from __future__ import annotations

import argparse
import json
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from aap_demo.addons import product_demos_base as base
from aap_demo.addons import product_demos_wiring as wiring
from aap_demo.addons.ao.api import Response
from aap_demo.addons.product_demos_api import RequestRejected
from aap_demo.core.errors import AddonError

ADMIN_SENTINEL = "private-admin-password"


class FakeProductDemosClient:
    route = "aap.example.test"
    username = "admin"
    password = ADMIN_SENTINEL

    def __init__(self):
        self.calls = []
        self.bootstrap_project_id = None
        self.resources = {
            "/organizations/": [{"id": 2, "name": "Default"}],
            "/instance_groups/": [{"id": 7, "name": "default"}],
        }
        self.licensed = True
        self.ready_after = 0
        self.update_start_fails = False
        self.project_status = ["running"]
        self.project_update_fields = {"current_update": 98}
        self.update_status = "successful"
        self.job_status = ["running", "successful"]

    @property
    def writes(self):
        return [call for call in self.calls if call[1] != "GET"]

    def add(self, path, **resource):
        self.resources.setdefault(path, []).append(resource)

    def list_all(self, api, path):
        self.calls.append((api, "GET", path, None))
        parsed = urlsplit(path)
        params = parse_qs(parsed.query)
        assert parsed.path != "/project_updates/", "unexpected traversal of project update history"
        if parsed.path == "/organizations/" and self.ready_after:
            self.ready_after -= 1
            raise AddonError("AAP API request failed")
        return [
            item.copy()
            for item in self.resources.get(parsed.path, [])
            if "name" not in params or item["name"] in params["name"]
        ]

    def find(self, api, path, **match):
        return next(
            (
                item
                for item in self.list_all(api, path)
                if all(str(item.get(key)) == value for key, value in match.items())
            ),
            None,
        )

    def attach_credential(self, template_id, credential_id):
        path = f"/job_templates/{template_id}/credentials/"
        if not any(item.get("id") == credential_id for item in self.list_all("controller", path)):
            self.call("controller", "POST", path, {"id": credential_id})
            self.resources.setdefault(path, []).append({"id": credential_id})

    def call(self, api, method, path, body=None):
        self.calls.append((api, method, path, body))
        parts = path.strip("/").split("/")
        collection = f"/{parts[0]}/"
        if path == "/config/":
            result = {"license_info": {"valid_key": self.licensed, "license_type": "trial"}}
        elif path == "/tokens/":
            result = {"token": "private-installer-token"}
        elif path.endswith("/update/"):
            if self.update_start_fails:
                raise AddonError("AAP API request failed (HTTP 400)")
            result = {"id": 98}
        elif collection == "/project_updates/":
            result = {"id": 98, "status": self.update_status, "job_explanation": self.password}
        elif method == "GET" and collection == "/projects/":
            result = {
                "id": int(parts[1]),
                "status": self.project_status.pop(0),
                **self.project_update_fields,
            }
        elif path.endswith("/credentials/") and len(parts) == 3:
            result = {}
        elif path.endswith("/launch/"):
            result = {"id": 99}
        elif path == "/jobs/99/":
            result = {"status": self.job_status.pop(0), "job_explanation": self.password}
        elif method == "POST":
            result = {"id": len(self.calls) + 100, **body}
            self.add(collection, **result)
        elif method == "PATCH":
            result = next(
                item for item in self.resources[collection] if item["id"] == int(parts[1])
            )
            result.update(body)
        elif method == "DELETE":
            self.resources[collection] = [
                item for item in self.resources[collection] if item["id"] != int(parts[1])
            ]
            result = {}
        else:
            raise AssertionError(f"Unexpected request {method} {path}")
        return Response(200, result)


@pytest.fixture
def fake_apd_api(monkeypatch):
    client = FakeProductDemosClient()
    monkeypatch.setattr(base, "client_for_context", lambda _ctx: client)
    return client


