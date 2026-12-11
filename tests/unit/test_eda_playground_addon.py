"""EDA Playground uses the Python command's legacy-addon boundary."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from aap_demo.addons import get, names, needs_cluster
from aap_demo.addons.shell import scripts_root


@pytest.fixture(autouse=True)
def _stub_installer_bash(monkeypatch):
    monkeypatch.setattr("aap_demo.addons.shell._installer_bash", lambda env: "bash")


def _deploy() -> str:
    return (scripts_root() / "eda-playground" / "deploy.sh").as_posix()


def test_eda_playground_is_a_public_legacy_addon() -> None:
    addon = get("eda-playground")

    assert addon.name == "eda-playground"
    assert addon.kind == "legacy"
    assert addon.public is True
    assert addon.needs_cluster is True
    assert "eda-playground" in names()
    assert needs_cluster("eda-playground") is True


def test_enable_uses_python_state_and_does_not_run_product_demo_wiring(
    app_ctx, monkeypatch
) -> None:
    monkeypatch.setattr(
        "aap_demo.addons.shell.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    app_ctx.runner.ok(["bash", _deploy()], stdout="installed\n")

    assert get("eda-playground").enable(app_ctx, argparse.Namespace(addon="eda-playground")) == 0

    call = app_ctx.runner.calls[0]
    assert call.argv == ("bash", _deploy())
    assert call.env["KUBECONFIG"] == str(app_ctx.kubeconfig)
    assert call.env["NAMESPACE"] == "aap-operator"
    assert (
        call.env["EDA_PLAYGROUND_STATE_DIR"]
        == (app_ctx.paths.state_dir / "eda-playground").as_posix()
    )
    assert app_ctx.config.get("addons.enabled") == ["eda-playground"]
    assert len(app_ctx.runner.calls) == 1


def test_enable_loads_safe_values_from_legacy_config(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(
        "aap_demo.addons.shell.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    app_ctx.paths.legacy_config_file.parent.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.legacy_config_file.write_text(
        "EDA_PLAYGROUND_IMAGE=eda-image\n"  # pragma: allowlist secret
        "EDA_PLAYGROUND_ALLOW_UNPINNED_IMAGE=true\n"  # pragma: allowlist secret
        "EDA_PLAYGROUND_TOKEN=do-not-pass\n",  # pragma: allowlist secret
        encoding="utf-8",
    )
    app_ctx.runner.ok(["bash", _deploy()], stdout="installed\n")

    get("eda-playground").enable(app_ctx, argparse.Namespace(addon="eda-playground"))

    env = app_ctx.runner.calls[0].env
    assert env["EDA_PLAYGROUND_IMAGE"] == "eda-image"
    assert env["EDA_PLAYGROUND_ALLOW_UNPINNED_IMAGE"] == "true"
    assert "EDA_PLAYGROUND_TOKEN" not in env


def test_process_environment_overrides_legacy_config(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(
        "aap_demo.addons.shell.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    app_ctx.paths.legacy_config_file.parent.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.legacy_config_file.write_text(
        "EDA_PLAYGROUND_IMAGE=from-file\n",  # pragma: allowlist secret
        encoding="utf-8",
    )
    app_ctx.env = {"EDA_PLAYGROUND_IMAGE": "from-environment"}
    app_ctx.runner.ok(["bash", _deploy()], stdout="installed\n")

    get("eda-playground").enable(app_ctx, argparse.Namespace(addon="eda-playground"))

    assert app_ctx.runner.calls[0].env["EDA_PLAYGROUND_IMAGE"] == "from-environment"


def test_eda_playground_scripts_are_bundled() -> None:
    root = Path(__file__).resolve().parents[2]
    assert (root / "addons/eda-playground/deploy.sh").is_file()
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert (  # pragma: allowlist secret
        '"addons/eda-playground" = "aap_demo/bundled/addons/' + 'eda-playground"' in text
    )
