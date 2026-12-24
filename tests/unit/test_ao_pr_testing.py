"""Run the developer add-on against isolated Controller, AO and kubectl fixtures."""

from __future__ import annotations

import argparse
import json
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from aap_demo.addons import addon_info, get, names
from aap_demo.addons.ao import instance, wiring
from aap_demo.addons.ao.api import Http, Response
from aap_demo.addons.ao_pr_testing import Install, controller, mcp
from aap_demo.addons.ao_pr_testing.session import HERE, NAME, OWNER
from aap_demo.addons.common.state import enabled_names
from aap_demo.cluster import ingress_ca
from aap_demo.core.errors import AddonError

HOST = "ao-pr-testing-openshift-mcp.apps.test"
RELEASE = "ao-pr-testing-openshift-mcp"
STATE = "ao-pr-testing"
OWNED = {"metadata": {"labels": {OWNER: NAME}}}


@pytest.fixture
def lab(app_ctx, monkeypatch):
    app_ctx.assume_yes = True
    runner = app_ctx.runner
    monkeypatch.setattr(ingress_ca, "fetch_cluster_ca", lambda ctx: None)
    monkeypatch.setattr(wiring, "_secret", lambda *args: "fixture")
    monkeypatch.setattr(
        wiring.Routes, "read", lambda *a: wiring.Routes("aap.apps.test", "ao.apps.test", "")
    )
    monkeypatch.setattr(wiring, "network_access", lambda *args: None)
    runner.ok("helm version").ok("helm repo add").ok("helm upgrade").ok("helm uninstall")
    runner.ok("kubectl get route", HOST).ok("kubectl create token", "short-lived")
    runner.ok(
        "kubectl get deployment",
        json.dumps(
            {
                "items": [
                    {
                        "metadata": {
                            "annotations": {"meta.helm.sh/release-name": RELEASE},
                            "labels": {"app.kubernetes.io/name": "redhat-openshift-mcp-server"},
                        },
                        "spec": {"template": {"spec": {"serviceAccountName": "mcp-read"}}},
                    }
                ]
            }
        ),
    )
    runner.fail("kubectl get secret", stderr="NotFound")
    runner.ok("kubectl apply").ok("kubectl create -f").ok("kubectl delete")
    return app_ctx