@pytest.fixture
def base_context(app_ctx, fake_runner, monkeypatch):
    app_ctx.config.set("core.namespace", "demo-ns")
    fake_runner.ok(
        "kubectl get ingresses.config/cluster -o jsonpath={.spec.domain} --request-timeout=5s",
        "apps.example.test",
    )
    fake_runner.ok(
        "kubectl get pods -n demo-ns -l app.kubernetes.io/name=aap-controller-task",
        "aap-controller-task-1",
    )
    fake_runner.ok("kubectl exec -i -n demo-ns aap-controller-task-1 -- awx-manage shell -c")
    monkeypatch.setattr(base.time, "sleep", lambda _delay: None)
    return app_ctx


def test_base_creates_resources_syncs_overlays_launches_and_waits(base_context, fake_apd_api):
    api = fake_apd_api
    assert base.ensure_base(base_context) is api
    assert not any("Ansible+Product+Demos+%28APD%29" in call[2] for call in api.calls)
    assert not base_context.config.get("addons.enabled")

    cred_type = api.resources["/credential_types/"][0]
    fields = cred_type["inputs"]["fields"]
    assert cred_type["name"] == "APD Installer Credentials"
    assert [field["id"] for field in fields if field.get("secret")] == ["aap_password", "aap_token"]
    assert cred_type["injectors"]["env"]["AAP_HOSTNAME"] == "{{ aap_hostname }}"

    cred = api.resources["/credentials/"][0]
    assert cred["name"] == "APD Installer - AAP Admin"
    assert cred["organization"] == 2
    assert cred["inputs"] == {
        "aap_hostname": "https://aap.example.test",
        "aap_username": "admin",
        "aap_password": api.password,
        "aap_token": "private-installer-token",
    }
    assert (
        "gateway",
        "POST",
        "/tokens/",
        {"description": "APD installer (aap-demo)", "scope": "write"},
    ) in api.writes

    project = api.resources["/projects/"][0]
    assert project["name"] == "APD Bootstrap Project"
    assert project["scm_url"] == "https://github.com/ansible/product-demos"
    assert project["scm_branch"] == "main"
    assert project["scm_clean"] is True
    assert project["scm_update_on_launch"] is False
    assert ("controller", "POST", f"/projects/{project['id']}/update/", None) in api.writes

    ee = api.resources["/execution_environments/"][0]
    assert ee["name"] == "Product Demos EE"
    assert ee["image"] == "quay.io/ansible-product-demos/apd-ee-27:latest"
    assert ee["pull"] == "missing"
    template = api.resources["/job_templates/"][0]
    assert template["name"] == "APD | Install Base Resources"
    assert template["execution_environment"] == ee["id"]
    assert template["project"] == project["id"]
    assert template["playbook"] == "install-apd-aap-demo.yml"
    assert json.loads(template["extra_vars"])["_aap_version"] == "2.7"
    template_path = f"/job_templates/{template['id']}/"
    assert ("controller", "POST", template_path + "credentials/", {"id": cred["id"]}) in api.writes
    assert (
        "controller",
        "POST",
        template_path + "launch/",
        {
            "extra_vars": {
                "_aap_version": "2.7",
                "apd_ee_image": ee["image"],
                "aap_validate_certs": False,
            }
        },
    ) in api.writes
    assert api.calls.count(("controller", "GET", "/jobs/99/", None)) == 2

    overlays = [c for c in base_context.runner.calls if c.argv[:2] == ("kubectl", "exec")]
    assert len(overlays) == 2
    payload = json.loads(overlays[0].input)
    assert payload["project"] == project["id"]
    assert "pinned for aap-demo" in payload["playbooks"]["install-apd-aap-demo.yml"]
    assert "when: _aap_version is not defined" in payload["playbooks"]["install-apd.yml"]
    assert payload["register"] == ["install-apd-aap-demo.yml"]
    assert overlays[0].argv[7:10] == ("awx-manage", "shell", "-c")
    assert api.password not in str(base_context.runner.calls)
    assert "private-installer-token" not in base_context.console.stdout


def test_installer_preserves_masked_token_on_reenable(base_context, fake_apd_api):
    api = fake_apd_api
    api.add(
        "/credentials/",
        name="APD Installer - AAP Admin",
        id=88,
        organization=2,
        inputs={"aap_token": "$encrypted$"},
    )
    base._installer_credential(base_context, api, 2, "https://aap.example.test")

    assert not any(service == "gateway" for service, *_ in api.writes)
    patch = next(body for _, method, path, body in api.writes if path == "/credentials/88/")
    assert patch["inputs"]["aap_token"] == "$encrypted$"


