"""Exercise Product Demos through the registry and verify legacy assets still ship."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest
import yaml
from test_product_demos_base import base_context as base_context
from test_product_demos_base import fake_apd_api as fake_apd_api

from aap_demo.addons import OLDER_COMMAND_GUIDE, get, needs_cluster
from aap_demo.addons.shell import BUNDLED_ADDON_DIRS, scripts_root
from aap_demo.cli.main import _addon_needs_cluster
from aap_demo.core.errors import AddonError

REPO_ROOT = Path(__file__).resolve().parents[2]
PRODUCT_DEMO_ADDONS = (
    "product-demos",
    "product-demos-base",
    "product-demo-linux",
    "product-demo-windows",
    "product-demo-network",
    "product-demo-cloud",
    "product-demo-openshift",
    "product-demo-satellite",
)


@pytest.mark.parametrize("output", ["basic", "json", "yaml"])
@pytest.mark.parametrize("name", PRODUCT_DEMO_ADDONS)
def test_registered_product_demos_run_without_shell_tools(
    name, base_context, fake_apd_api, monkeypatch, output
) -> None:
    base_context.output = output
    base_context.console.structured = output != "basic"
    monkeypatch.setattr("aap_demo.addons.shell.platform.system", lambda: "Linux")
    monkeypatch.setattr(
        "aap_demo.addons.shell.shutil.which",
        lambda tool: "/usr/bin/kubectl" if tool == "kubectl" else None,
    )
    monkeypatch.setattr("aap_demo.core.prompts.can_ask", lambda env: False)
    base_context.runner.ok("kubectl get pods -n fleet", '{"items": []}')
    base_context.runner.ok("kubectl get services -n fleet", '{"items": []}')
    fake_apd_api.job_status = ["successful"] * 6
    fake_apd_api.add("/organizations/", id=3, name="Ansible Product Demos (APD)")

    addon = get(name)
    for action, enabled in ((addon.enable, True), (addon.disable, False)):
        base_context.console.stdout_lines.clear()
        assert action(base_context, argparse.Namespace()) == 0
        assert (name in base_context.config.get("addons.enabled")) is enabled
        if output != "basic":
            (document,) = base_context.console.stdout_lines
            result = json.loads(document) if output == "json" else yaml.safe_load(document)
            assert result["message"]
            assert result["addon"] == name
            assert result["enabled"] is enabled
            if name == "product-demos":
                assert result["message"] == (
                    "Product demos installed" if enabled else "product-demos disabled"
                )
    assert base_context.runner.calls
    assert all(call.argv[0] == "kubectl" for call in base_context.runner.calls)


def test_packaged_scripts_are_used_outside_a_checkout(monkeypatch, tmp_path: Path) -> None:
    import aap_demo

    packaged = tmp_path / "aap_demo" / "bundled" / "addons" / "product-demos"
    packaged.mkdir(parents=True)
    (packaged / "deploy.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    init = tmp_path / "aap_demo" / "__init__.py"
    init.write_text("", encoding="utf-8")
    monkeypatch.setattr(aap_demo, "__file__", str(init))

    assert scripts_root() == tmp_path / "aap_demo" / "bundled" / "addons"


def test_ao_manifests_are_found_in_packaged_runtime(monkeypatch, tmp_path: Path) -> None:
    import aap_demo
    from aap_demo.addons.ao import manifests

    package = tmp_path / "aap_demo"
    demos = package / "bundled" / "addons" / "product-demos"
    demos.mkdir(parents=True)
    (demos / "deploy.sh").write_text("", encoding="utf-8")
    monkeypatch.setattr(aap_demo, "__file__", str(package / "__init__.py"))
    assert manifests.directory() == package / "bundled" / "addons" / "ao" / "manifests"


def test_pyproject_ships_every_product_demo_installer() -> None:
    root = scripts_root()
    assert root == REPO_ROOT / "addons"
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert set(PRODUCT_DEMO_ADDONS).isdisjoint(BUNDLED_ADDON_DIRS)
    for name in PRODUCT_DEMO_ADDONS:
        assert f'"addons/{name}" = "aap_demo/bundled/addons/{name}"' in text
        assert (root / name / "deploy.sh").is_file()
    assert (root / "product-demos-base" / "lib.sh").is_file()
    assert (REPO_ROOT / "src/aap_demo/addons/product_demos_wire.sh").is_file()


def test_pyproject_ships_the_opa_fallback_and_native_playbooks() -> None:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"addons/opa" = "aap_demo/bundled/addons/opa"' in text
    assert (REPO_ROOT / "addons/opa/deploy.sh").is_file()
    assert all(
        (REPO_ROOT / "addons/opa/playbooks" / name).is_file()
        for name in (
            "bootstrap.yml",
            "load-policies.yml",
            "test-policies.yml",
            "clear-policies.yml",
            "demo-policy.yml",
        )
    )


def test_product_demos_preflight_uses_the_cluster_and_portal_does_not() -> None:
    assert _addon_needs_cluster("enable", argparse.Namespace(addon="product-demos"))
    assert _addon_needs_cluster("disable", argparse.Namespace(addon="product-demo-linux"))
    assert _addon_needs_cluster("fleet", argparse.Namespace())
    assert not _addon_needs_cluster("enable", argparse.Namespace(addon="portal"))
    assert not _addon_needs_cluster("enable", argparse.Namespace(addon=None))
    assert needs_cluster("product-demos")
    assert not needs_cluster("portal")
    assert not needs_cluster(None)


def test_portal_stays_an_addon_error(app_ctx) -> None:
    with pytest.raises(AddonError, match="portal uses a different command") as excinfo:
        get("portal")
    assert "aap-demo-v1 enable portal" in (excinfo.value.hint or "")
    assert OLDER_COMMAND_GUIDE in (excinfo.value.hint or "")
    assert app_ctx.runner.calls == []


def test_installers_keep_the_collection_async_waits() -> None:
    """Zero async retries let workflow nodes be created before their workflow (Windows)."""
    for path in sorted(scripts_root().glob("product-demo*/**/*.sh")):
        assert "async_retries" not in path.read_text(encoding="utf-8"), path


def test_older_command_guide_link_points_at_a_real_page() -> None:
    relative = OLDER_COMMAND_GUIDE.split("/blob/main/", 1)[1]
    assert (REPO_ROOT / relative).is_file()