@pytest.fixture
def services(monkeypatch):
    records = {"organizations": [{"id": 1, "name": "Default"}], "projects": []}
    links = {}
    ao = {
        "projects": [{"id": "default", "is_default": True}],
        "integrations": [{"id": "aap", "name": wiring.AAP_INTEGRATION}],
        "credentials": [{"id": "login", "name": wiring.AAP_CREDENTIAL}],
        "credential_types": [{"id": "bearer", "name": "HTTP Bearer Token"}],
        "workflows": [],
        "service_accounts": [],
    }
    calls = []

    def request(self, method, url, *, body=None, headers=None):
        host = urlsplit(url).hostname
        path = urlsplit(url).path
        calls.append((method, path, body))
        if host in ("aap.apps.test", "aap.apps.127.0.0.1.nip.io"):
            assert path.startswith("/api/controller/v2/")
            parts = path.split("/")[4:-1]
            kind = parts[0]
            items = records.setdefault(kind, [])
            if len(parts) == 1:
                if method == "GET":
                    return Response(200, {"results": items})
                assert method == "POST"
                obj = dict(body, id=sum(map(len, records.values())) + 1)
                items.append(obj)
                return Response(201, obj)
            obj = next(i for i in items if str(i["id"]) == parts[1])
            if len(parts) == 2:
                if method == "PATCH":
                    obj.update(body)
                return Response(
                    200, dict(obj, status="successful", scm_revision=obj.get("scm_branch"))
                )
            if parts[2] == "survey_spec":
                assert method == "POST"
                obj["survey"] = body["spec"]
                return Response(200, {})
            if parts[2] == "credentials":
                attached = links.setdefault(obj["id"], [])
                if method == "POST":
                    if body.get("disassociate"):
                        attached.remove(body["id"])
                    else:
                        attached.append(body["id"])
                return Response(
                    200,
                    {"results": [i for i in records.get("credentials", []) if i["id"] in attached]},
                )
            if parts[2] == "update":
                return Response(202, {})
            assert parts[2] == "playbooks"
            return Response(
                200,
                [
                    "addons/ao-pr-testing/playbooks/" + p + ".yml"
                    for p in ("plaibook-review-bridge", "publish-plaibook-result")
                ],
            )
        assert host == "ao.apps.test", "Unexpected external call"
        path = path.removeprefix("/api/v1")
        if path in ("/auth/login", "/auth/token"):
            if path.endswith("/token"):
                assert b"grant_type=client_credentials" in body
            return Response(200, {"access_token": "fixture"})
        if path.startswith("/service_accounts/") and "/credentials" in path:
            return Response(
                200, {"id": "webhook", "identifier": "client", "client_secret": uuid4().hex}
            )
        if path == "/workflows/validate":
            return Response(200, {"valid": True})
        if path.endswith(("/publish", "/refresh", "/bulk_update")):
            return Response(200, {})
        if path.endswith("/tools"):
            return Response(200, {"resources": [{"id": "inspect"}]})
        parts = path.removeprefix("/projects/default").strip("/").split("/")
        items = ao[parts[0]]
        if len(parts) == 1:
            if method == "GET":
                return Response(200, {"resources": items})
            assert method == "POST"
            obj = dict(body, id=str(len(items) + 1), current_version=1)
            items.append(obj)
        else:
            obj = next(i for i in items if i["id"] == parts[1])
            if method == "PATCH":
                obj.update(body)
                if parts[0] == "workflows":
                    obj["current_version"] += 1
            if method == "DELETE":
                items.remove(obj)
        return Response(200, obj)

    monkeypatch.setattr(Http, "call", request)
    return records, links, ao, calls


def test_dev_only():
    assert NAME not in names()
    assert get(NAME).needs_cluster and get(NAME).kind == "native"
    assert "Developer" in addon_info(NAME)["note"]
    assert addon_info(NAME)["enable"] == "aap-demo enable ao-pr-testing"


