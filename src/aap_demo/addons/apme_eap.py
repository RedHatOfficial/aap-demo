"""Native V2 execution for the AMCE (formerly APME) Early Access addon."""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
import shutil
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

import yaml

import aap_demo
from aap_demo.addons.base import AddonKind
from aap_demo.addons.common import gateway, kube
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.cluster import kubeconfig as kubeconfig_mod
from aap_demo.cluster import pull_secret
from aap_demo.core import prompts
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError, PrerequisiteError
from aap_demo.core.output import is_structured, render

NAME = "amce"
#: Pre-rebrand identifiers kept stable by ADR-059: the addon files directory,
#: the on-disk state directory, the v1 auth file, and the legacy enabled-list
#: entry. Cluster-facing identifiers (namespace ``apme``, owner label) never
#: change with the name.
_LEGACY_NAME = "apme-eap"
NAMESPACE = "apme"

# Portal image selection and Quay pull credentials. The variable names predate
# the rebrand and the deleted v1 launcher; AMCE_* names are preferred, and
# APME_* names keep working.
_DEFAULT_PRELOADED_PULL_SECRET = "automation-portal-pull-secret"  # pragma: allowlist secret
_DEFAULT_ROBOT_USERNAME = "ansible-automation-platform-dev-preview+devtools-read"
_PRELOADED_REF_VARS = ("AMCE_PRELOADED_IMAGE_REF", "APME_PRELOADED_IMAGE_REF")
_QUAY_USERNAME_VARS = ("AMCE_QUAY_USERNAME", "APME_QUAY_USERNAME", "QUAY_USERNAME")
_QUAY_TOKEN_VARS = ("AMCE_QUAY_PULL_TOKEN", "APME_QUAY_PULL_TOKEN", "QUAY_PULL_TOKEN")
_AUTH_FILE_VARS = ("AMCE_PRELOADED_IMAGE_AUTH_FILE", "APME_PRELOADED_IMAGE_AUTH_FILE")
_PULL_SECRET_VARS = ("AMCE_PRELOADED_IMAGE_PULL_SECRET", "APME_PRELOADED_IMAGE_PULL_SECRET")
_AUTH_FILE_PATH_VARS = ("AMCE_QUAY_AUTH_FILE", "APME_QUAY_AUTH_FILE")
_QUAY_AUTH_FILE_NAME = "apme-eap-quay-auth.json"
REGISTRY_NAMESPACE = "aap-demo-registry"
REGISTRY_DEPLOYMENT = "registry"
_TOOLS = ("kubectl",)
#: Host binaries the playbooks shell out to: skopeo inspects the preloaded
#: portal image, podman validates the six-plugin contract (and builds local
#: images), helm renders the chart values. The deleted v1 launcher
#: auto-installed skopeo/helm; V2 fails before any cluster change with install
#: guidance instead. On macOS podman also needs a running podman machine.
_PLAYBOOK_TOOLS = ("skopeo", "helm", "podman")
_OWNER_LABEL = "app.kubernetes.io/managed-by"
_OWNER_VALUE = "aap-demo-apme-eap"
_NAMESPACE_DELETE_TIMEOUT = 300


def _addon_root() -> Path:
    package = Path(aap_demo.__file__).resolve().parent
    checkout = package.parents[1]
    checkout_root = checkout / "addons" / _LEGACY_NAME
    if (checkout / "pyproject.toml").is_file() and (checkout_root / "defaults.yml").is_file():
        return checkout_root
    bundled_root = package / "bundled" / "addons" / _LEGACY_NAME
    if (bundled_root / "defaults.yml").is_file():
        return bundled_root
    raise AddonError("AMCE addon files are not included in this aap-demo installation")


def _state_dir(ctx: AppContext) -> Path:
    # The state directory keeps the pre-rebrand name so an upgraded install
    # reuses its venv, vars file, and namespace UID record (ADR-059).
    return ctx.paths.addon_dir(_LEGACY_NAME)


def _user_vars_path(ctx: AppContext) -> Path:
    return _state_dir(ctx) / "vars.yml"


def _venv_dir(ctx: AppContext) -> Path:
    return _state_dir(ctx) / "venv"


def _venv_python(ctx: AppContext) -> Path:
    return _venv_dir(ctx) / "bin" / "python"


