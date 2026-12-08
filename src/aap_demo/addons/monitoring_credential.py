"""Provision the monitoring addon's read-only Gateway credential on an aap-demo cluster.

The admin password is used once, here, to create a ``Platform Auditor`` user. A
read-scoped Gateway token minted as that user is stored in a Secret in the AAP
namespace. The exporter only ever sees that token; the user's generated password is
never stored.
"""

from __future__ import annotations

import base64
import json
import secrets
import urllib.parse
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from aap_demo.addons.ao.api import Http, Response, aap_token, tls_context
from aap_demo.addons.common import gateway, kube
from aap_demo.cluster import aap
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError

READER_USERNAME = "aap-monitoring-reader"
READER_SECRET = "aap-monitoring-reader"  # pragma: allowlist secret
READER_ROLE = "Platform Auditor"
MANAGED_LABEL = "app.kubernetes.io/managed-by"
MANAGED_VALUE = "aap-demo-monitoring"
API = "/api/gateway/v1"


def _basic(username: str, password: str) -> Dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _first(response: Response) -> Dict[str, Any]:
    items = response.items()
    return items[0] if items else {}


def _require(response: Response, action: str) -> Response:
    if not response.ok:
        raise AddonError(f"could not {action} in AAP", hint=json.dumps(response.body)[:300])
    return response


def _managed_secret(ctx: AppContext, namespace: str) -> Optional[Dict[str, Any]]:
    secret = kube.read_object(ctx, "secret", READER_SECRET, namespace=namespace)
    if secret is None:
        return None
    labels = kube.as_dict(secret.get("metadata")).get("labels") or {}
    return secret if labels.get(MANAGED_LABEL) == MANAGED_VALUE else None


def _decode(secret: Dict[str, Any], key: str) -> str:
    try:
        return base64.b64decode(secret["data"][key]).decode("utf-8")
    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
        return ""


def ensure_reader(ctx: AppContext, namespace: str, url: str, *, http: Optional[Http] = None) -> str:
    """Return a working read-scoped Gateway token for the reader user, creating it if needed."""
    http = http or Http(context=tls_context(ctx))
    existing = _managed_secret(ctx, namespace)
    owned = existing is not None
    if existing is not None:
        token = _decode(existing, "token")
        if token:
            check = http.call(
                "GET", f"{url}{API}/me/", headers={"Authorization": f"Bearer {token}"}
            )
            if check.ok:
                return token

    admin_password = aap.admin_password(ctx, namespace)
    if not admin_password:
        raise AddonError(
            "could not read the AAP admin password to provision the monitoring reader",
            hint="Set AAP_MONITORING_CREDENTIAL_SECRET to use an existing read-only credential.",
        )
    admin = _basic("admin", admin_password)
    password = secrets.token_urlsafe(24)

    query = urllib.parse.urlencode({"username": READER_USERNAME})
    user = _first(
        _require(http.call("GET", f"{url}{API}/users/?{query}", headers=admin), "look up user")
    )
    if user and not owned:
        raise AddonError(
            f"AAP user {READER_USERNAME!r} already exists and was not created by aap-demo",
            hint="Rename or delete that user, or set AAP_MONITORING_CREDENTIAL_SECRET "
            "to use an existing read-only credential.",
        )
    if user:
        _require(
            http.call(
                "PATCH",
                f"{url}{API}/users/{user['id']}/",
                body={"password": password},
                headers=admin,
            ),
            "reset the monitoring reader password",
        )
    else:
        user = _require(
            http.call(
                "POST",
                f"{url}{API}/users/",
                body={"username": READER_USERNAME, "password": password, "is_superuser": False},
                headers=admin,
            ),
            "create the monitoring reader",
        ).body
    user_id = user.get("id") if isinstance(user, dict) else None
    if user_id is None:
        raise AddonError("AAP did not return an id for the monitoring reader")

    role_query = urllib.parse.urlencode({"name": READER_ROLE})
    role = _first(
        _require(
            http.call("GET", f"{url}{API}/role_definitions/?{role_query}", headers=admin),
            "look up role",
        )
    )
    if not role:
        raise AddonError(f"AAP has no {READER_ROLE!r} role definition")
    assign_query = urllib.parse.urlencode({"user": user_id, "role_definition": role["id"]})
    assigned = _first(
        _require(
            http.call("GET", f"{url}{API}/role_user_assignments/?{assign_query}", headers=admin),
            "look up role assignment",
        )
    )
    if not assigned:
        _require(
            http.call(
                "POST",
                f"{url}{API}/role_user_assignments/",
                body={"role_definition": role["id"], "user": user_id},
                headers=admin,
            ),
            f"assign {READER_ROLE!r} to the monitoring reader",
        )

    token = aap_token(
        http,
        urlsplit(url).netloc,
        password,
        description="aap-demo monitoring",
        scope="read",
        username=READER_USERNAME,
    )
    if not token:
        raise AddonError("could not mint a read-scoped Gateway token for the monitoring reader")

    manifest = json.dumps(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": READER_SECRET,
                "namespace": namespace,
                "labels": {MANAGED_LABEL: MANAGED_VALUE},
            },
            "type": "Opaque",
            "stringData": {"username": READER_USERNAME, "token": token},
        }
    )
    kube.apply_or_raise(ctx, manifest, message="could not store the monitoring reader Secret")
    return token


def remove_reader(ctx: AppContext, namespace: str, *, http: Optional[Http] = None) -> None:
    """Delete the managed Secret and its AAP user. A user-supplied Secret is never touched."""
    if _managed_secret(ctx, namespace) is None:
        return
    try:
        url = gateway.gateway_url(ctx, namespace=namespace)
        admin_password = aap.admin_password(ctx, namespace) if url else ""
    except AddonError:
        url, admin_password = "", ""  # AAP may already be down; the Secret is still removed
    if url and admin_password:
        http = http or Http(context=tls_context(ctx))
        admin = _basic("admin", admin_password)
        query = urllib.parse.urlencode({"username": READER_USERNAME})
        # A failed lookup or delete keeps the Secret so a retry can still find the AAP user.
        user = _first(
            _require(
                http.call("GET", f"{url}{API}/users/?{query}", headers=admin),
                "look up the monitoring reader",
            )
        )
        if user:
            deleted = http.call("DELETE", f"{url}{API}/users/{user['id']}/", headers=admin)
            if not deleted.ok and deleted.status != 404:
                _require(deleted, "delete the monitoring reader")
    ctx.runner.run(
        ["kubectl", "delete", "secret", READER_SECRET, "-n", namespace, "--ignore-not-found"]
    )
