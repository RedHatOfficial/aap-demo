"""Native V2 deployment of the Automation Portal through its operator."""

from __future__ import annotations

import argparse
import base64
import copy
import json
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Sequence
from urllib.parse import urlsplit

import yaml

from aap_demo.addons.ao.api import Http, tls_context
from aap_demo.addons.base import AddonKind
from aap_demo.addons.common import gateway, kube
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.cluster import aap as aap_mod
from aap_demo.cluster import ingress_ca
from aap_demo.core import waiting
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError
from aap_demo.core.output import render
from aap_demo.exec import kubectl

NAME = "portal"
NAMESPACE = "automation-portal"
OPERATOR_PACKAGE = "automation-portal-operator"
OPERATOR_CHANNEL = "fast"
OPERATOR_SOURCE = "redhat-operators"
RHDH_NAMESPACE = "openshift-operators"
RHDH_SUBSCRIPTION = "rhdh"
RHDH_CHANNEL = "fast-1.10"
OAUTH_APP_NAME = "automation-portal"
STATE_FILE = "ownership.json"
SECRET_KEY = "oauth"  # pragma: allowlist secret
OWNER_LABEL = "app.kubernetes.io/managed-by"
OWNER = "aap-demo-portal"
STATE_VERSION = 3
PORTAL_CRD = "automationportals.automationportal.aap.redhat.com"
RHDH_OPERATOR_GROUP = "global-operators"
RHDH_UNPACK_BINDING = "aap-demo-portal-unpack"
PORTAL_CATALOG_BINDING = "aap-demo-portal-catalog"
PORTAL_UNPACK_BINDING = "aap-demo-portal-operator-unpack"
LEGACY_SCCS = ("anyuid", "privileged")
DEFAULT_TIMEOUT = 600
PORTAL_MIN_CPU_M = 1600
PORTAL_ROLLOUT_CPU_M = 2850
ARM_PLUGIN_IMAGE = "quay.io/aapdemo/automation-portal-catalog"
ARM_PLUGIN_TAG = "sha256:930fa5c791cf0ac4100ff6b0d86e751838f81b34ef5d3084890f9ea89d289e34"

Sleep = Callable[[float], None]


class PortalAddon:
    name = NAME
    kind: AddonKind = "native"
    public = True
    needs_cluster = True

    def __init__(self, *, sleep: Sleep = time.sleep) -> None:
        self.sleep = sleep

    def enable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        del args
        if _bool_env(ctx, "PORTAL_GITHUB_ENABLED", False):
            _github_auth_type(ctx)
        ctx.console.addon_step("Check Portal prerequisites")
        _cpu_preflight(ctx)
        namespace = _namespace(ctx)
        state = _load_state(ctx)
        if state:
            _validate_state(ctx, state)
        else:
            state = _capture_state(ctx, namespace)
        channel = _rhdh_channel(ctx, state["aap_namespace"])
        _save_state(ctx, state)

        aap_namespace = gateway.aap_namespace(ctx)
        aap_url = gateway.gateway_url(ctx, namespace=aap_namespace, platform_name=state["aap_name"])
        admin_password = aap_mod.admin_password(ctx, aap_namespace)
        if not admin_password:
            raise AddonError(
                "could not read the AAP admin password",
                hint=f"kubectl get secrets -n {aap_namespace}",
            )

        ctx.console.addon_step("Prepare the Portal catalog")
        _ensure_namespace(ctx, namespace, state)
        source_namespace = _prepare_catalog_source(ctx, namespace, aap_namespace, state)
        _ensure_rhdh_namespace(ctx, source_namespace, state)
        ctx.console.addon_step("Install the Portal operator")
        _install_operator(ctx, namespace, source_namespace, state, sleep=self.sleep)
        route_host = _route_host(ctx, aap_url)
        document = _portal_document(
            ctx,
            namespace=namespace,
            route_host=route_host,
            check_ssl=_bool_env(ctx, "PORTAL_CHECK_SSL", True),
        )
        _check_plugin_schema(ctx, document)
        _configure_rhdh_subscription(ctx, source_namespace, state, channel=channel)
        ctx.console.addon_step("Wait for the Developer Hub bundle")
        _wait_for_rhdh_bundle(
            ctx, state, sleep=self.sleep, local_catalog=source_namespace != "openshift-marketplace"
        )

        ctx.console.addon_step("Prepare Portal credentials")
        organization = _ensure_organization(ctx, aap_url, admin_password)
        credentials = _ensure_credentials(
            ctx,
            aap_url,
            admin_password,
            namespace=namespace,
            organization=organization,
            state=state,
        )
        _apply_portal_secrets(ctx, namespace, aap_url, credentials, state)
        _apply_owned_document(
            ctx,
            state,
            document,
            message="could not apply the Automation Portal resource",
        )

        ctx.console.addon_step("Wait for the Portal deployment")
        deployment = _wait_for_deployment(ctx, namespace, sleep=self.sleep)
        _wait_for_rollout(ctx, deployment, namespace)
        _patch_router_host_alias(ctx, deployment, aap_url, namespace)
        _wait_for_rollout(ctx, deployment, namespace)
        ctx.console.addon_step("Check Portal readiness and OAuth")
        _wait_for_portal(ctx, namespace, sleep=self.sleep)
        _patch_oauth_redirect(ctx, aap_url, admin_password, credentials["oauth_app_id"], route_host)

        _remember(ctx)
        _say(
            ctx,
            "Automation Portal enabled",
            namespace=namespace,
            route=f"https://{route_host}",
            operator=_operator_package(ctx),
            image=_image_reference(ctx),
        )
        return 0

    def disable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        del args
        state = _load_state(ctx)
        if not state:
            _say(ctx, "Automation Portal is not enabled")
            return 0
        _validate_state(ctx, state, for_disable=True)
        namespace = str(state["namespace"])
        self._revoke_credentials(ctx, state)

        for key in _cleanup_order(state):
            _delete_owned_resource(ctx, state, key)

        _delete_state(ctx)
        _forget(ctx)
        _say(ctx, "Automation Portal disabled", namespace=namespace)
        return 0

    def status(self, ctx: AppContext, args: argparse.Namespace) -> int:
        del args
        namespace = _namespace(ctx)
        portal = _read_portal(ctx, _portal_name(ctx), namespace)
        route = _route(ctx, namespace, portal) if portal else ""
        phase = str((portal or {}).get("status", {}).get("phase") or "absent")
        ready = bool(portal) and phase.lower() in {"running", "ready"} and bool(route)
        _say(
            ctx,
            "Automation Portal status",
            namespace=namespace,
            readiness="ready" if ready else ("absent" if portal is None else "not-ready"),
            route=f"https://{route}" if route else None,
            phase=phase,
        )
        return 0 if ready else 1

    def _revoke_credentials(self, ctx: AppContext, state: Mapping[str, Any]) -> None:
        ownership = state.get("credentials")
        if not isinstance(ownership, Mapping):
            return
        app_owned = bool(ownership.get("oauth_app_owned"))
        token_owned = bool(ownership.get("api_token_owned"))
        if not app_owned and not token_owned:
            return
        try:
            saved = _load_credentials(ctx)
            _check_credential_ids(ownership, saved)
            app_id = str(ownership.get("oauth_app_id") or "")
            token_id = str(ownership.get("api_token_id") or "")
            aap_namespace = str(state["aap_namespace"])
            url = gateway.gateway_url(ctx, namespace=aap_namespace, platform_name=state["aap_name"])
            password = aap_mod.admin_password(ctx, aap_namespace)
            if not password:
                raise AddonError("could not read the AAP admin password while disabling the portal")
            http = Http(context=tls_context(ctx))
            headers = {"Authorization": _basic_auth("admin", password)}
            if token_owned:
                _delete_aap_resource(
                    http,
                    f"{url}/api/gateway/v1/tokens/{token_id}/",
                    headers,
                    "AAP catalog token",
                )
            if app_owned:
                _delete_aap_resource(
                    http,
                    f"{url}/api/gateway/v1/applications/{app_id}/",
                    headers,
                    "AAP OAuth application",
                )
        except AddonError:
            raise
        except Exception as exc:  # noqa: BLE001 - retain state and credentials on failure
            raise AddonError(
                "could not revoke the Automation Portal AAP credentials",
                hint=type(exc).__name__,
            ) from exc
        try:
            ctx.secrets.scoped(NAME).delete(SECRET_KEY)
        except Exception as exc:  # noqa: BLE001 - retain state if local cleanup fails
            raise AddonError(
                "could not remove the local Automation Portal credentials",
                hint=type(exc).__name__,
            ) from exc


