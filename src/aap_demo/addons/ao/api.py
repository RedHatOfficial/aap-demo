"""HTTPS calls to AO's and AAP's routes, verified against the cluster ingress CA.

The Bash wiring used ``curl -k``. Here the routes' certificates are checked:
the cluster's self-signed ingress CA is trusted next to the system store, so a
local route verifies and a public one still does.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from aap_demo.addons.common.http import Http, Response, tls_context
from aap_demo.addons.common.kube import as_dict
from aap_demo.core.errors import AddonError

LIST_LIMIT = 100
MAX_PAGES = 50


def aap_token(
    http: Http,
    route: str,
    password: str,
    *,
    description: str,
    scope: str = "write",
    username: str = "admin",
) -> str:
    """Mint an AAP Gateway token for one integration, as ``username`` (default admin)."""
    basic = base64.b64encode(f"{username}:{password}".encode()).decode()
    response = http.call(
        "POST",
        f"https://{route}/api/gateway/v1/tokens/",
        body={"description": description, "scope": scope},
        headers={"Authorization": f"Basic {basic}"},
    )
    return response.field("token")


@dataclass
class AoClient:
    """AO's REST API (``/api/v1``) with a bearer token from ``/auth/login``."""

    http: Http
    route: str
    token: str = ""
    _project: Optional[str] = field(default=None, repr=False)

    @property
    def base(self) -> str:
        return f"https://{self.route}/api/v1"

    def login(self, password: str) -> None:
        response = self.http.call(
            "POST", f"{self.base}/auth/login", body={"username": "admin", "password": password}
        )
        self.token = response.field("access_token")
        if not self.token:
            raise AddonError("Could not authenticate to the Automation Orchestrator API")

    def call(self, method: str, path: str, body: Optional[Any] = None) -> Response:
        return self.http.call(
            method,
            f"{self.base}{path}",
            body=body,
            headers={"Authorization": f"Bearer {self.token}"},
        )

    def get(self, path: str) -> Response:
        return self.call("GET", path)

    def list_all(self, path: str) -> List[Dict[str, Any]]:
        """Every item of a list endpoint, following AO's ``next`` cursor."""
        items: List[Dict[str, Any]] = []
        joiner = "&" if "?" in path else "?"
        url = path
        for _ in range(MAX_PAGES):
            page = self.get(url)
            items.extend(page.items())
            cursor = as_dict(page.body).get("next")
            if not cursor:
                break
            url = f"{path}{joiner}cursor={quote(str(cursor))}"
        return items

    def find(self, path: str, **match: str) -> Optional[Dict[str, Any]]:
        for item in self.list_all(path):
            if all(str(item.get(key)) == value for key, value in match.items()):
                return item
        return None

    def default_project(self) -> str:
        if self._project is None:
            item = self.find("/projects?limit=10&is_default=true", is_default="True")
            if item is None:
                listed = self.get("/projects?limit=10").items()
                item = listed[0] if listed else None
            self._project = str(item.get("id")) if item else ""
        return self._project


def quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def error_text(response: Response) -> str:
    return json.dumps(response.body)[:500]


__all__: Tuple[str, ...] = ("AoClient", "Http", "Response", "aap_token", "tls_context")
