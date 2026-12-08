"""Keeps unit tests away from the tools installed on the developer's machine."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

#: The only programs a unit test may really run. Anything else could change the
#: machine. ``crc``, for one, shells out to ``/usr/bin/security``, and on macOS
#: that can raise a Keychain dialog.
_ALLOWED = frozenset({"bash", "git", "openssl", Path(sys.executable).name})

#: Stand-ins that fail, ahead of the real tools on PATH. They stop what an allowed
#: program, such as a bash script under test, starts on its own.
_STUBBED = ("crc", "kubectl", "oc", "podman", "security", "ssh", "sudo")

_RealPopen = subprocess.Popen


class _GuardedPopen(_RealPopen):  # type: ignore[type-arg]
    """Treat every other installed program as missing, on every machine."""

    def __init__(self, args: Any, *pargs: Any, **kwargs: Any) -> None:
        program = str(args if isinstance(args, (str, Path)) else args[0])
        original_name = Path(program).name
        name = original_name
        if os.name == "nt" and name.lower().endswith(".exe"):
            name = name[:-4].lower()
        allowed = program == sys.executable or name in _ALLOWED or original_name in _ALLOWED
        if shutil.which(program) and not allowed:
            raise FileNotFoundError(2, "blocked in unit tests", program)
        super().__init__(args, *pargs, **kwargs)


@pytest.fixture(scope="session")
def _stub_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("stubbed-tools")
    for name in _STUBBED:
        stub = directory / name
        stub.write_text("#!/bin/sh\nexit 127\n", encoding="utf-8")
        stub.chmod(0o755)
    return directory


@pytest.fixture(autouse=True)
def _no_host_tools(monkeypatch: pytest.MonkeyPatch, _stub_dir: Path) -> None:
    monkeypatch.setenv("PATH", f"{_stub_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    # subprocess.run and check_output look Popen up here, so this also covers
    # code that does not go through SubprocessRunner.
    monkeypatch.setattr(subprocess, "Popen", _GuardedPopen)


def _find_bash() -> str:
    """bash on PATH, or Git for Windows' bash beside git.exe; "" when there is none."""
    found = shutil.which("bash")
    if found:
        return found
    git = shutil.which("git")
    if git and os.name == "nt":
        # git.exe sits in <Git>\cmd or <Git>\bin; bash.exe is in <Git>\bin.
        candidate = Path(git).resolve().parent.parent / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return ""


@pytest.fixture
def bash() -> str:
    """A bash to run shell scripts under test, or skip when the machine has none."""
    found = _find_bash()
    if not found:
        pytest.skip("no bash on this machine (on Windows, install Git for Windows)")
    return found


@pytest.fixture(scope="session")
def _can_symlink(tmp_path_factory: pytest.TempPathFactory) -> bool:
    probe = tmp_path_factory.mktemp("symlink-probe")
    try:
        (probe / "link").symlink_to(probe / "target")
    except OSError:
        return False
    return True


@pytest.fixture
def symlinks(_can_symlink: bool) -> None:
    """Skip a test that makes symlinks when this account may not create them.

    Windows allows it only in an elevated shell or with Developer Mode on.
    """
    if not _can_symlink:
        pytest.skip("this account cannot create symlinks (Windows: enable Developer Mode)")


@pytest.fixture
def create_symlink():
    """Create a symlink, skipping only when Windows withholds the privilege."""

    def create(link: Path, target: Path) -> None:
        try:
            link.symlink_to(target)
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows symlink privilege is unavailable for this test run")
            raise

    return create
