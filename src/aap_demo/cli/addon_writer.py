"""Keep two CLI add-on commands from saving conflicting config snapshots."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping

from aap_demo.core.config import read_yaml
from aap_demo.core.errors import ConfigError


@contextmanager
def addon_writer(command: str, config: Path, original: Mapping[str, Any]) -> Iterator[None]:
    if command not in {"enable", "disable"}:
        yield
        return

    # Config saves replace the file. Lock a stable sibling until the command
    # exits, and leave it in place so contenders always open the same inode.
    target = config.resolve()
    lock = target.with_name(f".{target.name}.addons.lock")
    try:
        lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        stream = lock.open("a+b")
    except OSError as exc:
        raise ConfigError(f"Cannot open the add-on lock {lock}: {exc}") from exc

    with stream:
        try:
            if sys.platform == "win32":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ConfigError("Another add-on command is running. Retry when it finishes.") from exc
        except OSError as exc:
            raise ConfigError(
                f"Cannot lock {lock}. Check for another add-on command: {exc}"
            ) from exc

        # The CLI reads settings to parse arguments before it knows the command.
        if read_yaml(config) != original:
            raise ConfigError("Configuration changed during startup. Retry the add-on command.")
        yield
