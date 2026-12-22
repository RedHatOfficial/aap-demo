"""Native Python EDA Playground add-on (ADR-060).

Replaces the legacy ``addons/eda-playground/deploy.sh`` bash installer with
the same behaviour in Python: namespace safety checks, AAP route/credential
discovery, Gateway OAuth application ownership, manifest rendering, revision
patching, MicroShift host aliases, rollout wait, and best-effort cleanup.
The bundled YAML manifests remain the source of truth (``scripts_root()``);
no bash, curl, jq, or openssl is required anymore — only ``kubectl`` (plus
``oc`` when present for the anyuid SCC). Divergences from the bash original
are deliberate and noted inline (JSON Secret instead of the dry-run pipe,
explicit HTTP timeouts, Python ``secrets`` instead of ``openssl rand``).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets as pysecrets
import shutil
import ssl
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from base64 import b64decode, b64encode
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from aap_demo.addons.base import AddonKind
from aap_demo.core.errors import AddonError, PrerequisiteError

APP_NAME_DEFAULT = "EDA Playground"
DEFAULT_NAMESPACE = "eda-playground"
SERVICE_ACCOUNT = "eda-playground"
MANAGED_BY = "aap-demo-eda-playground"
ROLL_OUT_TIMEOUT = "180s"
_PING_TIMEOUT = 10
_HTTP_TIMEOUT = 30
_NS_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")


def validate_namespace(namespace: str, aap_namespace: str) -> str:
    """Mirror the bash namespace-safety guard exactly."""
    if (
        not _NS_RE.fullmatch(namespace)
        or len(namespace) > 63
        or namespace == aap_namespace
        or namespace in {"aap-operator", "default"}
        or namespace.startswith("kube-")
        or namespace.startswith("openshift-")
    ):
        raise AddonError(f"unsafe EDA Playground namespace: {namespace}")
    return namespace


def valid_domain(domain: str) -> bool:
    """Port of the bash ``valid_domain`` helper."""
    if len(domain) > 238 or not re.fullmatch(r"[a-z0-9.-]+", domain):
        return False
    while True:
        label = domain.split(".", 1)[0]
        if len(label) > 63 or not _LABEL_RE.match(label):
            return False
        if "." not in domain:
            return True
        domain = domain.split(".", 1)[1]


def resolve_image(ctx, default_image: str) -> str:
    """Port of the bash image guards (pinned digest, no unsafe characters)."""
    image = (ctx.env.get("EDA_PLAYGROUND_IMAGE") or default_image or "").strip()
    allow_unpinned = ctx.env.get("EDA_PLAYGROUND_ALLOW_UNPINNED_IMAGE", "false") == "true"
    if not image:
        raise AddonError("EDA_PLAYGROUND_IMAGE must be set to an immutable image digest")
    if not re.fullmatch(r"[a-zA-Z0-9._:/-]+(?:@sha256:[0-9a-f]{64})?", image):
        raise AddonError("EDA_PLAYGROUND_IMAGE must be a valid image reference")
    if "@sha256:" not in image and not allow_unpinned:
        raise AddonError(
            "EDA_PLAYGROUND_IMAGE must use a sha256 digest; set "
            "EDA_PLAYGROUND_ALLOW_UNPINNED_IMAGE=true only for disposable testing"
        )
    return image


def resolve_ownership_enable(
    saved_id: str, apps: Sequence[dict], app_name: str
) -> Tuple[str, Optional[str]]:
    """Ownership rules for ``enable``. Returns (owned_id, error_or_None)."""
    matches = [a for a in apps if a.get("name") == app_name]
    saved_match = [a for a in matches if str(a.get("id")) == saved_id] if saved_id else []
    if len(saved_match) == 1:
        return saved_id, None
    if saved_id and matches:
        return (
            "",
            "OAuth application ownership mismatch or duplicate ID; restore "
            "matching state or resolve duplicates before retrying",
        )
    if len(matches) == 1:
        return "", (
            "existing OAuth application is not owned by EDA Playground; provide matching "
            "local state or choose a unique OAUTH_APP_NAME"
        )
    if len(matches) > 1:
        return (
            "",
            "multiple OAuth applications have the configured name; restore "
            "matching saved credentials or resolve duplicates before retrying",
        )
    return "", None


def resolve_ownership_delete(
    saved_id: str, apps: Sequence[dict], app_name: str
) -> Tuple[str, Optional[str], Optional[str]]:
    """Ownership rules for ``disable``. Returns (app_id, message, error)."""
    matches = [
        str(a.get("id"))
        for a in apps
        if a.get("name") == app_name and str(a.get("id", "")).isdigit()
    ]
    if saved_id:
        if saved_id in matches:
            return saved_id, None, None
        if matches:
            return "", "OAuth application ownership mismatch; skipping application deletion", None
        return "", None, None
    if len(matches) == 1:
        return "", "No saved OAuth application ownership state; skipping application deletion", None
    if len(matches) > 1:
        return "", None, "multiple exact-name OAuth applications found"
    return "", None, None


class OAuthState:
    """Two-phase OAuth ownership state, ported from the bash state machine.

    Files under ``state_dir``: ``oauth_credentials.json`` (oauth_app_id,
    client_id, client_secret), ``oauth_app_id`` (tombstone marker), and a
    ``.oauth-state-pending`` transaction directory used for crash recovery.
    """

    def __init__(self, state_dir: Path) -> None:
        self.dir = Path(state_dir)
        self.credentials = self.dir / "oauth_credentials.json"
        self.tombstone = self.dir / "oauth_app_id"
        self.transaction = self.dir / ".oauth-state-pending"

    # -- helpers ------------------------------------------------------------
    def _replace(self, source: Path, target: Path) -> None:
        staged = target.with_name(f".{target.name}.replace")
        try:
            staged.write_bytes(source.read_bytes())
            os.chmod(staged, 0o600)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)

    @staticmethod
    def _valid_credentials(data: dict) -> bool:
        return (
            str(data.get("oauth_app_id", "")).isdigit()
            and isinstance(data.get("client_id"), str)
            and len(data["client_id"]) > 0
            and isinstance(data.get("client_secret"), str)
            and len(data["client_secret"]) > 0
        )

    # -- public API -----------------------------------------------------------
    def recover(self) -> None:
        """Complete or refuse an interrupted transaction (bash recover_oauth_state)."""
        if not self.transaction.exists():
            return
        marker_new = self.transaction / "marker.new"
        creds_new = self.transaction / "credentials.new"
        try:
            new_id = marker_new.read_text().strip()
        except OSError:
            raise AddonError(
                "OAuth state recovery incomplete; check local state permissions and retry"
            ) from None
        if not re.fullmatch(r"[1-9][0-9]*", new_id or ""):
            raise AddonError(
                "OAuth state recovery incomplete; check local state permissions and retry"
            )
        try:
            creds = json.loads(creds_new.read_text())
        except (OSError, ValueError):
            raise AddonError(
                "OAuth state recovery incomplete; check local state permissions and retry"
            ) from None
        if (
            not isinstance(creds, dict)
            or str(creds.get("oauth_app_id", "")) != new_id
            or not self._valid_credentials(creds)
        ):
            raise AddonError(
                "OAuth state recovery incomplete; check local state permissions and retry"
            )
        for entry, target in (("credentials", self.credentials), ("marker", self.tombstone)):
            old = self.transaction / f"{entry}.old"
            absent = self.transaction / f"{entry}.absent"
            if old.exists():
                if absent.exists():
                    raise AddonError(
                        "OAuth state recovery incomplete; check local state permissions and retry"
                    )
                current = target.read_bytes() if target.exists() else None
                if (
                    current != old.read_bytes()
                    and current != (self.transaction / f"{entry}.new").read_bytes()
                ):
                    raise AddonError(
                        "OAuth state recovery incomplete; check local state permissions and retry"
                    )
            elif absent.exists():
                if target.exists() and current_ne(target, self.transaction / f"{entry}.new"):
                    raise AddonError(
                        "OAuth state recovery incomplete; check local state permissions and retry"
                    )
            else:
                raise AddonError(
                    "OAuth state recovery incomplete; check local state permissions and retry"
                )
        self._replace(creds_new, self.credentials)
        try:
            self._replace(marker_new, self.tombstone)
        except OSError:
            old = self.transaction / "credentials.old"
            if old.exists():
                self._replace(old, self.credentials)
            else:
                self.credentials.unlink(missing_ok=True)
            raise AddonError(
                "OAuth state recovery incomplete; check local state permissions and retry"
            ) from None
        shutil.rmtree(self.transaction, ignore_errors=True)

    def save(self, credentials: dict, app_id: str) -> None:
        """Two-phase save (bash save_oauth_state): stage, transaction, recover."""
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        prepared = Path(tempfile.mkdtemp(prefix=".oauth-state.", dir=str(self.dir)))
        try:
            (prepared / "credentials.new").write_text(json.dumps(credentials))
            (prepared / "marker.new").write_text(f"{app_id}\n")
            for entry, target in (("credentials", self.credentials), ("marker", self.tombstone)):
                if target.exists():
                    (prepared / f"{entry}.old").write_bytes(target.read_bytes())
                else:
                    (prepared / f"{entry}.absent").touch()
            if self.transaction.exists():
                raise AddonError(
                    "could not save OAuth state; check local state permissions and retry "
                    "deployment or delete"
                )
            os.replace(prepared, self.transaction)
        except BaseException:
            shutil.rmtree(prepared, ignore_errors=True)
            raise
        self.recover()

    def load_ownership(self) -> str:
        """Recover state and return the saved application id (``""`` when none)."""
        try:
            self.recover()
        except AddonError:
            raise AddonError(
                "OAuth state recovery incomplete or conflicting; check local state "
                "permissions and retry"
            ) from None
        saved_id = ""
        if self.tombstone.exists():
            saved_id = self.tombstone.read_text().strip()
            if not re.fullmatch(r"[1-9][0-9]*", saved_id):
                raise AddonError(
                    "saved OAuth ownership marker has a missing or invalid application ID"
                )
        if self.credentials.exists():
            try:
                creds = json.loads(self.credentials.read_text())
            except (OSError, ValueError):
                raise AddonError(
                    "saved OAuth metadata has a missing or invalid application ID"
                ) from None
            credential_id = str(creds.get("oauth_app_id") or "")
            if not re.fullmatch(r"[1-9][0-9]*", credential_id):
                raise AddonError("saved OAuth metadata has a missing or invalid application ID")
            if saved_id and saved_id != credential_id:
                raise AddonError(
                    "saved OAuth ownership records conflict; restore matching state before retrying"
                )
            saved_id = credential_id
        return saved_id

    def save_marker(self, app_id: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        staged = self.dir / f".oauth-app-id.{os.getpid()}"
        staged.write_text(f"{app_id}\n")
        os.chmod(staged, 0o600)
        os.replace(staged, self.tombstone)

    def read_credentials(self) -> dict:
        try:
            return json.loads(self.credentials.read_text())
        except (OSError, ValueError):
            return {}

    def remove_state(self) -> None:
        self.credentials.unlink(missing_ok=True)
        self.tombstone.unlink(missing_ok=True)
        try:
            self.dir.rmdir()
        except OSError:
            pass


def current_ne(target: Path, new: Path) -> bool:
    """True when the live file differs from the transaction's ``new`` copy."""
    if not target.exists():
        return False
    return target.read_bytes() != new.read_bytes()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Only the configured Gateway may receive authenticated requests."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Gateway:
    """Minimal AAP Gateway client with bash-faithful error semantics."""

    def __init__(self, base_url: str, admin_password: str, *, insecure: bool = False) -> None:
        self._base = base_url.rstrip("/")
        self._origin = (
            f"{urllib.parse.urlsplit(base_url).scheme}://{urllib.parse.urlsplit(base_url).netloc}"
        )
        token = b64encode(f"admin:{admin_password}".encode()).decode()
        self._headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}
        if insecure:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        else:
            context = ssl.create_default_context()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context), _NoRedirect()
        )

    def request(
        self, method: str, url: str, payload: Optional[dict] = None, *, timeout: int = _HTTP_TIMEOUT
    ) -> Tuple[int, str]:
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data=data, headers=self._headers, method=method)
        try:
            with self._opener.open(request, timeout=timeout) as response:
                return response.status, response.read().decode(errors="replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode(errors="replace")
        except (urllib.error.URLError, OSError) as exc:
            raise AddonError(f"Gateway request failed: {exc}") from None

    def _json(
        self,
        method: str,
        path: str,
        payload: Optional[dict] = None,
        *,
        timeout: int = _HTTP_TIMEOUT,
    ) -> dict:
        status, body = self.request(method, f"{self._base}{path}", payload, timeout=timeout)
        if not 200 <= status < 300:
            raise AddonError(f"Gateway request {method} {path} failed with HTTP {status}")
        try:
            return json.loads(body) if body.strip() else {}
        except ValueError:
            raise AddonError(f"Gateway response to {method} {path} was not valid JSON") from None

    def ping(self) -> None:
        status, _ = self.request("GET", f"{self._base}/ping/", timeout=_PING_TIMEOUT)
        if not 200 <= status < 300:
            raise AddonError("AAP Gateway ping failed")

    def organization_id(self) -> int:
        listing = self._json("GET", "/organizations/")
        results = listing.get("results") or []
        if results and results[0].get("id"):
            return int(results[0]["id"])
        created = self._json("POST", "/organizations/", {"name": "Default"})
        if not created.get("id"):
            raise AddonError("Gateway organization unavailable")
        return int(created["id"])

    def applications_named(self, name: str) -> List[dict]:
        """Paginated exact-name lookup with the bash pagination guards."""
        encoded = urllib.parse.quote(name)
        next_url = f"{self._base}/applications/?name={encoded}"
        seen: set = set()
        pages = 0
        matches: List[dict] = []
        while next_url:
            pages += 1
            if (
                pages > 100
                or not next_url.startswith(f"{self._base}/applications/?")
                or next_url in seen
            ):
                raise AddonError(
                    "Gateway application pagination is invalid; check Gateway and retry deployment"
                )
            seen.add(next_url)
            status, body = self.request("GET", next_url)
            if not 200 <= status < 300:
                raise AddonError(
                    "Gateway application lookup failed; check Gateway and retry deployment"
                )
            try:
                page = json.loads(body)
            except ValueError:
                raise AddonError(
                    "Gateway application response is invalid; check Gateway and retry deployment"
                ) from None
            results = page.get("results")
            following = page.get("next")
            if not isinstance(results, list) or (
                following is not None and not isinstance(following, str)
            ):
                raise AddonError(
                    "Gateway application response is invalid; check Gateway and retry deployment"
                )
            for item in results:
                if item.get("name") != name:
                    continue
                item_id = str(item.get("id", ""))
                if not re.fullmatch(r"[1-9][0-9]*", item_id):
                    raise AddonError("Gateway application has a missing or invalid ID")
                matches.append(item)
            if following and following.startswith("/api/gateway/v1/"):
                following = self._origin + following
            next_url = following or ""
        return matches

    def create_application(self, name: str, organization_id: int) -> dict:
        payload = {
            "name": name,
            "organization": organization_id,
            "authorization_grant_type": "authorization-code",
            "client_type": "confidential",
            "redirect_uris": "https://example.com",
        }
        created = self._json("POST", "/applications/", payload)
        app_id = str(created.get("id", ""))
        if (
            not re.fullmatch(r"[1-9][0-9]*", app_id)
            or not created.get("client_id")
            or not created.get("client_secret")
        ):
            raise AddonError("Gateway OAuth credentials incomplete")
        return created

    def update_redirect(self, app_id: str, redirect: str) -> None:
        """Point the Gateway app at the live route, as deploy.sh does after rollout."""
        try:
            self._json("PATCH", f"/applications/{app_id}/", {"redirect_uris": redirect})
        except AddonError:
            raise AddonError(
                "OAuth redirect update failed; retry deployment after checking "
                "the Gateway application"
            ) from None

    def delete_application(self, app_id: str) -> None:
        status, _ = self.request("DELETE", f"{self._base}/applications/{app_id}/")
        if status != 404 and not 200 <= status < 300:
            raise AddonError(f"OAuth application {app_id} deletion failed")


def kubectl(ctx, *args: str, check: bool = True):
    result = ctx.runner.run(["kubectl", *args])
    if check and not result.ok:
        detail = (result.stderr or result.stdout or "").strip()
        raise AddonError(detail or f"kubectl {' '.join(args)} failed")
    return result


def kubectl_output(ctx, *args: str) -> str:
    return kubectl(ctx, *args).stdout.strip()


def apply_manifest(ctx, filename: str, content: str) -> None:
    handle = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
    try:
        handle.write(content)
        handle.close()
        kubectl(ctx, "apply", "-f", handle.name)
    finally:
        os.unlink(handle.name)


# -- manifest rendering (pure; mirrors the bash awk/sed substitutions) --------


def render_namespace_manifest(text: str, namespace: str) -> str:
    """Port of the awk pass: first ``name:`` line plus every ``namespace:`` line."""
    out: List[str] = []
    name_seen = False
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\n")
        if not name_seen and stripped == "  name: eda-playground":
            line = line.replace("eda-playground", namespace, 1)
            name_seen = True
        elif stripped == "  namespace: eda-playground":
            line = line.replace("eda-playground", namespace)
        out.append(line)
    return "".join(out)


def render_anchored_namespace(text: str, namespace: str) -> str:
    """Port of ``sed s|namespace: eda-playground$|namespace: $NS|g``."""
    return re.sub(
        r"(?m)^(\s*)namespace: eda-playground$",
        lambda m: f"{m.group(1)}namespace: {namespace}",
        text,
    )


def render_deployment(text: str, namespace: str, image: str, base_url: str, redirect: str) -> str:
    text = text.replace("__EDA_PLAYGROUND_IMAGE__", image)
    text = text.replace("__EDA_PLAYGROUND_AAP_BASE_URL__", base_url)
    text = text.replace("__EDA_PLAYGROUND_REDIRECT_URI__", redirect)
    return text.replace("namespace: eda-playground", f"namespace: {namespace}")


def render_route(text: str, namespace: str, route_host: str) -> str:
    text = text.replace("__EDA_PLAYGROUND_ROUTE_HOST__", route_host)
    return text.replace("namespace: eda-playground", f"namespace: {namespace}")


def _manifests_dir() -> Path:
    # Imported lazily: shell imports the addon registry, which imports this package.
    from aap_demo.addons.shell import scripts_root

    return scripts_root() / DEFAULT_NAMESPACE


class EdaPlaygroundAddon:
    """Native EDA Playground add-on (ADR-060): same behaviour as deploy.sh, no bash."""

    name = DEFAULT_NAMESPACE
    kind: AddonKind = "native"
    public = True
    needs_cluster = True
    required_tools = ("kubectl",)
    delete_tools = ("kubectl",)

    def __init__(self, *, default_image: str = "") -> None:
        self._default_image = default_image

    # -- configuration --------------------------------------------------------
    def _settings(self, ctx):
        env = ctx.env
        aap_namespace = env.get("AAP_NAMESPACE") or getattr(ctx, "namespace", "") or "aap-operator"
        namespace = validate_namespace(
            env.get("EDA_PLAYGROUND_NAMESPACE") or DEFAULT_NAMESPACE, aap_namespace
        )
        insecure_raw = env.get("EDA_PLAYGROUND_INSECURE_TLS", "false")
        if insecure_raw not in {"true", "false"}:
            raise AddonError("EDA_PLAYGROUND_INSECURE_TLS must be true or false")
        state_dir = Path(
            env.get("EDA_PLAYGROUND_STATE_DIR") or Path(ctx.paths.state_dir) / self.name
        )
        return {
            "aap_namespace": aap_namespace,
            "namespace": namespace,
            "app_name": env.get("OAUTH_APP_NAME") or APP_NAME_DEFAULT,
            "insecure": insecure_raw == "true",
            "state": OAuthState(state_dir),
        }

    @staticmethod
    def _require_kubectl() -> None:
        if shutil.which("kubectl") is None:
            raise PrerequisiteError(
                "kubectl is required", hint="Install the OpenShift CLI or kubectl and retry."
            )

    def _aap_credentials(self, ctx, settings: dict) -> Tuple[str, str]:
        route = kubectl_output(
            ctx,
            "get",
            "route",
            "aap",
            "-n",
            settings["aap_namespace"],
            "-o",
            "jsonpath={.spec.host}",
        )
        if not route:
            raise AddonError(f"AAP route unavailable in {settings['aap_namespace']}")
        encoded = kubectl_output(
            ctx,
            "get",
            "secret",
            "aap-admin-password",
            "-n",
            settings["aap_namespace"],
            "-o",
            "jsonpath={.data.password}",
        )
        try:
            password = b64decode(encoded).decode()
        except (ValueError, UnicodeDecodeError):
            raise AddonError("AAP admin Secret could not be decoded") from None
        if not password:
            raise AddonError("AAP admin Secret unavailable")
        return route, password

    def _detect_domain(self, ctx, aap_route: str) -> Tuple[bool, str]:
        result = ctx.runner.run(
            [
                "kubectl",
                "get",
                "ingresses.config/cluster",
                "-o",
                "jsonpath={.spec.domain}",
                "--request-timeout=5s",
            ]
        )
        if result.ok:
            domain = result.stdout.strip()
            if not domain:
                raise AddonError(
                    "ingress discovery returned no domain; check cluster configuration "
                    "and retry deployment"
                )
            return False, domain
        error = result.stderr or ""
        if (
            'ingresses.config.openshift.io "cluster" not found' in error
            or "doesn't have a resource type" in error
        ):
            # MicroShift has no ingress controller resource; derive the domain from the AAP route.
            domain = aap_route.split(".", 1)[1] if "." in aap_route else ""
            return True, domain
        raise AddonError("ingress discovery failed; check cluster access and retry deployment")

    def _namespace_owned(self, ctx, namespace: str) -> bool:
        """True when the namespace exists and is owned; raises when unowned."""
        existing = kubectl(
            ctx, "get", "namespace", namespace, "--ignore-not-found", "-o", "name", check=False
        )
        if not existing.ok:
            raise AddonError(f"EDA Playground namespace {namespace} lookup failed")
        if not existing.stdout.strip():
            return False
        managed_by = kubectl_output(
            ctx,
            "get",
            "namespace",
            namespace,
            "-o",
            "jsonpath={.metadata.labels.app\\.kubernetes\\.io/managed-by}",
        )
        if managed_by != MANAGED_BY:
            raise AddonError(f"namespace {namespace} is not owned by EDA Playground")
        return True

    # -- enable ---------------------------------------------------------------
    def enable(self, ctx, args: argparse.Namespace) -> int:
        self._require_kubectl()
        settings = self._settings(ctx)
        namespace = settings["namespace"]
        kubectl(ctx, "cluster-info")
        self._namespace_owned(ctx, namespace)
        image = resolve_image(ctx, self._default_image)
        aap_route, admin_password = self._aap_credentials(ctx, settings)
        gateway = Gateway(
            f"https://{aap_route}/api/gateway/v1", admin_password, insecure=settings["insecure"]
        )
        gateway.ping()
        is_microshift, ingress_domain = self._detect_domain(ctx, aap_route)
        cluster_domain = ctx.env.get("EDA_PLAYGROUND_DOMAIN") or ingress_domain
        if (
            not valid_domain(ingress_domain)
            or not valid_domain(cluster_domain)
            or cluster_domain == aap_route
        ):
            raise AddonError(
                "ingress domain is invalid; check cluster configuration and domain "
                "override, then retry deployment"
            )
        # Keep separately named installations from competing for one Route.
        route_host = f"{namespace}.{cluster_domain}"
        if len(route_host) > 253 or route_host == aap_route:
            raise AddonError("Invalid or conflicting EDA Playground route host")

        state: OAuthState = settings["state"]
        state.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(state.dir, 0o700)
        saved_id = state.load_ownership()

        organization_id = gateway.organization_id()
        apps = gateway.applications_named(settings["app_name"])
        owned_id, error = resolve_ownership_enable(saved_id, apps, settings["app_name"])
        if error:
            raise AddonError(error)
        client_id = client_secret = ""
        if owned_id:
            record = next(a for a in apps if str(a.get("id")) == owned_id)
            client_id = str(record.get("client_id") or "")
            stored = state.read_credentials()
            if str(stored.get("oauth_app_id", "")) == owned_id:
                client_secret = str(stored.get("client_secret") or "")
            if not client_secret:
                # Owned app but lost secret: re-create it, keeping the ownership marker.
                state.save_marker(owned_id)
                gateway.delete_application(owned_id)
                owned_id = ""
        if not owned_id:
            created = gateway.create_application(settings["app_name"], organization_id)
            owned_id = str(created["id"])
            client_id = str(created["client_id"])
            client_secret = str(created["client_secret"])
        state.save(
            {"oauth_app_id": owned_id, "client_id": client_id, "client_secret": client_secret},
            owned_id,
        )
        session_secret = pysecrets.token_hex(16)
        base_url = f"http://{aap_route}" if is_microshift else f"https://{aap_route}"
        redirect = f"https://{route_host}/auth/callback"

        manifests = _manifests_dir()
        apply_manifest(
            ctx,
            "namespace.yaml",
            render_namespace_manifest((manifests / "namespace.yaml").read_text(), namespace),
        )
        secret_manifest = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": f"{DEFAULT_NAMESPACE}-oauth", "namespace": namespace},
            "type": "Opaque",
            "stringData": {
                "client-id": client_id,
                "client-secret": client_secret,
                "session-secret": session_secret,
            },
        }
        apply_manifest(ctx, "secret.json", json.dumps(secret_manifest))
        if shutil.which("oc"):
            scc = ctx.runner.run(
                [
                    "oc",
                    "adm",
                    "policy",
                    "add-scc-to-user",
                    "anyuid",
                    "-z",
                    SERVICE_ACCOUNT,
                    "-n",
                    namespace,
                ]
            )
            if not scc.ok:
                raise AddonError(
                    (scc.stderr or scc.stdout or "oc adm policy add-scc-to-user failed").strip()
                )
        for manifest in ("configmap.yaml", "service.yaml"):
            apply_manifest(
                ctx,
                manifest,
                render_anchored_namespace((manifests / manifest).read_text(), namespace),
            )
        apply_manifest(
            ctx,
            "deployment.yaml",
            render_deployment(
                (manifests / "deployment.yaml").read_text(), namespace, image, base_url, redirect
            ),
        )
        apply_manifest(
            ctx,
            "route.yaml",
            render_route((manifests / "route.yaml").read_text(), namespace, route_host),
        )

        current_result = kubectl(
            ctx,
            "get",
            "deployment",
            DEFAULT_NAMESPACE,
            "-n",
            namespace,
            "-o",
            "jsonpath={.spec.template.metadata.annotations.aap-demo/revision}",
            check=False,
        )
        current = current_result.stdout.strip() if current_result.ok else ""
        revision = str(int(current) + 1) if current.isdigit() else str(int(time.time()))
        if revision == current:
            revision += "1"
        patch = {
            "spec": {"template": {"metadata": {"annotations": {"aap-demo/revision": revision}}}}
        }
        kubectl(
            ctx,
            "patch",
            "deployment",
            DEFAULT_NAMESPACE,
            "-n",
            namespace,
            "--type=merge",
            "-p",
            json.dumps(patch),
        )

        if is_microshift:
            cluster_ip = kubectl_output(
                ctx,
                "get",
                "svc",
                "aap",
                "-n",
                settings["aap_namespace"],
                "-o",
                "jsonpath={.spec.clusterIP}",
            )
            if not cluster_ip:
                raise AddonError("AAP Service ClusterIP unavailable")
            alias_patch = {
                "spec": {
                    "template": {
                        "spec": {"hostAliases": [{"ip": cluster_ip, "hostnames": [aap_route]}]}
                    }
                }
            }
            kubectl(
                ctx,
                "patch",
                "deployment",
                DEFAULT_NAMESPACE,
                "-n",
                namespace,
                "--type=merge",
                "-p",
                json.dumps(alias_patch),
            )

        rollout = ctx.runner.run(
            [
                "kubectl",
                "rollout",
                "status",
                f"deployment/{DEFAULT_NAMESPACE}",
                "-n",
                namespace,
                f"--timeout={ROLL_OUT_TIMEOUT}",
            ]
        )
        if not rollout.ok:
            raise AddonError(
                f"EDA Playground rollout did not complete; inspect "
                f"deployment/{DEFAULT_NAMESPACE} in {namespace} and retry deployment"
            )
        live_host = kubectl_output(
            ctx, "get", "route", DEFAULT_NAMESPACE, "-n", namespace, "-o", "jsonpath={.spec.host}"
        )
        if not live_host:
            raise AddonError("EDA Playground Route unavailable")
        gateway.update_redirect(owned_id, f"https://{live_host}/auth/callback")
        ctx.console.out(f"EDA Playground is available at https://{live_host}")
        return 0

    # -- disable ----------------------------------------------------------------
    def disable(self, ctx, args: argparse.Namespace) -> int:
        self._require_kubectl()
        settings = self._settings(ctx)
        namespace = settings["namespace"]
        state: OAuthState = settings["state"]
        errors: List[str] = []

        probe = ctx.runner.run(["kubectl", "cluster-info"])
        if not probe.ok:
            raise AddonError("kubectl is not connected to a cluster; refusing cleanup")

        # Refuse an unrelated namespace before touching Gateway or local credentials.
        namespace_exists = self._namespace_owned(ctx, namespace)
        app_id = ""
        try:
            aap_route = kubectl_output(
                ctx,
                "get",
                "route",
                "aap",
                "-n",
                settings["aap_namespace"],
                "--ignore-not-found",
                "-o",
                "jsonpath={.spec.host}",
            )
        except AddonError:
            aap_route = ""
            errors.append("AAP Route lookup failed")
        admin_password = ""
        if aap_route:
            try:
                encoded = kubectl_output(
                    ctx,
                    "get",
                    "secret",
                    "aap-admin-password",
                    "-n",
                    settings["aap_namespace"],
                    "--ignore-not-found",
                    "-o",
                    "jsonpath={.data.password}",
                )
                admin_password = b64decode(encoded).decode() if encoded else ""
            except (AddonError, ValueError, UnicodeDecodeError):
                errors.append("AAP admin Secret lookup failed")
        saved_id = ""
        if not errors:
            try:
                saved_id = state.load_ownership()
            except AddonError as exc:
                errors.append(str(exc))
        if aap_route and admin_password and not errors:
            gateway = Gateway(
                f"https://{aap_route}/api/gateway/v1", admin_password, insecure=settings["insecure"]
            )
            try:
                gateway.ping()
                apps = gateway.applications_named(settings["app_name"])
                app_id, message, error = resolve_ownership_delete(
                    saved_id, apps, settings["app_name"]
                )
                if message:
                    ctx.console.out(message)
                if error:
                    errors.append(error)
                if app_id:
                    state.save_marker(app_id)
                    gateway.delete_application(app_id)
            except AddonError as exc:
                errors.append(str(exc))

        if saved_id and (not aap_route or not admin_password) and not errors:
            errors.append("AAP credentials unavailable, keeping OAuth ownership for retry")
        if namespace_exists and not errors:
            self._remove_scc(ctx, namespace, errors)
            if not errors and self._namespace_owned(ctx, namespace):
                removal = kubectl(
                    ctx, "delete", "namespace", namespace, "--ignore-not-found", check=False
                )
                if not removal.ok:
                    errors.append(f"namespace {namespace} deletion failed")
        if errors:
            raise AddonError("EDA Playground cleanup incomplete: " + "; ".join(errors))
        try:
            state.remove_state()
        except OSError as exc:
            raise AddonError("Local OAuth credential removal failed") from exc
        ctx.console.out(f"EDA Playground removed (namespace {namespace}).")
        return 0

    def _remove_scc(self, ctx, namespace: str, errors: List[str]) -> None:
        """Port of the anyuid SCC removal with NotFound tolerance and rolebinding verification."""
        if not shutil.which("oc"):
            return
        result = ctx.runner.run(
            [
                "oc",
                "adm",
                "policy",
                "remove-scc-from-user",
                "anyuid",
                "-z",
                SERVICE_ACCOUNT,
                "-n",
                namespace,
            ]
        )
        if result.ok:
            return
        error_text = (result.stderr or result.stdout or "").strip()
        tolerated = (
            'rolebindings.rbac.authorization.k8s.io "system:openshift:scc:anyuid" not found',
            'securitycontextconstraints.security.openshift.io "anyuid" not found',
            "unable to find target",
        )
        if any(fragment in error_text for fragment in tolerated[:2]):
            return
        if "unable to find target" not in error_text:
            errors.append(f"SCC binding removal failed in namespace {namespace}")
            return
        # "unable to find target": verify the binding is truly gone (or harmless) before deleting.
        binding = kubectl(
            ctx,
            "get",
            "rolebinding",
            "system:openshift:scc:anyuid",
            "-n",
            namespace,
            "-o",
            "json",
            check=False,
        )
        if not binding.ok:
            if "NotFound" not in binding.stderr:
                errors.append(
                    f"SCC subject absence could not be confirmed in namespace {namespace}"
                )
            return
        try:
            rolebinding = json.loads(binding.stdout)
        except ValueError:
            errors.append(f"SCC subject absence could not be confirmed in namespace {namespace}")
            return
        subjects = rolebinding.get("subjects") or []
        role_ref = rolebinding.get("roleRef") or {}
        healthy = (
            rolebinding.get("kind") == "RoleBinding"
            and (rolebinding.get("metadata") or {}).get("name") == "system:openshift:scc:anyuid"
            and (rolebinding.get("metadata") or {}).get("namespace") == namespace
            and role_ref.get("apiGroup") == "rbac.authorization.k8s.io"
            and role_ref.get("kind") == "ClusterRole"
            and role_ref.get("name") == "system:openshift:scc:anyuid"
            and all(
                subject.get("kind") in {"ServiceAccount", "User", "Group"}
                and isinstance(subject.get("name"), str)
                and (
                    subject.get("kind") != "ServiceAccount"
                    or isinstance(subject.get("namespace"), str)
                )
                and not (
                    subject.get("kind") == "ServiceAccount"
                    and subject.get("name") == SERVICE_ACCOUNT
                    and subject.get("namespace") == namespace
                )
                and not (
                    subject.get("kind") == "User"
                    and subject.get("name")
                    == f"system:serviceaccount:{namespace}:{SERVICE_ACCOUNT}"
                )
                for subject in subjects
            )
        )
        if not healthy:
            errors.append(f"SCC subject absence could not be confirmed in namespace {namespace}")


def eda_playground_environment(ctx) -> Dict[str, str]:
    """Environment mapping kept for compatibility with the legacy prepare hook."""
    return {"EDA_PLAYGROUND_IMAGE": ctx.env.get("EDA_PLAYGROUND_IMAGE") or ""}