def test_installer_reuses_existing_token_on_reenable(base_context, fake_apd_api):
    api = fake_apd_api

    base._installer_credential(base_context, api, 2, "https://aap.example.test")
    base._installer_credential(base_context, api, 2, "https://aap.example.test")

    assert [call for call in api.writes if call[0:3] == ("gateway", "POST", "/tokens/")] == [
        (
            "gateway",
            "POST",
            "/tokens/",
            {"description": "APD installer (aap-demo)", "scope": "write"},
        )
    ]


@pytest.mark.parametrize("failure", ["rejected", "timeout"])
def test_installer_token_cleanup_only_after_definitive_rejection(
    base_context, fake_apd_api, monkeypatch, failure
):
    api = fake_apd_api
    api.add("/tokens/", id=44, description="APD installer (aap-demo)")
    call = api.call

    def request(api_name, method, path, body=None):
        if api_name == "gateway" and method == "POST" and path == "/tokens/":
            return Response(201, {"id": 77, "token": "new-installer-token"})
        if api_name == "controller" and method == "POST" and path == "/credentials/":
            if failure == "rejected":
                raise RequestRejected("credential write rejected")
            raise AddonError("credential write timed out")
        return call(api_name, method, path, body)

    monkeypatch.setattr(api, "call", request)

    with pytest.raises(AddonError):
        base._installer_credential(base_context, api, 2, "https://aap.example.test")

    assert [path for api_name, method, path, _ in api.writes if method == "DELETE"] == (
        ["/tokens/77/"] if failure == "rejected" else []
    )
    assert {item["id"] for item in api.resources["/tokens/"]} == {44}


def test_base_adopts_legacy_project_and_cleans_duplicates_only_in_default_org(
    base_context, fake_apd_api
):
    api = fake_apd_api
    api.add(
        "/projects/",
        name="Ansible Product Demos",
        id=17,
        summary_fields={"organization": {"id": 2}},
    )
    api.add("/projects/", name="APD Bootstrap Project", id=18, organization=3)
    api.add("/projects/", name="Ansible Product Demos", id=19, organization=2)
    api.add("/projects/", name="Ansible Product Demos", id=20, organization=3)
    api.add("/job_templates/", name="APD | Install Domain Demo", id=21, organization=2)
    api.add("/job_templates/", name="APD | Install Domain Demo", id=22, organization=3)
    api.add("/job_templates/", name="APD | Install Base Resources", id=23, organization=2)
    api.add("/job_templates/", name="APD | Install Base Resources", id=24, organization=2)
    api.add("/job_templates/", name="APD | Install Base Resources", id=25, organization=3)

    base.ensure_base(base_context)

    mutations = {(method, path) for _, method, path, _ in api.writes}
    assert ("PATCH", "/projects/17/") in mutations
    assert ("POST", "/projects/") not in mutations
    assert {path for method, path in mutations if method == "DELETE"} == {
        "/projects/19/",
        "/job_templates/21/",
        "/job_templates/24/",
    }
    assert {
        path for method, path in mutations if method == "PATCH" and path.startswith("/projects/")
    } == {
        "/projects/17/",
    }