def _namespace(ctx: AppContext) -> str:
    return str(
        ctx.env.get("PORTAL_NAMESPACE") or ctx.env.get("PORTAL_OPERATOR_NAMESPACE") or NAMESPACE
    )


def _operator_package(ctx: AppContext) -> str:
    return str(ctx.env.get("PORTAL_OPERATOR_PACKAGE") or OPERATOR_PACKAGE)


def _operator_channel(ctx: AppContext) -> str:
    return str(ctx.env.get("PORTAL_OPERATOR_CHANNEL") or OPERATOR_CHANNEL)


def _operator_source(ctx: AppContext) -> str:
    return str(ctx.env.get("PORTAL_OPERATOR_SOURCE") or OPERATOR_SOURCE)


def _oauth_app_name(ctx: AppContext) -> str:
    return str(ctx.env.get("OAUTH_APP_NAME") or OAUTH_APP_NAME)


def _cpu_millicores(value: object) -> int:
    raw = str(value or "").strip()
    if not raw:
        return 0
    try:
        quantity = Decimal(raw[:-1]) if raw.endswith("m") else Decimal(raw) * 1000
    except InvalidOperation:
        return 0
    return max(0, int(quantity))


def _cpu_preflight(ctx: AppContext) -> None:
    if _bool_env(ctx, "SKIP_CPU_PREFLIGHT", False):
        return
    node = ctx.runner.run(
        ["kubectl", "get", "node", "-o", "jsonpath={.items[0].status.allocatable.cpu}"]
    )
    allocatable = _cpu_millicores(node.stdout if node.ok else "")
    if not allocatable:
        ctx.console.warn("Could not read allocatable CPU; skipping portal CPU preflight")
        return

    pods = ctx.runner.run(["kubectl", "get", "pods", "-A", "-o", "json"])
    if not pods.ok:
        ctx.console.warn("Could not read running pod CPU requests; skipping portal CPU preflight")
        return
    try:
        items = json.loads(pods.stdout or "{}").get("items", [])
    except json.JSONDecodeError:
        ctx.console.warn("Could not parse pod CPU requests; skipping portal CPU preflight")
        return
    requested = 0
    for pod in items if isinstance(items, list) else []:
        if not isinstance(pod, dict) or (pod.get("status") or {}).get("phase") != "Running":
            continue
        for container in (pod.get("spec") or {}).get("containers", []):
            if isinstance(container, dict):
                resources = container.get("resources") or {}
                requested += _cpu_millicores((resources.get("requests") or {}).get("cpu"))

    headroom = allocatable - requested
    if headroom >= PORTAL_ROLLOUT_CPU_M:
        return
    ctx.console.warn(
        f"Portal CPU headroom is {headroom}m; the recommended rollout headroom is "
        f"{PORTAL_ROLLOUT_CPU_M}m."
    )
    if headroom < PORTAL_MIN_CPU_M:
        ctx.console.warn(
            f"Headroom is below the portal minimum of {PORTAL_MIN_CPU_M}m; "
            "PostgreSQL may remain Pending."
        )
    ctx.console.note("Proceeding anyway; the portal install may stall until CPU is freed.")


def _portal_name(ctx: AppContext) -> str:
    return str(ctx.env.get("PORTAL_NAME") or "portal")


def _state_dir(ctx: AppContext) -> Path:
    path = ctx.paths.addon_dir(NAME)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def _state_path(ctx: AppContext) -> Path:
    return _state_dir(ctx) / STATE_FILE


def _load_state(ctx: AppContext) -> Dict[str, Any]:
    path = _state_path(ctx)
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AddonError("could not read the portal ownership state", hint=str(exc)) from exc
    return value if isinstance(value, dict) else {}


def _save_state(ctx: AppContext, value: Mapping[str, Any]) -> None:
    path = _state_path(ctx)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(dict(value), sort_keys=True) + "\n", encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(path)


def _delete_state(ctx: AppContext) -> None:
    path = _state_path(ctx)
    path.unlink(missing_ok=True)
    try:
        path.parent.rmdir()
    except OSError:
        pass


def _resource_key(kind: str, name: str, namespace: str = "") -> str:
    return f"{kind}:{namespace}:{name}"


def _uid(document: Mapping[str, Any] | None) -> str:
    return str((document or {}).get("metadata", {}).get("uid") or "")


def _is_owned(document: Mapping[str, Any] | None) -> bool:
    labels = (document or {}).get("metadata", {}).get("labels") or {}
    return labels.get(OWNER_LABEL) == OWNER


def _capture_resource(
    ctx: AppContext,
    state: Dict[str, Any],
    kind: str,
    name: str,
    namespace: str = "",
    *,
    delete: bool = True,
) -> None:
    current = (
        _read_portal(ctx, name, namespace)
        if kind == "automationportal"
        else kube.read_object(ctx, kind, name, namespace=namespace)
    )
    state["resources"][_resource_key(kind, name, namespace)] = {
        "kind": kind,
        "name": name,
        "namespace": namespace,
        "uid": _uid(current),
        "created": current is None,
        "managed": _is_owned(current),
        "delete": delete,
    }


def _read_portal(ctx: AppContext, name: str, namespace: str) -> Dict[str, Any] | None:
    # An unknown resource type is not the same kubectl error as an absent CR.
    if kube.read_object(ctx, "crd", PORTAL_CRD) is None:
        return None
    return kube.read_object(ctx, "automationportal", name, namespace=namespace)


def _identity(ctx: AppContext, namespace: str) -> Dict[str, str]:
    cluster = _uid(kube.read_object(ctx, "namespace", "kube-system"))
    platform = aap_mod.instance_name(ctx, namespace)
    if not cluster or not platform:
        raise AddonError("could not identify the Portal cluster and AAP instance")
    uid = _uid(kube.read_object(ctx, "aap", platform, namespace=namespace))
    if not uid:
        raise AddonError("could not identify the Portal AAP instance")
    return {"cluster_uid": cluster, "aap_uid": uid, "aap_name": platform}


def forget_cluster_state(ctx: AppContext) -> None:
    """Forget local Portal identities only after the old CRC VM is gone."""
    if (ctx.paths.addon_dir(NAME) / STATE_FILE).is_file():
        ctx.secrets.scoped(NAME).delete(SECRET_KEY)
        _delete_state(ctx)


def _capture_state(ctx: AppContext, namespace: str) -> Dict[str, Any]:
    package = _operator_package(ctx)
    portal_name = _portal_name(ctx)
    state: Dict[str, Any] = {
        "version": STATE_VERSION,
        "namespace": namespace,
        "portal_name": portal_name,
        "operator_package": package,
        "aap_namespace": gateway.aap_namespace(ctx),
        **_identity(ctx, gateway.aap_namespace(ctx)),
        "resources": {},
        "credentials": {
            "oauth_app_id": "",
            "api_token_id": "",
            "oauth_app_owned": False,
            "api_token_owned": False,
        },
    }
    for kind, name, resource_namespace, delete in (
        ("namespace", namespace, "", True),
        ("operatorgroup", "automation-portal", namespace, True),
        ("subscription", package, namespace, True),
        ("automationportal", portal_name, namespace, True),
        ("secret", "secrets-rhaap-portal", namespace, True),
        ("secret", "portal-ingress-ca", namespace, True),
        ("secret", "portal-registry-auth", namespace, True),
        ("secret", "secrets-scm", namespace, True),
        # The upstream portal operator hard-codes this namespace. It is a
        # shared platform namespace and is never removed by this addon.
        ("namespace", RHDH_NAMESPACE, "", False),
        ("operatorgroup", RHDH_OPERATOR_GROUP, RHDH_NAMESPACE, False),
        ("subscription", RHDH_SUBSCRIPTION, RHDH_NAMESPACE, True),
    ):
        _capture_resource(ctx, state, kind, name, resource_namespace, delete=delete)
    saved = _load_credentials(ctx)
    if saved:
        raise AddonError("stored Portal credentials have no matching ownership record")
    if not state["resources"][_resource_key("subscription", RHDH_SUBSCRIPTION, RHDH_NAMESPACE)][
        "created"
    ]:
        raise AddonError("refusing to claim an existing shared RHDH Subscription")
    return state


