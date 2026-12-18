"""Reconcile the credentials installed by the Product Demos playbooks."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

from aap_demo.addons.common.gateway import aap_namespace
from aap_demo.addons.common.kube import as_dict
from aap_demo.addons.product_demos_api import ProductDemosClient, RequestRejected
from aap_demo.addons.product_demos_base import (
    _id,
    _job_hostname,
    _named_path,
    _org_resources,
    _owned_token_ids,
    _retire_tokens,
    _revoke_new_token,
    _stored_secret,
    _upsert,
)
from aap_demo.addons.product_demos_domains import APD_ORGANIZATION, DOMAINS
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, AddonError
from aap_demo.exec import kubectl

CREDENTIALS = "/credentials/"
SERVICE_ACCOUNT = "apd-openshift-demo"
BINDING = "apd-openshift-demo-admin"
AAP_CREDENTIAL_TYPE = "Red Hat Ansible Automation Platform"
OPENSHIFT_CREDENTIAL_TYPE = "OpenShift or Kubernetes API Bearer Token"
CALLBACK_TOKEN_DESCRIPTION = "APD AAP callback (aap-demo)"


def _credential(client: ProductDemosClient, org: int, name: str) -> Optional[dict]:
    return next(iter(_org_resources(client, CREDENTIALS, name, org)), None)


def _patch_inputs(client: ProductDemosClient, target: int, inputs: dict) -> None:
    client.call("controller", "PATCH", f"{CREDENTIALS}{target}/", {"inputs": inputs})


def _credential_type(client: ProductDemosClient, name: str) -> int:
    credential_type = client.find("controller", _named_path("/credential_types/", name), name=name)
    if credential_type is None:
        raise AddonError(f"Could not find the {name} credential type in AAP")
    return _id(credential_type)


def _update_aap(ctx: AppContext, client: ProductDemosClient, org: int) -> None:
    credential = _credential(client, org, "AAP Credential")
    if credential is not None:
        _id(credential)
    credential_type = _credential_type(client, AAP_CREDENTIAL_TYPE) if credential is None else None
    hostname = _job_hostname(ctx, client, aap_namespace(ctx))
    token = _stored_secret(credential, "oauth_token")
    old_tokens: set[int] = set()
    token_response = None
    if token is None:
        old_tokens = _owned_token_ids(ctx, client, CALLBACK_TOKEN_DESCRIPTION)
        token_response = client.call(
            "gateway",
            "POST",
            "/tokens/",
            {"description": CALLBACK_TOKEN_DESCRIPTION, "scope": "write"},
        )
        token = as_dict(token_response.body).get("token")
        if not isinstance(token, str) or not token.strip():
            _revoke_new_token(ctx, client, token_response)
            raise AddonError("Could not get an AAP callback token")
    existing_inputs = as_dict(as_dict(credential).get("inputs"))
    timeout = str(existing_inputs.get("request_timeout") or "").strip() or "10"
    inputs = {"host": hostname, "verify_ssl": False, "request_timeout": timeout}
    if token:
        inputs["oauth_token"] = token
    try:
        _upsert(
            client,
            CREDENTIALS,
            credential,
            {
                "name": "AAP Credential",
                "organization": org,
                "credential_type": credential_type,
                "inputs": inputs,
            },
            {"inputs": inputs},
        )
    except RequestRejected:
        if token_response is not None:
            _revoke_new_token(ctx, client, token_response)
        raise
    if token_response is not None:
        _retire_tokens(ctx, client, CALLBACK_TOKEN_DESCRIPTION, old_tokens)


def _kubectl_output(ctx: AppContext, *args: str) -> str:
    result = kubectl.run(ctx.runner, *args)
    if not result.ok:
        raise AddonError("Could not configure the OpenShift demo service account")
    return result.stdout.strip()


def _create_openshift_token(ctx: AppContext) -> str:
    namespace = aap_namespace(ctx)
    if not _kubectl_output(
        ctx, "get", "serviceaccount", SERVICE_ACCOUNT, "-n", namespace, "--ignore-not-found"
    ):
        uid = _kubectl_output(
            ctx,
            "create",
            "serviceaccount",
            SERVICE_ACCOUNT,
            "-n",
            namespace,
            "-o",
            "jsonpath={.metadata.uid}",
        )
        _remember(ctx, "serviceaccount", uid)

    binding = _kubectl_output(
        ctx, "get", "clusterrolebinding", BINDING, "--ignore-not-found", "-o", "json"
    )
    if not binding:
        uid = _kubectl_output(
            ctx,
            "create",
            "clusterrolebinding",
            BINDING,
            "--clusterrole=cluster-admin",
            f"--serviceaccount={namespace}:{SERVICE_ACCOUNT}",
            "-o",
            "jsonpath={.metadata.uid}",
        )
        _remember(ctx, "clusterrolebinding", uid)
    else:
        try:
            binding_data = as_dict(json.loads(binding))
        except ValueError:
            binding_data = {}
        role = {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": "ClusterRole",
            "name": "cluster-admin",
        }
        subject = {"kind": "ServiceAccount", "namespace": namespace, "name": SERVICE_ACCOUNT}
        subjects = binding_data.get("subjects")
        if (
            binding_data.get("roleRef") != role
            or not isinstance(subjects, list)
            or subject not in subjects
        ):
            raise AddonError(
                "The existing OpenShift demo binding does not grant the expected access"
            )

    # Request one demo day. Re-enabling refreshes the generated credential.
    return _kubectl_output(
        ctx, "create", "token", SERVICE_ACCOUNT, "-n", namespace, "--duration=8h"
    )


def _ownership(ctx: AppContext, kind: str) -> Path:
    return ctx.paths.addon_dir("product-demos-base") / f"{kind}.json"


def _remember(ctx: AppContext, kind: str, uid: str) -> None:
    if not uid:
        raise AddonError("OpenShift did not return a resource UID")
    path = _ownership(ctx, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"namespace": aap_namespace(ctx), "uid": uid}), encoding="utf-8")


def _remove_owned(ctx: AppContext, kind: str, name: str, path: Path) -> None:
    namespace = aap_namespace(ctx)
    owner = as_dict(json.loads(path.read_text(encoding="utf-8")))
    if owner.get("namespace") != namespace or not re.fullmatch("[a-z0-9][-a-z0-9]*", namespace):
        raise AddonError("Namespace differs from the recorded installation")
    account = kind == "serviceaccount"
    scope = ["-n", namespace] if account else []
    raw = _kubectl_output(ctx, "get", kind, name, *scope, "--ignore-not-found", "-o", "json")
    if not raw:
        path.unlink(missing_ok=True)
        return
    obj = as_dict(json.loads(raw))
    meta = as_dict(obj.get("metadata"))
    if not owner.get("uid") or meta.get("uid") != owner["uid"]:
        raise AddonError("Resource has been replaced")
    if not account:
        expected = {"kind": "ServiceAccount", "namespace": namespace, "name": SERVICE_ACCOUNT}
        if obj.get("subjects") != [expected]:
            raise AddonError("Binding subjects changed")
    # The API server must reject concurrent replacement or edits after our GET.
    if not meta.get("resourceVersion"):
        raise AddonError("Missing resource version")
    url = (
        f"/api/v1/namespaces/{namespace}/serviceaccounts/{name}"
        if account
        else f"/apis/rbac.authorization.k8s.io/v1/clusterrolebindings/{name}"
    )
    options = {
        "apiVersion": "v1",
        "kind": "DeleteOptions",
        "preconditions": {"uid": owner["uid"], "resourceVersion": meta["resourceVersion"]},
    }
    if not kubectl.run(ctx.runner, "delete", "--raw", url, "-f", "-", input=json.dumps(options)).ok:
        raise AddonError("Conditional deletion failed")
    path.unlink(missing_ok=True)


def revoke_openshift_demo_access(ctx: AppContext, *, enabled: bool) -> None:
    """Retry incomplete cleanup even after disable cleared the enabled flag."""
    recorded = False
    for kind, name in (("clusterrolebinding", BINDING), ("serviceaccount", SERVICE_ACCOUNT)):
        path = _ownership(ctx, kind)
        if not path.is_file():
            continue
        recorded = True
        try:
            _remove_owned(ctx, kind, name, path)
        except (AapDemoError, OSError, ValueError) as exc:
            ctx.console.warn(
                f"Could not revoke {kind} {name}: {exc}. Inspect ownership and retry disable. "
                "Previously issued tokens may remain valid until they expire."
            )
    if enabled and not recorded:
        ctx.console.note(
            f"No recorded ownership of {SERVICE_ACCOUNT} or {BINDING}. "
            "Check older demo installations manually before removing shared resources."
        )


def _update_openshift(ctx: AppContext, client: ProductDemosClient, org: int) -> None:
    credential = _credential(client, org, "OpenShift Credential")
    if credential is not None:
        _id(credential)
    credential_type = (
        _credential_type(client, OPENSHIFT_CREDENTIAL_TYPE) if credential is None else None
    )
    host = ctx.env.get("OPENSHIFT_API_HOST") or DOMAINS["openshift"].openshift_api_host
    token = (ctx.env.get("OPENSHIFT_BEARER_TOKEN") or "").strip()
    if not token:
        result = kubectl.run(
            ctx.runner,
            "config",
            "view",
            "--minify",
            "--raw",
            "-o",
            "jsonpath={.users[0].user.token}",
        )
        if result.ok:
            token = result.stdout.strip()
    if not token:
        token = _create_openshift_token(ctx)
    if not token:
        raise AddonError("Could not get an OpenShift bearer token")
    inputs = {"host": host, "bearer_token": token, "verify_ssl": False}
    _upsert(
        client,
        CREDENTIALS,
        credential,
        {
            "name": "OpenShift Credential",
            "organization": org,
            "credential_type": credential_type,
            "inputs": inputs,
        },
        {"inputs": inputs},
    )


def _galaxy_token(ctx: AppContext) -> str:
    token_file = ctx.env.get("GALAXY_TOKEN_FILE")
    if token_file:
        token = "".join(Path(token_file).read_text(encoding="utf-8").split())
        if not token:
            raise AddonError("The Galaxy token file is empty")
        return token

    try:
        stored = ctx.secrets.get("galaxy-token") if ctx.secrets.available() else None
    except Exception:  # noqa: BLE001 - keyring backends can raise provider-specific errors
        raise AddonError("Could not read the Galaxy token from the credential store") from None
    return "".join((stored or "").split())


def _update_galaxy(ctx: AppContext, client: ProductDemosClient, org: int) -> None:
    token = _galaxy_token(ctx)
    if not token:
        return
    failed = False
    for name in ("Automation Hub Certified Content", "Automation Hub Validated Content"):
        try:
            credential = _credential(client, org, name)
            if credential is not None:
                _patch_inputs(
                    client, _id(credential), {**as_dict(credential.get("inputs")), "token": token}
                )
        except AddonError:
            failed = True
    if failed:
        raise AddonError("Could not update at least one Automation Hub credential")


def update_apd_credentials(ctx: AppContext, client: ProductDemosClient) -> None:
    try:
        organization = client.find(
            "controller", _named_path("/organizations/", APD_ORGANIZATION), name=APD_ORGANIZATION
        )
    except AddonError:
        organization = None
    if organization is None:
        raise AddonError("Could not find the Product Demos organization in AAP")
    org = _id(organization)

    failed = []
    for label, update in (
        ("AAP", _update_aap),
        ("OpenShift", _update_openshift),
        ("Galaxy", _update_galaxy),
    ):
        try:
            update(ctx, client, org)
        except (AapDemoError, OSError, ValueError):
            failed.append(f"{label} credentials were not updated.")
    if failed:
        raise AddonError(" ".join(failed))


def wire_credentials(ctx: AppContext, client: ProductDemosClient) -> None:
    try:
        update_apd_credentials(ctx, client)
    except AddonError as exc:
        ctx.console.warn(str(exc))
        ctx.console.warn("Product demos are installed. Run aap-demo enable again to retry wiring.")
