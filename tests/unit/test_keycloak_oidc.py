"""OIDC is an opt-in operation on an installed Keycloak lab."""

from __future__ import annotations

import base64
import json
import ssl
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from aap_demo.addons import keycloak
from aap_demo.addons import keycloak_oidc as kc
from aap_demo.addons.ao.api import Http, Response
from aap_demo.cli.main import _parse
from aap_demo.core.errors import AddonError, UsageError


def enable(ctx, *args):
    parsed, _, _ = _parse(["enable", "keycloak", "--oidc", *args], {})
    return parsed.func(ctx, parsed)


@pytest.fixture
def lab(app_ctx):
    labels = {
        "app.kubernetes.io/managed-by": keycloak.OWNER,
        "app.kubernetes.io/part-of": keycloak.PART_OF,
    }
    runner = app_ctx.runner
    runner.ok("kubectl get namespace", stdout=json.dumps({"metadata": {"labels": labels}}))
    runner.ok("kubectl get route keycloak", stdout="kc.test")
    runner.ok("kubectl get route aap", stdout="gateway.test")
    runner.ok("kubectl get route -n automation-orchestrator", stdout="ao.test")
    state = app_ctx.paths.addon_dir("keycloak")
    state.mkdir(parents=True, exist_ok=True)
    for name in ["aap-client-secret", "ao-client-secret", "admin-password"]:
        (state / name).write_text("fixture-value")
    return app_ctx


@pytest.mark.parametrize(
    "args",
    [
        ["keycloak", "--apply"],
        ["keycloak", "--map-groups"],
        ["ao", "--oidc", "all"],
        ["keycloak", "ao", "--oidc", "all"],
    ],
)
def test_require_explicit_target(args):
    with pytest.raises(UsageError, match="--oidc"):
        _parse(["enable", *args], {})


@pytest.mark.parametrize("target", ["all", "aap", "ao"])
def test_preview_reads_only_selected_routes_and_realm(lab, monkeypatch, target):
    def read(self, method, url):
        assert self.context.verify_mode == ssl.CERT_REQUIRED and self.context.check_hostname
        assert (method, url) == ("GET", "https://kc.test/realms/aap-lab")
        return Response(200, {"public_key": "fixture"})

    monkeypatch.setattr(Http, "call", read)
    assert enable(lab, target, "--map-groups") == 0
    assert all(tuple(c.argv[:2]) == ("kubectl", "get") for c in lab.runner.calls)
    output = lab.console.stdout
    assert "dry-run" in output and "fixture-value" not in output
    assert ("gateway.test" in output) == (target != "ao")
    assert ("gateway_superuser_group" in output) == (target != "ao")
    assert ("ao.test" in output) == (target != "aap")


def test_unowned_namespace_stops_before_credentials(app_ctx):
    app_ctx.runner.ok("kubectl get namespace", stdout="{}")
    with pytest.raises(AddonError, match="unowned"):
        enable(app_ctx, "all", "--apply")
    assert len(app_ctx.runner.calls) == 1


def test_invalid_ca_stops_before_api(lab, tmp_path):
    path = tmp_path / "bad.crt"
    path.write_text("invalid")
    lab.env["KEYCLOAK_CA_FILE"] = str(path)
    with pytest.raises(AddonError, match="CA bundle"):
        enable(lab, "aap", "--apply")


def test_gateway_retry_uses_existing_authenticator_and_exact_callback(lab, monkeypatch):
    monkeypatch.setattr(kc, "_password", lambda *args: "fixture")
    saved = []
    callbacks = []
    maps = []

    def request(self, method, url, *, body=None, headers=None):
        if url.endswith("/aap-lab"):
            return Response(200, {"public_key": "public"})
        if "authenticators/?" in url:
            return Response(200, {"authenticators": saved})
        if "authenticator_maps/?" in url:
            return Response(200, {"results": maps})
        if "authenticator_maps/" in url:
            if method == "POST":
                maps.append(dict(body, id=len(maps) + 1))
            return Response(200, body)
        if "authenticators/" in url:
            if method != "POST":
                assert url.endswith("/authenticators/lab%2F1%3F/")
            if method == "GET":
                return Response(200, {"slug": "lab"})
            assert method == ("PATCH" if saved else "POST")
            assert body["configuration"]["ADDITIONAL_UNVERIFIED_ARGS"]["VERIFY_SSL"]
            saved[:] = [dict(body, id="lab/1?")]
            return Response(200, saved[0])
        if url.endswith("/token"):
            assert b"grant_type=password" in body
            return Response(200, {"access_token": "fixture"})
        if "clients?" in url:
            return Response(200, [{"id": "lab"}])
        assert url.endswith("/clients/lab")
        if method == "PUT":
            callbacks.append(body["redirectUris"])
        return Response(200, {})

    monkeypatch.setattr(Http, "call", request)
    for _ in range(2):
        assert enable(lab, "aap", "--map-groups", "--apply") == 0
    assert callbacks == [["https://gateway.test/api/gateway/social/complete/lab/"]] * 2
    assert len(maps) == 4
    assert "fixture-value" not in lab.console.stdout