def _validate_state(
    ctx: AppContext, state: Mapping[str, Any], *, for_disable: bool = False
) -> None:
    if state.get("version") != STATE_VERSION:
        raise AddonError(
            "the portal ownership state is from an older version",
            hint="Run the previous portal disable command, then retry.",
        )
    required = (
        "namespace",
        "portal_name",
        "operator_package",
        "aap_namespace",
        "resources",
        "credentials",
    )
    if any(not state.get(key) for key in required):
        raise AddonError(
            "the portal ownership state is incomplete",
            hint="Remove the portal manually, then retry.",
        )
    expected = _identity(ctx, str(state["aap_namespace"]))
    if any(state.get(k) != value for k, value in expected.items()):
        raise AddonError("refusing to manage Portal on a replacement cluster or AAP instance")
    _check_credential_ids(state["credentials"], _load_credentials(ctx))
    namespace = str(state["namespace"])
    entry = state["resources"].get(_resource_key("namespace", namespace), {})
    current = kube.read_object(ctx, "namespace", namespace)
    if current and entry.get("uid") != _uid(current):
        raise AddonError(f"refusing to manage a replacement namespace {namespace}")
    if for_disable:
        return
    current = {
        "aap_namespace": gateway.aap_namespace(ctx),
        "namespace": _namespace(ctx),
        "portal_name": _portal_name(ctx),
        "operator_package": _operator_package(ctx),
    }
    for key, value in current.items():
        if str(state.get(key)) != value:
            raise AddonError(
                "portal configuration changed after the install started",
                hint=f"Disable the existing portal before changing {key}.",
            )


def _resource_entry(
    ctx: AppContext,
    state: Dict[str, Any],
    kind: str,
    name: str,
    namespace: str = "",
    *,
    delete: bool = True,
) -> Dict[str, Any]:
    key = _resource_key(kind, name, namespace)
    resources = state.setdefault("resources", {})
    entry = resources.get(key)
    if isinstance(entry, dict):
        if (
            entry.get("kind") != kind
            or entry.get("name") != name
            or entry.get("namespace", "") != namespace
        ):
            raise AddonError(f"portal ownership state does not match {kind} {name}")
        return entry
    current = kube.read_object(ctx, kind, name, namespace=namespace)
    entry = {
        "kind": kind,
        "name": name,
        "namespace": namespace,
        "uid": _uid(current),
        "created": current is None,
        "managed": _is_owned(current),
        "delete": delete,
    }
    resources[key] = entry
    return entry


def _guard_resource(
    ctx: AppContext,
    state: Dict[str, Any],
    kind: str,
    name: str,
    namespace: str = "",
    *,
    delete: bool = True,
) -> Dict[str, Any] | None:
    entry = _resource_entry(ctx, state, kind, name, namespace, delete=delete)
    current = kube.read_object(ctx, kind, name, namespace=namespace)
    if current is None:
        if not entry["created"]:
            raise AddonError(f"the previously owned {kind} {name} disappeared")
        _save_state(ctx, state)
        return None
    expected_uid = str(entry.get("uid") or "")
    actual_uid = _uid(current)
    if expected_uid and actual_uid != expected_uid:
        raise AddonError(f"refusing to use a replacement {kind} {name}")
    if kind == "rolebinding" and (not entry["created"] or not expected_uid):
        raise AddonError(f"refusing to claim an existing shared RoleBinding {name}")
    if not entry["created"] and not entry.get("managed") and not _is_owned(current):
        raise AddonError(
            f"refusing to modify unowned {kind} {name}",
            hint=(
                f"Add the {OWNER_LABEL}={OWNER} label only after verifying this resource "
                "belongs to the portal."
            ),
        )
    if entry["created"] and not expected_uid and not _is_owned(current):
        raise AddonError(f"refusing to modify unowned {kind} {name}")
    entry["uid"] = _uid(current)
    entry["managed"] = _is_owned(current)
    _save_state(ctx, state)
    return current


def _record_resource(
    ctx: AppContext, state: Dict[str, Any], kind: str, name: str, namespace: str = ""
) -> None:
    entry = _resource_entry(ctx, state, kind, name, namespace)
    current = kube.read_object(ctx, kind, name, namespace=namespace)
    if current is not None:
        entry["uid"] = _uid(current)
        entry["managed"] = _is_owned(current)
    _save_state(ctx, state)


def _apply_owned_document(
    ctx: AppContext,
    state: Dict[str, Any],
    document: Mapping[str, Any],
    *,
    message: str,
    delete: bool = True,
) -> None:
    metadata = document.get("metadata") or {}
    kind = str(document.get("kind") or "").lower()
    name = str(metadata.get("name") or "")
    namespace = str(metadata.get("namespace") or "")
    if not kind or not name:
        raise AddonError("portal generated an invalid Kubernetes resource")
    current = _guard_resource(ctx, state, kind, name, namespace, delete=delete)
    if kind in {"secret", "rolebinding"}:
        # Applying stringData merges into data and retains credentials from
        # the previous auth mode. Replace the exact version we inspected.
        body = dict(document)
        if current:
            body["metadata"] = {
                **metadata,
                "resourceVersion": current["metadata"]["resourceVersion"],
            }
        action = "replace" if current else "create"
        result = ctx.runner.run(
            ["kubectl", action, "-f", "-", "-o", "jsonpath={.metadata.uid}"], input=json.dumps(body)
        )
        if not result.ok or not result.stdout.strip():
            # kubectl can include the entire Secret in a validation error.
            raise AddonError(message)
        state["resources"][_resource_key(kind, name, namespace)].update(
            uid=result.stdout.strip(), managed=True
        )
        _save_state(ctx, state)
        return
    kube.apply_or_raise(ctx, yaml.safe_dump(dict(document), sort_keys=False), message=message)
    _record_resource(ctx, state, kind, name, namespace)


def _delete_owned_resource(ctx: AppContext, state: Dict[str, Any], key: str) -> None:
    entry = state.get("resources", {}).get(key)
    if not isinstance(entry, dict) or not entry.get("delete") or not entry.get("created"):
        return
    kind = str(entry.get("kind") or "")
    name = str(entry.get("name") or "")
    namespace = str(entry.get("namespace") or "")
    if not entry.get("uid"):
        # Creation failed or lost a race. We have no object to remove.
        return
    current = (
        _read_portal(ctx, name, namespace)
        if kind == "automationportal"
        else kube.read_object(ctx, kind, name, namespace=namespace)
    )
    if current is None:
        return
    expected_uid = str(entry.get("uid") or "")
    if namespace == RHDH_NAMESPACE and kind == "subscription" and not _is_owned(current):
        raise AddonError("refusing to remove an unowned shared RHDH Subscription")
    if not expected_uid or _uid(current) != expected_uid:
        raise AddonError(f"refusing to delete a replacement {kind} {name}")
    argv = ["kubectl", "delete", kind, name]
    if namespace:
        argv.extend(["-n", namespace])
    argv.append("--ignore-not-found")
    if kind == "namespace":
        argv.extend(["--wait=true", "--timeout=120s"])
    result = ctx.runner.run(argv)
    if not result.ok:
        raise AddonError(
            "could not remove the Automation Portal",
            hint=kube.output_of(result) or None,
        )


def _cleanup_order(state: Mapping[str, Any]) -> Sequence[str]:
    resources = state.get("resources") or {}
    # JSON state is sorted by key. Delete the CR before its operator and namespace.
    order = (
        "automationportal",
        "subscription",
        "secret",
        "catalogsource",
        "operatorgroup",
        "rolebinding",
        "clusterrolebinding",
        "namespace",
    )
    priorities = {kind: index for index, kind in enumerate(order)}
    return tuple(sorted(resources, key=lambda key: priorities.get(resources[key]["kind"], -1)))


