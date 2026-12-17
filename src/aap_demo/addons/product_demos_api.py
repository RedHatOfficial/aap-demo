"""Authenticated client for the AAP Controller and Gateway APIs."""

from __future__ import annotations

import base64
import urllib.parse
from collections.abc import Mapping
from typing import Any, List, Optional

from aap_demo.addons.ao.api import MAX_PAGES, Http, Response, tls_context
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError


class RequestRejected(AddonError):
    """The API explicitly rejected the request before applying it."""


class ProductDemosClient:
    def __init__(self, http: Http, route: str, username: str, password: str) -> None:
        self.http = http
        self.route = route.removeprefix("https://").removeprefix("http://").rstrip("/")
        self.username = username
        self.password = password
        self.bootstrap_project_id: Optional[int] = None

    def _url(self, api: str, path: str) -> str:
        if api not in ("controller", "gateway"):
            raise AddonError("unknown Product Demos API")
        root = "/api/controller/v2" if api == "controller" else "/api/gateway/v1"
        return f"https://{self.route}{root}{path}"

    def call(self, api: str, method: str, path: str, body: Optional[Any] = None) -> Response:
        return self._call_url(method, self._url(api, path), body)

    def attach_credential(self, template_id: int, credential_id: int) -> None:
        path = f"/job_templates/{template_id}/credentials/"
        if not any(item.get("id") == credential_id for item in self.list_all("controller", path)):
            self.call("controller", "POST", path, {"id": credential_id})

    def _call_url(
        self,
        method: str,
        url: str,
        body: Optional[Any] = None,
        error_endpoint: Optional[str] = None,
    ) -> Response:
        basic = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        try:
            response = self.http.call(
                method,
                url,
                body=body,
                headers={"Authorization": f"Basic {basic}"},
            )
        except Exception:
            # Raise outside the handler so the transport hint and chain cannot expose a next URL.
            response = None
        if response is None or not response.ok:
            endpoint = error_endpoint or urllib.parse.urlsplit(url).path
            status = f" (HTTP {response.status})" if response is not None else ""
            message = f"AAP API request failed: {method} {endpoint}{status}"
            if response is not None and response.status in (400, 401, 403, 404, 405, 409, 415, 422):
                raise RequestRejected(message)
            raise AddonError(message)
        return response

    def list_all(self, api: str, path: str) -> List[dict]:
        base = self._url(api, path)
        url = base
        endpoint = urllib.parse.urlsplit(base).path
        items: List[dict] = []
        for page_number in range(MAX_PAGES):
            page = self._call_url("GET", url, error_endpoint=endpoint)
            body = page.body if isinstance(page.body, Mapping) else {}
            found = body.get("results", body.get("resources"))
            if not isinstance(found, list) or not all(isinstance(item, dict) for item in found):
                raise AddonError(
                    f"Invalid AAP API list response: GET {endpoint} (HTTP {page.status})"
                )
            items.extend(found)
            next_link = body.get("next")
            if next_link is None or next_link == "":
                break
            if not isinstance(next_link, str):
                raise AddonError(f"AAP API pagination link is invalid for {endpoint}")
            try:
                candidate = urllib.parse.urljoin(url, next_link)
                candidate_origin = urllib.parse.urlsplit(candidate)
                base_origin = urllib.parse.urlsplit(base)
            except Exception:
                raise AddonError(f"AAP API pagination link is invalid for {endpoint}") from None
            if (candidate_origin.scheme.lower(), candidate_origin.netloc.lower()) != (
                base_origin.scheme.lower(),
                base_origin.netloc.lower(),
            ):
                raise AddonError("AAP API pagination link must stay on the same origin")
            if page_number == MAX_PAGES - 1:
                raise AddonError("AAP API pagination exceeded the page limit")
            url = candidate
        return items

    def find(self, api: str, path: str, **match: str) -> Optional[dict]:
        for item in self.list_all(api, path):
            if all(str(item.get(key)) == value for key, value in match.items()):
                return item
        return None


def client_for_context(ctx: AppContext) -> ProductDemosClient:
    from aap_demo.addons.common import gateway
    from aap_demo.cluster import aap

    namespace = gateway.aap_namespace(ctx)
    route = gateway.gateway_url(ctx, namespace=namespace)
    password = aap.admin_password(ctx, namespace)
    if not password:
        raise AddonError("could not find the AAP admin password")
    return ProductDemosClient(Http(tls_context(ctx)), route, "admin", password)


__all__ = ("ProductDemosClient", "RequestRejected", "client_for_context")
