"""Install and remove the Windows Python CLI from a source checkout.

This module uses only the standard library so the PowerShell bootstrap can run
it before the PyPI package and pipx environment exist.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import Any, Callable, List, Optional, Sequence, cast

PACKAGE = "aap-demo"
PIPX_SPEC = "pipx==1.7.1"
OC_PACKAGE_ID = "RedHat.OpenShift-Client"
KUBECTL_PACKAGE_ID = "Kubernetes.kubectl"
SETUP_COMMAND_TIMEOUT_SECONDS = 900
PULL_SECRET_URL = (
    "https://console.redhat.com/openshift/install/pull-secret"  # pragma: allowlist secret
)
MINIMUM_PYTHON = (3, 11)


class SetupError(RuntimeError):
    """An install, rollback, or uninstall operation could not finish safely."""


class SetupManager:
    """Own the Windows pipx install, compatibility shim, and user PATH entry."""

    def __init__(
        self,
        *,
        repo_root: Path,
        home: Path,
        python: str = sys.executable,
        run: Optional[Callable[..., subprocess.CompletedProcess]] = None,
        which: Optional[Callable[[str], Optional[str]]] = None,
        get_user_path: Optional[Callable[[], str]] = None,
        set_user_path: Optional[Callable[[str], None]] = None,
        pipx_scripts_dir: Optional[Path] = None,
        quiet: bool = False,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.home = home
        self.python = python
        self.run = run or subprocess.run
        self.which = which or shutil.which
        self.get_user_path = get_user_path or _get_user_path
        self.set_user_path = set_user_path or _set_user_path
        self.quiet = quiet
        self.config_dir = home / ".aap-demo"
        configured_bin = os.environ.get("PIPX_BIN_DIR")
        self.bin_dir = (
            Path(configured_bin).expanduser() if configured_bin else home / ".local" / "bin"
        )
        self.pipx_scripts_dir = pipx_scripts_dir
        if self.pipx_scripts_dir is None and os.name == "nt":
            scripts = sysconfig.get_path("scripts", "nt_user")
            self.pipx_scripts_dir = Path(scripts) if scripts else None
        self.repo_marker = self.config_dir / "repo-path"
        self.path_entry_marker = self.config_dir / "local-bin-path-added"
        self.pipx_owned_marker = self.config_dir / "pipx-owned"
        self._pipx_command: Optional[List[str]] = None
        self._pipx_installed_for_user = False

    @property
    def python_shim(self) -> Path:
        """The pipx-generated launcher; kept only to detect old installs."""
        return self.bin_dir / "aap-demo.exe"

    def _python_cli_installed(self) -> bool:
        """True when this installer owns a Python CLI (marker or old .exe launcher)."""
        return self.pipx_owned_marker.is_file() or self.python_shim.exists()

    def install(self) -> None:
        """Install ``aap-demo`` through pipx and preserve the Bash v1 fallback."""
        script = self.repo_root / "aap-demo.sh"
        if not script.is_file():
            raise SetupError(f"Run setup from the aap-demo repository (missing {script})")

        self._install_winget_tool_if_available("oc", OC_PACKAGE_ID)
        self._install_winget_tool_if_available("kubectl", KUBECTL_PACKAGE_ID)
        missing = [name for name in ("crc", "oc") if not self.which(name)]
        if not self._has_kubectl_client():
            missing.append("kubectl")
        if missing:
            joined = ", ".join(missing)
            raise SetupError(
                f"Missing required tools: {joined}. "
                "Install OpenShift Local (crc), oc, and kubectl (or use oc on Windows), then retry."
            )

        self._ensure_pipx()
        self._refresh_pipx_bin_dir()
        if self._pipx_has_aap_demo():
            self._run([*self._pipx(), "upgrade", self._package_spec()])
        else:
            self._run([*self._pipx(), "install", "--python", self.python, self._package_spec()])
            self.config_dir.mkdir(parents=True, exist_ok=True)
            self.pipx_owned_marker.write_text(PACKAGE, encoding="ascii")

        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self._write_repo_marker()
        self._remove_python_wrappers()
        self._write_v1_shim()
        self._write_python_shim()
        self._ensure_launcher_path()
        self._report_optional_tools()
        self._report_pull_secret()
        self._info("Python aap-demo installed from PyPI with pipx")

    def uninstall(self) -> None:
        """Remove launchers and the pipx package while preserving user data."""
        registered = self.repo_marker.is_file() or self.pipx_owned_marker.is_file()
        self._uninstall_python_cli()
        if registered:
            self._remove_python_wrappers()
            for directory in self._launcher_dirs():
                (directory / "aap-demo-v1.cmd").unlink(missing_ok=True)
                for name in ("aap-demo.exe", "aap-demo.exe.manifest"):
                    self._restore_launcher(directory / name)
        self.repo_marker.unlink(missing_ok=True)
        if self.path_entry_marker.is_file():
            self._remove_launcher_path()
            self.path_entry_marker.unlink(missing_ok=True)
        self._info("Removed the Python CLI and launchers; cluster and config data were preserved")

    def rollback_to_v1(self) -> None:
        """Restore the Bash v1 launcher before uninstalling the Python package."""
        if not self.repo_marker.is_file():
            raise SetupError("Cannot roll back: the registered Bash repository path is missing")
        registered = Path(self.repo_marker.read_text(encoding="utf-8").strip())
        script = registered / "aap-demo.sh"
        if not script.is_file():
            raise SetupError(f"Cannot roll back: aap-demo.sh was not found under {registered}")

        try:
            self._refresh_pipx_bin_dir()
        except SetupError:
            if not self._python_cli_installed():
                raise
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self._write_v1_shim()
        self._remove_python_wrappers()
        default = self.bin_dir / "aap-demo.cmd"
        default.write_text(
            '@echo off\r\ncall "%~dp0aap-demo-v1.cmd" %*\r\nexit /b %ERRORLEVEL%\r\n',
            encoding="ascii",
        )
        self._uninstall_python_cli(bin_dir_resolved=True)
        self._ensure_launcher_path()
        self._info("Rolled back the default command to the registered Bash checkout")

    def _install_winget_tool_if_available(self, executable: str, package_id: str) -> None:
        if self.which(executable):
            self._info(f"{executable} already on PATH")
            return
        winget = self.which("winget")
        if not winget:
            return
        self._info(f"Installing {executable} with winget")
        self._run(
            [
                winget,
                "install",
                "--id",
                package_id,
                "-e",
                "--source",
                "winget",
                "--accept-package-agreements",
                "--accept-source-agreements",
                "--disable-interactivity",
            ]
        )
        self._refresh_path()

    def _package_spec(self) -> str:
        version_file = self.repo_root / "src" / "aap_demo" / "__init__.py"
        try:
            source = version_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise SetupError(f"Could not read the package version from {version_file}") from exc
        match = re.search(r"^__version__\s*=\s*[\'\"]([^\'\"]+)[\'\"]", source, re.MULTILINE)
        if match is None:
            raise SetupError(f"Could not find __version__ in {version_file}")
        return f"{PACKAGE}=={match.group(1)}"

    def _has_kubectl_client(self) -> bool:
        return bool(self.which("kubectl")) or (os.name == "nt" and bool(self.which("oc")))

    def _refresh_path(self) -> None:
        """Expose PATH entries added by winget to this Python process."""
        if os.name != "nt":
            return
        import winreg

        registry: Any = winreg
        registered_paths = []
        for hive, key_name in (
            (
                registry.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            ),
            (registry.HKEY_CURRENT_USER, "Environment"),
        ):
            try:
                with registry.OpenKey(hive, key_name) as key:
                    value, _kind = registry.QueryValueEx(key, "Path")
            except OSError:
                continue
            if isinstance(value, str):
                registered_paths.append(value)

        # Keep transient entries as well (for example the selected Python's
        # Scripts directory), but put newly registered locations first.
        entries = _split_path(";".join((*registered_paths, os.environ.get("PATH", ""))))
        refreshed = []
        seen = set()
        for entry in entries:
            normalized = _normalize_path(entry)
            if normalized not in seen:
                refreshed.append(os.path.expandvars(entry))
                seen.add(normalized)
        os.environ["PATH"] = ";".join(refreshed)

    def _ensure_pipx(self) -> None:
        pipx = self.which("pipx")
        if pipx:
            self._pipx_command = [pipx]
            return
        self._info("Installing pipx with the selected Python runtime")
        self._pipx_installed_for_user = True
        self._run(
            [
                self.python,
                "-m",
                "pip",
                "install",
                "--user",
                PIPX_SPEC,
                "--disable-pip-version-check",
            ]
        )
        self._pipx_command = [self.python, "-m", "pipx"]

    def _refresh_pipx_bin_dir(self) -> None:
        result = self._run(
            [*self._pipx(), "environment", "--value", "PIPX_BIN_DIR"],
            show_output=False,
        )
        value = (result.stdout or "").strip()
        if value:
            self.bin_dir = Path(os.path.expandvars(value)).expanduser().resolve()

    def _pipx_has_aap_demo(self) -> bool:
        result = self._run([*self._pipx(), "list", "--json"], show_output=False)
        try:
            payload = json.loads(result.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise SetupError("pipx did not return a valid package list") from exc
        venvs = payload.get("venvs", {}) if isinstance(payload, dict) else {}
        if not isinstance(venvs, dict):
            return False
        return PACKAGE in venvs

    def _write_repo_marker(self) -> None:
        """Atomically register the checkout path using a Unicode-safe encoding."""
        self.config_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.repo_marker.with_suffix(".tmp")
        temporary.write_text(str(self.repo_root), encoding="utf-8")
        temporary.replace(self.repo_marker)

    def _pipx(self) -> List[str]:
        if self._pipx_command is None:
            pipx = self.which("pipx")
            if pipx:
                self._pipx_command = [pipx]
            else:
                self._pipx_command = [self.python, "-m", "pipx"]
        return self._pipx_command

    def _uninstall_python_cli(self, *, bin_dir_resolved: bool = False) -> None:
        pipx = self.which("pipx")
        command = [pipx] if pipx else [self.python, "-m", "pipx"]
        self._pipx_command = command
        if not bin_dir_resolved:
            try:
                self._refresh_pipx_bin_dir()
            except SetupError:
                if not self._python_cli_installed():
                    return
                raise
        if not self._pipx_has_aap_demo():
            return
        if not self.pipx_owned_marker.is_file():
            return
        self._run([*self._pipx(), "uninstall", PACKAGE])
        self.pipx_owned_marker.unlink(missing_ok=True)
        if self.python_shim.exists():
            raise SetupError("pipx did not remove the aap-demo launcher")

    def _run(self, argv: Sequence[str], *, show_output: bool = True) -> subprocess.CompletedProcess:
        try:
            result = self.run(
                list(argv),
                capture_output=True,
                text=True,
                check=False,
                timeout=SETUP_COMMAND_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            timeout = exc.timeout or SETUP_COMMAND_TIMEOUT_SECONDS
            command = " ".join(str(part) for part in argv)
            raise SetupError(f"Command timed out after {timeout} seconds: {command}") from exc
        except OSError as exc:
            raise SetupError(f"Could not run {argv[0]}: {exc}") from exc
        if result.returncode:
            detail = (result.stderr or result.stdout or "").strip()
            suffix = f": {detail}" if detail else ""
            raise SetupError(f"Command failed ({result.returncode}): {' '.join(argv)}{suffix}")
        if result.stdout and not self.quiet and show_output:
            print(result.stdout.rstrip())
        return result

    def _ensure_launcher_path(self) -> None:
        entries = _split_path(self.get_user_path())
        normalized = {_normalize_path(entry) for entry in entries}
        added = []
        bin_dir = self.bin_dir.expanduser().resolve()
        if _normalize_path(str(bin_dir)) not in normalized:
            entries.append(str(bin_dir))
            added.append(bin_dir)
            normalized.add(_normalize_path(str(bin_dir)))

        scripts_dir = None
        if self._pipx_installed_for_user and self.pipx_scripts_dir is not None:
            scripts_dir = self.pipx_scripts_dir.expanduser().resolve()
            if _normalize_path(str(scripts_dir)) not in normalized:
                entries.append(str(scripts_dir))
                added.append(scripts_dir)

        if not added:
            self._info("User PATH already contains the pipx app directory")
            return

        self.set_user_path(";".join(entries))
        os.environ["PATH"] = ";".join(entries)
        self.config_dir.mkdir(parents=True, exist_ok=True)
        if bin_dir in added:
            owned = self._owned_launcher_paths()
            if _normalize_path(str(bin_dir)) not in {_normalize_path(path) for path in owned}:
                owned.append(str(bin_dir))
            self.path_entry_marker.write_text("\n".join(owned) + "\n", encoding="utf-8")
            self._info(f"Added {bin_dir} to user PATH")
        if scripts_dir is not None and scripts_dir in added:
            self._info("Added the Python user Scripts directory so pipx can be run directly")
        self._refresh_path()

    def _remove_launcher_path(self) -> None:
        normalized = {_normalize_path(path) for path in self._owned_launcher_paths()}
        entries = [
            entry
            for entry in _split_path(self.get_user_path())
            if _normalize_path(entry) not in normalized
        ]
        self.set_user_path(";".join(entries))
        self._refresh_path()

    def _owned_launcher_paths(self) -> List[str]:
        """Read PATH entries this installer added, including the old marker format."""
        if not self.path_entry_marker.is_file():
            return []
        value = self.path_entry_marker.read_text(encoding="utf-8").strip()
        if value in {"added-by-aap-demo-installer", "added"}:
            return [str((self.home / ".local" / "bin").expanduser().resolve())]
        return [line.strip() for line in value.splitlines() if line.strip()]

    def _write_v1_shim(self) -> None:
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        shim = self.bin_dir / "aap-demo-v1.cmd"
        bash = self._find_git_bash()
        bash_line = f'set "AAP_DEMO_BASH={bash or ""}"'
        lines = [
            "@echo off",
            "setlocal",
            "chcp 65001 >nul",
            bash_line,
            'set "AAP_DEMO_REPO="',
            'for /f "usebackq delims=" %%R in ("%USERPROFILE%\\.aap-demo\\repo-path") '
            'do set "AAP_DEMO_REPO=%%R"',
            "if not defined AAP_DEMO_REPO (",
            "  echo aap-demo-v1 is not installed: missing %USERPROFILE%\\.aap-demo\\repo-path 1>&2",
            "  exit /b 1",
            ")",
            "if not defined AAP_DEMO_BASH (",
            "  echo Git Bash is required for v1; install Git for Windows. 1>&2",
            "  exit /b 1",
            ")",
            '"%AAP_DEMO_BASH%" "%AAP_DEMO_REPO%\\aap-demo.sh" %*',
            "exit /b %ERRORLEVEL%",
            "",
        ]
        shim.write_text("\r\n".join(lines), encoding="utf-8")

    def _find_git_bash(self, *, windows: Optional[bool] = None) -> Optional[str]:
        is_windows = os.name == "nt" if windows is None else windows
        if not is_windows:
            return self.which("bash")
        candidates: List[Path] = []
        for root in (
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)"),
            os.environ.get("LOCALAPPDATA"),
        ):
            if root:
                base = Path(root)
                candidates.extend(
                    (
                        base / "Git" / "bin" / "bash.exe",
                        base / "Programs" / "Git" / "bin" / "bash.exe",
                    )
                )
        git = self.which("git")
        if git:
            git_path = Path(git)
            candidates.extend(
                (git_path.parent / "bash.exe", git_path.parent.parent / "bin" / "bash.exe")
            )
        for name in ("bash.exe", "bash"):
            found = self.which(name)
            if found:
                candidates.append(Path(found))
        for candidate in candidates:
            if not candidate:
                continue
            path = Path(candidate)
            normalized = str(path).replace("/", "\\").lower()
            if is_windows and normalized.endswith("\\windows\\system32\\bash.exe"):
                continue
            if path.is_file():
                return str(path.resolve())
        return None

    def _pipx_venv_python(self) -> Optional[Path]:
        """Return the Python executable of the pipx aap-demo environment."""
        homes: List[Path] = []
        try:
            result = self._run(
                [*self._pipx(), "environment", "--value", "PIPX_HOME"],
                show_output=False,
            )
            value = (result.stdout or "").strip()
            if value:
                homes.append(Path(os.path.expandvars(value)).expanduser())
        except SetupError:
            pass
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            homes.append(Path(local_app_data) / "pipx")
        homes.append(self.home / ".local" / "share" / "pipx")
        for base in homes:
            python = base / "venvs" / PACKAGE / "Scripts" / "python.exe"
            if python.is_file():
                return python
        return None

    def _write_python_shim(self) -> None:
        """Make the default ``aap-demo`` command a text shim for the pipx module.

        The unsigned ``aap-demo.exe`` pipx generates can be blocked by Windows
        App Control policies before Python starts, so the default command runs
        ``python -m aap_demo`` from the pipx environment through text shims
        (``aap-demo.cmd`` for cmd/PowerShell, the extension-less ``aap-demo``
        for Git Bash) and the generated launcher is removed.
        """
        python = self._pipx_venv_python()
        if python is None:
            raise SetupError("Could not find the pipx aap-demo environment; re-run the installer")
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        (self.bin_dir / "aap-demo.cmd").write_text(
            f'@echo off\r\n"{python}" -m aap_demo %*\r\nexit /b %ERRORLEVEL%\r\n',
            encoding="utf-8",
        )
        # Git Bash needs LF line endings; write through open(newline="\n")
        # because Path.write_text would translate to CRLF on Windows.
        with (self.bin_dir / "aap-demo").open("w", encoding="utf-8", newline="\n") as shim:
            shim.write(f'#!/bin/sh\nexec "{python.as_posix()}" -m aap_demo "$@"\n')
        for name in ("aap-demo.exe", "aap-demo.exe.manifest"):
            launcher = self.bin_dir / name
            if self.pipx_owned_marker.is_file():
                launcher.unlink(missing_ok=True)
            elif launcher.is_file():
                # A user-managed pipx environment survives uninstall. Keep
                # its launcher beside the original so custom bins work too.
                backup = launcher.with_name(name + ".aap-demo-saved")
                if not backup.exists():
                    launcher.rename(backup)
                else:
                    launcher.unlink()

    @staticmethod
    def _restore_launcher(launcher: Path) -> None:
        backup = launcher.with_name(launcher.name + ".aap-demo-saved")
        if backup.is_file() and not launcher.exists():
            backup.rename(launcher)

    def _remove_python_wrappers(self) -> None:
        for directory in self._launcher_dirs():
            for name in (
                "aap-demo.ps1",
                "aap-demo.cmd",
                "aap-demo",
            ):
                (directory / name).unlink(missing_ok=True)

    def _launcher_dirs(self) -> List[Path]:
        """Include the old default launcher directory during custom pipx moves."""
        directories = (self.bin_dir, self.home / ".local" / "bin")
        return list(dict.fromkeys(path.expanduser().resolve() for path in directories))

    def _report_optional_tools(self) -> None:
        missing = []
        if not self._find_git_bash():
            missing.append("Git Bash")
        if not self.which("jq"):
            missing.append("jq")
        if missing and not self.quiet:
            print("Optional tools not found (shell-backed legacy commands may need them):")
            for name in missing:
                print(f"  - {name}")

    def _report_pull_secret(self) -> None:
        for name in ("pull-secret.txt", "pull-secret.json", "pull-secret"):
            path = self.config_dir / name
            if path.is_file():
                self._info(f"Pull secret found: {path}")
                return
        if not self.quiet:
            print("No pull secret found. Download one from:")
            print(f"  {PULL_SECRET_URL}")
            print(f"Save it under {self.config_dir}\\pull-secret.txt")

    def _info(self, message: str) -> None:
        if not self.quiet:
            print(message)


def _split_path(value: str) -> List[str]:
    return [entry for entry in value.split(";") if entry.strip()]


def _normalize_path(value: str) -> str:
    expanded = os.path.expandvars(value.strip().strip('"'))
    return os.path.normcase(os.path.normpath(os.path.abspath(expanded)))


def _get_user_path() -> str:
    if os.name != "nt":
        return os.environ.get("PATH", "")
    import winreg

    registry: Any = winreg
    try:
        with registry.OpenKey(registry.HKEY_CURRENT_USER, "Environment") as key:
            value, _kind = registry.QueryValueEx(key, "Path")
            return str(value)
    except FileNotFoundError:
        return ""


def _set_user_path(value: str) -> None:
    if os.name != "nt":
        raise SetupError("Changing the user PATH is supported only on Windows")
    import winreg

    registry: Any = winreg
    with registry.CreateKey(registry.HKEY_CURRENT_USER, "Environment") as key:
        try:
            _existing, kind = registry.QueryValueEx(key, "Path")
        except FileNotFoundError:
            kind = registry.REG_EXPAND_SZ
        registry.SetValueEx(key, "Path", 0, kind, value)
    try:
        # Refresh Explorer and other applications that cache the user PATH.
        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        user32: Any = cast(Any, ctypes).windll.user32
        send_message = user32.SendMessageTimeoutW
        send_message.argtypes = (
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_wchar_p,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_size_t),
        )
        send_message.restype = ctypes.c_ssize_t
        message_result = ctypes.c_size_t()
        send_message(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            "Environment",
            SMTO_ABORTIFHUNG,
            5000,
            ctypes.byref(message_result),
        )
    except (AttributeError, OSError, ctypes.ArgumentError):
        # PATH is still persisted; a new shell will read it even if the
        # broadcast cannot be delivered from this session.
        pass


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Install the Windows aap-demo Python CLI")
    parser.add_argument("action", choices=("install", "uninstall", "rollback-to-v1"))
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    if sys.version_info < MINIMUM_PYTHON:
        print("Windows setup requires Python 3.11+ to install and manage pipx", file=sys.stderr)
        return 1
    manager = SetupManager(
        repo_root=args.repo_root,
        home=Path.home(),
        quiet=args.quiet,
    )
    try:
        if args.action == "install":
            manager.install()
        elif args.action == "uninstall":
            manager.uninstall()
        else:
            manager.rollback_to_v1()
    except SetupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
