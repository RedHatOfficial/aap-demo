"""`aap-demo enable product-demos` runs the bash installer and records the addon."""

from __future__ import annotations

import argparse
import os
import stat
from pathlib import Path

import pytest

from aap_demo.addons import OLDER_COMMAND_GUIDE, get, names, needs_cluster
from aap_demo.addons.ao import llm
from aap_demo.addons.shell import (
    BUNDLED_ADDON_DIRS,
    GALAXY_TOKEN_PREFIX,
    PARTIAL_MARKER,
    scripts_root,
    wire_script,
)
from aap_demo.cli.main import _addon_needs_cluster
from aap_demo.core.errors import AddonError, PrerequisiteError
from aap_demo.exec.runner import CompletedCommand

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fleet_preflight(monkeypatch: pytest.MonkeyPatch, app_ctx) -> None:
    monkeypatch.setattr(
        "aap_demo.addons.shell.discover_fleet_host", lambda ctx: "fleet-ubi9", raising=False
    )
    AO_CALLS.clear()

    def record(self, ctx, args):
        AO_CALLS.append(
            {
                "fleet_host": args.fleet_host,
                "provider": llm.settings(ctx).provider,
                "model": llm.settings(ctx).model,
            }
        )
        return 0

    monkeypatch.setattr("aap_demo.addons.ao.AoAddon.enable", record)


#: Native AO enables started by product-demos (ADR-045).
AO_CALLS: list = []


def test_missing_fleet_warns_and_continues_when_confirmed(app_ctx, monkeypatch) -> None:
    from aap_demo.addons.product_demos_fleet import NoFleetHostError

    _present_tools(monkeypatch)
    monkeypatch.setattr(
        "aap_demo.addons.shell.discover_fleet_host",
        lambda ctx: (_ for _ in ()).throw(NoFleetHostError("no Fleet host")),
    )
    monkeypatch.setattr("aap_demo.addons.shell.prompts.can_ask", lambda env: True)
    monkeypatch.setattr("aap_demo.addons.shell.prompts.confirm", lambda question: True)
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.ok(["bash", str(wire_script())])
    get("product-demos").enable(app_ctx, argparse.Namespace())
    assert "AAP_DEMO_FLEET_HOST" not in app_ctx.runner.calls[0].env
    assert AO_CALLS == []
    assert "product-demos" in app_ctx.config.get("addons.enabled")


def test_missing_fleet_declined_stops_before_install(app_ctx, monkeypatch) -> None:
    from aap_demo.addons.product_demos_fleet import NoFleetHostError

    _present_tools(monkeypatch)
    monkeypatch.setattr(
        "aap_demo.addons.shell.discover_fleet_host",
        lambda ctx: (_ for _ in ()).throw(NoFleetHostError("no Fleet host")),
    )
    monkeypatch.setattr("aap_demo.addons.shell.prompts.can_ask", lambda env: True)
    monkeypatch.setattr("aap_demo.addons.shell.prompts.confirm", lambda question: False)
    get("product-demos").enable(app_ctx, argparse.Namespace())
    assert app_ctx.runner.calls == []
    assert "product-demos" not in (app_ctx.config.get("addons.enabled") or [])


def test_missing_fleet_noninteractive_continues_with_warning(app_ctx, monkeypatch) -> None:
    from aap_demo.addons.product_demos_fleet import NoFleetHostError

    _present_tools(monkeypatch)
    app_ctx.env["AAP_DEMO_FLEET_HOST"] = "stale"

    def unavailable(ctx):
        raise NoFleetHostError("no Fleet host")

    monkeypatch.setattr("aap_demo.addons.shell.discover_fleet_host", unavailable)
    monkeypatch.setattr("aap_demo.addons.shell.prompts.can_ask", lambda env: False)
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.ok(["bash", str(wire_script())])
    get("product-demos").enable(app_ctx, argparse.Namespace())
    assert "AAP_DEMO_FLEET_HOST" not in app_ctx.runner.calls[0].env
    assert AO_CALLS == []
    assert "aap-demo enable fleet" in app_ctx.console.stderr


