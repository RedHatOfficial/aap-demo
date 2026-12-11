"""Verified HTTP requests for the local cluster APIs. Redirects never forward credentials."""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from aap_demo.addons.common.kube import as_dict
from aap_demo.cluster import ingress_ca
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError

TIMEOUT = 60

Opener = Callable[..., Any]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect must not carry a password or token to another host."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _open(request: urllib.request.Request, *, timeout: float, context: ssl.SSLContext) -> Any:
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=context))
    return opener.open(request, timeout=timeout)


def tls_context(ctx: AppContext, ca: Optional[str] = None) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if ca is None:
        ca = ingress_ca.fetch_cluster_ca(ctx)
    if ca:
        context.load_verify_locations(cadata=ca)
    return context


@dataclass
class Response:
    status: int
    body: Any

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300 and not (
            isinstance(self.body, dict) and "code" in self.body
        )

    def field(self, name: str) -> str:
        return str(as_dict(self.body).get(name) or "")

    def items(self) -> List[Dict[str, Any]]:
        """AO list endpoints return ``resources``; older ones ``results``."""
        body = as_dict(self.body)
        found = body.get("resources", body.get("results", []))
        return [as_dict(item) for item in found or [] if isinstance(item, dict)]


@dataclass
class Http:
    context: Optional[ssl.SSLContext]
    opener: Opener = _open
    timeout: float = TIMEOUT

    def call(
        self,
        method: str,
        url: str,
        *,
        body: Optional[Any] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Response:
        data = (
            body
            if isinstance(body, bytes)
            else json.dumps(body).encode()
            if body is not None
            else None
        )
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with self.opener(request, timeout=self.timeout, context=self.context) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        except (urllib.error.URLError, OSError) as exc:
            raise AddonError(
                f"could not reach {urllib.parse.urlsplit(url).netloc}", hint=str(exc)
            ) from exc
        try:
            parsed: Any = json.loads(raw) if raw else {}
        except ValueError:
            parsed = {"raw": raw.decode("utf-8", "replace")}
        return Response(status=status, body=parsed)
