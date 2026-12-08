"""Long cluster commands and every error name the aap-demo release that ran."""

from __future__ import annotations

from pathlib import Path

import pytest

from aap_demo import __version__
from aap_demo.cli import main as main_mod
from aap_demo.core import version as version_mod
from aap_demo.exec.runner import FakeRunner


@pytest.mark.parametrize("command", sorted(main_mod.ANNOUNCE_VERSION))
def test_long_cluster_commands_start_with_the_version(app_ctx, monkeypatch, command) -> None:
    monkeypatch.setattr(main_mod, "version_label", lambda: "9.9.9rc9")
    main_mod._announce_version(app_ctx, command)
    assert "aap-demo 9.9.9rc9" in app_ctx.console.stderr
    assert "9.9.9rc9" not in app_ctx.console.stdout


@pytest.mark.parametrize("command", ["status", "version", "config", "kubeconfig", ""])
def test_quick_commands_do_not(app_ctx, monkeypatch, command) -> None:
    monkeypatch.setattr(main_mod, "version_label", lambda: "9.9.9rc9")
    main_mod._announce_version(app_ctx, command)
    assert "9.9.9rc9" not in app_ctx.console.stderr + app_ctx.console.stdout


@pytest.mark.parametrize("output", ["json", "yaml"])
def test_structured_output_stays_clean(app_ctx, monkeypatch, output) -> None:
    monkeypatch.setattr(main_mod, "version_label", lambda: "9.9.9rc9")
    app_ctx.output = output
    main_mod._announce_version(app_ctx, "deploy")
    assert "9.9.9rc9" not in app_ctx.console.stderr + app_ctx.console.stdout


def test_quiet_skips_it(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(main_mod, "version_label", lambda: "9.9.9rc9")
    app_ctx.config.set("core.quiet", True)
    main_mod._announce_version(app_ctx, "deploy")
    assert "9.9.9rc9" not in app_ctx.console.stderr + app_ctx.console.stdout


def test_every_error_ends_with_the_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "config.yaml"
    bad.write_text("crc:\n  cpus: lots\n", encoding="utf-8")
    monkeypatch.setenv("AAP_DEMO_DIR", str(tmp_path))
    monkeypatch.setenv("AAP_DEMO_SKIP_MIGRATION", "1")
    monkeypatch.setattr(main_mod, "version_label", lambda: "9.9.9rc9")

    assert main_mod.main(["--config", str(bad), "status"], runner=FakeRunner()) == 2

    err = capsys.readouterr().err
    assert "cpus" in err
    assert err.rstrip().splitlines()[-1].strip() == "aap-demo 9.9.9rc9"


def test_the_label_is_the_release_with_its_commit_when_there_is_one(monkeypatch) -> None:
    assert main_mod.version_label().startswith(__version__)

    def broken(*_args, **_kwargs):
        raise OSError("no git")

    monkeypatch.setattr(version_mod, "version_info", broken)
    assert main_mod.version_label() == __version__
