from __future__ import annotations

import argparse
import json

import pytest
from test_product_demos_base import FakeProductDemosClient

from aap_demo.addons import product_demos_base as base
from aap_demo.addons import product_demos_domains as domains
from aap_demo.core.errors import AddonError

APD_ORG_PATH = "/organizations/?name=Ansible+Product+Demos+%28APD%29"


@pytest.fixture
def domain_api(app_ctx, monkeypatch):
    client = FakeProductDemosClient()
    client.add("/projects/", id=31, name="APD Bootstrap Project", organization=2)
    client.add("/execution_environments/", id=32, name="Product Demos EE", organization=2)
    client.add("/credentials/", id=33, name="APD Installer - AAP Admin", organization=2)
    monkeypatch.setattr(domains, "ensure_base", lambda _ctx: client)
    monkeypatch.setattr(base.time, "sleep", lambda _delay: None)
    return client


@pytest.mark.parametrize(
    "category,label,prefix,public,next_steps",
    [
        (
            "linux",
            "Linux",
            "LINUX",
            False,
            ("Configure the 'Insights Inventory' credential", "Add managed Linux hosts"),
        ),
        (
            "windows",
            "Windows",
            "WINDOWS",
            False,
            ("Configure the 'APD Machine Credential'", "Add Windows hosts"),
        ),
        ("network", "Network", "NETWORK", False, ("Run demo job templates",)),
        (
            "cloud",
            "Cloud",
            "CLOUD",
            False,
            ("Configure the 'AWS' credential", "Run cloud provisioning demo templates"),
        ),
        (
            "openshift",
            "OpenShift",
            "OPENSHIFT",
            False,
            ("OpenShift Credential", "https://kubernetes.default.svc:443", "Run OpenShift"),
        ),
        ("satellite", "Satellite", "SATELLITE", True, ("Update Satellite credentials",)),
    ],
)
def test_domain_creates_launches_and_waits(
    app_ctx, domain_api, monkeypatch, category, label, prefix, public, next_steps
):
    addon = domains.ProductDemoDomainAddon(domains.DOMAINS[category])
    assert addon.name == f"product-demo-{category}"
    assert addon.kind == "native"
    assert addon.needs_cluster
    assert addon.public is public
    call = domain_api.call

    def check_state(api, method, path, body=None):
        if path.endswith("/launch/") or path.startswith("/jobs/"):
            assert not app_ctx.config.get("addons.enabled")
        return call(api, method, path, body)

    list_all = domain_api.list_all

    def check_wiring_state(api, path):
        if path == APD_ORG_PATH:
            assert app_ctx.config.get("addons.enabled") == [addon.name, "product-demos-base"]
            assert app_ctx.paths.config_file.exists()
        return list_all(api, path)

    monkeypatch.setattr(domain_api, "call", check_state)
    monkeypatch.setattr(domain_api, "list_all", check_wiring_state)
    assert addon.enable(app_ctx, argparse.Namespace()) == 0

    template = domain_api.resources["/job_templates/"][0]
    assert template["name"] == f"APD | Install {label} Demos"
    assert template["organization"] == 2
    assert template["project"] == 31
    assert template["execution_environment"] == 32
    assert template["playbook"] == "setup_demo.yml"
    assert template["inventory"] == 1
    assert template["job_type"] == "run"
    assert template["ask_variables_on_launch"] is False
    assert json.loads(template["extra_vars"]) == {
        "demo": category,
        "_aap_version": "2.7",
        "apd_ee_image": "quay.io/ansible-product-demos/apd-ee-27:latest",
        "aap_validate_certs": False,
    }
    path = f"/job_templates/{template['id']}/"
    assert ("controller", "POST", f"{path}credentials/", {"id": 33}) in domain_api.writes
    assert ("controller", "POST", f"{path}launch/", None) in domain_api.writes
    assert domain_api.calls.count(("controller", "GET", "/jobs/99/", None)) == 2
    assert app_ctx.config.get("addons.enabled") == [addon.name, "product-demos-base"]
    assert domain_api.calls[-1] == ("controller", "GET", APD_ORG_PATH, None)
    assert "https://aap.example.test" in app_ctx.console.stdout
    assert "Ansible Product Demos (APD)" in app_ctx.console.stdout
    for step in next_steps:
        assert step in app_ctx.console.stdout

    assert addon.disable(app_ctx, argparse.Namespace()) == 0
    assert f"{prefix} |" in app_ctx.console.stdout
    assert app_ctx.config.get("addons.enabled") == ["product-demos-base"]
    assert not any(method == "DELETE" for _, method, _, _ in domain_api.calls)
    assert not app_ctx.runner.calls