def register_microshift_gateway(runner, host):
    labels = {
        "app.kubernetes.io/component": "aap-gateway",
        "app.kubernetes.io/managed-by": "aap-operator",
    }
    deployment = {"kind": "Deployment", "name": "gateway", "uid": "deploy-uid", "controller": True}
    replica_set = {"kind": "ReplicaSet", "name": "gateway-rs", "uid": "rs-uid", "controller": True}
    platform = {"kind": "AnsibleAutomationPlatform", "name": "aap", "uid": "aap-uid"}
    ready_pod = {"name": "gateway-rs-pod", "uid": "pod-uid"}
    resources = {
        "aap": [{"metadata": {"name": "aap", "uid": "aap-uid"}}],
        "deploy": [
            {
                "metadata": {**deployment, "ownerReferences": [platform]},
                "spec": {"selector": {"matchLabels": labels}},
            }
        ],
        "rs": [{"metadata": {**replica_set, "ownerReferences": [deployment]}}],
        "pods": [
            {
                "metadata": {**ready_pod, "labels": labels, "ownerReferences": [replica_set]},
                "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]},
            }
        ],
        "svc": [
            {"metadata": {"name": "aap"}, "spec": {"clusterIP": "10.0.0.1", "selector": labels}},
            {
                "metadata": {"name": "aap-api"},
                "spec": {"clusterIP": "10.0.0.2", "selector": labels},
            },
        ],
        "route": [
            {"spec": {"host": "unrelated.example.test", "to": {"name": "aap"}}},
            {"spec": {"host": host, "to": {"name": "aap-api"}}},
        ],
    }
    for name, items in resources.items():
        runner.ok(f"kubectl get {name} -n demo-ns -o json", json.dumps({"items": items}))
    endpoints = {"subsets": [{"addresses": [{"targetRef": {"kind": "Pod", **ready_pod}}]}]}
    runner.ok("kubectl get endpoints aap-api -n demo-ns -o json", json.dumps(endpoints))
    endpoints["subsets"][0]["addresses"][0]["targetRef"]["uid"] = "unrelated-uid"
    runner.ok("kubectl get endpoints aap -n demo-ns -o json", json.dumps(endpoints))
    runner.ok("kubectl get svc aap -n demo-ns -o jsonpath={.spec.clusterIP}", "10.0.0.1")


def test_base_preserves_install_settings_and_microshift_job_networking(base_context, fake_apd_api):
    fake_apd_api.route = "aap.127.0.0.1.nip.io"
    base_context.env = {
        "PRODUCT_DEMOS_REPO": "https://example.test/product-demos",
        "PRODUCT_DEMOS_BRANCH": "custom-branch",
        "PRODUCT_DEMOS_EE": "example.test/apd-ee:custom",
        "PRODUCT_DEMOS_EE_NAME": "Custom Demos EE",
        "APD_BOOTSTRAP_PROJECT_NAME": "Custom Bootstrap",
        "APD_INSTALL_PLAYBOOK": "install-apd.yml",
        "APD_AAP_VERSION": "2.7.1",
    }
    register_microshift_gateway(base_context.runner, fake_apd_api.route)

    base.ensure_base(base_context)

    api = fake_apd_api
    override = json.loads(api.resources["/instance_groups/"][0]["pod_spec_override"])
    assert override["spec"]["hostAliases"] == [{"ip": "10.0.0.2", "hostnames": [api.route]}]
    assert api.resources["/credentials/"][0]["inputs"]["aap_hostname"] == f"http://{api.route}"
    project = api.resources["/projects/"][0]
    assert (project["name"], project["scm_url"], project["scm_branch"]) == (
        "Custom Bootstrap",
        "https://example.test/product-demos",
        "custom-branch",
    )
    ee = api.resources["/execution_environments/"][0]
    assert (ee["name"], ee["image"]) == ("Custom Demos EE", "example.test/apd-ee:custom")
    template = api.resources["/job_templates/"][0]
    assert template["playbook"] == "install-apd.yml"
    assert json.loads(template["extra_vars"])["_aap_version"] == "2.7.1"
    overlay = next(c for c in base_context.runner.calls if c.argv[:2] == ("kubectl", "exec"))
    payload = json.loads(overlay.input)
    assert set(payload["playbooks"]) == {"install-apd.yml"}
    assert not payload["register"]


def test_base_refuses_microshift_alias_when_verified_route_changed(base_context, fake_apd_api):
    fake_apd_api.route = "old.127.0.0.1.nip.io"
    register_microshift_gateway(base_context.runner, "new.127.0.0.1.nip.io")

    with pytest.raises(AddonError, match="verified gateway"):
        base.ensure_base(base_context)

    assert not fake_apd_api.writes


