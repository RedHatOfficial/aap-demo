"""Tracking running ``aap-demo`` operations so ``aap-demo cancel`` can find them (#511).

While a command runs, ``tracked()`` writes one JSON record under
``state_dir/operations`` with its pid and command, and removes it when the
command finishes — however it finishes. The records are advisory: ``cancel``
checks the process creation time and invocation before sending any signal.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List

import psutil

#: Commands that never run long: display-only, or the cancellation itself.
SKIP_COMMANDS = frozenset({"cancel", "doctor", "version", "status", "ocp-version-list", "help", ""})


def operations_dir(paths: Any) -> Path:
    return Path(paths.state_dir) / "operations"


def read_operations(paths: Any) -> List[Dict[str, Any]]:
    """Every recorded operation, oldest first. Unparseable records are removed."""
    directory = operations_dir(paths)
    operations: List[Dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if (
            isinstance(data, dict)
            and type(data.get("pid")) is int
            and 1 < data["pid"] <= 2**31 - 1
            and path.name == f"{data['pid']}.json"
        ):
            data["_path"] = path
            operations.append(data)
        else:
            path.unlink(missing_ok=True)  # a crash mid-write left garbage
    return operations


@contextmanager
def tracked(ctx: Any, command: str) -> Iterator[None]:
    """Record the running command while it runs, unless it is display-only."""
    if command in SKIP_COMMANDS:
        yield
        return
    directory = operations_dir(ctx.paths)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{os.getpid()}.json"
    try:
        process = psutil.Process(os.getpid())
        record = {
            "pid": process.pid,
            "command": command,
            "started": process.create_time(),
            "invocation": fingerprint(process.cmdline()),
        }
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as stream:
            json.dump(record, stream)
        Path(stream.name).replace(path)
    except (psutil.Error, OSError):
        # Failure to register must not prevent the original operation.
        yield
        return
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def fingerprint(argv: List[str]) -> str:
    """Compare the full invocation without persisting command-line secrets."""
    return hashlib.sha256(json.dumps(argv).encode()).hexdigest()


def is_cli(argv: List[str]) -> bool:
    if not argv:
        return False
    names = {"aap-demo", "aap-demo.exe", "aap-demo-script.py"}
    if Path(argv[0]).name.lower() in names:
        return True
    return (
        Path(argv[0]).name.lower().startswith("python")
        and len(argv) > 1
        and (Path(argv[1]).name.lower() in names or argv[1:3] == ["-m", "aap_demo"])
    )


def _active(process: psutil.Process) -> bool:
    """A zombie has exited and cannot be reaped until its parent waits."""
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _wait(group: List[psutil.Process], timeout: float) -> List[psutil.Process]:
    deadline = time.monotonic() + timeout
    while True:
        group = [p for p in group if _active(p)]
        if not group or time.monotonic() >= deadline:
            return group
        time.sleep(0.05)


def cancel_tree(record: Dict[str, Any], grace: float) -> tuple[str, str]:
    """Use process handles that check for PID reuse before each signal."""
    try:
        root = psutil.Process(record["pid"])
        argv = root.cmdline()
        if (
            root.create_time() != record.get("started")
            or not is_cli(argv)
            or fingerprint(argv) != record.get("invocation")
        ):
            return "reused", ""
        children = root.children(recursive=True)
        if not root.is_running() or root.cmdline() != argv:
            return "reused", ""
        # Stop descendants first. Keep the parent available for retry when
        # a child cannot be signaled.
        for group in (list(reversed(children)), [root]):
            for target in group:
                try:
                    if _active(target):
                        if target is root and target.cmdline() != argv:
                            return "reused", ""
                        target.terminate()
                except psutil.NoSuchProcess:
                    continue
            alive = _wait(group, grace)
            for target in alive:
                try:
                    if _active(target):
                        if target is root and target.cmdline() != argv:
                            return "reused", ""
                        target.kill()
                except psutil.NoSuchProcess:
                    continue
            if _wait(alive, 1):
                return "failed", "process still running after cancellation"
        return "cancelled", ""
    except psutil.NoSuchProcess:
        return "gone", ""
    except (psutil.Error, OSError) as exc:
        return "failed", str(exc)