def _require_tools() -> None:
    missing = [tool for tool in _TOOLS if shutil.which(tool) is None]
    if missing:
        raise PrerequisiteError(
            "amce requires " + ", ".join(missing),
            hint="Install the missing tools and run aap-demo enable amce again.",
        )
    missing_playbook = [tool for tool in _PLAYBOOK_TOOLS if shutil.which(tool) is None]
    if missing_playbook:
        tools = " ".join(missing_playbook)
        if sys.platform == "darwin":
            how = f"brew install {tools}"
        else:
            how = f"install {tools} for your platform (dnf or apt; helm via get.helm.sh)"
        hint = f"{how}, then run aap-demo enable amce again."
        if "podman" in missing_playbook and sys.platform == "darwin":
            hint += (
                " On macOS, podman also needs a running machine:"
                " podman machine init && podman machine start."
            )
        raise PrerequisiteError(
            "amce requires "
            + " and ".join(missing_playbook)
            + " for portal image inspection, validation, and Helm chart steps",
            hint=hint,
        )


def _env_get(ctx: AppContext, name: str, default: str = "") -> str:
    """Read ``name``, preferring the AMCE_* alias over the legacy APME_* name."""
    if name.startswith("APME_"):
        alias = "AMCE_" + name[len("APME_") :]
        if alias in ctx.env:
            return str(ctx.env[alias])
    value = ctx.env.get(name)
    return default if value is None else str(value)


def _env_or_discover(ctx: AppContext, env_name: str, command: list[str]) -> str:
    value = _env_get(ctx, env_name).strip()
    if value:
        return value
    result = ctx.runner.run(command)
    if not result.ok or not result.stdout.strip():
        raise AddonError(
            f"could not discover {env_name}",
            hint=(result.stderr or result.stdout).strip() or None,
        )
    return result.stdout.strip()


def _hash_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ensure_venv(ctx: AppContext, root: Path) -> Path:
    state_dir = _state_dir(ctx)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    state_dir.chmod(0o700)
    venv_dir = _venv_dir(ctx)
    python = _venv_python(ctx)
    if not python.is_file():
        result = ctx.runner.run([sys.executable, "-m", "venv", str(venv_dir)])
        if not result.ok:
            raise AddonError(
                "could not create the AMCE Python environment",
                hint=(result.stderr or result.stdout).strip() or None,
            )
    if not python.is_file():
        raise AddonError("AMCE Python environment was not created")
    requirements = root / "requirements.txt"
    requirements_hash = _hash_file(requirements)
    requirements_stamp = venv_dir / ".requirements.sha256"
    installed_requirements = (
        requirements_stamp.read_text(encoding="utf-8").strip()
        if requirements_stamp.exists()
        else ""
    )
    if installed_requirements != requirements_hash:
        result = ctx.runner.run(
            [str(python), "-m", "pip", "install", "--quiet", "-r", str(requirements)]
        )
        if not result.ok:
            raise AddonError(
                "could not install AMCE Python requirements",
                hint=(result.stderr or result.stdout).strip() or None,
            )
        requirements_stamp.write_text(requirements_hash + "\n", encoding="utf-8")
    collections = root / "requirements.yml"
    collections_hash = _hash_file(collections)
    collections_stamp = venv_dir / ".collections.sha256"
    installed_collections = (
        collections_stamp.read_text(encoding="utf-8").strip() if collections_stamp.exists() else ""
    )
    if installed_collections != collections_hash:
        galaxy = python.parent / "ansible-galaxy"
        result = ctx.runner.run(
            [
                str(galaxy),
                "collection",
                "install",
                "-r",
                str(collections),
            ]
        )
        if not result.ok:
            raise AddonError(
                "could not install AMCE Ansible collections",
                hint=(result.stderr or result.stdout).strip() or None,
            )
        collections_stamp.write_text(collections_hash + "\n", encoding="utf-8")
    return python


def _aap_namespace(ctx: AppContext) -> str:
    return _env_get(ctx, "APME_EAP_AAP_NAMESPACE") or ctx.namespace


