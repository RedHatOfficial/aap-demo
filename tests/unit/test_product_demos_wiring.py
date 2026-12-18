from __future__ import annotations

import json
import traceback
from urllib.parse import parse_qs, urlsplit

import pytest
from keyring.errors import KeyringError

from aap_demo.addons import product_demos_base as base
from aap_demo.addons import product_demos_domains as domains
from aap_demo.addons import product_demos_wiring as wiring
from aap_demo.addons.ao.api import Http, Response
from aap_demo.addons.product_demos_api import ProductDemosClient
from aap_demo.addons.product_demos_wiring import (
    _update_aap,
    _update_galaxy,
    _update_openshift,
    update_apd_credentials,
    wire_credentials,
)
from aap_demo.core.errors import AddonError

SENTINEL = "private-test-value"
AAP = "AAP Credential"
OPENSHIFT = "OpenShift Credential"
CERTIFIED = "Automation Hub Certified Content"
VALIDATED = "Automation Hub Validated Content"
INGRESS = "kubectl get ingresses.config/cluster -o jsonpath={.spec.domain} --request-timeout=5s"
CONTEXT_TOKEN = "kubectl config view --minify --raw -o jsonpath={.users[0].user.token}"
SERVICE_ACCOUNT = "kubectl get serviceaccount apd-openshift-demo -n demo-ns --ignore-not-found"
BINDING = "kubectl get clusterrolebinding apd-openshift-demo-admin --ignore-not-found -o json"
CREATE_ACCOUNT = (
    "kubectl create serviceaccount apd-openshift-demo -n demo-ns -o jsonpath={.metadata.uid}"
)
CREATE_BINDING = (
    "kubectl create clusterrolebinding apd-openshift-demo-admin --clusterrole=cluster-admin "
    "--serviceaccount=demo-ns:apd-openshift-demo -o jsonpath={.metadata.uid}"
)
CREATE_TOKEN = "kubectl create token apd-openshift-demo -n demo-ns --duration=8h"


class WiringHttp(Http):
    def __init__(self):
        super().__init__(context=None)
        self.resources = {
            "/organizations/": [{"id": 2, "name": domains.APD_ORGANIZATION}],
            "/credential_types/": [
                {"id": 10, "name": "Red Hat Ansible Automation Platform"},
                {"id": 11, "name": "OpenShift or Kubernetes API Bearer Token"},
            ],
        }
        self.writes = []
        self.failed = set()

    def add(self, credential, identifier, **fields):
        self.resources.setdefault("/credentials/", []).append(
            {"id": identifier, "name": credential, "organization": 2, **fields}
        )

    def call(self, method, url, *, body=None, headers=None):
        parsed = urlsplit(url)
        path = parsed.path.removeprefix("/api/controller/v2")
        if method == "GET":
            name = parse_qs(parsed.query).get("name", [None])[0]
            items = self.resources.get(path, [])
            return Response(200, {"results": [item for item in items if item["name"] == name]})
        self.writes.append((method, path, body))
        if path in self.failed:
            return Response(400, {"detail": SENTINEL})
        if path == "/api/gateway/v1/tokens/":
            return Response(201, {"id": 56, "token": SENTINEL})
        if method == "DELETE":
            return Response(204, {})
        if method == "POST":
            identifier = 100 + len(self.resources.get(path, []))
            resource = {"id": identifier, **body}
            self.resources.setdefault(path, []).append(resource)
            return Response(201, resource)
        assert method == "PATCH"
        parts = path.strip("/").split("/")
        collection = f"/{parts[0]}/"
        resource = next(item for item in self.resources[collection] if item["id"] == int(parts[1]))
        resource.update(body)
        return Response(200, resource)


@pytest.fixture
def apd():
    http = WiringHttp()
    return http, ProductDemosClient(http, "aap.example.test", "admin", SENTINEL)


def test_microshift_callback_uses_the_verified_service_address(app_ctx, apd, monkeypatch):
    http, client = apd
    http.add(AAP, 9)
    http.resources["/instance_groups/"] = [{"id": 3, "name": "default"}]
    app_ctx.runner.fail(INGRESS)
    monkeypatch.setattr(base, "gateway_route", lambda *args, **kwargs: (client.route, "10.43.5.4"))

    _update_aap(app_ctx, client, 2)

    assert http.writes[0][:2] == ("PATCH", "/instance_groups/3/")
    assert json.loads(http.writes[0][2]["pod_spec_override"]) == {
        "spec": {"hostAliases": [{"hostnames": [client.route], "ip": "10.43.5.4"}]}
    }
    assert http.writes[-1][2]["inputs"]["host"] == f"http://{client.route}"


