"""CLI surface parity with the bash tool.

``BASH_COMMANDS`` is the bash command set this CLI owns. ``--help`` must name
those commands and keep the ENVIRONMENT / EXAMPLES / REQUIREMENTS trailer.
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import List

import pytest
import yaml

from aap_demo.cli import ops
from aap_demo.cli.main import build_parser, run
from aap_demo.core.console import RecordingConsole

#: Command names from bash ``show_help`` that this CLI owns.
#: ``test`` was removed upstream (#184). ``fleet`` and ``wire`` stay bash-only
#: until the Python addon platform replaces them.
BASH_COMMANDS = [
    "deploy",
    "status",
    "clean",
    "watch",
    "redeploy",
    "idle",
    "diagnose",
    "must-gather",
    "enable",
    "disable",
    "redhat-status",
    "config",
    "update",
    "version",
    "help",
    "create",
    "destroy",
    "stop",
    "start",
    "ssh",
    "repair",
    "setup",
    "kubeconfig",
    "redeploy-all",
]

#: Aliases the bash dispatch case accepts.
BASH_ALIASES = {"rh-status": "redhat-status", "deploy-all": "deploy"}

#: New in the rewrite.
NEW_COMMANDS = [
    "addon",
    "playbooks",
    "gui",
    "completion",
    "oc",
    "fleet",
    "ocp-version-list",
    "trust-ca",
]


@pytest.fixture(scope="module")
def help_text() -> str:
    return build_parser().format_help()


@pytest.fixture(scope="module")
def subcommands() -> List[str]:
    import argparse

    parser = build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return list(action.choices)
    raise AssertionError("the root parser has no subparsers")


@pytest.mark.parametrize("command", BASH_COMMANDS)
def test_every_bash_command_exists(command: str, subcommands: List[str]) -> None:
    assert command in subcommands


@pytest.mark.parametrize("command", BASH_COMMANDS)
def test_every_bash_command_is_listed_in_help(command: str, help_text: str) -> None:
    assert command in help_text


@pytest.mark.parametrize("alias,target", sorted(BASH_ALIASES.items()))
def test_aliases_resolve(alias: str, target: str, subcommands: List[str]) -> None:
    assert alias in subcommands


@pytest.mark.parametrize("command", NEW_COMMANDS)
def test_new_commands_exist(command: str, subcommands: List[str]) -> None:
    assert command in subcommands


def test_trust_ca_command_invokes_ingress_import(app_ctx, monkeypatch) -> None:
    from aap_demo.cli import lifecycle
    from aap_demo.cluster.ingress_ca import InstallResult

    calls = []
    monkeypatch.setattr(
        lifecycle.ingress_ca,
        "install_result",
        lambda ctx: calls.append(ctx) or InstallResult("imported", True),
    )

    assert lifecycle.trust_ca(app_ctx, None) == 0
    assert calls == [app_ctx]


def test_trust_ca_reports_when_installation_is_disabled(app_ctx, monkeypatch) -> None:
    from aap_demo.cli import lifecycle

    app_ctx.config.set("trust.install_ca", False)

    assert lifecycle.trust_ca(app_ctx, None) == 0
    assert "trust.install_ca" in app_ctx.console.stderr
    assert app_ctx.runner.calls == []


@pytest.mark.parametrize(
    "output_format",
    ["json", "yaml"],
)
@pytest.mark.parametrize(
    ("status", "trusted", "expected_exit"),
    [
        ("already_trusted", True, 0),
        ("imported", True, 0),
        ("disabled", False, 0),
        ("needs_user_action", False, 1),
        ("unavailable", False, 1),
    ],
)
def test_trust_ca_emits_structured_outcome(
    app_ctx, monkeypatch, status: str, trusted: bool, expected_exit: int, output_format: str
) -> None:
    from aap_demo.cli import lifecycle

    outcome = SimpleNamespace(status=status, trusted=trusted, messages=("detail",))
    monkeypatch.setattr(lifecycle.ingress_ca, "install_result", lambda _ctx: outcome, raising=False)
    app_ctx.output = output_format
    app_ctx.console.structured = True

    assert lifecycle.trust_ca(app_ctx, None) == expected_exit
    parse = json.loads if output_format == "json" else yaml.safe_load
    assert parse(app_ctx.console.stdout) == {
        "status": status,
        "trusted": trusted,
        "messages": ["detail"],
    }


def test_trust_ca_cli_entry_uses_selected_cluster_preflight(tmp_path, monkeypatch) -> None:
    from aap_demo.cli import main as cli_main

    selected_kubeconfig = tmp_path / "crc-kubeconfig"
    observed = {}

    def setup_kubeconfig(ctx, *, guard=True):
        observed["context"] = ctx.kube_context
        observed["kubeconfig"] = ctx.kubeconfig_override
        observed["guard"] = guard

    monkeypatch.setattr(cli_main.preflight, "setup_kubeconfig", setup_kubeconfig)
    monkeypatch.setattr(cli_main.preflight, "warn_cluster_state", lambda _ctx: None)
    monkeypatch.setattr(cli_main.lifecycle, "trust_ca", lambda _ctx, _args: 0)

    result = run(
        ["--kubeconfig", str(selected_kubeconfig), "--context", "crc", "trust-ca"],
        env={"HOME": str(tmp_path), "AAP_DEMO_SKIP_MIGRATION": "1"},
    )

    assert result == 0
    assert observed == {
        "context": "crc",
        "kubeconfig": selected_kubeconfig,
        "guard": True,
    }


def test_help_carries_the_bash_trailer_sections(help_text: str) -> None:
    for block in ("ENVIRONMENT:", "EXAMPLES:", "REQUIREMENTS:"):
        assert block in help_text


def test_help_keeps_the_bash_examples(help_text: str) -> None:
    for example in (
        "aap-demo create",
        "aap-demo deploy",
        "aap-demo status",
        "aap-demo stop",
        "aap-demo start",
        "aap-demo ssh",
        "aap-demo oc cluster-info",
    ):
        assert example in help_text


def test_help_keeps_the_bash_requirements(help_text: str) -> None:
    assert "OpenShift Local" in help_text
    assert "libvirt-daemon" in help_text
    assert "kubectl" in help_text
    assert "pull-secret" in help_text
    assert "~/.config/aap-demo/pull-secret.txt" in help_text
    assert "used automatically" in help_text


def test_help_title_matches_bash(help_text: str) -> None:
    assert "aap-demo - Deploy AAP 2.7 to OpenShift Local" in help_text


# -- global option parity -------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["--context=foo", "version"],
        ["--context", "foo", "version"],
        ["--kubeconfig=/tmp/kc", "version"],
        ["--kubeconfig", "/tmp/kc", "version"],
        ["-n", "other", "version"],
        ["--namespace=other", "version"],
    ],
)
def test_both_equals_and_space_forms_parse(argv: List[str]) -> None:
    build_parser().parse_args(argv)


def test_branch_flag_is_gone() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--branch", "main", "version"])


@pytest.mark.parametrize(
    "oc_args",
    [
        ["get", "pods", "-n", "aap", "--context", "other"],
        ["-n", "aap", "get", "pods"],
        ["--request-timeout=5s", "get", "nodes"],
        ["--kubeconfig", "other.yaml", "get", "nodes"],
        ["--help"],
        ["exec", "pod", "--", "echo", "--verbose"],
    ],
)
def test_oc_forwards_its_flags_instead_of_treating_them_as_aap_demo_options(oc_args) -> None:
    args = build_parser().parse_args(["--context", "demo", "oc", *oc_args])
    assert args.command == "oc"
    assert args.context == "demo"
    assert args.oc_args == oc_args


def test_oc_payload_cannot_select_the_wrapper_config(tmp_path, monkeypatch) -> None:
    child_config = tmp_path / "child.yaml"
    child_config.write_text("[invalid aap-demo YAML")
    payload = ["exec", "pod", "--", "client", "--config", str(child_config)]
    forwarded = []
    monkeypatch.setattr(ops.oc_mod, "exec_oc", lambda _path, args, **_kw: forwarded.extend(args))

    result = run(
        ["-n", "oc", "oc", *payload],
        env={"HOME": str(tmp_path), "AAP_DEMO_DIR": str(tmp_path / "app"), "QUIET": "1"},
    )
    assert result == 0
    assert forwarded == payload


def test_oc_payload_cannot_select_the_aap_config(tmp_path, monkeypatch) -> None:
    broken = tmp_path / "oc payload.yaml"
    broken.write_text("not: [yaml", encoding="utf-8")
    received = []
    from aap_demo.cli import ops

    monkeypatch.setattr(ops, "oc", lambda _ctx, args: received.extend(args.oc_args) or 0)
    payload = ["exec", "pod", "--", "command", "--config", str(broken)]
    # The first "oc" is a global option's value, the second is the subcommand.
    assert (
        run(
            ["--context", "oc", "oc", *payload],
            env={"AAP_DEMO_DIR": str(tmp_path), "QUIET": "true"},
        )
        == 0
    )
    assert received == payload


def test_unknown_command_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as excinfo:
        build_parser().parse_args(["nonesuch"])
    assert excinfo.value.code == 2


# -- dispatch ---------------------------------------------------------------


def test_no_args_shows_the_welcome_banner(tmp_path, capsys) -> None:
    rc = run([], env={"AAP_DEMO_DIR": str(tmp_path), "QUIET": ""})
    out = capsys.readouterr().out
    assert rc == 0
    assert "aap-demo - Deploy AAP 2.7 to OpenShift Local" in out
    assert "aap-demo create" in out
    assert "pull-secret.txt" in out
    assert "config set pull-secret" in out


def test_welcome_names_the_xdg_pull_secret(tmp_path, capsys) -> None:
    home = tmp_path / "home"
    home.mkdir()
    rc = run([], env={"HOME": str(home), "QUIET": ""})
    out = capsys.readouterr().out
    assert rc == 0
    assert "~/.config/aap-demo/pull-secret.txt" in out
    assert "config set pull-secret" in out


def test_welcome_skips_the_pull_secret_hint_when_the_file_is_already_there(
    tmp_path, capsys
) -> None:
    (tmp_path / "pull-secret.txt").write_text("{}\n")
    rc = run([], env={"AAP_DEMO_DIR": str(tmp_path), "HOME": str(tmp_path), "QUIET": ""})
    out = capsys.readouterr().out
    assert rc == 0
    assert "Save it as" not in out


def test_quiet_silences_the_welcome_banner(tmp_path, capsys) -> None:
    rc = run([], env={"AAP_DEMO_DIR": str(tmp_path), "QUIET": "1"})
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out == ""
    assert captured.err == ""


def test_help_command_prints_help(tmp_path, capsys) -> None:
    rc = run(["help"], env={"AAP_DEMO_DIR": str(tmp_path)})
    assert rc == 0
    assert "<COMMAND>" in capsys.readouterr().out


def test_version_command_reports_the_package_version(tmp_path, capsys) -> None:
    from aap_demo import __version__

    rc = run(["version"], env={"AAP_DEMO_DIR": str(tmp_path)})
    assert rc == 0
    assert __version__ in capsys.readouterr().out


def test_version_command_supports_json(tmp_path, capsys) -> None:
    import json

    rc = run(["--output", "json", "version"], env={"AAP_DEMO_DIR": str(tmp_path)})
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["version"]


@pytest.mark.parametrize(
    "command",
    # deploy/redeploy/clean/setup left this list; they now reach a
    # real cluster and are covered by tests/unit/test_cluster_deploy.py.
    ["gui"],
)
def test_unported_commands_fail_cleanly(command: str, tmp_path, capsys) -> None:
    """A skeleton command must say so, not pretend to succeed."""
    from aap_demo.cli.main import main

    rc = main([command, "--config", str(tmp_path / "c.yaml")])
    assert rc == 1
    assert "not yet implemented" in capsys.readouterr().err


def test_set_requires_key_value(tmp_path, capsys, monkeypatch) -> None:
    from aap_demo.cli.main import main

    monkeypatch.setenv("AAP_DEMO_DIR", str(tmp_path))
    rc = main(["--set", "BROKEN", "version"])
    assert rc == 2
    assert "KEY=VALUE" in capsys.readouterr().err


def test_console_ascii_fallback_when_the_stream_cannot_encode() -> None:
    from aap_demo.core.console import ASCII_GLYPHS, Console

    stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    console = Console(stdout=stream, env={})
    assert console.glyphs == ASCII_GLYPHS


def test_diagnose_report_is_safe_for_cp1252_stream() -> None:
    from aap_demo.core.console import Console
    from aap_demo.diagnostics.checks import DiagnoseReport
    from aap_demo.diagnostics.report import render_text

    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    render_text(Console(stdout=stream, stderr=stream, color=False), DiagnoseReport())
    stream.flush()
    assert "=" * 37 in stream.buffer.getvalue().decode("cp1252")


def test_recording_console_captures_streams() -> None:
    console = RecordingConsole()
    console.success("done")
    console.warn("careful")
    assert "done" in console.stdout
    assert "careful" in console.stderr


def test_diagnose_accepts_ai_flag() -> None:
    args = build_parser().parse_args(["diagnose", "--ai"])
    assert args.ai is True
    assert args.command == "diagnose"