def test_install_retry_and_remove(lab, services):
    records, links, ao, calls = services
    lab.env["AO_PR_TESTING_GITHUB_REPOSITORY"] = "example/test"
    lab.env["AO_PR_TESTING_WORKFLOW_NAME"] = "Custom PR review"
    runner = lab.runner
    runner.ok("kubectl get namespace", json.dumps(OWNED))
    for kind in ("clusterrole", "clusterrolebinding"):
        runner.ok("kubectl get " + kind, json.dumps(OWNED))
    for _ in range(2):
        assert get(NAME).enable(lab, argparse.Namespace()) == 0
    assert enabled_names(lab) == [NAME]
    assert len(records["projects"]) == len(ao["workflows"]) == 1
    assert len(records["job_templates"]) == 2
    assert all(len(ids) == 1 for ids in links.values())
    assert len(records["credentials"]) == 1
    project = records["projects"][0]
    assert project["scm_branch"] == controller.PROJECT_COMMIT
    assert project["scm_branch"] in project["scm_refspec"]
    assert not project["scm_update_on_launch"] and not project["allow_override"]
    assert project["credential"] is None
    for tmpl, field in zip(records["job_templates"], ("ao_pr_input", "review_publication_payload")):
        assert not tmpl["ask_variables_on_launch"] and tmpl["survey_enabled"]
        assert [x["variable"] for x in tmpl["survey"]] == [field]
        assert tmpl["survey"][0]["required"]
    assert ao["service_accounts"][0]["name"] == "aap-demo PR testing webhook"
    assert records["execution_environments"][0]["image"] == controller.EE_IMAGE
    assert (
        json.loads(records["job_templates"][0]["extra_vars"])["plaibook_source_branch"]
        == controller.SOURCE_COMMIT
    )
    assert len(ao["integrations"]) == 2
    assert ao["integrations"][1]["management_credential_id"] == ao["credentials"][1]["id"]
    assert len(ao["credentials"]) == 2
    definition = ao["workflows"][0]["workflow_definition"]
    review, publish = [n["parameters"] for n in definition["nodes"]]
    assert [review["job_template_id"], publish["job_template_id"]] == [
        t["id"] for t in records["job_templates"]
    ]
    assert all(
        n["integration_id"] == "aap" and n["credential_id"] == "login" for n in [review, publish]
    )
    assert review["extra_vars"] == {"ao_pr_input": "pr:${trigger}"}
    assert all(
        json.loads(job["extra_vars"])["ao_pr_repository"] == "example/test"
        for job in records["job_templates"]
    )
    assert set(publish["extra_vars"]) == {"review_publication_payload"}
    assert "run_plaibook_review.artifacts" in publish["extra_vars"]["review_publication_payload"]
    assert [t["type"] for t in definition["triggers"]] == ["webhook_trigger", "manual_trigger"]
    assert sum(p.endswith("/publish") for _, p, _ in calls) == 2
    assert sum(p.endswith("/service_accounts/1/credentials") for _, p, _ in calls) == 1
    state = lab.paths.legacy_dir / STATE
    assert json.loads((state / "state.json").read_text())["workflow_id"] == "1"
    del lab.env["AO_PR_TESTING_WORKFLOW_NAME"]
    assert get(NAME).disable(lab, argparse.Namespace()) == 0
    assert enabled_names(lab) == [] and not (state / "webhook-client-secret").exists()
    assert not ao["service_accounts"]
    assert not ao["workflows"] and len(ao["credentials"]) == len(ao["integrations"]) == 1
    assert runner.called("helm uninstall " + RELEASE)
    assert runner.called("kubectl delete namespace openshift-mcp-server")
    assert runner.called("kubectl delete clusterrole " + mcp.ROLE)
    assert len(records["job_templates"]) == 2


def test_saved_workflow_falls_back_only_when_missing(lab, services, monkeypatch):
    session = Install(lab)
    session.state.mkdir(parents=True, exist_ok=True)
    state = session.state / "state.json"
    state.write_text(json.dumps({"workflow_id": "old-id"}))
    fallback = {"id": "new-id", "name": session.workflow}
    services[2]["workflows"].append(fallback)
    monkeypatch.setattr(session.ao, "default_project", lambda: "default")
    monkeypatch.setattr(session.ao, "get", lambda path: Response(404, {}))
    assert session.installed_workflow() == fallback
    monkeypatch.setattr(session.ao, "get", lambda path: Response(503, {}))
    with pytest.raises(AddonError, match="verify"):
        session.disable()
    assert state.exists()
    state.write_text(json.dumps({"workflow_id": "../unrelated"}))
    with pytest.raises(AddonError, match="Invalid saved"):
        session.disable()
    assert state.exists()


def test_disable_preserves_unowned_saved_workflow(lab, services):
    session = Install(lab)
    session.state.mkdir(parents=True, exist_ok=True)
    (session.state / "state.json").write_text(json.dumps({"workflow_id": "other"}))
    workflows = services[2]["workflows"]
    workflows.append({"id": "other", "name": session.workflow, "labels": {}})
    lab.runner.ok("kubectl get namespace").ok("kubectl get clusterrole").ok(
        "kubectl get clusterrolebinding"
    )
    session.disable()
    assert workflows