def test_microshift_callback_rejects_a_changed_route_before_minting(app_ctx, apd, monkeypatch):
    http, client = apd
    http.add(AAP, 9)
    app_ctx.runner.fail(INGRESS)
    monkeypatch.setattr(
        base, "gateway_route", lambda *args, **kwargs: ("different.test", "10.0.0.1")
    )

    with pytest.raises(AddonError, match="verified gateway"):
        _update_aap(app_ctx, client, 2)

    assert not http.writes


@pytest.mark.parametrize(("timeout", "expected_timeout"), [(None, "10"), (" ", "10"), ("35", "35")])
def test_aap_uses_verified_job_hostname_and_preserves_request_timeout(
    app_ctx, apd, timeout, expected_timeout
):
    http, client = apd
    http.add(AAP, 7, organization=1)
    http.add(AAP + " copy", 8)
    http.add(
        AAP,
        9,
        organization=None,
        summary_fields={"organization": {"id": 2}},
        inputs={"request_timeout": timeout} if timeout is not None else {},
    )
    app_ctx.runner.ok(INGRESS, "apps.example.test")
    app_ctx.env["OPENSHIFT_BEARER_TOKEN"] = SENTINEL

    _update_aap(app_ctx, client, 2)

    assert http.writes == [
        (
            "POST",
            "/api/gateway/v1/tokens/",
            {"description": "APD AAP callback (aap-demo)", "scope": "write"},
        ),
        (
            "PATCH",
            "/credentials/9/",
            {
                "inputs": {
                    "host": "https://aap.example.test",
                    "oauth_token": SENTINEL,
                    "verify_ssl": False,
                    "request_timeout": expected_timeout,
                }
            },
        ),
    ]
    assert app_ctx.runner.commands == [INGRESS]


def test_callback_preserves_masked_token_on_reenable(app_ctx, apd):
    http, client = apd
    http.add(AAP, 9, inputs={"oauth_token": "$encrypted$", "request_timeout": "35"})
    app_ctx.runner.ok(INGRESS, "apps.example.test")

    _update_aap(app_ctx, client, 2)

    assert len(http.writes) == 1
    method, path, body = http.writes[0]
    assert (method, path) == ("PATCH", "/credentials/9/")
    assert body["inputs"]["oauth_token"] == "$encrypted$"
    assert body["inputs"]["request_timeout"] == "35"


def test_missing_apd_credentials_are_created_once_in_the_apd_organization(app_ctx, apd):
    http, client = apd
    http.add(AAP, 7, organization=1)
    http.add(OPENSHIFT, 8, organization=1)
    app_ctx.env.update(OPENSHIFT_BEARER_TOKEN=SENTINEL, OPENSHIFT_API_HOST="https://api.test")
    app_ctx.runner.ok(INGRESS, "apps.example.test")

    update_apd_credentials(app_ctx, client)
    update_apd_credentials(app_ctx, client)

    creates = [
        body for method, path, body in http.writes if method == "POST" and path == "/credentials/"
    ]
    assert creates == [
        {
            "name": AAP,
            "organization": 2,
            "credential_type": 10,
            "inputs": {
                "host": "https://aap.example.test",
                "oauth_token": SENTINEL,
                "verify_ssl": False,
                "request_timeout": "10",
            },
        },
        {
            "name": OPENSHIFT,
            "organization": 2,
            "credential_type": 11,
            "inputs": {"host": "https://api.test", "bearer_token": SENTINEL, "verify_ssl": False},
        },
    ]
    assert sum(path == "/api/gateway/v1/tokens/" for _, path, _ in http.writes) == 1
    assert sum(method == "POST" and path == "/credentials/" for method, path, _ in http.writes) == 2


