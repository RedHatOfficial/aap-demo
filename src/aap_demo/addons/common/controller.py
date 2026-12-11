"""Scoped Controller API access over the verified AAP Gateway route."""

from __future__ import annotations

import base64
from typing import Any, Optional
from urllib.parse import urlencode

from aap_demo.addons.common import gateway, kube
from aap_demo.addons.common.http import Http, tls_context
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError


class Controller:
    def __init__(self, ctx: AppContext):
        self.http = Http(tls_context(ctx))
        self.base = gateway.gateway_url(ctx).rstrip("/") + "/api/controller/v2"
        secret = (
            kube.read_object(ctx, "secret", "aap-admin-password", namespace=ctx.namespace) or {}
        )
        password = base64.b64decode(secret.get("data", {}).get("password", "")).decode()
        if not password:
            raise AddonError("Cannot read the AAP administrator credential.")
        self.headers = {
            "Authorization": "Basic " + base64.b64encode(("admin:" + password).encode()).decode()
        }

    def request(self, path: str, method: str = "GET", body: Any = None) -> Any:
        response = self.http.call(method, self.base + path, body=body, headers=self.headers)
        if not response.ok:
            detail = response.field("detail").lower()
            hint = None
            if "license" in detail or "subscription" in detail:
                hint = (
                    "Attach an AAP subscription before registering managed hosts or running jobs."
                )
            raise AddonError(
                f"Controller {method} {path.split('?')[0]} failed (HTTP {response.status}).",
                hint=hint,
            )
        return response.body

    def find(self, kind: str, name: str, **filters: Any) -> Optional[dict]:
        query = urlencode(dict(filters, name=name))
        result = self.request(f"/{kind}/?{query}")
        matches = [i for i in result["results"] if i["name"] == name]
        if len(matches) > 1 or result.get("next"):
            raise AddonError(f"Multiple {kind} match {name!r}.")
        return matches[0] if matches else None

    def ensure(self, kind: str, body: dict, **filters: Any) -> dict:
        obj = self.find(kind, body["name"], **filters)
        if obj:
            return self.request(f"/{kind}/{obj['id']}/", "PATCH", body)
        return self.request(f"/{kind}/", "POST", body)