def _discover_vars(ctx: AppContext) -> Dict[str, Any]:
    aap_namespace = _aap_namespace(ctx)
    api_url = _env_or_discover(
        ctx,
        "APME_EAP_OPENSHIFT_API_URL",
        ["kubectl", "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"],
    )
    password = _env_get(ctx, "APME_EAP_AAP_PASSWORD")
    aap_cr = _env_get(ctx, "APME_EAP_AAP_CR_NAME").strip()
    if not password and not aap_cr:
        names = _env_or_discover(
            ctx,
            "APME_EAP_AAP_CR_NAME",
            [
                "kubectl",
                "get",
                "aap",
                "-n",
                aap_namespace,
                "-o",
                "jsonpath={.items[*].metadata.name}",
            ],
        ).split()
        if len(names) != 1:
            raise AddonError("select one AAP instance with APME_EAP_AAP_CR_NAME")
        aap_cr = names[0]
    aap_route = _env_get(ctx, "APME_EAP_AAP_HOST").strip()
    if not aap_route:
        aap_route = gateway.gateway_url(ctx, namespace=aap_namespace, platform_name=aap_cr)
    if not aap_route.startswith("http"):
        aap_route = "https://" + aap_route
    domain = _env_get(ctx, "APME_EAP_CLUSTER_DOMAIN").strip()
    if not domain:
        console = ctx.runner.run(
            [
                "kubectl",
                "get",
                "route",
                "-n",
                "openshift-console",
                "console",
                "-o",
                "jsonpath={.spec.host}",
            ]
        )
        if console.ok and console.stdout.strip():
            domain = console.stdout.strip()
        else:
            route_host = aap_route.removeprefix("https://").removeprefix("http://")
            if "." not in route_host:
                raise AddonError(
                    "could not discover APME_EAP_CLUSTER_DOMAIN",
                    hint=(console.stderr or console.stdout).strip() or None,
                )
            domain = route_host.split(".", 1)[1]
    if domain.startswith("console-openshift-console."):
        domain = domain.removeprefix("console-openshift-console.")
    if not password:
        result = ctx.runner.run(
            [
                "kubectl",
                "get",
                "secret",
                f"{aap_cr}-admin-password",
                "-n",
                aap_namespace,
                "-o",
                "json",
            ]
        )
        if not result.ok:
            raise AddonError(
                "could not read the AAP admin password Secret",
                hint=(result.stderr or result.stdout).strip() or None,
            )
        try:
            data = json.loads(result.stdout)["data"]
            password = base64.b64decode(data["password"]).decode("utf-8")
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AddonError("AAP admin password Secret has no usable password") from exc
    return {
        "openshift_api_url": api_url,
        "openshift_project_name": NAMESPACE,
        "openshift_cluster_domain": domain,
        "openshift_validate_certs": _env_get(ctx, "APME_EAP_VALIDATE_CERTS", "true").lower()
        not in {"0", "false", "no"},
        "aap_host": aap_route,
        "aap_host_url": _portal_host_url(aap_route, domain),
        "aap_username": "admin",
        "aap_password": password,
        "oci_registry": _discover_registry_host(ctx) + "/apme",
        "oci_registry_internal": "registry.aap-demo-registry.svc.cluster.local:5000/apme",
    }


def _discover_registry_host(ctx: AppContext) -> str:
    override = _env_get(ctx, "APME_EAP_REGISTRY_HOST").strip()
    if override:
        return override
    result = ctx.runner.run(
        [
            "kubectl",
            "get",
            "route",
            "registry",
            "-n",
            REGISTRY_NAMESPACE,
            "-o",
            "jsonpath={.spec.host}",
        ]
    )
    if result.ok and result.stdout.strip():
        return result.stdout.strip()
    raise AddonError(
        "could not discover the registry Route",
        hint="Set APME_EAP_REGISTRY_HOST or check the registry Route.",
    )


def _portal_host_url(aap_host: str, cluster_domain: str) -> str:
    host = aap_host.removeprefix("https://").removeprefix("http://").rstrip("/")
    if cluster_domain == "crc.testing" or cluster_domain.endswith(".crc.testing"):
        return f"http://{host}"
    return aap_host.rstrip("/")


def _env_first(ctx: AppContext, names: tuple) -> Optional[str]:
    """Value of the first explicitly set variable; an empty value still counts."""
    for name in names:
        if name in ctx.env:
            return str(ctx.env[name]).strip()
    return None