@pytest.mark.parametrize("source", ["environment", "context", "generated", "existing_account"])
def test_openshift_token_precedence_and_in_memory_payload(app_ctx, apd, source):
    http, client = apd
    http.add(OPENSHIFT, 7, organization=1)
    http.add(OPENSHIFT, 8)
    app_ctx.config.set("core.namespace", "demo-ns")
    if source == "environment":
        app_ctx.env.update(OPENSHIFT_BEARER_TOKEN=SENTINEL, OPENSHIFT_API_HOST="https://api.test")
        commands = []
    elif source == "context":
        app_ctx.runner.ok(CONTEXT_TOKEN, SENTINEL + "\n")
        commands = [CONTEXT_TOKEN]
    else:
        app_ctx.runner.ok(CONTEXT_TOKEN)
        app_ctx.runner.ok(CREATE_TOKEN, SENTINEL + "\n")
        if source == "generated":
            app_ctx.runner.ok(SERVICE_ACCOUNT).ok(CREATE_ACCOUNT, "sa-id")
            app_ctx.runner.ok(BINDING).ok(CREATE_BINDING, "binding-id")
            commands = [CONTEXT_TOKEN, SERVICE_ACCOUNT, CREATE_ACCOUNT, BINDING, CREATE_BINDING]
        else:
            app_ctx.runner.ok(SERVICE_ACCOUNT, "serviceaccount/apd-openshift-demo")
            app_ctx.runner.ok(
                BINDING,
                json.dumps(
                    {
                        "roleRef": {
                            "apiGroup": "rbac.authorization.k8s.io",
                            "kind": "ClusterRole",
                            "name": "cluster-admin",
                        },
                        "subjects": [
                            {
                                "kind": "ServiceAccount",
                                "namespace": "demo-ns",
                                "name": "apd-openshift-demo",
                            }
                        ],
                    }
                ),
            )
            commands = [CONTEXT_TOKEN, SERVICE_ACCOUNT, BINDING]
        commands.append(CREATE_TOKEN)

    _update_openshift(app_ctx, client, 2)

    assert app_ctx.runner.commands == commands
    for kind in ("serviceaccount", "clusterrolebinding"):
        assert wiring._ownership(app_ctx, kind).exists() == (source == "generated")
    assert http.writes == [
        (
            "PATCH",
            "/credentials/8/",
            {
                "inputs": {
                    "host": (
                        "https://api.test"
                        if source == "environment"
                        else domains.DOMAINS["openshift"].openshift_api_host
                    ),
                    "bearer_token": SENTINEL,
                    "verify_ssl": False,
                }
            },
        )
    ]
    for invocation in app_ctx.runner.calls:
        assert SENTINEL not in repr(invocation)
        assert invocation.input is invocation.stdin_path is invocation.stdout_path is None
    assert SENTINEL not in app_ctx.console.stdout + app_ctx.console.stderr


@pytest.mark.parametrize("stage", [BINDING, CREATE_TOKEN])
def test_openshift_failures_omit_kubectl_output(app_ctx, apd, stage):
    http, client = apd
    http.add(OPENSHIFT, 8)
    app_ctx.config.set("core.namespace", "demo-ns")
    app_ctx.runner.fail(CONTEXT_TOKEN, stderr=SENTINEL)
    app_ctx.runner.ok(SERVICE_ACCOUNT, "serviceaccount/apd-openshift-demo")
    if stage == BINDING:
        app_ctx.runner.ok(BINDING, json.dumps({"detail": SENTINEL}))
    else:
        app_ctx.runner.ok(BINDING).ok(CREATE_BINDING, "binding-id")
        app_ctx.runner.fail(CREATE_TOKEN, stderr=SENTINEL)

    with pytest.raises(AddonError) as error:
        _update_openshift(app_ctx, client, 2)

    assert SENTINEL not in "".join(
        traceback.format_exception(type(error.value), error.value, error.value.__traceback__)
    )
    assert not http.writes
    assert app_ctx.runner.called(CREATE_TOKEN) == (stage == CREATE_TOKEN)


@pytest.mark.parametrize("use_file", [True, False])
def test_galaxy_updates_both_credentials_and_preserves_existing_inputs(
    app_ctx, apd, tmp_path, use_file
):
    http, client = apd
    http.add(
        CERTIFIED, 8, inputs={"url": "https://galaxy.example.test", "auth_url": "https://auth.test"}
    )
    http.add(VALIDATED, 9)
    app_ctx.secrets.set("galaxy-token", "unused-keyring-value" if use_file else SENTINEL)
    if use_file:
        token_file = tmp_path / "galaxy"
        token_file.write_text(f" \n{SENTINEL}\t\n", encoding="utf-8")
        app_ctx.env["GALAXY_TOKEN_FILE"] = str(token_file)

    _update_galaxy(app_ctx, client, 2)

    assert http.writes == [
        (
            "PATCH",
            "/credentials/8/",
            {
                "inputs": {
                    "url": "https://galaxy.example.test",
                    "auth_url": "https://auth.test",
                    "token": SENTINEL,
                }
            },
        ),
        ("PATCH", "/credentials/9/", {"inputs": {"token": SENTINEL}}),
    ]
    assert not app_ctx.runner.calls
    assert not app_ctx.paths.state_dir.exists()