def _delete_aap_resource(
    http: Http, url: str, headers: Mapping[str, str], description: str
) -> None:
    if url.endswith("//"):
        raise AddonError(f"cannot revoke the {description}: its ID is missing")
    response = http.call("DELETE", url, headers=dict(headers))
    if response.status != 404 and not response.ok:
        raise AddonError(f"could not revoke the {description}", hint=f"HTTP {response.status}")


def _ensure_namespace(ctx: AppContext, namespace: str, state: Dict[str, Any]) -> None:
    document = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": namespace,
            "labels": {
                OWNER_LABEL: OWNER,
                "pod-security.kubernetes.io/enforce": "restricted",
                "pod-security.kubernetes.io/audit": "restricted",
                "pod-security.kubernetes.io/warn": "restricted",
            },
        },
    }
    _apply_owned_document(ctx, state, document, message="could not configure portal namespace")
    _remove_legacy_scc_bindings(ctx, namespace, state)


def _remove_legacy_scc_bindings(ctx: AppContext, namespace: str, state: Mapping[str, Any]) -> None:
    for scc in LEGACY_SCCS:
        name = f"aap-demo-portal-scc-{scc}-{namespace}-group"
        current = kube.read_object(ctx, "clusterrolebinding", name)
        if current is None:
            continue
        key = _resource_key("clusterrolebinding", name)
        recorded_uid = state["resources"].get(key, {}).get("uid")
        subjects = current.get("subjects") or []
        expected_subject = {"kind": "Group", "name": f"system:serviceaccounts:{namespace}"}
        # The API server defaults apiGroup for Group subjects on readback.
        stored_subject = {**expected_subject, "apiGroup": "rbac.authorization.k8s.io"}
        if (
            not _is_owned(current)
            or (recorded_uid and recorded_uid != _uid(current))
            or (current.get("roleRef") or {}).get("name") != f"system:openshift:scc:{scc}"
            or subjects not in ([expected_subject], [stored_subject])
        ):
            raise AddonError(f"refusing to remove an unowned legacy {scc} SCC binding")
        result = ctx.runner.run(
            ["kubectl", "delete", "clusterrolebinding", name, "--ignore-not-found"]
        )
        if not result.ok:
            raise AddonError(
                f"could not remove the legacy {scc} SCC binding",
                hint=kube.output_of(result) or None,
            )


def _ensure_rhdh_namespace(ctx: AppContext, source_namespace: str, state: Dict[str, Any]) -> None:
    if kube.read_object(ctx, "namespace", RHDH_NAMESPACE) is None:
        _apply_owned_document(
            ctx,
            state,
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": RHDH_NAMESPACE}},
            message="could not create the RHDH operator namespace",
            delete=False,
        )

    if (
        kube.read_object(ctx, "operatorgroup", RHDH_OPERATOR_GROUP, namespace=RHDH_NAMESPACE)
        is None
    ):
        operator_group = {
            "apiVersion": "operators.coreos.com/v1",
            "kind": "OperatorGroup",
            "metadata": {
                "name": RHDH_OPERATOR_GROUP,
                "namespace": RHDH_NAMESPACE,
                "labels": {OWNER_LABEL: OWNER},
            },
            "spec": {},
        }
        _apply_owned_document(
            ctx,
            state,
            operator_group,
            message="could not configure RHDH OLM",
            delete=False,
        )
    if source_namespace not in {"openshift-marketplace", RHDH_NAMESPACE}:
        _allow_catalog_uid(
            ctx,
            state,
            "aap-demo-portal-catalog",
            _operator_source(ctx),
            namespace=RHDH_NAMESPACE,
        )
        _copy_catalog_source(ctx, source_namespace, RHDH_NAMESPACE, state)


def _allow_catalog_uid(
    ctx: AppContext,
    state: Dict[str, Any],
    name: str,
    account: str,
    *,
    namespace: str,
) -> None:
    # MicroShift's OLM catalog and unpack job run as non-root UID 1001,
    # outside the namespace's allocated UID range.
    binding = {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "RoleBinding",
        "metadata": {"name": name, "namespace": namespace, "labels": {OWNER_LABEL: OWNER}},
        "roleRef": {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": "ClusterRole",
            "name": "system:openshift:scc:nonroot-v2",
        },
        "subjects": [{"kind": "ServiceAccount", "name": account, "namespace": namespace}],
    }
    _apply_owned_document(
        ctx,
        state,
        binding,
        message=f"could not configure the {account} service account in {namespace}",
    )


def _csv_ready(ctx: AppContext, sub: Mapping[str, Any], namespace: str) -> bool:
    status = sub.get("status") or {}
    csv = status.get("installedCSV")
    if not csv or (status.get("currentCSV") and status["currentCSV"] != csv):
        return False
    return (
        kubectl.jsonpath(ctx.runner, "csv", csv, "-n", namespace, path="{.status.phase}")
        == "Succeeded"
    )


def _wait_for_rhdh_bundle(
    ctx: AppContext, state: Dict[str, Any], *, sleep: Sleep, local_catalog: bool
) -> None:
    def resolved(_attempt: int) -> bool:
        sub = kube.read_object(ctx, "subscription", RHDH_SUBSCRIPTION, namespace=RHDH_NAMESPACE)
        entry = state["resources"][_resource_key("subscription", RHDH_SUBSCRIPTION, RHDH_NAMESPACE)]
        if not sub or _uid(sub) != entry["uid"]:
            raise AddonError("the RHDH Subscription changed during installation")
        return _csv_ready(ctx, sub, RHDH_NAMESPACE)

    key = _resource_key("rolebinding", RHDH_UNPACK_BINDING, RHDH_NAMESPACE)
    try:
        if resolved(0):
            return
        if local_catalog:
            _allow_catalog_uid(ctx, state, RHDH_UNPACK_BINDING, "default", namespace=RHDH_NAMESPACE)
        if not waiting.wait_for(resolved, timeout=DEFAULT_TIMEOUT, interval=3, sleep=sleep).ok:
            raise AddonError("RHDH operator did not become ready")
    finally:
        if key in state["resources"]:
            _delete_owned_resource(ctx, state, key)


def _rhdh_channel(ctx: AppContext, aap_namespace: str) -> str:
    channel = str(ctx.env.get("PORTAL_RHDH_CHANNEL") or RHDH_CHANNEL)
    namespace = str(ctx.env.get("PORTAL_OPERATOR_SOURCE_NAMESPACE") or aap_namespace)
    package = kube.read_object(ctx, "packagemanifest", RHDH_SUBSCRIPTION, namespace=namespace)
    status = (package or {}).get("status") or {}
    if not package or status.get("catalogSource") != _operator_source(ctx):
        return channel
    arch = _cluster_arch(ctx)
    labels = package.get("metadata", {}).get("labels") or {}
    if labels.get(f"operatorframework.io/arch.{arch}") == "unsupported":
        raise AddonError(
            f"the RHDH operator catalog marks {arch} as unsupported",
            hint="Use a compatible operator catalog or a supported cluster architecture.",
        )
    channels = {str(channel.get("name")) for channel in status.get("channels") or []}
    if channels and channel not in channels:
        raise AddonError(
            f"the RHDH operator catalog does not provide the requested {channel} channel",
            hint="Set PORTAL_RHDH_CHANNEL to a channel provided by the selected catalog.",
        )
    return channel


def _prepare_catalog_source(
    ctx: AppContext, namespace: str, aap_namespace: str, state: Dict[str, Any]
) -> str:
    source = _operator_source(ctx)
    source_namespace = str(ctx.env.get("PORTAL_OPERATOR_SOURCE_NAMESPACE") or "").strip()
    if source_namespace:
        if kube.read_object(ctx, "catalogsource", source, namespace=source_namespace) is None:
            raise AddonError(
                f"CatalogSource {source!r} was not found",
                hint=f"kubectl get catalogsource -n {source_namespace}",
            )
        return source_namespace

    if (
        aap_namespace != "openshift-marketplace"
        and kube.read_object(ctx, "catalogsource", source, namespace=aap_namespace) is not None
    ):
        _copy_catalog_source(ctx, aap_namespace, namespace, state)
        return namespace
    if kube.read_object(ctx, "catalogsource", source, namespace="openshift-marketplace"):
        return "openshift-marketplace"
    if kube.read_object(ctx, "catalogsource", source, namespace=aap_namespace):
        _copy_catalog_source(ctx, aap_namespace, namespace, state)
        return namespace
    raise AddonError(
        f"CatalogSource {source!r} was not found",
        hint=f"kubectl get catalogsource {source} -A",
    )