def test_base_subscription_is_checked_before_mutating_api_or_cluster(base_context, fake_apd_api):
    fake_apd_api.licensed = False

    with pytest.raises(AddonError, match="subscription") as exc:
        base.ensure_base(base_context)

    assert "Settings" in exc.value.hint
    assert not fake_apd_api.writes
    assert not base_context.runner.calls


def test_base_uses_configured_waits_and_reports_safe_sync_diagnostics(
    base_context, fake_apd_api, monkeypatch
):
    base_context.env = {
        "APD_API_WAIT_ATTEMPTS": "2",
        "APD_API_WAIT_DELAY": "0.5",
        "APD_PROJECT_SYNC_ATTEMPTS": "2",
        "APD_PROJECT_SYNC_DELAY": "1.25",
    }
    fake_apd_api.ready_after = 1
    fake_apd_api.update_status = "running"
    sleeps = []
    monkeypatch.setattr(base.time, "sleep", sleeps.append)

    with pytest.raises(AddonError, match="Project sync") as exc:
        base.ensure_base(base_context)

    assert sleeps == [0.5, 1.25]
    assert "running" in str(exc.value)
    assert "98" in exc.value.hint
    assert fake_apd_api.password not in str(exc.value) + exc.value.hint
    assert not base_context.runner.called("kubectl exec")


@pytest.mark.parametrize(
    "fields", [{"current_update": 98}, {"summary_fields": {"current_update": {"id": 98}}}]
)
def test_base_waits_for_project_update_already_in_progress(base_context, fake_apd_api, fields):
    fake_apd_api.update_start_fails = True
    fake_apd_api.project_update_fields = fields

    base.ensure_base(base_context)

    assert ("controller", "GET", "/project_updates/98/", None) in fake_apd_api.calls


def test_base_waits_on_project_when_active_update_id_is_unavailable(base_context, fake_apd_api):
    fake_apd_api.update_start_fails = True
    fake_apd_api.project_update_fields = {}
    fake_apd_api.project_status = ["running", "successful"]

    base.ensure_base(base_context)

    project = fake_apd_api.resources["/projects/"][0]
    assert fake_apd_api.calls.count(("controller", "GET", f"/projects/{project['id']}/", None)) == 2
    assert not any("/project_updates/" in call[2] for call in fake_apd_api.calls)


def test_base_failed_job_keeps_enable_unrecorded(base_context, fake_apd_api):
    fake_apd_api.job_status = ["failed"]

    with pytest.raises(AddonError, match="APD base install failed") as exc:
        base.ProductDemosBaseAddon().enable(base_context, argparse.Namespace())

    assert "/#/jobs/playbook/99/output" in exc.value.hint
    assert not any("Ansible+Product+Demos+%28APD%29" in call[2] for call in fake_apd_api.calls)
    assert fake_apd_api.password not in str(exc.value) + exc.value.hint
    assert not base_context.config.get("addons.enabled")


def test_base_enable_records_success_once_and_adopts_resources(base_context, fake_apd_api):
    addon = base.ProductDemosBaseAddon()
    assert (addon.name, addon.kind, addon.public, addon.needs_cluster) == (
        "product-demos-base",
        "native",
        False,
        True,
    )

    assert addon.enable(base_context, argparse.Namespace()) == 0
    fake_apd_api.job_status = ["successful"]
    assert addon.enable(base_context, argparse.Namespace()) == 0

    assert "five default domains" in base_context.console.stdout
    assert "Include satellite in PRODUCT_DEMOS_DOMAINS" in base_context.console.stdout
    assert base_context.config.get("addons.enabled") == ["product-demos-base"]
    assert base_context.paths.config_file.exists()
    for path in (
        "/credential_types/",
        "/credentials/",
        "/projects/",
        "/execution_environments/",
        "/job_templates/",
    ):
        assert len(fake_apd_api.resources[path]) == 1


@pytest.mark.parametrize(
    "dependent",
    [
        "product-demos",
        "product-demo-linux",
        "product-demo-windows",
        "product-demo-network",
        "product-demo-cloud",
        "product-demo-openshift",
        "product-demo-satellite",
    ],
)
def test_base_disable_refuses_while_dependent_is_enabled(base_context, fake_apd_api, dependent):
    addon = base.ProductDemosBaseAddon()
    base_context.config.set("addons.enabled", [addon.name, dependent])

    with pytest.raises(AddonError, match=dependent) as exc:
        addon.disable(base_context, argparse.Namespace())

    assert f"aap-demo disable {dependent}" in exc.value.hint
    assert base_context.config.get("addons.enabled") == [addon.name, dependent]
    assert not fake_apd_api.calls
    assert not base_context.runner.calls


