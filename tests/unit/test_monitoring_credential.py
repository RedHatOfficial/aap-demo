"""Auto-provisioned read-only Gateway credential for the monitoring addon."""

from __future__ import annotations

import base64
import json

import pytest

from aap_demo.addons import monitoring
from aap_demo.addons import monitoring_credential as cred
from aap_demo.addons.ao.api import Response
from aap_demo.core.errors import AddonError

URL = "https://aap.example.test"


class FakeHttp:
    def __init__(self, *, users=None, assigned=False, me_ok=True) -> None:
        self.users = users or []
        self.assigned = assigned
        self.me_ok = me_ok
        self.calls: list[tuple[str, str, object]] = []

    def call(self, method, url, *, body=None, headers=None):
        self.calls.append((method, url, body))
        path = url.removeprefix(URL)
        if path.startswith("/api/gateway/v1/me/"):
            return Response(200 if self.me_ok else 401, {})
        if method == "POST" and path == "/api/gateway/v1/tokens/":
            return Response(201, {"token": "reader-token"})
        if path.startswith("/api/gateway/v1/users/?"):
            return Response(200, {"results": self.users})
        if method == "PATCH":
            return Response(200, {"id": 7})
        if method == "POST" and path == "/api/gateway/v1/users/":
            return Response(201, {"id": 7})
        if path.startswith("/api/gateway/v1/role_definitions/"):
            return Response(200, {"results": [{"id": 3, "name": "Platform Auditor"}]})
        if path.startswith("/api/gateway/v1/role_user_assignments/?"):
            return Response(200, {"results": [{"id": 1}] if self.assigned else []})
        if method == "POST" and path == "/api/gateway/v1/role_user_assignments/":
            return Response(201, {"id": 1})
        if method == "DELETE":
            return Response(204, {})
        raise AssertionError(f"unexpected {method} {url}")


@pytest.fixture(autouse=True)
def _admin(monkeypatch):
    monkeypatch.setattr(cred.aap, "admin_password", lambda ctx, ns: "admin-secret")


def _applied(app_ctx) -> str:
    return " ".join(str(call.input or "") for call in app_ctx.runner.calls)


def test_ensure_creates_user_role_and_token_secret(app_ctx) -> None:
    app_ctx.runner.fail(["kubectl", "get", "secret", "aap-monitoring-reader"], stderr="NotFound")
    app_ctx.runner.ok(["kubectl", "apply"])
    http = FakeHttp()

    token = cred.ensure_reader(app_ctx, "aap-operator", URL, http=http)

    assert token == "reader-token"
    methods = [(m, u.removeprefix(URL)) for m, u, _ in http.calls]
    assert ("POST", "/api/gateway/v1/users/") in methods
    assert ("POST", "/api/gateway/v1/role_user_assignments/") in methods
    manifest = json.loads(_applied(app_ctx))
    assert manifest["stringData"] == {"username": "aap-monitoring-reader", "token": "reader-token"}
    mint = next(body for m, u, body in http.calls if u.endswith("/tokens/"))
    assert mint == {"description": "aap-demo monitoring", "scope": "read"}
    assert manifest["metadata"]["labels"][cred.MANAGED_LABEL] == cred.MANAGED_VALUE
    assert "admin-secret" not in _applied(app_ctx)


def test_ensure_reuses_working_managed_secret(app_ctx) -> None:
    encode = lambda v: base64.b64encode(v.encode()).decode()  # noqa: E731
    app_ctx.runner.ok(
        ["kubectl", "get", "secret", "aap-monitoring-reader"],
        stdout=json.dumps(
            {
                "metadata": {"labels": {cred.MANAGED_LABEL: cred.MANAGED_VALUE}},
                "data": {"username": encode("aap-monitoring-reader"), "token": encode("tok")},
            }
        ),
    )
    http = FakeHttp()

    assert cred.ensure_reader(app_ctx, "aap-operator", URL, http=http) == "tok"
    assert [m for m, _, _ in http.calls] == ["GET"]