def _catalog_secret_name(name: str) -> str:
    return f"aap-demo-portal-{name}"


def _copy_catalog_source(
    ctx: AppContext, source_namespace: str, target_namespace: str, state: Dict[str, Any]
) -> None:
    source_name = _operator_source(ctx)
    source = kube.read_object(ctx, "catalogsource", source_name, namespace=source_namespace)
    if source is None:
        raise AddonError(
            f"could not read CatalogSource {source_name!r}",
            hint=f"kubectl get catalogsource {source_name} -n {source_namespace}",
        )
    spec = copy.deepcopy(source.get("spec") or {})
    if not spec.get("image"):
        raise AddonError(f"CatalogSource {source_name!r} has no image")
    secret_names = []
    for secret_name in spec.get("secrets") or []:
        target_name = _catalog_secret_name(str(secret_name))
        _copy_secret(ctx, str(secret_name), target_name, source_namespace, target_namespace, state)
        secret_names.append(target_name)
    if secret_names:
        spec["secrets"] = secret_names
    document = {
        "apiVersion": "operators.coreos.com/v1alpha1",
        "kind": "CatalogSource",
        "metadata": {
            "name": source_name,
            "namespace": target_namespace,
            "labels": {OWNER_LABEL: OWNER},
        },
        "spec": spec,
    }
    _apply_owned_document(
        ctx,
        state,
        document,
        message="could not copy the operator catalog",
    )


def _copy_secret(
    ctx: AppContext,
    source_name: str,
    target_name: str,
    source_namespace: str,
    target_namespace: str,
    state: Dict[str, Any],
) -> None:
    secret = kube.read_object(ctx, "secret", source_name, namespace=source_namespace)
    if secret is None:
        raise AddonError(
            f"operator catalog Secret {source_name!r} was not found",
            hint=f"kubectl get secret {source_name} -n {source_namespace}",
        )
    document = copy.deepcopy(secret)
    metadata = document.setdefault("metadata", {})
    metadata["name"] = target_name
    metadata["namespace"] = target_namespace
    metadata["labels"] = {**(metadata.get("labels") or {}), OWNER_LABEL: OWNER}
    for field in (
        "uid",
        "resourceVersion",
        "creationTimestamp",
        "managedFields",
        "ownerReferences",
    ):
        metadata.pop(field, None)
    _apply_owned_document(
        ctx,
        state,
        document,
        message=f"could not copy catalog Secret {source_name!r}",
    )


def _install_operator(
    ctx: AppContext,
    namespace: str,
    source_namespace: str,
    state: Dict[str, Any],
    *,
    sleep: Sleep = time.sleep,
) -> None:
    package = _operator_package(ctx)
    source = _operator_source(ctx)
    operator_group = {
        "apiVersion": "operators.coreos.com/v1",
        "kind": "OperatorGroup",
        "metadata": {
            "name": "automation-portal",
            "namespace": namespace,
            "labels": {OWNER_LABEL: OWNER},
        },
        "spec": {"targetNamespaces": [namespace]},
    }
    subscription = {
        "apiVersion": "operators.coreos.com/v1alpha1",
        "kind": "Subscription",
        "metadata": {
            "name": package,
            "namespace": namespace,
            "labels": {OWNER_LABEL: OWNER},
        },
        "spec": {
            "channel": _operator_channel(ctx),
            "installPlanApproval": "Automatic",
            "name": package,
            "source": source,
            "sourceNamespace": source_namespace,
        },
    }
    unpack_key = _resource_key("rolebinding", PORTAL_UNPACK_BINDING, namespace)
    try:
        if source_namespace == namespace:
            _allow_catalog_uid(
                ctx,
                state,
                PORTAL_CATALOG_BINDING,
                source,
                namespace=namespace,
            )
        _allow_catalog_uid(
            ctx,
            state,
            PORTAL_UNPACK_BINDING,
            "default",
            namespace=namespace,
        )
        _apply_owned_document(
            ctx,
            state,
            operator_group,
            message="could not install the Automation Portal Operator",
        )
        _apply_owned_document(
            ctx,
            state,
            subscription,
            message="could not install the Automation Portal Operator",
        )

        def ready(_attempt: int) -> bool:
            if not kubectl.exists(ctx.runner, "crd", PORTAL_CRD):
                return False
            sub = kube.read_object(ctx, "subscription", package, namespace=namespace)
            return sub is not None and _csv_ready(ctx, sub, namespace)

        result = waiting.wait_for(
            ready,
            timeout=DEFAULT_TIMEOUT,
            interval=5,
            description="Automation Portal Operator",
            sleep=sleep,
        )
        if not result.ok:
            raise AddonError(
                "Automation Portal Operator did not become ready",
                hint=f"kubectl get subscription,csv -n {namespace}",
            )
    finally:
        if unpack_key in state["resources"]:
            _delete_owned_resource(ctx, state, unpack_key)


def _ensure_organization(ctx: AppContext, url: str, password: str) -> str:
    http = Http(context=tls_context(ctx))
    headers = {"Authorization": _basic_auth("admin", password)}
    response = http.call(
        "GET", f"{url}/api/gateway/v1/organizations/?page_size=200", headers=headers
    )
    if not response.ok:
        raise AddonError("could not list AAP organizations", hint=f"HTTP {response.status}")
    items = response.items()
    if items and items[0].get("id") is not None:
        return str(items[0]["id"])
    response = http.call(
        "POST",
        f"{url}/api/gateway/v1/organizations/",
        body={"name": "Default", "description": "Default organization for Automation Portal"},
        headers=headers,
    )
    if not response.ok or response.field("id") == "":
        raise AddonError("could not create the AAP organization", hint=f"HTTP {response.status}")
    return response.field("id")


def _check_credential_ids(ownership: Mapping[str, Any], saved: Mapping[str, Any]) -> None:
    for key in ("oauth_app", "api_token"):
        recorded = str(ownership.get(f"{key}_id") or "")
        stored = str(saved.get(f"{key}_id") or "")
        if ownership.get(f"{key}_owned"):
            if recorded.isdecimal() and int(recorded) > 0 and (not stored or recorded == stored):
                continue
        elif not recorded and not stored:
            continue
        raise AddonError("Portal credential IDs do not match the ownership record")