@pytest.mark.parametrize(
    "source", ["unavailable", "empty", "read_error", "probe_error", "missing_file", "blank_file"]
)
def test_galaxy_optional_lookup_uses_redacted_warnings(app_ctx, apd, monkeypatch, tmp_path, source):
    http, client = apd
    http.add(CERTIFIED, 8)
    monkeypatch.setattr(wiring, "_update_aap", lambda *_args: None)
    monkeypatch.setattr(wiring, "_update_openshift", lambda *_args: None)

    def keyring_error(*args):
        raise KeyringError(SENTINEL)

    if source == "unavailable":
        monkeypatch.setattr(app_ctx.secrets, "available", lambda: False)
    elif source == "read_error":
        monkeypatch.setattr(app_ctx.secrets, "get", keyring_error)
    elif source == "probe_error":
        monkeypatch.setattr(app_ctx.secrets, "available", keyring_error)
    elif source.endswith("_file"):
        token_file = tmp_path / SENTINEL
        if source == "blank_file":
            token_file.write_text(" \n", encoding="utf-8")
        app_ctx.env["GALAXY_TOKEN_FILE"] = str(token_file)
        app_ctx.secrets.set("galaxy-token", SENTINEL)

    wire_credentials(app_ctx, client)

    assert not http.writes
    assert ("Galaxy credentials were not updated" in app_ctx.console.stderr) == (
        source not in ("empty", "unavailable")
    )
    assert SENTINEL not in app_ctx.console.stdout + app_ctx.console.stderr


def test_standalone_base_records_success_before_best_effort_wiring(app_ctx, apd, monkeypatch):
    http, client = apd
    monkeypatch.setattr(wiring, "_update_openshift", lambda *_args: None)
    http.add(AAP, 7)
    http.add(CERTIFIED, 8)
    http.add(VALIDATED, 9)
    http.failed.update({"/credentials/7/", "/credentials/8/"})
    app_ctx.runner.ok(INGRESS, "apps.example.test")
    app_ctx.secrets.set("galaxy-token", SENTINEL)
    monkeypatch.setattr(base, "ensure_base", lambda _ctx: client)
    call = http.call

    def after_save(method, url, **kwargs):
        assert app_ctx.config.get("addons.enabled") == [base.BASE_NAME]
        assert app_ctx.paths.config_file.exists()
        return call(method, url, **kwargs)

    monkeypatch.setattr(http, "call", after_save)

    assert base.ProductDemosBaseAddon().enable(app_ctx, object()) == 0
    assert ("PATCH", "/credentials/9/", {"inputs": {"token": SENTINEL}}) in http.writes
    assert "AAP credentials were not updated" in app_ctx.console.stderr
    assert "Galaxy credentials were not updated" in app_ctx.console.stderr
    assert "Run aap-demo enable again to retry wiring" in app_ctx.console.stderr
    assert SENTINEL not in app_ctx.console.stdout + app_ctx.console.stderr


@pytest.mark.parametrize("status", [400, 403, 408, 503, None])
def test_revoke_only_new_callback_token_after_definitive_rejection(
    app_ctx, apd, monkeypatch, status
):
    http, client = apd
    monkeypatch.setattr(wiring, "_update_openshift", lambda *_args: None)
    http.add(AAP, 7)
    app_ctx.runner.ok(INGRESS, "apps.example.test")
    call = http.call

    def reject(method, url, **kwargs):
        if method == "PATCH":
            if status is None:
                raise OSError(SENTINEL)
            return Response(status, {"detail": SENTINEL})
        return call(method, url, **kwargs)

    monkeypatch.setattr(http, "call", reject)
    wire_credentials(app_ctx, client)
    assert [path for method, path, _ in http.writes if method == "DELETE"] == (
        ["/api/gateway/v1/tokens/56/"] if status in (400, 403) else []
    )
    assert "AAP credentials were not updated" in app_ctx.console.stderr
    assert SENTINEL not in app_ctx.console.stdout + app_ctx.console.stderr


def test_invalid_callback_target_cannot_mint_a_token(app_ctx, apd, monkeypatch):
    http, client = apd
    monkeypatch.setattr(wiring, "_update_openshift", lambda *_args: None)
    http.add(AAP, None)
    app_ctx.runner.ok(INGRESS, "apps.example.test")
    wire_credentials(app_ctx, client)
    assert "AAP credentials were not updated" in app_ctx.console.stderr
    assert not http.writes


@pytest.mark.parametrize("issued", [{"id": True}, {}, {"id": -1}, {"id": "unverified"}])
def test_rejection_without_valid_new_token_id_never_revokes(app_ctx, apd, monkeypatch, issued):
    http, client = apd
    monkeypatch.setattr(wiring, "_update_openshift", lambda *_args: None)
    http.add(AAP, 7)
    app_ctx.runner.ok(INGRESS, "apps.example.test")
    http.failed.add("/credentials/7/")
    call = http.call

    def issue(method, url, **kwargs):
        if method == "POST":
            return Response(201, {"token": SENTINEL, **issued})
        return call(method, url, **kwargs)

    monkeypatch.setattr(http, "call", issue)
    wire_credentials(app_ctx, client)
    assert [method for method, path, body in http.writes] == ["PATCH"]