@pytest.mark.parametrize("arch", ["arm64", "amd64"])
def test_crc_runtime_is_limited_to_pinned_arm64_jobs(lab, services, arch):
    records, links, _, _ = services
    session = Install(lab)
    session.routes = wiring.Routes("aap.apps.127.0.0.1.nip.io", "ao.apps.test", "")
    lab.runner.ok("kubectl get nodes", arch)
    review, publish = controller.provision_jobs(session)
    assert links[review] == links[publish]
    assert len(links[review]) == (2 if arch == "arm64" else 1)
    if arch == "arm64":
        schema = next(t for t in records["credential_types"] if "env" in t["injectors"])
        assert schema["injectors"] == {"env": {"OPENSSL_armcap": "{{ armcap }}"}}
        cred = next(c for c in records["credentials"] if c["credential_type"] == schema["id"])
        assert cred["inputs"] == {"armcap": "0"} and cred["id"] in links[review]
    lab.env["AO_PR_TESTING_EE_IMAGE"] = "example.org/ee@sha256:" + "b" * 64
    assert controller.provision_jobs(session) == (review, publish)
    assert len(links[review]) == len(links[publish]) == 1


def test_token_removal_and_provider_isolation(lab, services, monkeypatch):
    records, links, ao, calls = services
    lab.env.update(
        AO_PR_TESTING_PLAIBOOK_RELEASE="0.1.36",
        AO_PR_TESTING_PLAIBOOK_SOURCE_BRANCH="a" * 40,
        AO_PR_TESTING_EE_IMAGE="example.org/ee@sha256:" + "b" * 64,
        AO_PR_TESTING_GITHUB_TOKEN="test-value",
    )
    call = Http.call

    def probe(self, method, url, **kwargs):
        if url.startswith("https://api.github.com/"):
            assert url.endswith("/issues") and kwargs["body"] == {} and method == "POST"
            return Response(422, {})
        return call(self, method, url, **kwargs)

    monkeypatch.setattr(Http, "call", probe)
    session = Install(lab)
    ids = controller.provision_jobs(session)
    review, publish = ids
    assert len(links[review]) == 1
    assert len(links[publish]) == 2
    token = next(c for c in records["credentials"] if "token" in c["inputs"])
    assert token["id"] in links[publish] and token["id"] not in links[review]
    assert records["projects"][0]["credential"] is None
    assert "test-value" not in json.dumps(records["job_templates"])
    assert "test-value" not in lab.console.stdout
    assert records["execution_environments"][0]["image"].endswith("@sha256:" + "b" * 64)
    assert (
        json.loads(records["job_templates"][0]["extra_vars"])["plaibook_source_branch"] == "a" * 40
    )
    lab.env.clear()
    assert controller.provision_jobs(session) == ids
    assert links[review] == links[publish] and len(links[review]) == 1


def test_declines_unrelated_workflow_before_changes(lab, services):
    services[2]["workflows"].append({"name": "aap-demo PR Validation", "labels": {}})
    with pytest.raises(AddonError, match="unrelated"):
        Install(lab).enable()
    assert not lab.runner.calls
    assert not services[0]["projects"]


def test_preserve_unowned_cluster_resources(lab, monkeypatch):
    lab.runner.ok("kubectl get namespace", '{"metadata":{}}')
    lab.runner.ok("kubectl get clusterrole", '{"metadata":{}}')
    lab.runner.ok("kubectl get clusterrolebinding", '{"metadata":{}}')
    monkeypatch.setattr(mcp, "deployment", lambda s: None)
    session = Install(lab)
    with pytest.raises(AddonError, match="unrelated"):
        mcp.install_mcp(session)
    mcp.remove_mcp(session)
    assert not lab.runner.called("kubectl delete") and not lab.runner.called("helm")


