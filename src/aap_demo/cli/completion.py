"""``aap-demo completion``: shell completion from the argparse parser, on every shell.

argcomplete writes the script for bash, zsh, fish, and PowerShell from the same
parser, so every shell completes the same commands and flags. Only where the
script goes differs; see ``SHELLS``.

PowerShell also gets an ``aap-demo`` alias for the pipx launcher. Tab then
offers ``aap-demo`` instead of ``aap-demo.exe``, and the alias wins over the
launcher when both match.

``--install`` writes the script to the state directory and adds one line that
loads it to the shell's startup file. Loading a file costs nothing when a shell
starts; running aap-demo there would add most of a second to every new shell.
Running ``--install`` again refreshes the script and leaves one copy of the line.
"""

from __future__ import annotations

import argparse
import codecs
import os
import platform
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError
from aap_demo.core.paths import user_home

COMMAND = "aap-demo"
BEGIN = "# >>> aap-demo completion >>>"
END = "# <<< aap-demo completion <<<"
#: Execution policies under which a profile cannot load the script.
BLOCKING_POLICIES = ("Restricted", "AllSigned")


def _launcher() -> Optional[Path]:
    """The installed aap-demo program, for the PowerShell alias.

    pip's launcher drops ``.exe`` from ``sys.argv[0]``, so both spellings are tried.
    """
    started = Path(sys.argv[0])
    if started.name.lower().startswith(COMMAND):
        for candidate in (started, started.with_name(started.name + ".exe")):
            if candidate.is_file():
                return candidate.resolve()
    found = shutil.which(COMMAND)
    return Path(found).resolve() if found else None


def _argcomplete(shell: str) -> str:
    import argcomplete

    return argcomplete.shellcode([COMMAND], shell=shell)


#: Splices an empty-line filter in front of the ``ForEach-Object`` that reads
#: argcomplete's completion file. An empty choice, such as ``--cr ''``, makes
#: CompletionResult throw, and PowerShell then drops every completion and lists
#: files instead. The reader line changed shape across argcomplete releases
#: (3.9 added ``-Encoding UTF8`` and a script block), so match on the
#: completion-file variable rather than the whole line, and stay idempotent.
_PS_READ_FILTER = re.compile(
    r"(\$completion_file\s*\|\s*)(?:Where-Object \{ \$_ \} \| )?ForEach-Object"
)


def _powershell_script() -> str:
    lines = []
    launcher = _launcher()
    if launcher is not None:
        target = str(launcher).replace("'", "''")
        lines.append(f"Set-Alias -Name {COMMAND} -Value '{target}' -Scope Global")
    filtered = _PS_READ_FILTER.sub(
        r"\g<1>Where-Object { $_ } | ForEach-Object", _argcomplete("powershell")
    )
    lines.append(filtered)
    return "\n".join(lines) + "\n"


def _profiles(ctx: AppContext) -> List[Path]:
    """Ask each installed PowerShell where its profile is. Documents can be redirected."""
    found: List[Path] = []
    for program in ("pwsh", "powershell"):
        if shutil.which(program) is None:
            continue
        result = ctx.runner.run(
            [program, "-NoProfile", "-NonInteractive", "-Command", "$PROFILE.CurrentUserAllHosts"]
        )
        text = (result.stdout or "").strip() if result.ok else ""
        if text and Path(text) not in found:
            found.append(Path(text))
    return found


#: The policy a new window gets. The Process scope is left out: it belongs to
#: the shell that ran aap-demo, not to the windows the profile is for.
_POLICY_COMMAND = (
    "(Get-ExecutionPolicy -List | Where-Object { $_.Scope -ne 'Process' -and "
    "$_.ExecutionPolicy -ne 'Undefined' } | Select-Object -First 1).ExecutionPolicy"
)


def _execution_policy(ctx: AppContext) -> str:
    """Effective policy for a new window. Nothing set means Windows' client default."""
    program = "pwsh" if shutil.which("powershell") is None else "powershell"
    result = ctx.runner.run([program, "-NoProfile", "-NonInteractive", "-Command", _POLICY_COMMAND])
    if not result.ok:
        return ""
    return (result.stdout or "").strip() or "Restricted"


def _home(ctx: AppContext) -> Path:
    return user_home(ctx.env)


@dataclass(frozen=True)
class Shell:
    script: Callable[[], str]
    #: Script file name under the state directory.
    filename: str
    #: Files that load the script. Empty means the shell finds the file itself.
    startup_files: Callable[[AppContext], List[Path]]
    #: The line that loads ``path``.
    loader: Callable[[Path], str]
    #: Where the script must live, when the shell loads it from a fixed place.
    fixed_location: Optional[Callable[[AppContext], Path]] = None
    encoding: str = "utf-8"


def _posix_loader(path: Path) -> str:
    quoted = str(path).replace("'", "'\\''")
    return f"[ -f '{quoted}' ] && . '{quoted}'"


def _powershell_loader(path: Path) -> str:
    quoted = str(path).replace("'", "''")
    return f"if (Test-Path '{quoted}') {{ . '{quoted}' }}"


