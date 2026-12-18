"""Tracking running ``aap-demo`` operations so ``aap-demo cancel`` can find them (#511).

While a command runs, ``tracked()`` writes one JSON record under
``state_dir/operations`` with its pid and command, and removes it when the
command finishes — however it finishes. The records are advisory: ``cancel``
treats a pid it cannot signal, or one whose command line is no longer an
aap-demo run, as stale and only removes the record.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List

#: Commands that never run long: display-only, or the cancellation itself.
SKIP_COMMANDS = frozenset(
    {"cancel", "doctor", "version", "status", "ocp-version-list", "help", ""}
)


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
        if isinstance(data, dict) and isinstance(data.get("pid"), int):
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
    path.write_text(
        json.dumps({"pid": os.getpid(), "command": command, "started": time.time()}),
        encoding="utf-8",
    )
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