def test_base_disable_prints_manual_cleanup_and_removes_only_base_state(
    base_context, fake_runner, fake_apd_api
):
    addon = base.ProductDemosBaseAddon()
    base_context.config.set("addons.enabled", ["monitoring", addon.name])
    base_context.env = {"PRODUCT_DEMOS_EE_NAME": "Custom Demos EE"}

    assert addon.disable(base_context, argparse.Namespace()) == 0

    assert base_context.config.get("addons.enabled") == ["monitoring"]
    assert "Ansible Product Demos (APD)" in base_context.console.stdout
    assert "Custom Demos EE" in base_context.console.stdout
    assert not fake_apd_api.calls
    assert not fake_runner.calls  # No ownership records, even though the base was enabled.


def test_revoke_retries_with_uid_preconditions(base_context, fake_runner):
    addon = base.ProductDemosBaseAddon()
    base_context.config.set("addons.enabled", [addon.name])
    wiring._remember(base_context, "serviceaccount", "original")
    get = "kubectl get serviceaccount apd-openshift-demo"
    delete = "kubectl delete --raw /api/v1/namespaces/demo-ns/serviceaccounts/apd-openshift-demo"
    fake_runner.fail(get)
    assert addon.disable(base_context, argparse.Namespace()) == 0
    assert "may remain valid" in base_context.console.stderr
    assert wiring._ownership(base_context, "serviceaccount").exists()
    from aap_demo.exec.runner import FakeRunner

    retry = FakeRunner()
    base_context.runner = retry
    meta = {"uid": "original", "resourceVersion": "17"}
    retry.ok(get, json.dumps({"metadata": meta})).ok(delete)
    assert addon.disable(base_context, argparse.Namespace()) == 0
    assert json.loads(retry.calls[-1].input)["preconditions"] == meta
    assert not wiring._ownership(base_context, "serviceaccount").exists()


@pytest.mark.parametrize(
    "uid,shared", [("replaced", False), ("original", True), ("original", False)]
)
def test_revoke_preserves_shared_or_replaced_binding(base_context, fake_runner, uid, shared):
    wiring._remember(base_context, "clusterrolebinding", "original")
    subjects = [{"kind": "ServiceAccount", "namespace": "demo-ns", "name": wiring.SERVICE_ACCOUNT}]
    if shared:
        subjects.append({"kind": "User", "name": "other"})
    obj = {"metadata": {"uid": uid, "resourceVersion": "21"}, "subjects": subjects}
    fake_runner.ok("kubectl get clusterrolebinding", json.dumps(obj))
    if uid == "original" and not shared:
        fake_runner.ok("kubectl delete --raw")
    wiring.revoke_openshift_demo_access(base_context, enabled=True)
    assert fake_runner.called("kubectl delete --raw") == (uid == "original" and not shared)


def test_revoke_preserves_other_namespace(base_context, fake_runner):
    wiring._remember(base_context, "serviceaccount", "original")
    base_context.config.set("core.namespace", "other")
    wiring.revoke_openshift_demo_access(base_context, enabled=True)
    assert not fake_runner.calls


def test_base_disable_skips_revocation_when_base_was_not_enabled(base_context, fake_apd_api):
    base_context.config.set("addons.enabled", ["monitoring"])

    assert base.ProductDemosBaseAddon().disable(base_context, argparse.Namespace()) == 0

    assert not base_context.runner.calls
    assert not fake_apd_api.calls