def test_domain_adopts_only_the_default_org_and_honors_overrides(app_ctx, domain_api):
    app_ctx.env.update(
        APD_AAP_VERSION="custom-version",
        APD_BOOTSTRAP_PROJECT_NAME="Missing custom project",
        PRODUCT_DEMOS_EE_NAME="Custom Demo EE",
        PRODUCT_DEMOS_EE="registry.example.test/apd-ee:v1",
    )
    name = "APD | Install Linux Demos"
    domain_api.add("/projects/", id=41, name="Missing custom project", organization=1)
    domain_api.add("/projects/", id=42, name="Ansible Product Demos", organization=2)
    domain_api.add("/execution_environments/", id=43, name="Custom Demo EE", organization=1)
    domain_api.add("/execution_environments/", id=44, name="Custom Demo EE", organization=2)
    domain_api.resources["/credentials/"].insert(
        0, {"id": 45, "name": "APD Installer - AAP Admin", "organization": 1}
    )
    domain_api.add("/job_templates/", id=50, name=name, organization=1)
    domain_api.add("/job_templates/", id=51, name=name, summary_fields={"organization": {"id": 2}})
    domain_api.add("/job_templates/", id=52, name=name, organization=2)
    app_ctx.config.set("addons.enabled", ["unrelated", "product-demos-base", "product-demo-linux"])
    addon = domains.ProductDemoDomainAddon(domains.DOMAINS["linux"])

    assert addon.enable(app_ctx, argparse.Namespace()) == 0
    foreign, adopted = domain_api.resources["/job_templates/"]
    assert foreign == {"id": 50, "name": name, "organization": 1}
    assert adopted["id"] == 51
    assert adopted["project"] == 42
    assert adopted["execution_environment"] == 44
    extra_vars = json.loads(adopted["extra_vars"])
    assert extra_vars["_aap_version"] == "custom-version"
    assert extra_vars["apd_ee_image"] == "registry.example.test/apd-ee:v1"
    assert ("controller", "POST", "/job_templates/51/credentials/", {"id": 33}) in domain_api.writes
    assert ("controller", "POST", "/job_templates/51/launch/", None) in domain_api.writes
    assert domain_api.calls[-4:] == [
        ("controller", "GET", "/jobs/99/", None),
        ("controller", "GET", "/projects/?name=Ansible+Product+Demos", None),
        ("controller", "DELETE", "/job_templates/52/", None),
        ("controller", "GET", APD_ORG_PATH, None),
    ]
    assert app_ctx.config.get("addons.enabled") == [
        "unrelated",
        "product-demos-base",
        "product-demo-linux",
    ]


def test_domain_refuses_ambiguous_bootstrap_projects_without_base_selection(app_ctx, domain_api):
    domain_api.add("/projects/", id=34, name="APD Bootstrap Project", organization=2)

    with pytest.raises(AddonError, match="Multiple bootstrap projects"):
        domains.install_domain(app_ctx, domain_api, domains.DOMAINS["linux"])

    assert not any(method == "DELETE" for _, method, _, _ in domain_api.writes)


@pytest.mark.parametrize("failure", ["launch", "failed", "timeout"])
def test_failed_install_preserves_state_and_keeps_a_retry_path(
    app_ctx, domain_api, monkeypatch, failure
):
    call = domain_api.call
    app_ctx.config.set("addons.enabled", ["unrelated"])
    name = "APD | Install Windows Demos"
    domain_api.add("/job_templates/", id=50, name=name, organization=2)
    domain_api.add("/job_templates/", id=51, name=name, organization=2)

    def fail_launch(api, method, path, body=None):
        if path.endswith("/launch/") and failure == "launch":
            raise AddonError("AAP API request failed (HTTP 400)")
        return call(api, method, path, body)

    monkeypatch.setattr(domain_api, "call", fail_launch)
    domain_api.job_status = ["running"] * 160 if failure == "timeout" else ["failed"]
    addon = domains.ProductDemoDomainAddon(domains.DOMAINS["windows"])

    with pytest.raises(AddonError, match="Windows") as ex:
        addon.enable(app_ctx, argparse.Namespace())

    assert app_ctx.config.get("addons.enabled") == ["unrelated"]
    assert [template["id"] for template in domain_api.resources["/job_templates/"]] == [50, 51]
    assert "aap-demo enable product-demo-windows" in ex.value.hint
    assert domain_api.password not in str(ex.value) + app_ctx.console.stdout
    assert "Add Windows hosts" not in app_ctx.console.stdout
    assert not any(call[2] == APD_ORG_PATH for call in domain_api.calls)
    if failure == "timeout":
        assert domain_api.calls.count(("controller", "GET", "/jobs/99/", None)) == 160


@pytest.mark.parametrize("outcome", ["absent", "failed", "updated"])
def test_openshift_guidance_uses_configured_host_without_claiming_success(
    app_ctx, domain_api, monkeypatch, outcome
):
    app_ctx.env.update(
        OPENSHIFT_BEARER_TOKEN="test-private", OPENSHIFT_API_HOST="https://api.example.test"
    )
    domain_api.add("/organizations/", name=domains.APD_ORGANIZATION, id=3)
    if outcome != "absent":
        domain_api.add("/credentials/", name="OpenShift Credential", organization=3, id=30)
    original = domain_api.call

    def patch(api, method, path, body=None):
        if path == "/credentials/30/" and outcome == "failed":
            raise AddonError("test-private")
        return original(api, method, path, body)

    monkeypatch.setattr(domain_api, "call", patch)

    addon = domains.ProductDemoDomainAddon(domains.DOMAINS["openshift"])
    assert addon.enable(app_ctx, argparse.Namespace()) == 0
    assert "Verify" in app_ctx.console.stdout
    assert "OpenShift Credential" in app_ctx.console.stdout
    assert "OPENSHIFT_API_HOST" in app_ctx.console.stdout
    assert "auto-configured" not in app_ctx.console.stdout
    assert "kubernetes.default.svc" not in app_ctx.console.stdout
    assert "test-private" not in app_ctx.console.stdout + app_ctx.console.stderr
    assert ("OpenShift" in app_ctx.console.stderr) == (outcome != "updated")
    assert not any(
        method == "POST" and path == "/credentials/" for _, method, path, _ in domain_api.writes
    )


def test_domain_uses_same_job_poll_settings_as_base(app_ctx, domain_api, monkeypatch):
    app_ctx.env.update(APD_JOB_WAIT_ATTEMPTS="2", APD_JOB_WAIT_DELAY="0.5")
    sleeps = []
    monkeypatch.setattr(base.time, "sleep", sleeps.append)
    domains.install_domain(app_ctx, domain_api, domains.DOMAINS["linux"])
    assert sleeps == [0.5]
