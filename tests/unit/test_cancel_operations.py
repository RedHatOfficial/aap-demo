"""Operation tracking and ``aap-demo cancel`` (#511).

The tests never kill a real process: ``signal.kill`` is patched, and every
``ps`` call goes through the FakeRunner, which fails on unregistered commands.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
from pathlib import Path
from typing import Any, List

import pytest

from aap_demo.cli import ops as ops_mod
from aap_demo.cli.main import run
from aap_demo.core import operations
from aap_demo.core.context import AppContext
from aap_demo.exec.runner import CompletedCommand, FakeRunner

LIVE_ARGS = "python -m aap_demo create --ocp-version 4.20"


def _record(ctx: AppContext, pid: int, command: str = "create") -> Path:
    directory = operations.operations_dir(ctx.paths)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{pid}.json"
    path.write_text(
        json.dumps({"pid": pid, "command": command, "started": 1.0}), encoding="utf-8"
    )
    return path


def _cancel(ctx: AppContext) -> int:
    return ops_mod.cancel(ctx, argparse.Namespace())


# -- tracked() ---------------------------------------------------------------


def test_tracked_records_the_running_command_and_removes_it(app_ctx: AppContext) -> None:
    with operations.tracked(app_ctx, "create"):
        records = operations.read_operations(app_ctx.paths)
        assert [r["pid"] for r in records] == [os.getpid()]
        assert records[0]["command"] == "create"
    assert operations.read_operations(app_ctx.paths) == []


def test_tracked_skips_display_only_commands(app_ctx: AppContext) -> None:
    with operations.tracked(app_ctx, "status"):
        pass
    assert not operations.operations_dir(app_ctx.paths).exists()


def test_tracked_removes_the_record_when_the_command_fails(app_ctx: AppContext) -> None:
    with pytest.raises(ValueError):
        with operations.tracked(app_ctx, "create"):
            raise ValueError("boom")
    assert operations.read_operations(app_ctx.paths) == []


def test_read_operations_drops_a_corrupt_record(app_ctx: AppContext) -> None:
    directory = operations.operations_dir(app_ctx.paths)
    directory.mkdir(parents=True)
    (directory / "garbage.json").write_text("{not json", encoding="utf-8")
    _record(app_ctx, 4242)
    assert [r["pid"] for r in operations.read_operations(app_ctx.paths)] == [4242]
    assert not (directory / "garbage.json").exists()


# -- cancel() ----------------------------------------------------------------


def test_cancel_with_nothing_running_is_a_success(app_ctx: AppContext) -> None:
    assert _cancel(app_ctx) == 0
    assert "no running aap-demo operations" in "\n".join(app_ctx.console.stdout_lines)
    assert app_ctx.runner.commands == []


def test_cancel_never_kills_its_own_pid(app_ctx: AppContext) -> None:
    _record(app_ctx, os.getpid())
    assert _cancel(app_ctx) == 0
    assert app_ctx.runner.commands == []
    assert operations.read_operations(app_ctx.paths) != []


def test_cancel_removes_a_record_whose_process_is_gone(app_ctx: AppContext) -> None:
    path = _record(app_ctx, 424242)
    app_ctx.runner.fail("ps -p 424242 -o args=", returncode=1)
    assert _cancel(app_ctx) == 0
    assert not path.exists()
    assert "record was gone; removed" in "\n".join(app_ctx.console.stdout_lines)


def test_cancel_treats_a_recycled_pid_as_stale(app_ctx: AppContext) -> None:
    path = _record(app_ctx, 424242)
    app_ctx.runner.ok("ps -p 424242 -o args=", stdout="sleep 999")
    assert _cancel(app_ctx) == 0
    assert not path.exists()
    assert "record was reused; removed" in "\n".join(app_ctx.console.stdout_lines)


def test_cancel_kills_a_live_operation_its_children(app_ctx: AppContext, monkeypatch) -> None:
    path = _record(app_ctx, 424242)
    calls = {"ps": 0}

    def ps_then_gone(argv: Any) -> CompletedCommand:
        calls["ps"] += 1
        # First probe (the state check) sees the live command; every probe
        # after SIGTERM sees it exited.
        if calls["ps"] == 1:
            return CompletedCommand(argv=tuple(argv), returncode=0, stdout=LIVE_ARGS)
        return CompletedCommand(argv=tuple(argv), returncode=1, stdout="")

    app_ctx.runner.register("ps -p 424242 -o args=", ps_then_gone)
    app_ctx.runner.ok("ps -ax -o pid= -o ppid=", stdout="")
    sent: List[Any] = []
    monkeypatch.setattr(ops_mod.os, "kill", lambda pid, sig: sent.append((pid, sig)))

    assert _cancel(app_ctx) == 0
    assert sent == [(424242, signal.SIGTERM)]
    assert not path.exists()
    lines = "\n".join(app_ctx.console.stdout_lines)
    assert "cancelled create (pid 424242)" in lines
    assert "aap-demo status" in lines  # partial-state hint


def test_cancel_reports_when_it_cannot_signal(app_ctx: AppContext, monkeypatch) -> None:
    path = _record(app_ctx, 424242)

    def denied(pid: int, sig: int) -> None:
        raise PermissionError("not allowed")

    app_ctx.runner.ok("ps -p 424242 -o args=", stdout=LIVE_ARGS)
    app_ctx.runner.ok("ps -ax -o pid= -o ppid=", stdout="")
    monkeypatch.setattr(ops_mod.os, "kill", denied)

    assert _cancel(app_ctx) == 1
    assert not path.exists()
    assert "could not cancel create (pid 424242): pid 424242: not allowed" in "\n".join(
        app_ctx.console.stdout_lines
    )


def test_cancel_reports_state_as_json(app_ctx: AppContext) -> None:
    _record(app_ctx, 424242)
    app_ctx.runner.fail("ps -p 424242 -o args=", returncode=1)
    app_ctx.output = "json"
    assert _cancel(app_ctx) == 0
    payload = json.loads(app_ctx.console.stdout_lines[0])
    assert payload["ok"] is True
    assert payload["cancelled"] == []
    assert [r["pid"] for r in payload["stale"]] == [424242]
    assert payload["failed"] == []


# -- CLI wiring --------------------------------------------------------------


def test_cancel_is_a_documented_command() -> None:
    from aap_demo.cli.main import build_parser

    help_text = build_parser().format_help()
    assert "cancel" in help_text


@pytest.mark.parametrize(
    "broken", ["crc: [\n", "- a list\n"], ids=["syntax", "top-level list"]
)
def test_cancel_runs_past_a_broken_config(
    tmp_path: Path, broken: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Cancelling is the repair path of last resort: bad config must not block it."""
    config = tmp_path / "config.yaml"
    config.write_text(broken, encoding="utf-8")
    rc = run(
        ["--config", str(config), "cancel"],
        env={"AAP_DEMO_DIR": str(tmp_path), "AAP_DEMO_SKIP_MIGRATION": "1"},
        runner=FakeRunner(),
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert str(config) in captured.err  # the config problem is still reported
    assert "no running aap-demo operations" in captured.out