def test_fleet_inspection_errors_are_not_hidden(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)

    def unavailable(ctx):
        raise AddonError("could not inspect Fleet pods")

    monkeypatch.setattr("aap_demo.addons.shell.discover_fleet_host", unavailable)
    with pytest.raises(AddonError, match="could not inspect Fleet pods"):
        get("product-demos").enable(app_ctx, argparse.Namespace())
    assert app_ctx.runner.calls == []


def test_product_demos_automatically_enables_ao(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.ok(["bash", str(wire_script())])
    get("product-demos").enable(app_ctx, argparse.Namespace())
    assert AO_CALLS == [
        {"fleet_host": "fleet-ubi9", "provider": "none", "model": AO_CALLS[0]["model"]}
    ]
    assert "AO_LLM_PROVIDER" not in app_ctx.env  # the caller's context is unchanged


def test_product_demos_does_not_record_success_when_ao_fails(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.ok(["bash", str(wire_script())])

    def fail_ao(ctx, env):
        raise AddonError("Automation Orchestrator setup failed")

    monkeypatch.setattr("aap_demo.addons.shell._enable_ao", fail_ao)
    with pytest.raises(AddonError, match="Automation Orchestrator setup failed"):
        get("product-demos").enable(app_ctx, argparse.Namespace())
    assert "product-demos" not in app_ctx.config.get("addons.enabled")


def test_product_demos_preserves_saved_ao_provider(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.paths.legacy_config_file.parent.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.legacy_config_file.write_text(
        "AO_LLM_PROVIDER=external\nAO_LLM_MODEL=existing-model\n",  # pragma: allowlist secret
        encoding="utf-8",
    )
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.ok(["bash", str(wire_script())])
    get("product-demos").enable(app_ctx, argparse.Namespace())
    assert AO_CALLS[-1]["provider"] == "external"
    assert AO_CALLS[-1]["model"] == "existing-model"


def _present_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "aap_demo.addons.shell.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    monkeypatch.setattr("aap_demo.addons.shell.find_bash", lambda _which=None: "bash")


def _deploy(name: str) -> str:
    return str(scripts_root() / name / "deploy.sh")


def _token_files(app_ctx) -> list:
    state = app_ctx.paths.state_dir
    return sorted(state.glob(GALAXY_TOKEN_PREFIX + "*")) if state.exists() else []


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


def test_checkout_scripts_are_the_ones_enable_runs() -> None:
    root = scripts_root()
    assert root == REPO_ROOT / "addons"
    assert (root / "product-demos" / "deploy.sh").is_file()
    assert (root / "product-demos-base" / "lib.sh").is_file()
    assert wire_script().is_file()


def test_pyproject_ships_every_product_demo_installer() -> None:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for name in BUNDLED_ADDON_DIRS:
        assert f'"addons/{name}"' in text
        assert (REPO_ROOT / "addons" / name / "deploy.sh").is_file()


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


def test_enable_with_no_name_lists_fleet_and_product_demos() -> None:
    assert names() == [
        "ao",
        "eda-playground",
        "fleet",
        "mcp-server",
        "ollama",
        "opa",
        "product-demo-satellite",
        "product-demos",
    ]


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
    with pytest.raises(AddonError, match="implemented addons") as excinfo:
        get("portal")
    assert "aap-demo-v1 enable portal" in (excinfo.value.hint or "")
    assert OLDER_COMMAND_GUIDE in (excinfo.value.hint or "")
    assert app_ctx.runner.calls == []


def test_missing_jq_stops_before_the_installer(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr("aap_demo.addons.shell.shutil.which", lambda name: None)
    monkeypatch.setattr("aap_demo.addons.shell.platform.system", lambda: "Linux")

    with pytest.raises(PrerequisiteError, match="jq"):
        get("product-demos").enable(app_ctx, argparse.Namespace(addon="product-demos"))

    assert app_ctx.runner.calls == []
    assert "product-demos" not in (app_ctx.config.get("addons.enabled") or [])


def test_enable_runs_the_installer_and_records_it(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.runner.ok(["bash", _deploy("product-demos")], stdout="installed\n")
    app_ctx.runner.ok(["bash", str(wire_script())], stdout="wired\n")

    assert get("product-demos").enable(app_ctx, argparse.Namespace(addon="product-demos")) == 0

    deploy_call, wire_call = app_ctx.runner.calls
    assert deploy_call.argv == ("bash", _deploy("product-demos"))
    assert deploy_call.env["KUBECONFIG"] == str(app_ctx.kubeconfig)
    assert deploy_call.env["NAMESPACE"] == "aap-operator"
    assert deploy_call.env["AAP_DEMO_FLEET_HOST"] == "fleet-ubi9"
    assert deploy_call.env["AAP_DEMO_WIRE_AFTER_DEPLOY"] == "0"
    assert wire_call.argv[0:2] == ("bash", str(wire_script()))
    assert Path(wire_call.argv[2]) == scripts_root() / "product-demos-base" / "lib.sh"
    assert [call["fleet_host"] for call in AO_CALLS] == ["fleet-ubi9"]
    assert app_ctx.config.get("addons.enabled") == ["product-demos", "product-demos-base"]
    assert "Product demos installed" in app_ctx.console.stdout
    assert _token_files(app_ctx) == []


def test_enable_passes_domain_selection_and_a_galaxy_token(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.env = {"PRODUCT_DEMOS_DOMAINS": "linux cloud"}
    app_ctx.secrets.set("galaxy-token", "offline-token")
    seen = {}

    def _see_token(args):
        call = app_ctx.runner.calls[-1]
        token_path = Path(call.env["GALAXY_TOKEN_FILE"])
        seen["token"] = token_path.read_text(encoding="utf-8")
        seen["name"] = token_path.name
        seen["mode"] = stat.S_IMODE(token_path.stat().st_mode)
        assert "offline-token" not in " ".join(args)
        return CompletedCommand(argv=tuple(args), returncode=0)

    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.register(["bash", str(wire_script())], _see_token)

    get("product-demos").enable(
        app_ctx,
        argparse.Namespace(addon="product-demos", addon_args=["--ignored"]),
    )

    deploy_call = app_ctx.runner.calls[0]
    assert deploy_call.argv[-1] == "--ignored"
    assert deploy_call.env["PRODUCT_DEMOS_DOMAINS"] == "linux cloud"
    assert seen["token"] == "offline-token\n"
    assert seen["name"].startswith(GALAXY_TOKEN_PREFIX)
    # Windows reports DOS attributes, not Unix mode 0600.
    if os.name != "nt":
        assert seen["mode"] == 0o600
    assert _token_files(app_ctx) == []


def test_wire_removes_token_when_compatibility_file_setup_fails(app_ctx, monkeypatch) -> None:
    import aap_demo.addons.shell as shell

    app_ctx.secrets.set("galaxy-token", "offline-token")
    monkeypatch.setattr(shell, "find_bash", lambda _which=None: "bash")
    monkeypatch.setattr(shell, "use_oc_for_kubectl", lambda **_kwargs: True)

    def fail_named_temporary_file(**_kwargs):
        raise OSError("temp file unavailable")

    monkeypatch.setattr(shell.tempfile, "NamedTemporaryFile", fail_named_temporary_file)

    with pytest.raises(OSError, match="temp file unavailable"):
        shell._wire(app_ctx, {})

    assert _token_files(app_ctx) == []


def test_wire_closes_compatibility_file_before_removing_token(app_ctx, monkeypatch) -> None:
    import aap_demo.addons.shell as shell

    app_ctx.secrets.set("galaxy-token", "offline-token")
    monkeypatch.setattr(shell, "find_bash", lambda _which=None: "bash")
    monkeypatch.setattr(shell, "use_oc_for_kubectl", lambda **_kwargs: True)
    real_named_temporary_file = shell.tempfile.NamedTemporaryFile
    open_files = []

    class FailingWrite:
        def __init__(self, **kwargs):
            self.handle = real_named_temporary_file(**kwargs)
            self.name = self.handle.name
            open_files.append(self)

        def write(self, _value):
            raise OSError("compatibility file write failed")

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

        def close(self):
            self.handle.close()

    monkeypatch.setattr(shell.tempfile, "NamedTemporaryFile", FailingWrite)

    try:
        with pytest.raises(OSError):
            shell._wire(app_ctx, {})
        assert _token_files(app_ctx) == []
    finally:
        for handle in open_files:
            handle.close()


def test_locked_keyring_does_not_fail_a_finished_install(app_ctx, monkeypatch) -> None:
    import keyring.errors

    _present_tools(monkeypatch)

    def locked(_name: str) -> str:
        raise keyring.errors.KeyringLocked("login keychain is locked")

    monkeypatch.setattr(app_ctx.secrets, "get", locked)
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.ok(["bash", str(wire_script())])

    assert get("product-demos").enable(app_ctx, argparse.Namespace()) == 0

    assert "product-demos" in (app_ctx.config.get("addons.enabled") or [])
    assert "GALAXY_TOKEN_FILE" not in (app_ctx.runner.calls[1].env or {})
    assert "KeyringLocked" in app_ctx.console.stderr
    assert "Product demos installed" in app_ctx.console.stdout
    assert app_ctx.runner.calls[1].argv[0:2] == ("bash", str(wire_script()))


def test_failed_enable_does_not_record_or_wire(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.runner.fail(["bash", _deploy("product-demos")], stderr="job failed")

    with pytest.raises(AddonError, match="enable product-demos failed"):
        get("product-demos").enable(app_ctx, argparse.Namespace())

    assert app_ctx.runner.commands == [f"bash {_deploy('product-demos')}"]
    assert app_ctx.config.get("addons.enabled") == []


def test_failed_rerun_keeps_an_addon_that_was_already_enabled(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.config.set("addons.enabled", ["product-demos", "product-demos-base"])
    app_ctx.config.save()
    app_ctx.runner.fail(["bash", _deploy("product-demos")])

    with pytest.raises(AddonError):
        get("product-demos").enable(app_ctx, argparse.Namespace())

    assert app_ctx.config.get("addons.enabled") == ["product-demos", "product-demos-base"]
    assert app_ctx.runner.calls[0].env["AAP_DEMO_ENABLED_ADDONS"] == (
        "product-demos product-demos-base"
    )


def test_domain_enable_is_accepted(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.runner.ok(["bash", _deploy("product-demo-linux")])
    app_ctx.runner.ok(["bash", str(wire_script())])

    assert get("product-demo-linux").enable(app_ctx, argparse.Namespace()) == 0

    assert app_ctx.config.get("addons.enabled") == [
        "product-demo-linux",
        "product-demos-base",
    ]
    assert "product-demo-linux" not in names()


@pytest.mark.parametrize("name", ["product-demos", "product-demo-linux", "product-demos-base"])
def test_disable_needs_only_bash(app_ctx, monkeypatch, name) -> None:
    monkeypatch.setattr(
        "aap_demo.addons.shell.shutil.which",
        lambda tool: "/bin/bash" if tool == "bash" else None,
    )
    monkeypatch.setattr("aap_demo.addons.shell.find_bash", lambda _which=None: "bash")
    app_ctx.runner.ok(["bash", _deploy(name), "--delete"])

    assert get(name).disable(app_ctx, argparse.Namespace()) == 0
    assert app_ctx.runner.calls[0].argv == ("bash", _deploy(name), "--delete")


def test_disable_without_bash_names_only_bash(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr("aap_demo.addons.shell.shutil.which", lambda tool: None)
    monkeypatch.setattr("aap_demo.addons.shell.find_bash", lambda _which=None: None)

    with pytest.raises(PrerequisiteError, match="need bash$"):
        get("product-demos").disable(app_ctx, argparse.Namespace())
    assert app_ctx.runner.calls == []


@pytest.mark.parametrize("name", ["product-demos", "product-demo-satellite", "eda-playground"])
def test_bash_addons_on_windows_without_bash_say_not_available_yet(
    app_ctx, monkeypatch, name
) -> None:
    monkeypatch.setattr("aap_demo.addons.shell.shutil.which", lambda tool: None)
    monkeypatch.setattr("aap_demo.addons.shell.platform.system", lambda: "Windows")

    with pytest.raises(PrerequisiteError, match="not available on Windows yet") as excinfo:
        get(name).enable(app_ctx, argparse.Namespace(addon_args=[]))
    assert "Install bash" not in (excinfo.value.hint or "")
    assert app_ctx.runner.calls == []


def test_bash_addons_on_windows_with_bash_still_run(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(
        "aap_demo.addons.shell.shutil.which",
        lambda tool: "C:/Git/bin/bash.exe" if tool == "bash" else None,
    )
    monkeypatch.setattr("aap_demo.addons.shell.platform.system", lambda: "Windows")
    app_ctx.runner.ok(["bash", _deploy("product-demos"), "--delete"])

    assert get("product-demos").disable(app_ctx, argparse.Namespace()) == 0


def test_disable_removes_only_the_named_addon(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.config.set("addons.enabled", ["product-demos", "product-demos-base", "fleet"])
    app_ctx.config.save()
    app_ctx.runner.ok(["bash", _deploy("product-demos"), "--delete"])

    assert get("product-demos").disable(app_ctx, argparse.Namespace()) == 0

    assert app_ctx.runner.calls[0].argv == ("bash", _deploy("product-demos"), "--delete")
    assert app_ctx.config.get("addons.enabled") == ["product-demos-base", "fleet"]
    assert "product-demos disabled" in app_ctx.console.stdout


def test_wiring_failure_still_leaves_the_addon_enabled(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.fail(["bash", str(wire_script())], stderr="wire failed")

    assert get("product-demos").enable(app_ctx, argparse.Namespace()) == 0

    assert "product-demos" in app_ctx.config.get("addons.enabled")
    assert "credential wiring did not finish" in app_ctx.console.stderr


def test_token_file_is_created_0600_not_chmodded_later(app_ctx, monkeypatch) -> None:
    """The token file never exists with a wider mode, even under a permissive umask."""
    if os.name == "nt":
        pytest.skip("Windows reports DOS attributes, not Unix mode bits")
    _present_tools(monkeypatch)
    app_ctx.secrets.set("galaxy-token", "offline-token")
    monkeypatch.setattr(
        "pathlib.Path.chmod",
        lambda *_a, **_k: pytest.fail("the token file must not need a chmod"),
    )
    seen = {}

    def _see_token(args):
        token_path = Path(app_ctx.runner.calls[-1].env["GALAXY_TOKEN_FILE"])
        seen["mode"] = stat.S_IMODE(token_path.stat().st_mode)
        return CompletedCommand(argv=tuple(args), returncode=0)

    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.register(["bash", str(wire_script())], _see_token)
    old_umask = os.umask(0o022)
    try:
        assert get("product-demos").enable(app_ctx, argparse.Namespace()) == 0
    finally:
        os.umask(old_umask)

    assert seen["mode"] == 0o600
    assert _token_files(app_ctx) == []


def test_token_write_failure_does_not_fail_a_finished_install(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.secrets.set("galaxy-token", "offline-token")

    def no_space(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("aap_demo.addons.shell.tempfile.mkstemp", no_space)
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.ok(["bash", str(wire_script())])

    assert get("product-demos").enable(app_ctx, argparse.Namespace()) == 0

    assert "product-demos" in (app_ctx.config.get("addons.enabled") or [])
    assert "GALAXY_TOKEN_FILE" not in (app_ctx.runner.calls[1].env or {})
    assert "No space left on device" in app_ctx.console.stderr
    assert "Galaxy credentials were not updated" in app_ctx.console.stderr
    assert "Product demos installed" in app_ctx.console.stdout


def test_token_is_removed_when_the_write_fails_partway(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.secrets.set("galaxy-token", "offline-token")

    class _Broken:
        def __init__(self, fd, _mode):
            os.close(fd)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def write(self, _data):
            raise OSError(5, "Input/output error")

    monkeypatch.setattr("aap_demo.addons.shell.os.fdopen", _Broken)
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.ok(["bash", str(wire_script())])

    assert get("product-demos").enable(app_ctx, argparse.Namespace()) == 0

    assert "GALAXY_TOKEN_FILE" not in (app_ctx.runner.calls[1].env or {})
    assert "Input/output error" in app_ctx.console.stderr
    assert _token_files(app_ctx) == []


def _partial_installer(app_ctx, failed: str):
    """The installer marks a partial install in its result file and exits 1."""

    def _run(args):
        marker = Path(app_ctx.runner.calls[-1].env["AAP_DEMO_RESULT_FILE"])
        marker.write_text(f"{PARTIAL_MARKER} {failed}\n", encoding="utf-8")
        return CompletedCommand(argv=tuple(args), returncode=1, stderr="domains failed")

    return _run


def _result_files(app_ctx) -> list:
    state = app_ctx.paths.state_dir
    return sorted(state.glob(".addon-result.*")) if state.exists() else []


def test_partial_install_is_recorded_and_wired_then_reported(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.runner.register(
        ["bash", _deploy("product-demos")], _partial_installer(app_ctx, "windows network")
    )
    app_ctx.runner.ok(["bash", str(wire_script())])

    with pytest.raises(AddonError, match="these demo domains failed: windows, network"):
        get("product-demos").enable(app_ctx, argparse.Namespace())

    # The base and the domains that worked are in AAP, so disable must see them.
    assert app_ctx.config.get("addons.enabled") == ["product-demos", "product-demos-base"]
    assert app_ctx.runner.calls[1].argv[0:2] == ("bash", str(wire_script()))
    assert "Product demos installed" not in app_ctx.console.stdout
    assert _result_files(app_ctx) == []


@pytest.mark.parametrize("returncode", [1, 3])
def test_a_failure_without_the_marker_is_not_recorded(app_ctx, monkeypatch, returncode) -> None:
    """The exit code alone never means partial: under set -e anything can exit 3."""
    _present_tools(monkeypatch)
    app_ctx.runner.fail(["bash", _deploy("product-demos")], returncode=returncode)

    with pytest.raises(AddonError, match="enable product-demos failed"):
        get("product-demos").enable(app_ctx, argparse.Namespace())

    assert app_ctx.config.get("addons.enabled") == []
    assert len(app_ctx.runner.calls) == 1
    assert _result_files(app_ctx) == []


def test_disable_gets_no_result_file(app_ctx, monkeypatch) -> None:
    _present_tools(monkeypatch)
    app_ctx.config.set("addons.enabled", ["product-demos", "product-demos-base"])
    app_ctx.runner.fail(["bash", _deploy("product-demos"), "--delete"])

    with pytest.raises(AddonError, match="disable product-demos failed"):
        get("product-demos").disable(app_ctx, argparse.Namespace())

    assert "AAP_DEMO_RESULT_FILE" not in (app_ctx.runner.calls[0].env or {})
    assert app_ctx.config.get("addons.enabled") == ["product-demos", "product-demos-base"]


def test_installer_marks_only_the_partial_branch() -> None:
    script = (scripts_root() / "product-demos" / "deploy.sh").read_text(encoding="utf-8")
    assert script.count('"$AAP_DEMO_RESULT_FILE"') == 1
    assert f"printf '{PARTIAL_MARKER} %s" in script
    assert "exit 3" not in script


def test_installers_keep_the_collection_async_waits() -> None:
    """Zero async retries let workflow nodes be created before their workflow (Windows)."""
    for path in sorted(scripts_root().glob("product-demo*/**/*.sh")):
        assert "async_retries" not in path.read_text(encoding="utf-8"), path


def test_an_unexpected_credential_store_error_is_not_hidden(app_ctx, monkeypatch) -> None:
    """Only keyring errors are optional. A bug in the lookup still surfaces."""
    _present_tools(monkeypatch)

    def broken(_name: str) -> str:
        raise RuntimeError("bug in the lookup")

    monkeypatch.setattr(app_ctx.secrets, "get", broken)
    app_ctx.runner.ok(["bash", _deploy("product-demos")])
    app_ctx.runner.ok(["bash", str(wire_script())])

    with pytest.raises(RuntimeError, match="bug in the lookup"):
        get("product-demos").enable(app_ctx, argparse.Namespace())


def test_older_command_guide_link_points_at_a_real_page() -> None:
    relative = OLDER_COMMAND_GUIDE.split("/blob/main/", 1)[1]
    assert (REPO_ROOT / relative).is_file()