def _ensure_credentials(
    ctx: AppContext,
    url: str,
    password: str,
    *,
    namespace: str,
    organization: str,
    state: Dict[str, Any],
) -> Dict[str, str]:
    del namespace
    app_name = _oauth_app_name(ctx)
    saved = _load_credentials(ctx)
    ownership = state["credentials"]
    _check_credential_ids(ownership, saved)
    for key in ("oauth_app", "api_token"):
        if ownership.get(f"{key}_owned") and not saved.get(f"{key}_id"):
            raise AddonError(
                "missing stored Portal credentials", hint="Run aap-demo disable portal first."
            )
    http = Http(context=tls_context(ctx))
    headers = {"Authorization": _basic_auth("admin", password)}
    base = f"{url}/api/gateway/v1"
    app_id = str(saved.get("oauth_app_id") or "")
    existing = http.call("GET", f"{base}/applications/?name={app_name}", headers=headers)
    if not existing.ok:
        raise AddonError(
            "could not inspect the AAP OAuth application", hint=f"HTTP {existing.status}"
        )
    apps = [item for item in existing.items() if item.get("name") == app_name]
    current = next((item for item in apps if str(item.get("id")) == app_id), None)

    def checkpoint(key: str, resource: str) -> None:
        # AAP only returns the secret at creation. Persist each response
        # independently so a token rejection can resume with the same app.
        identifier = str(saved[f"{key}_id"])
        ownership[f"{key}_id"] = identifier
        ownership[f"{key}_owned"] = True
        try:
            _save_state(ctx, state)
            ctx.secrets.scoped(NAME).set(SECRET_KEY, json.dumps(saved, sort_keys=True))
        except Exception as exc:  # noqa: BLE001 - compensate only for this POST
            _delete_aap_resource(http, f"{base}/{resource}/{identifier}/", headers, resource)
            ownership[f"{key}_id"] = ""
            ownership[f"{key}_owned"] = False
            _save_state(ctx, state)
            raise AddonError(
                "could not persist Portal credentials", hint=type(exc).__name__
            ) from exc

    if saved and (
        not saved.get("client_id")
        or not saved.get("client_secret")
        or current is None
        or current.get("client_id", saved["client_id"]) != saved["client_id"]
    ):
        raise AddonError(
            f"the owned AAP OAuth application {app_name!r} was not found",
            hint="Run aap-demo disable portal, then enable it again.",
        )
    if current is None:
        if apps:
            raise AddonError(
                f"an unowned AAP OAuth application named {app_name!r} already exists",
                hint="Set OAUTH_APP_NAME to a unique value, then retry.",
            )
        created = http.call(
            "POST",
            f"{base}/applications/",
            body={
                "name": app_name,
                "organization": int(organization),
                "authorization_grant_type": "authorization-code",
                "client_type": "confidential",
                "redirect_uris": "https://example.com",
            },
            headers=headers,
        )
        if (
            not created.ok
            or not created.field("id").isdecimal()
            or not created.field("client_id")
            or not created.field("client_secret")
        ):
            raise AddonError(
                "could not create the AAP OAuth application", hint=f"HTTP {created.status}"
            )
        saved = {
            "oauth_app_id": created.field("id"),
            "client_id": created.field("client_id"),
            "client_secret": created.field("client_secret"),
        }
        checkpoint("oauth_app", "applications")

    token_values = (bool(saved.get("api_token")), bool(saved.get("api_token_id")))
    if any(token_values) and (token_values != (True, True) or not ownership.get("api_token_owned")):
        raise AddonError("the stored AAP catalog token has no complete ownership record")
    if not all(token_values):
        token = http.call(
            "POST",
            f"{base}/tokens/",
            body={"description": "Automation Portal catalog access", "scope": "write"},
            headers=headers,
        )
        if not token.ok or not token.field("token") or not token.field("id").isdecimal():
            raise AddonError("could not create the AAP catalog token", hint=f"HTTP {token.status}")
        saved["api_token"] = token.field("token")
        saved["api_token_id"] = token.field("id")
        checkpoint("api_token", "tokens")
    return {key: str(value) for key, value in saved.items()}


def _load_credentials(ctx: AppContext) -> Dict[str, Any]:
    raw = ctx.secrets.scoped(NAME).get(SECRET_KEY)
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AddonError(
            "stored portal credentials are invalid", hint="Run aap-demo disable portal"
        ) from exc
    return value if isinstance(value, dict) else {}


def _apply_portal_secrets(
    ctx: AppContext,
    namespace: str,
    url: str,
    credentials: Mapping[str, str],
    state: Dict[str, Any],
) -> None:
    values = {
        "aap-host-url": url,
        "oauth-client-id": credentials["client_id"],
        "oauth-client-secret": credentials["client_secret"],
        "aap-token": credentials["api_token"],
    }
    document = _secret_document(namespace, "secrets-rhaap-portal", values)
    _apply_owned_document(
        ctx,
        state,
        document,
        message="could not store portal credentials",
    )

    if _bool_env(ctx, "PORTAL_CHECK_SSL", True):
        ca = ingress_ca.fetch_cluster_ca(ctx)
        if not ca:
            raise AddonError(
                "could not read the live OpenShift ingress CA",
                hint="Run aap-demo trust-ca, then retry aap-demo enable portal.",
            )
        ca_secret = _secret_document(namespace, "portal-ingress-ca", {"ca-bundle.crt": ca})
        _apply_owned_document(
            ctx,
            state,
            ca_secret,
            message="could not store the portal ingress CA",
        )

    auth = _registry_auth(ctx, gateway.aap_namespace(ctx))
    if auth:
        registry = _secret_document(namespace, "portal-registry-auth", {"auth.json": auth})
        _apply_owned_document(
            ctx,
            state,
            registry,
            message="could not store portal registry credentials",
        )
    else:
        raise AddonError(
            "AAP registry pull secret was not found",
            hint=f"kubectl get secret redhat-operators-pull-secret -n {gateway.aap_namespace(ctx)}",
        )

    _apply_scm_secret(ctx, namespace, state)


def _registry_auth(ctx: AppContext, namespace: str) -> str:
    secret = kube.read_object(ctx, "secret", "redhat-operators-pull-secret", namespace=namespace)
    if not secret:
        return ""
    encoded = (secret.get("data") or {}).get(".dockerconfigjson")
    if not encoded:
        return ""
    try:
        auth = json.loads(base64.b64decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise AddonError("AAP registry pull secret is not valid JSON") from None
    if not isinstance(auth, dict):
        raise AddonError("AAP registry pull secret is not valid JSON")
    if _plugin_bundle(ctx) == (ARM_PLUGIN_IMAGE, ARM_PLUGIN_TAG):
        # shortcut: public temporary ARM bundle; remove Quay credentials until upstream replaces it
        auths = auth.get("auths")
        if isinstance(auths, dict):
            auths.pop("quay.io", None)
    return json.dumps(auth)


def _github_auth_type(ctx: AppContext) -> str:
    mode = str(ctx.env.get("PORTAL_GITHUB_AUTH_TYPE") or "app")
    if mode not in {"app", "token"}:
        raise AddonError("PORTAL_GITHUB_AUTH_TYPE must be app or token")
    return mode


def _apply_scm_secret(ctx: AppContext, namespace: str, state: Dict[str, Any]) -> None:
    if not _bool_env(ctx, "PORTAL_GITHUB_ENABLED", False):
        return
    if _github_auth_type(ctx) == "token":
        values = {"github-token": str(ctx.env.get("GITHUB_TOKEN") or "")}
    else:
        values = {
            name.lower().replace("_", "-"): str(ctx.env.get(name) or "")
            for name in ("GITHUB_APP_ID", "GITHUB_APP_CLIENT_ID", "GITHUB_APP_CLIENT_SECRET")
        }
        private_key = ctx.env.get("GITHUB_APP_PRIVATE_KEY_PATH")
        if not private_key:
            raise AddonError("GitHub integration credentials are incomplete")
        try:
            values["github-app-private-key"] = Path(private_key).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise AddonError("could not read the GitHub App private key") from exc
    if not all(values.values()):
        raise AddonError("GitHub integration credentials are incomplete")
    document = _secret_document(namespace, "secrets-scm", values)
    _apply_owned_document(
        ctx,
        state,
        document,
        message="could not store SCM credentials",
    )


def _secret_document(namespace: str, name: str, values: Mapping[str, str]) -> Dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": namespace, "labels": {OWNER_LABEL: OWNER}},
        "type": "Opaque",
        "stringData": dict(values),
    }