def test_microshift_merges_gateway_alias_once(base_context, fake_apd_api):
    api = fake_apd_api
    api.route = "aap.127.0.0.1.nip.io"
    register_microshift_gateway(base_context.runner, api.route)
    group = api.resources["/instance_groups/"][0]
    group["pod_spec_override"] = f"""
metadata:
  labels: {{demo: custom}}
spec:
  serviceAccountName: custom
  hostAliases:
  - ip: 10.0.0.5
    hostnames: [{api.route}, another.test]
  - ip: 10.0.0.3
    hostnames: [{api.route}]
  - ip: 10.0.0.4
    hostnames: [unrelated.test]
"""
    for _ in range(2):
        assert base._job_hostname(base_context, api, "demo-ns") == f"http://{api.route}"
    assert yaml.safe_load(group["pod_spec_override"]) == {
        "metadata": {"labels": {"demo": "custom"}},
        "spec": {
            "serviceAccountName": "custom",
            "hostAliases": [
                {"ip": "10.0.0.5", "hostnames": ["another.test"]},
                {"ip": "10.0.0.4", "hostnames": ["unrelated.test"]},
                {"ip": "10.0.0.2", "hostnames": [api.route]},
            ],
        },
    }
    assert len(api.writes) == 1


@pytest.mark.parametrize(
    "override",
    [
        "secret: [",
        "[]",
        "spec: []",
        "spec: {hostAliases: {}}",
        "spec: {hostAliases: [secret]}",
        "spec: {hostAliases: [{ip: invalid, hostnames: [secret]}]}",
        "spec: {hostAliases: [{ip: 10.0.0.1, hostnames: secret}]}",
        42,
    ],
)
def test_microshift_refuses_malformed_pod_spec(base_context, fake_apd_api, override):
    api = fake_apd_api
    api.route = "aap.127.0.0.1.nip.io"
    register_microshift_gateway(base_context.runner, api.route)
    api.resources["/instance_groups/"][0]["pod_spec_override"] = override
    with pytest.raises(AddonError, match="pod_spec_override") as error:
        base.ensure_base(base_context)
    assert "secret" not in str(error.value)
    assert not api.writes


@pytest.mark.parametrize("bootstrap", ["Custom Project", base.LEGACY_PROJECT])
def test_setup_jobs_clean_recreated_default_org_projects(
    base_context, fake_apd_api, monkeypatch, bootstrap
):
    from aap_demo.addons.product_demos_domains import DOMAINS, install_domain

    api = fake_apd_api
    base_context.env["APD_BOOTSTRAP_PROJECT_NAME"] = bootstrap
    api.add("/projects/", id=12, name=bootstrap, organization=2)
    api.add("/projects/", id=13, name=base.LEGACY_PROJECT, organization=3)
    api.job_status = ["successful"] * 3
    call = api.call

    def setup(api_name, method, path, body=None):
        if path.endswith("/launch/"):
            assert [p["id"] for p in api.resources["/projects/"]] == [12, 13]
        result = call(api_name, method, path, body)
        if path == "/jobs/99/":
            api.add("/projects/", id=90, name=base.LEGACY_PROJECT, organization=2)
        return result

    monkeypatch.setattr(api, "call", setup)
    base.ensure_base(base_context)
    for domain in ("linux", "windows"):
        assert [p["id"] for p in api.resources["/projects/"]] == [12, 13]
        api.resources["/projects/"].insert(
            0, {"id": 91, "name": base.LEGACY_PROJECT, "organization": 2}
        )
        install_domain(base_context, api, DOMAINS[domain])
    assert [p["id"] for p in api.resources["/projects/"]] == [12, 13]
    assert [t["project"] for t in api.resources["/job_templates/"]] == [12, 12, 12]


def test_microshift_uses_existing_gateway_ip_without_rewriting_current_alias():
    raw = "spec: {hostAliases: [{ip: 10.0.0.2, hostnames: [another.test]}]}"
    updated = base._gateway_override(raw, "gateway.test", "10.0.0.2")
    assert yaml.safe_load(updated)["spec"]["hostAliases"] == [
        {"ip": "10.0.0.2", "hostnames": ["another.test", "gateway.test"]}
    ]
    assert base._gateway_override(updated, "gateway.test", "10.0.0.2") is None


