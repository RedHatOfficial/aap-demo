"""The CommandRunner seam and its FakeRunner double."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from aap_demo.core.errors import AapDemoError, PrerequisiteError
from aap_demo.core.events import EventEmitter, ListSink
from aap_demo.exec.runner import (
    CommandFailed,
    CompletedCommand,
    FakeRunner,
    SubprocessRunner,
    command_argv_for_platform,
)

# -- FakeRunner -------------------------------------------------------------


def test_registered_prefix_matches() -> None:
    runner = FakeRunner().ok("kubectl get pods", stdout="no resources")
    result = runner.run(["kubectl", "get", "pods", "-n", "aap-operator"])
    assert result.ok and result.stdout == "no resources"


def test_unregistered_invocation_fails_the_test() -> None:
    runner = FakeRunner().ok("kubectl get pods")
    with pytest.raises(AssertionError, match="unregistered command"):
        runner.run(["oc", "adm", "policy", "add-scc-to-group"])


def test_wildcard_token_matches_anything() -> None:
    runner = FakeRunner().ok(["oc", "adm", "policy", "add-scc-to-group", "*", "*"])
    assert runner.run(
        ["oc", "adm", "policy", "add-scc-to-group", "anyuid", "system:serviceaccounts:aap-operator"]
    ).ok


def test_regex_token_matches() -> None:
    runner = FakeRunner().ok(["kubectl", "get", "~^(pods|pvc)$"])
    assert runner.run(["kubectl", "get", "pvc"]).ok


def test_kubectl_uses_oc_when_kubectl_is_missing() -> None:
    def which(name: str) -> str | None:
        return "C:/Program Files/OpenShift/oc.exe" if name == "oc" else None

    assert command_argv_for_platform(["kubectl", "get", "pods"], which=which) == [
        "C:/Program Files/OpenShift/oc.exe",
        "get",
        "pods",
    ]


def test_kubectl_is_preferred_over_oc_when_both_are_installed() -> None:
    def which(name: str) -> str | None:
        return {"kubectl": "/usr/local/bin/kubectl", "oc": "/usr/local/bin/oc"}[name]

    assert command_argv_for_platform(["kubectl", "get", "pods"], which=which) == [
        "kubectl",
        "get",
        "pods",
    ]


def test_non_kubectl_commands_are_left_alone() -> None:
    def which(name: str) -> str | None:
        return "/usr/local/bin/oc" if name == "oc" else None

    assert command_argv_for_platform(["crc", "start"], which=which) == ["crc", "start"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("source", ["path", "bundle", "both", "two_oc"])
def test_kubectl_resolution_uses_child_environment(tmp_path, monkeypatch, stream, source):
    parent = tmp_path / "parent"
    child = tmp_path / "child bin"
    bundle = tmp_path / ".crc" / "bin" / "oc"
    for directory in (parent, child, bundle):
        directory.mkdir(parents=True)
    kubectl, oc = ("kubectl.exe", "oc.exe") if os.name == "nt" else ("kubectl", "oc")
    (parent / kubectl).touch(mode=0o755)
    if source in ("bundle", "two_oc"):
        (bundle / oc).touch(mode=0o755)
    if source != "bundle":
        (child / oc).touch(mode=0o755)
    if source == "both":
        (child / kubectl).touch(mode=0o755)
    expected = {
        "bundle": bundle / oc,
        "path": child / oc,
        "both": child / kubectl,
        "two_oc": (bundle if os.name == "nt" else child) / oc,
    }
    launch = Mock(return_value=Mock(returncode=0, stdout=[] if stream else "", stderr=""))
    monkeypatch.setattr(subprocess, "Popen" if stream else "run", launch)
    monkeypatch.setenv("PATH", str(parent))
    runner = SubprocessRunner(
        base_env={"HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "PATH": str(parent)}
    )
    result = runner.run(
        ["kubectl", "get", "pods"],
        env={"PATH": str(child)},
        sink=EventEmitter(sink=ListSink()) if stream else None,
    )
    assert result.ok
    executable, *args = launch.call_args.args[0]
    assert Path(executable) == expected[source]
    assert args == ["get", "pods"]


def test_callable_result_sees_the_argv() -> None:
    runner = FakeRunner().register(
        "kubectl get", lambda argv: CompletedCommand(argv=argv, returncode=0, stdout=argv[-1])
    )
    assert runner.run(["kubectl", "get", "aap"]).stdout == "aap"


def test_exception_result_is_raised() -> None:
    runner = FakeRunner().register("crc start", PrerequisiteError("crc not found"))
    with pytest.raises(PrerequisiteError):
        runner.run(["crc", "start"])


def test_ordering_is_assertable() -> None:
    """The SCC-grant-timing class of bug ADR-010 flagged as a drift risk."""
    runner = FakeRunner().ok("oc adm policy").ok("kubectl apply")
    runner.run(["oc", "adm", "policy", "add-scc-to-group", "anyuid", "g"])
    runner.run(["kubectl", "apply", "-f", "-"])
    assert runner.index_of("oc adm policy") < runner.index_of("kubectl apply")


def test_never_called_is_an_explicit_failure() -> None:
    with pytest.raises(AssertionError, match="never called"):
        FakeRunner().index_of("crc stop")


def test_check_raises_command_failed() -> None:
    runner = FakeRunner().fail("crc start", returncode=3, stderr="boom")
    with pytest.raises(CommandFailed) as excinfo:
        runner.run(["crc", "start"], check=True)
    assert excinfo.value.exit_code == 1
    assert "boom" in (excinfo.value.hint or "")


def test_input_and_env_are_recorded() -> None:
    runner = FakeRunner().ok("kubectl apply")
    runner.run(["kubectl", "apply", "-f", "-"], input="manifest", env={"KUBECONFIG": "/kc"})
    call = runner.calls[0]
    assert call.input == "manifest"
    assert call.env == {"KUBECONFIG": "/kc"}


def test_file_stream_paths_are_recorded_and_passed_through(tmp_path: Path) -> None:
    from aap_demo.exec.runner import EnvRunner

    source = tmp_path / "source.tar"
    destination = tmp_path / "destination.tar"
    runner = FakeRunner().ok("ssh")
    wrapped = EnvRunner(runner, {"KUBECONFIG": "config"})

    wrapped.run(["ssh", "host"], stdin_path=source, stdout_path=destination)

    call = runner.calls[0]
    assert call.stdin_path == source
    assert call.stdout_path == destination
    assert call.env == {"KUBECONFIG": "config"}


def test_streaming_mode_emits_log_events() -> None:
    sink = ListSink()
    emitter = EventEmitter(sink=sink)
    runner = FakeRunner().ok("crc start", stdout="line one\nline two")
    runner.run(["crc", "start"], sink=emitter)
    assert sink.texts("log") == ["line one", "line two"]
    assert [e.seq for e in sink.events] == [0, 1]


# -- SubprocessRunner -------------------------------------------------------


def test_real_runner_captures_output() -> None:
    result = SubprocessRunner().run([sys.executable, "-c", "print('hello')"])
    assert result.ok and result.stdout.strip() == "hello"


def test_real_runner_streams_binary_files_without_buffering_them(tmp_path: Path) -> None:
    source = tmp_path / "source.tar"
    destination = tmp_path / "destination.tar"
    payload = bytes(range(256)) * 32
    source.write_bytes(payload)

    result = SubprocessRunner().run(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())",
        ],
        stdin_path=source,
        stdout_path=destination,
    )

    assert result.ok
    assert destination.read_bytes() == payload


def test_real_runner_reports_a_non_zero_exit() -> None:
    result = SubprocessRunner().run([sys.executable, "-c", "raise SystemExit(4)"])
    assert result.returncode == 4 and not result.ok


def test_missing_binary_is_a_prerequisite_error() -> None:
    with pytest.raises(PrerequisiteError) as excinfo:
        SubprocessRunner().run(["definitely-not-a-real-binary-xyz"])
    assert excinfo.value.exit_code == 3


def test_real_runner_streams_lines_as_events() -> None:
    sink = ListSink()
    runner = SubprocessRunner()
    runner.run([sys.executable, "-c", "print('a'); print('b')"], sink=EventEmitter(sink=sink))
    assert sink.texts("log") == ["a", "b"]


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
@pytest.mark.parametrize("detach", [False, True])
def test_real_streaming_runner_starts_a_separate_process_group_only_when_detached(detach) -> None:
    result = SubprocessRunner().run(
        [sys.executable, "-c", "import os; print(os.getpgrp())"],
        sink=EventEmitter(sink=ListSink()),
        timeout=10,
        detach=detach,
    )

    assert result.ok
    assert (int(result.stdout) != os.getpgrp()) is detach


def test_real_runner_streaming_enforces_timeout() -> None:
    sink = ListSink()
    runner = SubprocessRunner()
    with pytest.raises(AapDemoError, match="timed out"):
        runner.run(
            [sys.executable, "-c", "import time; print('start'); time.sleep(2)"],
            sink=EventEmitter(sink=sink),
            timeout=0.1,
        )


def test_env_override_is_merged_not_replaced() -> None:
    result = SubprocessRunner().run(
        [sys.executable, "-c", "import os; print(os.environ['AAP_DEMO_PROBE'])"],
        env={"AAP_DEMO_PROBE": "value"},
    )
    assert result.stdout.strip() == "value"


def test_runner_never_uses_shell() -> None:
    """shell=True would reintroduce per-platform quoting divergence."""
    import ast
    import inspect

    from aap_demo.exec import runner as runner_mod

    tree = ast.parse(inspect.getsource(runner_mod))
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "shell":
            pytest.fail("exec/runner.py passes shell= to subprocess")


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in tool is a POSIX script")
def test_unit_tests_cannot_run_installed_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "ran"
    tool = tmp_path / "crc"
    tool.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(PrerequisiteError):
        SubprocessRunner().run(["crc", "version"])
    with pytest.raises(FileNotFoundError, match="blocked in unit tests"):
        subprocess.run(["crc", "version"], check=False)
    assert not marker.exists()