def test_form_data_reaches_token_endpoint_unchanged():
    opener = MagicMock()
    response = opener.return_value.__enter__.return_value
    response.status = 200
    response.read.return_value = b"{}"
    Http(None, opener=opener).call(
        "POST",
        "https://kc.test/token",
        body=b"client_id=admin-cli",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    request = opener.call_args.args[0]
    assert request.data == b"client_id=admin-cli"
    assert request.get_header("Content-type") == "application/x-www-form-urlencoded"


def test_gateway_preserves_bundle_and_skips_duplicate_ca(app_ctx):
    certs = Path(__file__).resolve().parents[1] / "fixtures" / "certs"
    old = (certs / "old-ca.crt").read_text()
    new = (certs / "new-ca.crt").read_text()
    runner = app_ctx.runner
    runner.ok(
        "kubectl get aap",
        stdout=json.dumps({"items": [{"spec": {"bundle_cacert_secret": "custom"}}]}),
    )
    runner.ok(
        "kubectl get deployment", stdout=json.dumps({"items": [{"metadata": {"name": "gateway"}}]})
    )
    runner.ok("kubectl wait deployment/gateway")
    runner.ok("kubectl rollout status")
    runner.ok("kubectl replace")
    secret = {
        "metadata": {"resourceVersion": "1"},
        "data": {"other": "keep", "bundle-ca.crt": base64.b64encode(old.encode()).decode()},
    }
    runner.ok("kubectl get secret custom", stdout=json.dumps(secret))
    kc._trust_gateway(app_ctx, new)
    for call in runner.calls:
        if call.argv[1:3] in (("get", "aap"), ("get", "deployment")) or call.argv[1] == "replace":
            assert call.timeout == kc.keycloak_crc.KUBECTL_TIMEOUT
    wait, rollout = runner.calls[-2:]
    assert wait.argv[1] == "wait" and any(arg.endswith("}=custom") for arg in wait.argv)
    assert rollout.argv[1] == "rollout"
    saved = json.loads(next(c.input for c in runner.calls if c.argv[1] == "replace"))
    assert saved["data"]["other"] == "keep"
    bundle = base64.b64decode(saved["data"]["bundle-ca.crt"]).decode()
    assert old.strip() in bundle and new.strip() in bundle
    kc._trust_gateway(app_ctx, old)
    assert sum(c.argv[1] == "replace" for c in runner.calls) == 1


@pytest.mark.parametrize(
    "body",
    [None, {}, {"resources": {}}, {"resources": [None]}, {"resources": [{"name": "Keycloak lab"}]}],
)
def test_ao_rejects_malformed_pages_before_writing(app_ctx, monkeypatch, tmp_path, body):
    ao = MagicMock()
    ao.get.return_value = Response(200, body)
    monkeypatch.setattr(kc, "AoClient", lambda *args: ao)
    monkeypatch.setattr(kc, "_password", lambda *args: "fixture")
    with pytest.raises(AddonError, match="Invalid AO"):
        kc._ao(app_ctx, None, tmp_path, "issuer", "ao.test", "callback", True)
    ao.call.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [None, {}, {"enabled": "false", "configuration": {}}, {"enabled": True, "configuration": []}],
)
def test_ao_rejects_malformed_provider_before_writing(app_ctx, monkeypatch, tmp_path, body):
    ao = MagicMock()
    ao.get.side_effect = [
        Response(200, {"resources": [{"name": "Keycloak lab", "id": "idp"}]}),
        Response(200, body),
    ]
    monkeypatch.setattr(kc, "AoClient", lambda *args: ao)
    monkeypatch.setattr(kc, "_password", lambda *args: "fixture")
    (tmp_path / "ao-client-secret").write_text("fixture")
    with pytest.raises(AddonError, match="Invalid AO identity provider"):
        kc._ao(app_ctx, None, tmp_path, "issuer", "ao.test", "callback", True)
    ao.call.assert_not_called()