SHELLS: Dict[str, Shell] = {
    "bash": Shell(
        script=lambda: _argcomplete("bash"),
        filename="aap-demo.bash",
        startup_files=lambda ctx: [_home(ctx) / ".bashrc"],
        loader=_posix_loader,
    ),
    "zsh": Shell(
        script=lambda: _argcomplete("zsh"),
        filename="aap-demo.zsh",
        startup_files=lambda ctx: [_home(ctx) / ".zshrc"],
        loader=_posix_loader,
    ),
    "fish": Shell(
        script=lambda: _argcomplete("fish"),
        filename="aap-demo.fish",
        startup_files=lambda ctx: [],
        loader=_posix_loader,
        fixed_location=lambda ctx: (
            _home(ctx) / ".config" / "fish" / "completions" / "aap-demo.fish"
        ),
    ),
    "powershell": Shell(
        script=_powershell_script,
        filename="aap-demo.ps1",
        startup_files=_profiles,
        loader=_powershell_loader,
        # Windows PowerShell 5.1 reads a script without a BOM as the ANSI code page.
        encoding="utf-8-sig",
    ),
}


def default_shell(env: Optional[Dict[str, str]] = None) -> str:
    if platform.system() == "Windows":
        return "powershell"
    name = Path((env if env is not None else os.environ).get("SHELL", "")).name
    return name if name in SHELLS else "bash"


def _read(path: Path) -> "tuple[str, str]":
    """Text and the encoding to write it back with. A UTF-16 profile stays UTF-16."""
    raw = path.read_bytes() if path.is_file() else b""
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16"), "utf-16"
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    return raw.decode("utf-8", errors="replace"), "utf-8"


def add_loader(path: Path, line: str) -> bool:
    """Put ``line`` in ``path`` between the markers, once. True when the file changed."""
    text, encoding = _read(path)
    newline = "\r\n" if "\r\n" in text else "\n"
    block = f"{BEGIN}{newline}{line}{newline}{END}{newline}"
    start, end = text.find(BEGIN), text.find(END)
    if start != -1 and end > start:
        tail = text[end + len(END) :]
        updated = text[:start] + block + tail.lstrip("\r\n")
    else:
        separator = "" if not text or text.endswith(("\n", "\r")) else newline
        updated = text + separator + block
    if updated == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=encoding, newline="") as handle:
        handle.write(updated)
    return True


def remove_loader(path: Path) -> bool:
    """Take the marked block out of ``path``. True when the file changed."""
    if not path.is_file():
        return False
    text, encoding = _read(path)
    start, end = text.find(BEGIN), text.find(END)
    if start == -1 or end < start:
        return False
    updated = text[:start] + text[end + len(END) :].lstrip("\r\n")
    with path.open("w", encoding=encoding, newline="") as handle:
        handle.write(updated)
    return True


def _script_path(ctx: AppContext, shell: Shell) -> Path:
    if shell.fixed_location is not None:
        return shell.fixed_location(ctx)
    return ctx.paths.state_dir / "completion" / shell.filename


def uninstall(ctx: AppContext, shell_name: str) -> List[Path]:
    """Undo :func:`install`. Returns the files changed or removed."""
    shell = SHELLS[shell_name]
    changed = [target for target in shell.startup_files(ctx) if remove_loader(target)]
    script_path = _script_path(ctx, shell)
    if script_path.is_file():
        script_path.unlink()
        changed.append(script_path)
    return changed


def install(ctx: AppContext, shell_name: str) -> List[Path]:
    """Write the script and load it from each startup file. Returns the files changed."""
    shell = SHELLS[shell_name]
    script_path = _script_path(ctx, shell)
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(shell.script(), encoding=shell.encoding)
    changed = [script_path]
    targets = shell.startup_files(ctx)
    if shell.fixed_location is None and not targets:
        raise AapDemoError(
            f"Could not find a {shell_name} startup file",
            hint=f"Add this line to it yourself: {shell.loader(script_path)}",
        )
    for target in targets:
        if add_loader(target, shell.loader(script_path)):
            changed.append(target)
    return changed


def completion(ctx: AppContext, args: argparse.Namespace) -> int:
    shell_name = args.shell or default_shell(dict(ctx.env))
    if getattr(args, "uninstall", False):
        for path in uninstall(ctx, shell_name):
            ctx.console.checkpoint(f"Removed aap-demo completion from {path}")
        return 0
    if not getattr(args, "install", False):
        sys.stdout.write(SHELLS[shell_name].script())
        return 0
    for path in install(ctx, shell_name):
        ctx.console.checkpoint(f"Updated {path}")
    if shell_name == "powershell":
        policy = _execution_policy(ctx)
        if policy in BLOCKING_POLICIES:
            ctx.console.warn(
                f"PowerShell's execution policy is {policy}, so it will not load your profile. "
                "To allow local scripts for your account: "
                "Set-ExecutionPolicy -Scope CurrentUser RemoteSigned"
            )
    ctx.console.note(f"Open a new {shell_name} window to use completion.")
    return 0
