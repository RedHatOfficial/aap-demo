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


def _broken_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bad = tmp_path / "config.yaml"
    bad.write_text("crc:\n  cpus: lots\n", encoding="utf-8")
    monkeypatch.setenv("AAP_DEMO_DIR", str(tmp_path))
    monkeypatch.setenv("AAP_DEMO_SKIP_MIGRATION", "1")
    monkeypatch.setattr(main_mod, "version_label", lambda: "9.9.9rc9")
    return bad


@pytest.mark.parametrize("flags", [["-q"], ["--quiet"], ["--output", "json"], ["--output=yaml"]])
def test_quiet_and_structured_errors_have_no_version_footer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], flags
) -> None:
    bad = _broken_config(tmp_path, monkeypatch)
    assert main_mod.main(["--config", str(bad), *flags, "status"], runner=FakeRunner()) == 2
    captured = capsys.readouterr()
    assert "9.9.9rc9" not in captured.err + captured.out


def test_the_quiet_environment_variable_drops_the_footer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = _broken_config(tmp_path, monkeypatch)
    monkeypatch.setenv("QUIET", "1")
    assert main_mod.main(["--config", str(bad), "status"], runner=FakeRunner()) == 2
    with pytest.raises(SystemExit):
        main_mod.main(["deploy", "--no-such-option"], runner=FakeRunner())
    captured = capsys.readouterr()
    assert "9.9.9rc9" not in captured.err + captured.out


def test_main_skips_the_footer_when_run_marks_the_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """run() marks errors from a quiet or json/yaml command; main honours it."""
    monkeypatch.setattr(main_mod, "version_label", lambda: "9.9.9rc9")

    def run(argv, **_kwargs):
        error = main_mod.AapDemoError("it broke")
        error.version_footer = False
        raise error

    monkeypatch.setattr(main_mod, "run", run)
    assert main_mod.main(["deploy", "-q"]) == 1
    assert "9.9.9rc9" not in capsys.readouterr().err


def test_usage_errors_end_with_the_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(main_mod, "version_label", lambda: "9.9.9rc9")
    with pytest.raises(SystemExit) as excinfo:
        main_mod.main(["deploy", "--no-such-option"], runner=FakeRunner())
    assert excinfo.value.code == 2
    err = capsys.readouterr().err
    assert "unrecognized arguments: --no-such-option" in err
    assert err.rstrip().splitlines()[-1].strip() == "aap-demo 9.9.9rc9"


def test_usage_errors_with_json_output_have_no_footer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(main_mod, "version_label", lambda: "9.9.9rc9")
    with pytest.raises(SystemExit):
        main_mod.main(["--output", "json", "deploy", "--no-such-option"], runner=FakeRunner())
    assert "9.9.9rc9" not in capsys.readouterr().err


def test_the_deploy_all_alias_is_announced_too() -> None:
    assert "deploy-all" in main_mod.ANNOUNCE_VERSION


def test_every_version_output_uses_the_same_label(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    info = version_mod.VersionInfo(
        version="9.9.9", source="test", install_mode="git", full_version="9.9.9+gabc1234"
    )
    assert info.label == "9.9.9+gabc1234"
    assert version_mod.VersionInfo(version="9.9.9", source="t", install_mode="package").label == (
        "9.9.9"
    )
    monkeypatch.setattr(version_mod, "version_info", lambda *_a, **_k: info)
    assert main_mod.version_label() == "9.9.9+gabc1234"
    assert version_mod.render_text(info).splitlines()[0] == "aap-demo 9.9.9+gabc1234"
    with pytest.raises(SystemExit):
        main_mod.main(["--version"])
    assert capsys.readouterr().out == "aap-demo 9.9.9+gabc1234\n"


def test_the_label_is_the_release_with_its_commit_when_there_is_one(monkeypatch) -> None:
    assert main_mod.version_label().startswith(__version__)

    def broken(*_args, **_kwargs):
        raise OSError("no git")

    monkeypatch.setattr(version_mod, "version_info", broken)
    assert main_mod.version_label() == __version__