def test_project_cleanup_failure_preserves_job_diagnostic(base_context, fake_apd_api, monkeypatch):
    api = fake_apd_api
    api.job_status = ["failed"]
    original = api.list_all

    def list_all(name, path):
        if not api.job_status and path.startswith("/projects/"):
            raise AddonError("private")
        return original(name, path)

    monkeypatch.setattr(api, "list_all", list_all)
    with pytest.raises(AddonError, match="APD base install failed") as error:
        base.ensure_base(base_context)
    assert "View job output" in error.value.hint
    assert "duplicate Product Demos projects" in base_context.console.stderr
    assert "private" not in base_context.console.stderr


def test_cold_base_job_can_finish_on_last_poll(base_context, fake_apd_api, monkeypatch):
    fake_apd_api.job_status = ["running"] * 159 + ["successful"]
    sleeps = []
    monkeypatch.setattr(base.time, "sleep", sleeps.append)
    base.ensure_base(base_context)
    assert sleeps == [3] * 159
    assert sum(path.endswith("/launch/") for _, _, path, _ in fake_apd_api.writes) == 1


def test_base_job_timeout_shows_active_job_and_preserves_state(
    base_context, fake_apd_api, monkeypatch
):
    base_context.env.update(APD_JOB_WAIT_ATTEMPTS="2", APD_JOB_WAIT_DELAY="0.25")
    fake_apd_api.job_status = ["running", "running", "successful"]
    sleeps = []
    monkeypatch.setattr(base.time, "sleep", sleeps.append)
    with pytest.raises(AddonError, match="timeout") as error:
        base.ProductDemosBaseAddon().enable(base_context, argparse.Namespace())
    assert "/jobs/playbook/99/output" in error.value.hint
    assert "before retrying" in error.value.hint
    assert sleeps == [0.25]
    assert not base_context.config.get("addons.enabled")


@pytest.mark.parametrize(
    "key,value",
    [
        ("APD_JOB_WAIT_ATTEMPTS", "0"),
        ("APD_JOB_WAIT_ATTEMPTS", "two"),
        ("APD_JOB_WAIT_DELAY", "-1"),
        ("APD_JOB_WAIT_DELAY", "nan"),
    ],
)
def test_bad_job_wait_fails_before_writes(base_context, fake_apd_api, key, value):
    base_context.env[key] = value
    with pytest.raises(AddonError, match="APD_JOB_WAIT"):
        base.ensure_base(base_context)
    assert not fake_apd_api.writes


def test_base_disable_protects_newly_registered_domain(base_context, monkeypatch):
    from dataclasses import replace

    from aap_demo.addons.product_demos_domains import DOMAINS

    extra = replace(DOMAINS["linux"], category="extra", addon_name="product-demo-extra")
    monkeypatch.setitem(DOMAINS, extra.category, extra)
    enabled = [base.BASE_NAME, extra.addon_name]
    base_context.config.set("addons.enabled", enabled)
    with pytest.raises(AddonError, match=extra.addon_name):
        base.ProductDemosBaseAddon().disable(base_context, argparse.Namespace())
    assert base_context.config.get("addons.enabled") == enabled


@pytest.mark.parametrize("callback", [False, True])
def test_token_listing_failure_warns_without_guessing_which_to_delete(
    base_context, fake_apd_api, monkeypatch, callback
):
    from aap_demo.addons import product_demos_wiring as wiring

    api = fake_apd_api
    api.add("/tokens/", id=44, description="APD installer (aap-demo)")
    original = api.list_all

    def unavailable(service, path):
        if service == "gateway" and path == "/tokens/":
            raise AddonError(ADMIN_SENTINEL)
        return original(service, path)

    monkeypatch.setattr(api, "list_all", unavailable)
    if callback:
        api.add("/credential_types/", id=12, name=wiring.AAP_CREDENTIAL_TYPE)
        wiring._update_aap(base_context, api, 2)
    else:
        base._installer_credential(base_context, api, 2, "https://aap.example.test")
    assert "Could not list Product Demos AAP tokens" in base_context.console.stderr
    assert ADMIN_SENTINEL not in base_context.console.stderr
    assert any(call[:3] == ("gateway", "POST", "/tokens/") for call in api.writes)
    assert not any(call[:2] == ("gateway", "DELETE") for call in api.writes)