def test_ao_mapping_retries_send_saved_secret_and_keep_provider_settings(
    app_ctx, monkeypatch, tmp_path
):
    writes = []

    class AO:
        def login(self, _password):
            pass

        def get(self, url):
            if url == "/identity_providers":
                return Response(200, {"resources": [], "next": "second"})
            if url.startswith("/identity_providers?"):
                return Response(200, {"resources": [{"name": "Keycloak lab", "id": "idp"}]})
            if url == "/identity_providers/idp":
                config = {"custom": True, "client_secret": "redacted"}  # pragma: allowlist secret
                return Response(
                    200,
                    {
                        "enabled": False,
                        "configuration": dict(config, issuer_url="issuer", client_id="aap-demo-ao"),
                    },
                )
            assert url == "/groups"
            return Response(200, {"resources": [{"name": g, "id": g} for g in kc.GROUPS]})

        def call(self, method, url, body):
            writes.append((method, url, body))
            return Response(200, {"id": "idp"})

    monkeypatch.setattr(kc, "AoClient", lambda *args: AO())
    monkeypatch.setattr(kc, "_password", lambda *args: "fixture")
    (tmp_path / "ao-client-secret").write_text("fixture")
    for _ in range(2):
        kc._ao(app_ctx, None, tmp_path, "issuer", "ao.test", "callback", True)
    assert writes[0] == writes[1]
    method, url, body = writes[0]
    assert (method, url) == ("PATCH", "/identity_providers/idp")
    config = body["configuration"]
    assert config["custom"] and not body["enabled"]
    assert config["client_secret"] == (tmp_path / "ao-client-secret").read_text()
    assert "fixture" not in app_ctx.console.stdout
    assert {m["mapped_group_id"] for m in config["group_mapping_entries"]} == set(kc.GROUPS)
    assert not config["allow_all_authenticated"]


@pytest.mark.parametrize("flag", ["--app", "--map"])
def test_require_full_privileged_flags(flag):
    with pytest.raises(UsageError, match="Spell out"):
        _parse(["enable", "keycloak", "--oidc", "aap", flag], {})


def test_create_ao_only_uses_registered_redirect_and_verified_tls(lab, monkeypatch):
    redirect = "https://ao.test/custom"
    (lab.paths.addon_dir("keycloak") / "ao-redirect-uri").write_text(redirect)
    monkeypatch.setattr(kc, "_password", lambda *args: "fixture")
    writes = []

    def request(self, method, url, *, body=None, headers=None):
        if url.endswith("/aap-lab"):
            return Response(200, {"public_key": "fixture"})
        assert url.startswith("https://ao.test/api/v1/")
        if url.endswith("/auth/login"):
            return Response(200, {"access_token": "fixture"})
        assert url.endswith("/identity_providers")
        if method == "GET":
            return Response(200, {"resources": []})
        assert method == "POST"
        writes.append(body["configuration"])
        return Response(201, {})

    monkeypatch.setattr(Http, "call", request)
    assert enable(lab, "ao", "--apply") == 0
    assert len(writes) == 1
    assert writes[0]["redirect_uri"] == redirect
    assert writes[0]["disable_tls_verify"] is False
    assert writes[0]["client_id"] == "aap-demo-ao"
    assert (
        writes[0]["client_secret"]
        == (lab.paths.addon_dir("keycloak") / "ao-client-secret").read_text()
    )


@pytest.mark.parametrize("body", [{}, [], {"results": None}, {"results": [{}]}, {"unexpected": []}])
def test_invalid_gateway_list_stops_before_create(lab, monkeypatch, body):
    monkeypatch.setattr(kc, "_password", lambda *args: "fixture")

    def read(self, method, url, **kwargs):
        assert method == "GET"
        if url.endswith("/aap-lab"):
            return Response(200, {"public_key": "fixture"})
        return Response(200, body)

    monkeypatch.setattr(Http, "call", read)
    with pytest.raises(AddonError, match="Invalid Gateway list response for authenticators"):
        enable(lab, "aap", "--apply")


ECHOED_VALUE = "private-value"


def test_checked_bounds_validation_detail_and_redacts_request_data():
    body = {
        "redirect_uri": ["Invalid URL"],
        "detail": [
            {"input": {"KEY": ECHOED_VALUE}, "client_secret": ECHOED_VALUE},
            {"SECRET": ECHOED_VALUE, "password": ECHOED_VALUE},
        ],
        "more": "x" * 400,
    }
    with pytest.raises(AddonError) as exc:
        kc.checked(Response(400, body), "Saving provider")
    prefix = "Saving provider failed (HTTP 400). "
    message = str(exc.value)
    assert message.startswith(prefix)
    assert "redirect_uri" in message and "Invalid URL" in message
    assert ECHOED_VALUE not in message
    assert len(message) == len(prefix) + 200