def _defaults_image_ref(root: Path) -> str:
    try:
        data = yaml.safe_load((root / "defaults.yml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return ""
    return str(data.get("apme_preloaded_image_ref") or "").strip()


def effective_preloaded_image_ref(ctx: AppContext, root: Path, user_vars: Mapping) -> str:
    """Resolve the portal image reference: env beats user vars beats defaults.

    An explicitly empty environment value selects the local build from the
    verified artifact, matching the v1 launcher's ``APME_PRELOADED_IMAGE_REF=""``.
    """
    env_ref = _env_first(ctx, _PRELOADED_REF_VARS)
    if env_ref is not None:
        return env_ref
    value = user_vars.get("apme_preloaded_image_ref")
    if value is not None:
        return str(value).strip()
    return _defaults_image_ref(root)


def _cluster_architecture(ctx: AppContext) -> str:
    result = ctx.runner.run(
        ["kubectl", "get", "nodes", "-o", "jsonpath={.items[0].status.nodeInfo.architecture}"]
    )
    if not result.ok:
        return ""
    return result.stdout.strip().lower()


def _check_image_architecture(ctx: AppContext, ref: str) -> None:
    """Refuse an architecture-suffixed immutable tag that cannot schedule here.

    Only ``apme-...-amd64``/``apme-...-arm64`` tags name one architecture; the
    multi-arch manifest and digest references work on either.
    """
    if not ref or "@" in ref.rsplit("/", 1)[-1]:
        return
    last = ref.rsplit("/", 1)[-1]
    tag = last.rsplit(":", 1)[1] if ":" in last else ""
    if tag.endswith("-arm64"):
        wanted = "arm64"
    elif tag.endswith("-amd64"):
        wanted = "amd64"
    else:
        return
    node_arch = _cluster_architecture(ctx)
    if node_arch and node_arch != wanted:
        raise AddonError(
            f"portal image {ref!r} is published for {wanted} "
            f"but the cluster nodes report {node_arch}",
            hint="Use the multi-architecture 'latest' manifest, a digest reference, "
            "or the tag for this cluster's architecture.",
        )


def _write_registry_auth_file(path: Path, registry: str, username: str, token: str) -> None:
    credential = base64.b64encode(f"{username}:{token}".encode()).decode()
    payload = {"auths": {registry: {"username": username, "password": token, "auth": credential}}}
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, raw = tempfile.mkstemp(prefix=".auth.", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", closefd=True) as handle:
            handle.write(json.dumps(payload) + "\n")
        os.chmod(raw, 0o600)
        os.replace(raw, path)
    except BaseException:
        Path(raw).unlink(missing_ok=True)
        raise


def _getpass_secret(prompt: str) -> str:
    """Read a secret without echo; getpass must never fall back to visible input."""
    # getpass can otherwise fall back to reading a password with echo enabled.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt)


def _prompt_quay_token(
    ctx: AppContext, auth_path: Path, *, secret_read: Callable[[str], str]
) -> str:
    """Ask for the Quay read-only token, matching v1's ``prompt_apme_quay_token``."""
    ctx.console.out("")
    ctx.console.out("The preloaded portal image requires Quay read-only credentials.")
    ctx.console.out(f"The token will be stored locally at {auth_path} with mode 0600.")
    try:
        token = secret_read("Quay read-only token (hidden): ").strip()
    except (EOFError, OSError, getpass.GetPassWarning):
        token = ""
    if not token:
        raise AddonError(
            "A Quay pull token is required for the preloaded portal image.",
            hint="Set AMCE_QUAY_PULL_TOKEN (or APME_QUAY_PULL_TOKEN), or run the command "
            "again in a terminal to be asked for the token.",
        )
    return token


def _preloaded_image_auth_vars(
    ctx: AppContext,
    ref: str,
    user_vars: Mapping,
    *,
    secret_read: Callable[[str], str] = _getpass_secret,
) -> Dict[str, str]:
    """Resolve pull credentials for the selected portal image, v1 parity.

    Returns playbook variable overrides; empty when the local build is selected
    or the caller supplies mirror credentials through ``REGISTRY_AUTH_FILE``.
    A missing Quay token is asked for at a terminal (or with
    ``AAP_DEMO_INTERACTIVE=1``) instead of failing, same as v1.
    """
    if not ref:
        return {}
    secret_name = _env_first(ctx, _PULL_SECRET_VARS)
    if secret_name is None:
        secret_name = str(user_vars.get("apme_preloaded_image_pull_secret") or "").strip() or None
    overrides: Dict[str, str] = {}
    auth_file = _env_first(ctx, _AUTH_FILE_VARS)
    if auth_file:
        if not Path(auth_file).is_file():
            raise AddonError(f"Registry auth file does not exist: {auth_file}")
    else:
        registry = ref.split("/", 1)[0] if "/" in ref else ""
        saved = str(user_vars.get("apme_preloaded_image_auth_file") or "").strip()
        if saved and Path(saved).is_file():
            auth_file = saved
        elif registry == "quay.io":
            username = _env_first(ctx, _QUAY_USERNAME_VARS) or _DEFAULT_ROBOT_USERNAME
            token = _env_first(ctx, _QUAY_TOKEN_VARS)
            auth_path = _env_first(ctx, _AUTH_FILE_PATH_VARS)
            auth_file = str(auth_path or ctx.paths.legacy_dir / _QUAY_AUTH_FILE_NAME)
            prompted = False
            if not token:
                stored = Path(auth_file)
                if stored.is_file() and stored.stat().st_size > 0:
                    # v1 persisted the credential path in its vars file so later
                    # runs reused it; the stored read-only robot file is the
                    # durable record here, so reuse it without prompting.
                    ctx.console.out(f"Reusing stored Quay read-only credentials from {auth_file}.")
                elif not prompts.can_ask(ctx.env):
                    raise AddonError(
                        "A Quay pull token and username are required for the "
                        "preloaded portal image.",
                        hint="Set AMCE_QUAY_PULL_TOKEN (or APME_QUAY_PULL_TOKEN) and "
                        "optionally AMCE_QUAY_USERNAME, or point "
                        "AMCE_PRELOADED_IMAGE_AUTH_FILE at an auth.json file.",
                    )
                else:
                    token = _prompt_quay_token(ctx, Path(auth_file), secret_read=secret_read)
                    prompted = True
            if token:
                _write_registry_auth_file(Path(auth_file), registry, username, token)
            if prompted:
                ctx.console.out("Quay pull credentials configured for the portal deployment.")
        else:
            # Mirror credentials are supplied by the caller, never invented here.
            auth_file = ""
    if auth_file:
        overrides["apme_preloaded_image_auth_file"] = auth_file
        overrides["apme_preloaded_image_pull_secret"] = (
            secret_name or _DEFAULT_PRELOADED_PULL_SECRET
        )
    elif secret_name:
        overrides["apme_preloaded_image_pull_secret"] = secret_name
    return overrides


def _load_user_vars(ctx: AppContext) -> Dict[str, Any]:
    path = _user_vars_path(ctx)
    if not path.exists():
        return {}
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise AddonError("could not read the AMCE vars file", hint=str(exc)) from exc
    if not isinstance(value, dict):
        raise AddonError("the AMCE vars file must contain a YAML mapping")
    return value


# Always taken from the live cluster on every enable, never from a vars file.
_DISCOVERED_ONLY_VARS = ("openshift_project_name", "aap_username", "aap_password")


def _write_run_vars(ctx: AppContext, generated: Mapping[str, Any]) -> Path:
    state_dir = _state_dir(ctx)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    state_dir.chmod(0o700)
    merged = dict(generated)
    merged.update(_load_user_vars(ctx))
    # User vars must not override the namespace ownership boundary, and must not
    # pin AAP credentials: a legacy vars file keeps the password from when it was
    # generated and goes stale after AAP is redeployed (401 from the gateway).
    for key in _DISCOVERED_ONLY_VARS:
        if key in generated:
            merged[key] = generated[key]
    fd, raw_path = tempfile.mkstemp(prefix=".run-vars.", suffix=".yml", dir=state_dir)
    path = Path(raw_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", closefd=True) as handle:
            handle.write(yaml.safe_dump(merged, sort_keys=False))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


_GALAXY_TOKEN_SECRET = "galaxy-token"


def _resolve_galaxy_token_file(
    ctx: AppContext, ansible_tmp: str, user_vars: Mapping[str, Any]
) -> Optional[str]:
    """Point the setup-pah role at a Galaxy token it cannot see on its own.

    The role only stats ``~/.aap-demo/galaxy-token`` (#699), so a token saved
    with ``aap-demo config secrets set galaxy-token`` - or pointed at by
    ``GALAXY_TOKEN_FILE``, the Product Demos convention - was invisible to it:
    setup-pah skipped and portal catalog sync stayed off even though the
    credential store held a valid token. When such a token exists, return a
    file path for ``apme_pah_galaxy_token_file``. The value is materialized
    0600 inside the Ansible temp directory, which the caller's
    ``TemporaryDirectory`` removes with the playbook run: nothing persists and
    the token never reaches a vars file or the console.
    """
    if str(user_vars.get("apme_pah_galaxy_token_file", "")).strip():
        return None  # the user's vars file manages this path
    if (ctx.paths.legacy_dir / _GALAXY_TOKEN_SECRET).is_file():
        return None  # legacy file: the role default already finds it
    env_file = str(ctx.env.get("GALAXY_TOKEN_FILE", "")).strip()
    if env_file and Path(env_file).is_file():
        return env_file
    try:
        stored = ctx.secrets.get(_GALAXY_TOKEN_SECRET) if ctx.secrets.available() else None
    except Exception:  # noqa: BLE001 - keyring backends raise provider-specific errors
        ctx.console.warn("Could not read the Galaxy token from the credential store")
        return None
    token = "".join((stored or "").split())
    if not token:
        return None
    fd, raw = tempfile.mkstemp(prefix=".galaxy-token.", dir=ansible_tmp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", closefd=True) as handle:
            handle.write(token)
        os.chmod(raw, 0o600)
    except BaseException:
        Path(raw).unlink(missing_ok=True)
        raise
    return raw


def _create_namespace(ctx: AppContext, manifest: dict) -> str:
    name = manifest["metadata"]["name"]
    result = ctx.runner.run(
        ["kubectl", "create", "-f", "-", "-o", "jsonpath={.metadata.uid}"],
        input=json.dumps(manifest),
    )
    if not result.ok or not result.stdout.strip():
        raise AddonError(f"could not create namespace {name}", hint=kube.output_of(result))
    return result.stdout.strip()


def _owned_uid(ctx: AppContext, namespace: dict) -> str:
    meta = namespace.get("metadata", {})
    uid = str(meta.get("uid") or "")
    uid_file = _state_dir(ctx) / "namespace-uid"
    if not uid or meta.get("labels", {}).get(_OWNER_LABEL) != _OWNER_VALUE:
        raise AddonError(f"refusing to use unowned namespace {NAMESPACE!r}")
    if uid_file.exists():
        if uid_file.read_text(encoding="utf-8").strip() == uid:
            return uid
    elif {NAME, _LEGACY_NAME} & set(enabled_names(ctx)):
        # Migrate an already enabled, labeled installation from before UID
        # tracking; the enabled entry may still carry the pre-rebrand id.
        uid_file.parent.mkdir(parents=True, exist_ok=True)
        uid_file.write_text(uid, encoding="utf-8")
        return uid
    raise AddonError("AMCE namespace UID does not match this installation")


def _delete_namespace(ctx: AppContext, uid: str) -> None:
    result = ctx.runner.run(
        ["kubectl", "delete", "--raw", f"/api/v1/namespaces/{NAMESPACE}", "-f", "-"],
        input=json.dumps(
            {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}}
        ),
    )
    if not result.ok and not kube.is_missing(kube.output_of(result)):
        raise AddonError("could not remove the AMCE namespace", hint=kube.output_of(result))
    # Block until the namespace is gone so an immediate re-enable does not find
    # the old, still-terminating namespace.
    if not is_structured(ctx.output):
        ctx.console.info(
            f"Waiting for namespace {NAMESPACE} to finish terminating "
            f"(up to {_NAMESPACE_DELETE_TIMEOUT // 60} minutes)..."
        )
    waited = ctx.runner.run(
        [
            "kubectl",
            "wait",
            "--for=delete",
            f"namespace/{NAMESPACE}",
            f"--timeout={_NAMESPACE_DELETE_TIMEOUT}s",
        ],
        timeout=_NAMESPACE_DELETE_TIMEOUT + 30,
    )
    if not waited.ok and not kube.is_missing(kube.output_of(waited)):
        raise AddonError(
            f"namespace {NAMESPACE!r} did not finish terminating",
            hint=kube.output_of(waited),
        )


def _ensure_registry(ctx: AppContext, root: Path) -> None:
    namespace = kube.read_object(ctx, "namespace", REGISTRY_NAMESPACE)
    if (
        namespace is not None
        and namespace.get("metadata", {}).get("labels", {}).get("app") != REGISTRY_NAMESPACE
    ):
        raise AddonError(f"refusing to use unowned namespace {REGISTRY_NAMESPACE!r}")
    registry = kube.read_object(
        ctx,
        "deployment",
        REGISTRY_DEPLOYMENT,
        namespace=REGISTRY_NAMESPACE,
    )
    if registry is None:
        manifest = root / "registry.yaml"
        if not manifest.is_file():
            raise AddonError("AMCE local registry manifest is not included in this installation")
        resources = list(yaml.safe_load_all(manifest.read_text(encoding="utf-8")))
        if namespace is None:
            _create_namespace(ctx, resources[0])
        kube.apply_or_raise(
            ctx,
            yaml.safe_dump_all(resources[1:]),
            message="could not deploy the AMCE local registry",
        )
    kube.run_or_raise(
        ctx,
        [
            "kubectl",
            "wait",
            "--for=condition=available",
            f"deployment/{REGISTRY_DEPLOYMENT}",
            "-n",
            REGISTRY_NAMESPACE,
            "--timeout=120s",
        ],
        message="AMCE local registry did not become ready",
    )


def _say(ctx: AppContext, message: str, **fields: object) -> None:
    if is_structured(ctx.output):
        render(ctx.console, {"message": message, **fields}, output=ctx.output)
    else:
        ctx.console.out(message)


class ApmeEapAddon:
    name = NAME
    kind: AddonKind = "native"
    public = True
    needs_cluster = True

    def enable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        del args
        if sys.platform == "win32":
            raise PrerequisiteError(
                "amce requires a Unix-like environment (macOS or Linux)",
                hint=(
                    "The AMCE deployment playbooks run on an Ansible control node,"
                    " which does not support Windows. Run enable on macOS or Linux."
                ),
            )
        ctx.console.addon_step("Check APME prerequisites")
        _require_tools()
        root = _addon_root()
        if not (root / "playbooks" / "deploy_apme_portal.yml").is_file():
            raise AddonError("AMCE addon playbooks are not included in this installation")
        # Preflight image selection before venv setup, registry bootstrap, or any
        # cluster change: the reference, its architecture, and the pull
        # credentials all resolve locally.
        user_vars = _load_user_vars(ctx)
        image_ref = effective_preloaded_image_ref(ctx, root, user_vars)
        _check_image_architecture(ctx, image_ref)
        image_overrides = _preloaded_image_auth_vars(ctx, image_ref, user_vars)
        if _env_first(ctx, _PRELOADED_REF_VARS) is not None:
            image_overrides["apme_preloaded_image_ref"] = image_ref
        namespace = kube.read_object(ctx, "namespace", NAMESPACE)
        if namespace is not None:
            _owned_uid(ctx, namespace)
        ctx.console.addon_step("Prepare the Ansible environment")
        ansible_python = _ensure_venv(ctx, root)
        _ensure_registry(ctx, root)
        generated_vars = _discover_vars(ctx)
        created_uid = ""
        try:
            if namespace is None:
                created_uid = _create_namespace(
                    ctx,
                    {
                        "apiVersion": "v1",
                        "kind": "Namespace",
                        "metadata": {"name": NAMESPACE, "labels": {_OWNER_LABEL: _OWNER_VALUE}},
                    },
                )
                (_state_dir(ctx) / "namespace-uid").write_text(created_uid, encoding="utf-8")
            registry_pull_secret = pull_secret.ensure(ctx, NAMESPACE)
            generated_vars["apme_image_pull_secret"] = (
                pull_secret.SECRET_NAME if registry_pull_secret is not None else ""
            )
            env = ctx.kube_env()
            env["PATH"] = os.pathsep.join((str(ansible_python.parent), env.get("PATH", os.defpath)))
            with tempfile.TemporaryDirectory(prefix="aap-demo-apme-eap-ansible-") as ansible_tmp:
                env["ANSIBLE_LOCAL_TEMP"] = ansible_tmp
                env["ANSIBLE_REMOTE_TEMP"] = ansible_tmp
                ansible_kubeconfig = kubeconfig_mod.materialize_current_context(
                    ctx, Path(ansible_tmp) / "kubeconfig"
                )
                env["K8S_AUTH_KUBECONFIG"] = str(ansible_kubeconfig)
                vars_path = _write_run_vars(ctx, generated_vars)
                galaxy_token_file = _resolve_galaxy_token_file(ctx, ansible_tmp, user_vars)
                try:
                    ctx.console.addon_step("Run the APME deployment playbook")
                    result = ctx.runner.run(
                        [
                            str(ansible_python.parent / "ansible-playbook"),
                            str(root / "playbooks" / "deploy_apme_portal.yml"),
                            "-e",
                            f"@{root / 'defaults.yml'}",
                            "-e",
                            f"@{vars_path}",
                            "-e",
                            json.dumps(
                                {
                                    "apme_render_dir": str(Path(ansible_tmp) / "rendered"),
                                    "apme_report_dir": str(_state_dir(ctx)),
                                    **image_overrides,
                                    **(
                                        {"apme_pah_galaxy_token_file": galaxy_token_file}
                                        if galaxy_token_file
                                        else {}
                                    ),
                                }
                            ),
                        ],
                        env=env,
                        cwd=str(root),
                        sink=ctx.console.log_sink(),
                    )
                finally:
                    vars_path.unlink(missing_ok=True)
            if not result.ok:
                raise AddonError("enable amce failed", hint=kube.output_of(result))
        except (Exception, KeyboardInterrupt):
            if created_uid:
                _delete_namespace(ctx, created_uid)
                (_state_dir(ctx) / "namespace-uid").unlink(missing_ok=True)
            raise
        # Migrate the pre-rebrand enabled-list entry (ADR-059).
        names = [name for name in enabled_names(ctx) if name != _LEGACY_NAME]
        if NAME not in names:
            names.append(NAME)
        set_enabled_names(ctx, names, save=True)
        _say(ctx, "AMCE enabled", namespace=NAMESPACE)
        return 0

    def disable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        namespace = kube.read_object(ctx, "namespace", NAMESPACE)
        if namespace is not None:
            _delete_namespace(ctx, _owned_uid(ctx, namespace))
        (_state_dir(ctx) / "namespace-uid").unlink(missing_ok=True)
        if getattr(args, "purge_creds", False) or _env_get(ctx, "APME_PURGE_CREDS") in {
            "true",
            "1",
        }:
            legacy = ctx.paths.legacy_dir
            (legacy / "apme-eap-github-creds.yml").unlink(missing_ok=True)
            key = Path(ctx.env.get("GITHUB_APP_PRIVATE_KEY_PATH") or legacy / "apme-github-app.pem")
            key.unlink(missing_ok=True)
        names = [name for name in enabled_names(ctx) if name not in (NAME, _LEGACY_NAME)]
        set_enabled_names(ctx, names, save=True)
        _say(ctx, "AMCE disabled", namespace=NAMESPACE)
        return 0

    def destroy(self, ctx: AppContext, args: argparse.Namespace) -> int:
        return self.disable(ctx, args)

    def status(self, ctx: AppContext, args: argparse.Namespace) -> int:
        del args
        namespace = kube.read_object(ctx, "namespace", NAMESPACE)
        if namespace is None:
            _say(ctx, "AMCE status", namespace=NAMESPACE, readiness="absent")
            return 1
        overrides = _load_user_vars(ctx)
        deployments = (
            str(overrides.get("portal_helm_release_name", "redhat-rhaap-portal")),
            str(overrides.get("apme_helm_release_name", "apme")) + "-gateway",
        )
        ready = True
        for name in deployments:
            deploy = kube.read_object(ctx, "deployment", name, namespace=NAMESPACE) or {}
            status = deploy.get("status", {})
            replicas = deploy.get("spec", {}).get("replicas", 1)
            if not (
                replicas > 0
                and status.get("availableReplicas", 0) >= replicas
                and status.get("updatedReplicas", 0) >= replicas
                and status.get("observedGeneration") == deploy.get("metadata", {}).get("generation")
            ):
                ready = False
                break
        _say(ctx, "AMCE status", namespace=NAMESPACE, readiness="ready" if ready else "not-ready")
        return 0 if ready else 1
