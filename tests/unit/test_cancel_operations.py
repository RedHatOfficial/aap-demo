"""Operation tracking and cancellation with mocked process handles."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from unittest.mock import Mock

import psutil
import pytest

from aap_demo.cli import ops as ops_mod
from aap_demo.cli.main import run
from aap_demo.core import operations
from aap_demo.core.context import AppContext
from aap_demo.exec.runner import FakeRunner

LIVE_ARGS = "python -m aap_demo create --ocp-version 4.20"


def _record(ctx: AppContext, pid: int, command: str = "create") -> Path:
    directory = operations.operations_dir(ctx.paths)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{pid}.json"
    path.write_text(
        json.dumps(
            {
                "pid": pid,
                "command": command,
                "started": 1.0,
                "invocation": operations.fingerprint(LIVE_ARGS.split()),
            }
        ),
        encoding="utf-8",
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


@pytest.fixture
def process(monkeypatch):
    root = Mock(pid=424242)
    root.cmdline.return_value = LIVE_ARGS.split()
    root.create_time.return_value = 1.0
    root.children.return_value = []
    monkeypatch.setattr(operations.psutil, "Process", Mock(return_value=root))
    monkeypatch.setattr(operations, "_wait", Mock(return_value=[]))
    return root


@pytest.mark.parametrize(
    "argv", [["python.exe", "report.py"], ["sleep", "99"], ["python", "-m", "aap_demo", "stop"]]
)
def test_cancel_rejects_unrelated_commands(app_ctx, process, argv):
    path = _record(app_ctx, process.pid)
    process.cmdline.return_value = argv
    assert _cancel(app_ctx) == 0
    process.terminate.assert_not_called()
    assert not path.exists()


def test_cancel_rejects_reused_pid(app_ctx, process):
    _record(app_ctx, process.pid)
    process.create_time.return_value = 2.0
    assert _cancel(app_ctx) == 0
    process.terminate.assert_not_called()


def test_cancel_descendants_and_recheck_before_kill(app_ctx, process):
    path = _record(app_ctx, process.pid)
    child, grandchild = Mock(), Mock()
    process.children.return_value = [child, grandchild]
    operations._wait.side_effect = [[child], [], [], []]
    child.is_running.side_effect = [True, False]
    assert _cancel(app_ctx) == 0
    process.children.assert_called_once_with(recursive=True)
    for p in (child, grandchild, process):
        p.terminate.assert_called_once()
    child.kill.assert_not_called()
    assert not path.exists()
    assert "aap-demo status" in app_ctx.console.stdout


def test_cancel_permission_failure_keeps_record(app_ctx, process):
    path = _record(app_ctx, process.pid)
    process.terminate.side_effect = psutil.AccessDenied(process.pid)
    assert _cancel(app_ctx) == 1
    assert path.exists()
    process.terminate.side_effect = None
    assert _cancel(app_ctx) == 0
    assert not path.exists()


@pytest.mark.parametrize("pid", [-1, 0, 1, True, 2**40])
def test_invalid_pid_never_signaled(app_ctx, process, pid):
    _record(app_ctx, pid)
    assert _cancel(app_ctx) == 0
    process.terminate.assert_not_called()


def test_cancel_reports_state_as_json(app_ctx, process):
    _record(app_ctx, 424242)
    process.cmdline.side_effect = psutil.NoSuchProcess(424242)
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


@pytest.mark.parametrize("broken", ["crc: [\n", "- a list\n"], ids=["syntax", "top-level list"])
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


def test_zombie_does_not_block_parent_cancellation():
    child = Mock()
    child.status.return_value = psutil.STATUS_ZOMBIE
    assert operations._wait([child], 0) == []


def test_cancel_does_not_escalate_after_exec(app_ctx, process):
    _record(app_ctx, process.pid)
    process.cmdline.side_effect = [LIVE_ARGS.split()] * 3 + [["python", "other.py"]]
    operations._wait.side_effect = [[], [], [process]]
    assert _cancel(app_ctx) == 0
    process.terminate.assert_called_once()
    process.kill.assert_not_called()