def _portal_document(
    ctx: AppContext, *, namespace: str, route_host: str, check_ssl: bool
) -> Dict[str, Any]:
    sync_interval = int(ctx.env.get("PORTAL_CATALOG_SYNC_INTERVAL") or "60")
    image = _image_config(ctx)
    deployment: Dict[str, Any] = {
        "image": image,
        "replicas": 1,
        "route": {"enabled": True, "host": route_host},
    }
    if check_ssl:
        deployment["caCertificates"] = {
            "secretRef": "portal-ingress-ca"  # pragma: allowlist secret
        }
    catalog: Dict[str, Any] = {
        "syncInterval": sync_interval,
        "jobTemplates": {"enabled": True},
        "collections": {"enabled": _bool_env(ctx, "PORTAL_COLLECTIONS_ENABLED", False)},
        "gitContents": {"enabled": _bool_env(ctx, "PORTAL_GIT_CONTENTS_ENABLED", False)},
    }
    spec: Dict[str, Any] = {
        "aap": {
            "checkSSL": check_ssl,
            "credentials": {"secretRef": "secrets-rhaap-portal"},  # pragma: allowlist secret
        },
        "deployment": deployment,
        "plugins": {
            "registry": str(ctx.env.get("PORTAL_PLUGIN_REGISTRY") or "registry.redhat.io"),
            "catalog": catalog,
        },
        "devtools": {"enabled": _bool_env(ctx, "PORTAL_DEVTOOLS_ENABLED", True)},
        "permissions": {"enabled": True},
    }
    catalog_index_image = str(ctx.env.get("PORTAL_PLUGIN_CATALOG_INDEX_IMAGE") or "").strip()
    if catalog_index_image:
        spec["plugins"]["catalogIndexImage"] = catalog_index_image
    plugin_image, plugin_tag = _plugin_bundle(ctx)
    if plugin_image:
        spec["plugins"]["ociPluginImage"] = plugin_image
    if plugin_tag:
        spec["plugins"]["tag"] = plugin_tag
    if _bool_env(ctx, "PORTAL_GITHUB_ENABLED", False):
        host = str(ctx.env.get("PORTAL_GITHUB_HOST") or "github.com")
        auth_type = _github_auth_type(ctx)
        spec["scm"] = {
            "credentials": {"secretRef": "secrets-scm"},  # pragma: allowlist secret
            "github": {"enabled": True, "host": host, "authType": auth_type},
        }
        spec["auth"] = {
            "providers": {
                "github": {
                    "enabled": True,
                    "credentials": {"secretRef": "secrets-scm"},  # pragma: allowlist secret
                }
            }
        }
    return {
        "apiVersion": "automationportal.aap.redhat.com/v1alpha1",
        "kind": "AutomationPortal",
        "metadata": {
            "name": _portal_name(ctx),
            "namespace": namespace,
            "labels": {OWNER_LABEL: OWNER},
        },
        "spec": spec,
    }


def _cluster_arch(ctx: AppContext) -> str:
    override = str(ctx.env.get("PORTAL_ARCH") or "").lower()
    if override in {"arm", "arm64", "aarch64"}:
        return "arm64"
    if override in {"x86", "x86_64", "amd64"}:
        return "amd64"
    result = ctx.runner.run(
        ["kubectl", "get", "nodes", "-o", "jsonpath={.items[0].status.nodeInfo.architecture}"]
    )
    if not result.ok or not result.stdout.strip():
        raise AddonError(
            "could not detect the cluster architecture",
            hint="kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}'",
        )
    architecture = result.stdout.strip().lower()
    if architecture in {"arm64", "aarch64"}:
        return "arm64"
    if architecture in {"amd64", "x86_64"}:
        return "amd64"
    raise AddonError("unsupported cluster architecture", hint=architecture)


def _plugin_bundle(ctx: AppContext) -> tuple[str, str]:
    image = str(ctx.env.get("PORTAL_PLUGIN_OCI_IMAGE") or "").strip()
    if not image and _cluster_arch(ctx) == "arm64":
        image = ARM_PLUGIN_IMAGE
    tag = str(ctx.env.get("PORTAL_PLUGIN_TAG") or "").strip()
    if not tag and image == ARM_PLUGIN_IMAGE:
        tag = ARM_PLUGIN_TAG
    return image, tag


def _check_plugin_schema(ctx: AppContext, document: Dict[str, Any]) -> None:
    # Older CRDs can silently prune the digest and pull an unintended version.
    requested = {"ociPluginImage", "tag", "catalogIndexImage"}.intersection(
        document["spec"]["plugins"]
    )
    if not requested:
        return
    crd = kube.read_object(ctx, "crd", PORTAL_CRD) or {}
    versions = crd.get("spec", {}).get("versions", [])
    version = document["apiVersion"].split("/")[-1]
    schema: Dict[str, Any] = next(
        (v["schema"]["openAPIV3Schema"] for v in versions if v["name"] == version and v["served"]),
        {},
    )
    for field in ("spec", "plugins"):
        schema = schema.get("properties", {}).get(field, {})
    missing = requested.difference(schema.get("properties", {}))
    if missing:
        raise AddonError(
            "AutomationPortal CRD does not support "
            + ", ".join(f"spec.plugins.{key}" for key in sorted(missing)),
            hint="Use a compatible Portal Operator and CRD as described in ADR-057.",
        )


def _image_config(ctx: AppContext) -> Dict[str, str]:
    arm = _cluster_arch(ctx) == "arm64"
    defaults = (
        ("quay.io", "rhdh-community/rhdh", "1.10")
        if arm
        else ("registry.redhat.io", "rhdh/rhdh-hub-rhel9", "1.10")
    )
    return {
        "registry": str(ctx.env.get("PORTAL_RHDH_REGISTRY") or defaults[0]),
        "repository": str(ctx.env.get("PORTAL_RHDH_REPOSITORY") or defaults[1]),
        "tag": str(ctx.env.get("PORTAL_RHDH_TAG") or defaults[2]),
    }


def _image_reference(ctx: AppContext) -> str:
    image = _image_config(ctx)
    return f"{image['registry']}/{image['repository']}:{image['tag']}"


def _route_host(ctx: AppContext, url: str) -> str:
    configured = str(ctx.env.get("PORTAL_ROUTE_HOST") or "").strip()
    if configured:
        parsed = urlsplit(configured if "://" in configured else f"https://{configured}")
        if parsed.hostname != configured.removeprefix("https://").removeprefix("http://"):
            raise AddonError("PORTAL_ROUTE_HOST must be a hostname without a path")
        return parsed.hostname
    host = urlsplit(url).hostname or ""
    if "." not in host:
        raise AddonError("could not derive the cluster application domain from the AAP route")
    return f"automation-portal.{host.split('.', 1)[1]}"


def _wait_for_deployment(ctx: AppContext, namespace: str, *, sleep: Sleep = time.sleep) -> str:
    result = waiting.wait_for(
        lambda _attempt: _portal_deployment(ctx, namespace),
        timeout=DEFAULT_TIMEOUT,
        interval=5,
        description="Automation Portal deployment",
        sleep=sleep,
    )
    if not result.ok or not result.value:
        raise AddonError(
            "Automation Portal deployment was not created",
            hint=f"kubectl get deployment -n {namespace}",
        )
    return str(result.value)


def _portal_deployment(ctx: AppContext, namespace: str) -> str:
    result = ctx.runner.run(["kubectl", "get", "deployment", "-n", namespace, "-o", "json"])
    if not result.ok:
        return ""
    try:
        items = json.loads(result.stdout or "{}").get("items", [])
    except json.JSONDecodeError:
        return ""
    matches = [item["metadata"]["name"] for item in items if _matches_deployment(ctx, item)]
    if len(matches) > 1:
        raise AddonError("multiple deployments match the Automation Portal")
    return str(matches[0]) if matches else ""


def _matches_deployment(ctx: AppContext, item: Mapping[str, Any]) -> bool:
    metadata = item.get("metadata") or {}
    expected = f"backstage-{_portal_name(ctx)}"
    name = metadata.get("name")
    label = (metadata.get("labels") or {}).get("rhdh.redhat.com/app")
    owners = metadata.get("ownerReferences") or []
    if owners and not any(
        ref.get("kind") == "Backstage"
        and ref.get("name") in {_portal_name(ctx), f"{_portal_name(ctx)}-backstage"}
        for ref in owners
    ):
        return False
    return name in {expected, f"{expected}-backstage"} and label in {
        None,
        expected,
        f"{expected}-backstage",
    }


def _matches_backstage(ctx: AppContext, item: Mapping[str, Any]) -> bool:
    metadata = item.get("metadata") or {}
    expected = _portal_name(ctx)
    owners = metadata.get("ownerReferences") or []
    return metadata.get("name") == expected and any(
        ref.get("kind") == "AutomationPortal" and ref.get("name") == expected for ref in owners
    )