def test_ensure_rejects_unmanaged_existing_user(app_ctx) -> None:
    app_ctx.runner.fail(["kubectl", "get", "secret", "aap-monitoring-reader"], stderr="NotFound")
    http = FakeHttp(users=[{"id": 7}], assigned=True)

    with pytest.raises(AddonError, match="not created by aap-demo"):
        cred.ensure_reader(app_ctx, "aap-operator", URL, http=http)

    assert [m for m, _, _ in http.calls] == ["GET"]


def test_ensure_fails_without_admin_password(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(cred.aap, "admin_password", lambda ctx, ns: "")
    app_ctx.runner.fail(["kubectl", "get", "secret", "aap-monitoring-reader"], stderr="NotFound")

    with pytest.raises(AddonError, match="admin password"):
        cred.ensure_reader(app_ctx, "aap-operator", URL, http=FakeHttp())


def test_remove_leaves_unmanaged_secret_alone(app_ctx) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "secret", "aap-monitoring-reader"],
        stdout=json.dumps({"metadata": {"labels": {}}, "data": {}}),
    )

    cred.remove_reader(app_ctx, "aap-operator", http=FakeHttp())

    assert not app_ctx.runner.called(["kubectl", "delete", "secret"])


def test_remove_deletes_managed_user_and_secret(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(cred.gateway, "gateway_url", lambda ctx, namespace="": URL)
    app_ctx.runner.ok(
        ["kubectl", "get", "secret", "aap-monitoring-reader"],
        stdout=json.dumps({"metadata": {"labels": {cred.MANAGED_LABEL: cred.MANAGED_VALUE}}}),
    )
    app_ctx.runner.ok(["kubectl", "delete", "secret"])
    http = FakeHttp(users=[{"id": 7}])

    cred.remove_reader(app_ctx, "aap-operator", http=http)

    assert ("DELETE", f"{URL}/api/gateway/v1/users/7/", None) in http.calls
    assert app_ctx.runner.called(["kubectl", "delete", "secret", "aap-monitoring-reader"])


def test_remove_keeps_secret_when_aap_delete_fails(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(cred.gateway, "gateway_url", lambda ctx, namespace="": URL)
    app_ctx.runner.ok(
        ["kubectl", "get", "secret", "aap-monitoring-reader"],
        stdout=json.dumps({"metadata": {"labels": {cred.MANAGED_LABEL: cred.MANAGED_VALUE}}}),
    )
    http = FakeHttp(users=[{"id": 7}])
    http.call = lambda method, url, **_: (  # type: ignore[method-assign]
        Response(200, {"results": [{"id": 7}]}) if method == "GET" else Response(500, {})
    )

    with pytest.raises(AddonError, match="delete the monitoring reader"):
        cred.remove_reader(app_ctx, "aap-operator", http=http)

    assert not app_ctx.runner.called(["kubectl", "delete", "secret"])


def test_default_credential_is_provisioned_without_env(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(monitoring.gateway, "gateway_url", lambda ctx, namespace="": URL)
    monkeypatch.setattr(
        monitoring.monitoring_credential, "ensure_reader", lambda ctx, ns, url: "tok"
    )

    assert monitoring._gateway_credential(app_ctx) == ("", "", URL, "tok")


def test_override_env_skips_provisioning(app_ctx, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise AssertionError("must not provision")

    monkeypatch.setattr(monitoring.monitoring_credential, "ensure_reader", boom)
    app_ctx.env["AAP_MONITORING_CREDENTIAL_SECRET"] = "mine"  # pragma: allowlist secret
    app_ctx.env["AAP_MONITORING_GATEWAY_URL"] = URL
    app_ctx.runner.ok(
        ["kubectl", "get", "secret", "mine"],
        stdout=json.dumps(
            {
                "data": {
                    "username": base64.b64encode(b"u").decode(),
                    "password": base64.b64encode(b"p").decode(),
                }
            }
        ),
    )

    assert monitoring._gateway_credential(app_ctx) == ("p", "u", URL, "")