@pytest.mark.parametrize(
    "body",
    [
        {"raw": f"password={ECHOED_VALUE}"},
        {"message": f"Bearer {ECHOED_VALUE}"},
        {"access_token": ECHOED_VALUE},
        {"message": f"invalid client_secret value '{ECHOED_VALUE}'"},
        {"errors": [f'Invalid password "{ECHOED_VALUE}"']},
        {"detail": f"invalid access_token value '{ECHOED_VALUE}'"},
    ],
)
def test_checked_does_not_print_echoed_credentials(body):
    with pytest.raises(AddonError, match="HTTP 401") as exc:
        kc.checked(Response(401, body), "Keycloak login")
    assert ECHOED_VALUE not in str(exc.value)


def test_http_only_marks_json_bodies_as_json():
    opener = MagicMock()
    opener.return_value.__enter__.return_value.read.return_value = b"{}"
    http = Http(None, opener=opener)
    for body, expected in [(b"field=value", None), ({"field": "value"}, "application/json")]:
        http.call("POST", "https://kc.test/token", body=body)
        assert opener.call_args.args[0].get_header("Content-type") == expected


@pytest.mark.parametrize("target", ["ao", "aap"])
def test_pagination_limit_stops_before_creating_duplicates(lab, monkeypatch, target):
    monkeypatch.setattr(kc, "MAX_PAGES", 2)
    monkeypatch.setattr(kc, "_password", lambda *args: "fixture")
    pages = []

    def request(self, method, url, **kwargs):
        if url.endswith("/aap-lab"):
            return Response(200, {"public_key": "fixture"})
        if url.endswith("/auth/login"):
            return Response(200, {"access_token": "fixture"})
        assert method == "GET"
        pages.append(url)
        if target == "ao":
            return Response(200, {"resources": [], "next": str(len(pages))})
        return Response(200, {"results": [], "next": f"?page={len(pages) + 1}"})

    monkeypatch.setattr(Http, "call", request)
    with pytest.raises(AddonError, match="more than 2 pages"):
        enable(lab, target, "--apply")
    assert len(set(pages)) == 2


@pytest.mark.parametrize("target", ["all", "aap", "ao"])
def test_crc_preview_and_apply_are_scoped(lab, monkeypatch, target):
    host = "keycloak.apps.127.0.0.1.nip.io"
    routes = {"keycloak": host, "aap": "gateway.test", "": "ao.test"}
    monkeypatch.setattr(keycloak, "_route", lambda ctx, name, ns: routes[name])
    lab.runner.ok("kubectl config view", "https://localhost:6443")
    lab.runner.ok("kubectl annotate namespace")
    ca = (Path(__file__).resolve().parents[1] / "fixtures/certs/new-ca.crt").read_text()
    monkeypatch.setattr(kc.keycloak_crc, "router_ca", lambda ctx: ca)
    monkeypatch.setattr(Http, "call", lambda *a: Response(200, {"public_key": "fixture"}))
    actions = []
    for module, names in [
        (kc.keycloak_crc, ["dns", "ao_trust", "verify"]),
        (kc, ["_trust_gateway", "_aap", "_ao"]),
    ]:
        for name in names:
            monkeypatch.setattr(
                module, name, lambda *a, _name=name, **kw: actions.append((_name, kw))
            )
    assert enable(lab, target) == 0
    assert not actions and not lab.runner.called("kubectl annotate")
    assert "CRC ingress CA" in lab.console.stdout
    assert enable(lab, target, "--apply") == 0
    assert lab.runner.called("kubectl annotate")
    assert actions[0] == ("dns", {})
    for name in ("_trust_gateway", "_aap"):
        assert ((name, {}) in actions) == (target != "ao")
    for name in ("ao_trust", "_ao"):
        assert ((name, {}) in actions) == (target != "aap")
    assert (("verify", {"ao": True}) in actions) == (target != "aap")
    assert (("verify", {"ao": False}) in actions) == (target != "ao")


def test_gateway_retries_only_transient_reads(lab, monkeypatch):
    calls = []
    monkeypatch.setattr(kc, "_password", lambda *args: "fixture")
    wait = kc.wait_for
    monkeypatch.setattr(kc, "wait_for", lambda *a, **kw: wait(*a, **kw, sleep=lambda _: None))

    def request(self, method, url, **kwargs):
        if url.endswith("/aap-lab"):
            return Response(200, {"public_key": "fixture"})
        calls.append(method)
        if len(calls) == 2:
            return Response(200, {"results": []})
        return Response(503, {})

    monkeypatch.setattr(Http, "call", request)
    with pytest.raises(AddonError, match="Saving authenticators failed"):
        enable(lab, "aap", "--apply")
    assert calls == ["GET", "GET", "POST"]