def _patch_router_host_alias(
    ctx: AppContext, deployment: str, aap_url: str, namespace: str
) -> None:
    route_host = urlsplit(aap_url).hostname
    if not route_host or not deployment:
        return
    router_ip = ""
    for service in ("router-internal-default", "router-default"):
        result = ctx.runner.run(
            ["kubectl", "get", "service", service, "-n", "openshift-ingress", "-o", "json"]
        )
        if result.ok:
            try:
                router_ip = str(json.loads(result.stdout).get("spec", {}).get("clusterIP") or "")
            except json.JSONDecodeError:
                router_ip = ""
        if router_ip:
            break
    if not router_ip:
        ctx.console.warn("OpenShift router Service IP not found; skipping the AAP route host alias")
        return
    backstage_name = _portal_name(ctx)
    current = kube.read_object(ctx, "backstage", backstage_name, namespace=namespace)
    if (
        current is None
        or not _matches_backstage(ctx, current)
        or not current["metadata"].get("resourceVersion")
    ):
        raise AddonError(
            "could not inspect the portal Backstage resource before patching host aliases"
        )
    deployment_patch = (
        ((current.get("spec") or {}).get("deployment") or {}).get("patch") or {}
    ).get("spec") or {}
    pod_template = deployment_patch.get("template") or {}
    aliases = (pod_template.get("spec") or {}).get("hostAliases")
    aliases = aliases if isinstance(aliases, list) else []
    strategy = deployment_patch.get("strategy") or {}
    route_alias_present = any(
        isinstance(alias, dict)
        and alias.get("ip") == router_ip
        and route_host in alias.get("hostnames", [])
        for alias in aliases
    )
    if route_alias_present and strategy.get("type") == "Recreate":
        return
    desired = copy.deepcopy(aliases)
    if not route_alias_present:
        match = next(
            (item for item in desired if isinstance(item, dict) and item.get("ip") == router_ip),
            None,
        )
        if match is None:
            desired.append({"ip": router_ip, "hostnames": [route_host]})
        else:
            match.setdefault("hostnames", []).append(route_host)
    patched = ctx.runner.run(
        [
            "kubectl",
            "patch",
            "backstage",
            backstage_name,
            "-n",
            namespace,
            "--type=merge",
            "-p",
            json.dumps(
                {
                    "metadata": {"resourceVersion": current["metadata"]["resourceVersion"]},
                    "spec": {
                        "deployment": {
                            "patch": {
                                "spec": {
                                    "strategy": {"$patch": "replace", "type": "Recreate"},
                                    "template": {"spec": {"hostAliases": desired}},
                                }
                            }
                        }
                    },
                }
            ),
        ]
    )
    if not patched.ok:
        raise AddonError(
            "could not patch the portal Backstage route settings",
            hint=kube.output_of(patched),
        )


def _wait_for_rollout(ctx: AppContext, deployment: str, namespace: str) -> None:
    timeout = str(ctx.env.get("PORTAL_ROLLOUT_TIMEOUT") or "900s")
    result = ctx.runner.run(
        [
            "kubectl",
            "rollout",
            "status",
            f"deployment/{deployment}",
            "-n",
            namespace,
            f"--timeout={timeout}",
        ]
    )
    if not result.ok:
        raise AddonError(
            "Automation Portal rollout did not complete",
            hint=kube.output_of(result) or f"kubectl logs deployment/{deployment} -n {namespace}",
        )


def _wait_for_portal(ctx: AppContext, namespace: str, *, sleep: Sleep = time.sleep) -> None:
    name = _portal_name(ctx)

    def running(_attempt: int) -> bool:
        portal = kube.read_object(ctx, "automationportal", name, namespace=namespace)
        status = (portal or {}).get("status") or {}
        phase = str(status.get("phase") or "")
        if phase.lower() == "failed":
            raise waiting.Aborted("portal reconciliation failed", value=portal)
        return phase.lower() in {"running", "ready"} and bool(
            portal and _route(ctx, namespace, portal)
        )

    result = waiting.wait_for(
        running,
        timeout=DEFAULT_TIMEOUT,
        interval=5,
        description="Automation Portal",
        sleep=sleep,
    )
    if not result.ok:
        raise AddonError(
            "Automation Portal did not become ready",
            hint=f"kubectl describe automationportal {name} -n {namespace}",
        )


def _configure_rhdh_subscription(
    ctx: AppContext, source_namespace: str, state: Dict[str, Any], *, channel: str
) -> None:
    # The operator otherwise creates this in a shared namespace. A name and
    # creation time cannot establish which installation owns that object.
    key = _resource_key("subscription", RHDH_SUBSCRIPTION, RHDH_NAMESPACE)
    entry = state["resources"][key]
    if not entry["created"]:
        raise AddonError("refusing to claim an existing shared RHDH Subscription")
    document: Dict[str, Any] = {
        "apiVersion": "operators.coreos.com/v1alpha1",
        "kind": "Subscription",
        "metadata": {
            "name": RHDH_SUBSCRIPTION,
            "namespace": RHDH_NAMESPACE,
            "labels": {OWNER_LABEL: OWNER},
        },
        "spec": {
            "name": RHDH_SUBSCRIPTION,
            "channel": channel,
            "installPlanApproval": "Automatic",
            "source": _operator_source(ctx),
            "sourceNamespace": (
                "openshift-marketplace"
                if source_namespace == "openshift-marketplace"
                else RHDH_NAMESPACE
            ),
        },
    }
    current = kube.read_object(ctx, "subscription", RHDH_SUBSCRIPTION, namespace=RHDH_NAMESPACE)
    if current is not None:
        if not entry["uid"] or entry["uid"] != _uid(current) or not _is_owned(current):
            raise AddonError("refusing to claim an unowned shared RHDH Subscription")
        actual = current.get("spec") or {}
        for field in ("name", "channel", "source", "sourceNamespace"):
            if actual.get(field) != document["spec"][field]:
                raise AddonError(
                    f"existing RHDH Subscription has a different {field}",
                    hint="Restore the prior catalog and channel or disable and re-enable Portal.",
                )
        return
    result = ctx.runner.run(
        ["kubectl", "create", "-f", "-", "-o", "json"], input=json.dumps(document)
    )
    if not result.ok:
        raise AddonError(
            "could not create the shared RHDH Subscription", hint=kube.output_of(result)
        )
    uid = _uid(json.loads(result.stdout))
    if not uid:
        raise AddonError("missing UID for the new RHDH Subscription")
    entry.update(uid=uid, managed=True)
    _save_state(ctx, state)


def _patch_oauth_redirect(
    ctx: AppContext, url: str, password: str, app_id: str, route_host: str
) -> None:
    http = Http(context=tls_context(ctx))
    response = http.call(
        "PATCH",
        f"{url}/api/gateway/v1/applications/{app_id}/",
        body={"redirect_uris": f"https://{route_host}/api/auth/rhaap/handler/frame"},
        headers={"Authorization": _basic_auth("admin", password)},
    )
    if not response.ok:
        raise AddonError(
            "could not update the AAP OAuth redirect URI", hint=f"HTTP {response.status}"
        )


def _basic_auth(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return f"Basic {token}"


def _bool_env(ctx: AppContext, name: str, default: bool) -> bool:
    value = ctx.env.get(name)
    if value is None or value == "":
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _route(ctx: AppContext, namespace: str, portal: Mapping[str, Any]) -> str:
    expected = portal.get("spec", {}).get("deployment", {}).get("route", {}).get("host")
    if not expected:
        return ""
    result = ctx.runner.run(["kubectl", "get", "route", "-n", namespace, "-o", "json"])
    if not result.ok:
        return ""
    try:
        items = json.loads(result.stdout or "{}").get("items", [])
    except json.JSONDecodeError:
        return ""
    matches = [item for item in items if (item.get("spec") or {}).get("host") == expected]
    if len(matches) != 1:
        return ""
    service = matches[0]["spec"].get("to", {}).get("name")
    target = f"backstage-{_portal_name(ctx)}"
    return str(expected) if service in {target, f"{target}-backstage"} else ""


def _remember(ctx: AppContext) -> None:
    names = enabled_names(ctx)
    if NAME not in names:
        set_enabled_names(ctx, [*names, NAME], save=True)


def _forget(ctx: AppContext) -> None:
    set_enabled_names(ctx, [name for name in enabled_names(ctx) if name != NAME], save=True)


def _say(ctx: AppContext, message: str, **fields: object) -> None:
    payload = {
        "message": message,
        **{key: value for key, value in fields.items() if value is not None},
    }
    if ctx.output in ("json", "yaml"):
        render(ctx.console, payload, output=ctx.output)
        return
    ctx.console.out(message)
    for key, value in fields.items():
        if value is not None:
            ctx.console.out(f"  {key.replace('_', ' ').title()}: {value}")


__all__ = ["PortalAddon"]