def test_read_only_chart_and_rbac(lab, services):
    lab.runner.fail("kubectl get namespace", stderr="NotFound")
    for kind in ("clusterrole", "clusterrolebinding"):
        lab.runner.fail("kubectl get " + kind, stderr="NotFound")
    session = Install(lab)
    session.project = "default"
    mcp.install_mcp(session)
    values = json.loads((HERE / "chart-values.json").read_text())
    config = values["config"]
    assert config["read_only"] and config["disable_destructive"]
    assert config["require_oauth"] is True
    assert config["cluster_auth_mode"] == "passthrough"
    assert {i["kind"] for i in config["deniedResources"]} == {
        "Secret",
        "ConfigMap",
        "Role",
        "RoleBinding",
        "ClusterRole",
        "ClusterRoleBinding",
    }
    assert values["image"]["version"].startswith("sha256:")
    assert "extraClusterRoleBindings" not in values["rbac"]
    (role,) = values["rbac"]["extraRoles"]
    (binding,) = values["rbac"]["extraRoleBindings"]
    assert binding["namespace"] == role["namespace"] == "automation-orchestrator"
    assert binding["roleRef"] == {"name": role["name"], "kind": "Role"}
    assert {v for rule in role["rules"] for v in rule["verbs"]} == {"get", "list"}
    assert {r for rule in role["rules"] for r in rule["resources"]} == {
        "pods",
        "services",
        "deployments",
        "routes",
    }
    assert any("--duration=1h" in c.argv for c in lab.runner.calls)
    assert not lab.runner.called("kubectl apply")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("EE_IMAGE", "example/ee:latest"),
        ("PLAIBOOK_SOURCE_BRANCH", "v0.1.35"),
        ("PLAIBOOK_PROJECT_BRANCH", "main"),
        ("WEBHOOK_PATH", "../another"),
    ],
)
def test_untrusted_settings_fail_before_provisioning(lab, services, key, value):
    lab.env["AO_PR_TESTING_" + key] = value
    with pytest.raises(AddonError):
        Install(lab).enable()
    assert not services[0]["projects"] and not services[1]


def test_keep_mcp_route_when_reconfiguring_ao(lab):
    assert not instance.pr_testing_hosts(lab)
    lab.config.set("addons.enabled", [NAME])
    assert instance.pr_testing_hosts(lab) == [HOST]


def test_resume_after_failed_publication(lab, services, monkeypatch):
    records, _, ao, calls = services
    lab.runner.ok("kubectl get namespace", json.dumps(OWNED))
    lab.runner.ok("kubectl get clusterrole", json.dumps(OWNED))
    lab.runner.ok("kubectl get clusterrolebinding", json.dumps(OWNED))
    request = Http.call

    def fail(self, method, url, **kwargs):
        if url.endswith("/publish"):
            return Response(503, {"detail": "sensitive failure"})
        return request(self, method, url, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Http, "call", fail)
        with pytest.raises(AddonError, match="503") as exc:
            get(NAME).enable(lab, argparse.Namespace())
        assert "sensitive failure" not in str(exc.value)
    assert not enabled_names(lab)
    assert not (lab.paths.legacy_dir / NAME / "state.json").exists()
    assert get(NAME).enable(lab, argparse.Namespace()) == 0
    assert len(records["projects"]) == len(ao["workflows"]) == 1
    assert len(records["job_templates"]) == 2
    assert sum(p.endswith("/service_accounts/1/credentials") for _, p, _ in calls) == 1


def test_recognize_only_the_legacy_mcp_credential(lab, services):
    ao = services[2]
    ao["integrations"].append(
        {"id": "cluster", "description": mcp.MANAGER, "name": mcp.INTEGRATION}
    )
    legacy = {
        "id": "old",
        "description": wiring.DESCRIPTION,
        "name": mcp.CREDENTIAL,
        "project_id": "default",
        "credential_type_id": "bearer",
    }
    ao["credentials"].append(legacy)
    session = Install(lab)
    session.project = "default"
    assert mcp.register(session, HOST, "fixture") == "cluster"
    assert ao["integrations"][-1]["management_credential_id"] == "old"
    assert legacy["description"] == mcp.MANAGER
    lab.env["AO_PR_TESTING_OPENSHIFT_CREDENTIAL_NAME"] = wiring.AAP_CREDENTIAL
    with pytest.raises(AddonError, match="unrelated"):
        mcp.register(session, HOST, "fixture")


def test_model_credential_stays_on_review_template(lab, services, monkeypatch):
    records, links, _, _ = services
    key = uuid4().hex
    lab.env.update(
        AO_LLM_PROVIDER="external",
        AO_LLM_MODEL="example-model",
        AO_PR_TESTING_PLAIBOOK_API_KEY=key,
    )
    session = Install(lab)
    monkeypatch.setattr(session.ao, "find", lambda *a, **kw: {"id": "integration"})
    monkeypatch.setattr(session.ao, "list_all", lambda path: [{"model_id": "example-model"}])
    review, publish = controller.provision_jobs(session)
    assert len(links[review]) == 2 and len(links[publish]) == 1
    assert key not in json.dumps(records["job_templates"])
    assert key not in lab.console.stdout
    assert (
        json.loads(records["job_templates"][0]["extra_vars"])["review_openai_model"]
        == "example-model"
    )


def test_the_saved_ollama_model_drives_pr_testing(lab, services, monkeypatch):
    """#397: the model ``enable ao`` saved reaches PR testing without env vars."""
    records, links, _, _ = services
    lab.env["AO_LLM_PROVIDER"] = "ollama"
    lab.config.set("addons.options", {"ao": {"ollama_model": "saved:3b"}})
    session = Install(lab)
    monkeypatch.setattr(session.ao, "find", lambda *a, **kw: {"id": "integration"})
    monkeypatch.setattr(session.ao, "list_all", lambda path: [{"model_id": "saved:3b"}])
    review, publish = controller.provision_jobs(session)
    extra = json.loads(records["job_templates"][0]["extra_vars"])
    assert extra["review_openai_model"] == "saved:3b"
    assert extra["review_ollama_compat"] is True


def test_the_pr_testing_model_env_beats_the_saved_ollama_model(lab, services, monkeypatch):
    records, links, _, _ = services
    lab.env.update(
        AO_LLM_PROVIDER="ollama",
        AO_PR_TESTING_PLAIBOOK_MODEL="override:7b",
    )
    lab.config.set("addons.options", {"ao": {"ollama_model": "saved:3b"}})
    session = Install(lab)
    monkeypatch.setattr(session.ao, "find", lambda *a, **kw: {"id": "integration"})
    monkeypatch.setattr(
        session.ao,
        "list_all",
        lambda path: [{"model_id": "saved:3b"}, {"model_id": "override:7b"}],
    )
    review, publish = controller.provision_jobs(session)
    extra = json.loads(records["job_templates"][0]["extra_vars"])
    assert extra["review_openai_model"] == "override:7b"


def test_release_matches_bash_and_bridge_contract():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "addons" / NAME
    deploy = (root / "deploy.sh").read_text(encoding="utf-8")
    assert f"AO_PR_TESTING_PLAIBOOK_RELEASE {controller.RELEASE})" in deploy
    bridge = (root / "playbooks" / "plaibook-review-bridge.yml").read_text(encoding="utf-8")
    assert "review_runtime_from_image: true" in bridge and "collections-requirements.yml" in bridge


def test_missing_or_incorrect_aap_integration_fails_before_helm(lab, services):
    services[2]["integrations"][0]["integration_type"] = "mcp_server"
    with pytest.raises(AddonError, match="connection"):
        Install(lab).enable()
    assert not lab.runner.calls


def test_migrate_only_saved_shared_webhook_credential(lab, services):
    _, _, ao, calls = services
    shared = {"name": "aap-demo webhook caller", "id": "shared", "project_id": "default"}
    ao["service_accounts"].append(shared)
    session = Install(lab)
    session.project = "default"
    session.state.mkdir(parents=True, exist_ok=True)
    for filename in ("webhook-credential-id", "webhook-client-id", "webhook-client-secret"):
        (session.state / filename).write_text("previous")
    assert session.webhook() != "shared"
    assert ("DELETE", "/api/v1/service_accounts/shared/credentials/previous", None) in calls
    assert shared in ao["service_accounts"]
    assert not any(path.endswith("/auth/token") for _, path, _ in calls)


def test_refuse_unowned_pr_account(lab, services):
    services[2]["service_accounts"].append(
        {"name": "aap-demo PR testing webhook", "id": "other", "project_id": "default"}
    )
    session = Install(lab)
    session.project = "default"
    with pytest.raises(AddonError, match="unrelated"):
        session.webhook()
