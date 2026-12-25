"""Download and install the CRC release pinned in ``data/crc-release``.

The bundle version is baked into the ``crc`` binary. ``create`` uses this
module when the ``crc`` on PATH is missing or older than that pin, then puts
the new binary first on PATH for the rest of the command.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import platform
import re
import shutil
import stat
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Callable, Dict, List, Mapping, Optional, cast

from aap_demo.core import prompts
from aap_demo.core.errors import AapDemoError, PrerequisiteError
from aap_demo.core.paths import user_home
from aap_demo.diagnostics import crc_host
from aap_demo.exec.download import curl_argv
from aap_demo.exec.download import failed as download_failed
from aap_demo.infra.crc import managed_crc_release

MIRROR = "https://mirror.openshift.com/pub/openshift-v4/clients/crc/{release}/{name}"

_INSTALL_NAMES = frozenset(
    {
        "crc",
        "crc.exe",
        "crc-admin-helper-darwin",
        "crc-admin-helper-windows.exe",
        "crc-background-launcher.exe",
        "vfkit",
    }
)
_ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def mirror_url(release: str, name: str) -> str:
    return MIRROR.format(release=release, name=name)


def archive_filename(system: str, machine: str) -> str:
    """Archive name published for one OS and CPU, matching the CRC mirror."""
    if system == "Darwin":
        return "crc-macos-installer.pkg"
    arch = _ARCH.get(machine.lower())
    if system == "Linux" and arch:
        return f"crc-linux-{arch}.tar.xz"
    if system == "Windows" and arch == "amd64":
        return "crc-windows-installer.zip"
    raise PrerequisiteError(f"Unsupported platform for CRC install: {system} {machine}")


def parse_sha256sum(text: str, filename: str) -> str:
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == filename:
            return parts[0]
    raise AapDemoError(f"Checksum for {filename} was not in sha256sum.txt")


def extract_crc_tarball(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:xz") as tar:
        for member in tar.getmembers():
            _extract_named_member(member, tar.extractfile(member), dest)
    _require_crc_binary(dest)


def _install_file(source: Path, dest: Path) -> None:
    """Copy to a temporary name, then rename over ``dest``.

    Overwriting a signed binary in place keeps its inode. macOS then kills the
    new binary at launch (exit 137) because the kernel's cached signature no
    longer matches. A rename gives ``dest`` a new inode.
    """
    temporary = dest.with_name(f"{dest.name}.tmp{os.getpid()}")
    try:
        shutil.copy2(source, temporary)
        temporary.chmod(0o755)
        os.replace(temporary, dest)
    finally:
        if temporary.exists():
            temporary.unlink()


def extract_crc_zip(ctx: Any, archive: Path, dest: Path) -> None:
    msi_packages = []
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            name = Path(info.filename).name
            if info.is_dir():
                continue
            if name.lower().endswith(".msi"):
                msi_packages.append((name, bundle.read(info)))
                continue
            if name not in _INSTALL_NAMES:
                continue
            target = dest / name
            target.write_bytes(bundle.read(info))
            target.chmod(0o755)
    if msi_packages and not (dest / "crc.exe").is_file():
        for index, (name, payload) in enumerate(msi_packages):
            _extract_crc_msi(ctx, name, payload, archive.parent, dest, index)
    _require_crc_binary(dest)


def _extract_crc_msi(
    ctx: Any, name: str, payload: bytes, work: Path, dest: Path, index: int
) -> None:
    """Extract a Windows CRC MSI without installing it on the machine."""
    msi = work / f"crc-{index}-{Path(name).name}"
    staging = work / f"crc-msi-{index}"
    msi.write_bytes(payload)
    try:
        result = ctx.runner.run(
            [
                "msiexec.exe",
                "/a",
                str(msi),
                "/qn",
                "/norestart",
                f"TARGETDIR={staging}",
                "/l*v",
                str(work / f"crc-msi-{index}.log"),
            ]
        )
        if not result.ok:
            raise AapDemoError(
                "Could not extract the CRC Windows installer",
                hint=(result.stderr or result.stdout or "msiexec /a failed").strip(),
            )
        binaries = list(staging.rglob("crc.exe"))
        if not binaries:
            raise AapDemoError("CRC Windows installer did not contain crc.exe")
        bundle_dir = binaries[0].parent
        for install_name in _INSTALL_NAMES:
            source = bundle_dir / install_name
            if source.is_file():
                _install_file(source, dest / install_name)
    finally:
        msi.unlink(missing_ok=True)
        if staging.exists():
            shutil.rmtree(staging)


def extract_gzip_odc(payload: Path, dest: Path) -> None:
    """Unpack a macOS pkg ``Payload`` (gzip-compressed odc cpio)."""
    with gzip.open(payload, "rb") as handle:
        _extract_odc(cast(IO[bytes], handle), dest)


@dataclass(frozen=True)
class InstallMethod:
    """How one OS installs the CRC release it downloaded.

    ``needs_admin`` methods ask first: install now (an elevation prompt), or
    install it yourself and retry, or quit and run ``create`` again later.
    ``manual_steps`` takes (release, archive name, expected SHA-256).
    ``system_dir`` is where that OS's installer puts ``crc``.
    """

    install: Callable[..., Path]
    needs_admin: bool = False
    manual_steps: Optional[Callable[[str, str, str], List[str]]] = None
    system_dir: Optional[Callable[[Mapping[str, str]], Path]] = None


class InstallCancelled(Exception):
    """The person declined the elevation prompt or cancelled the installer."""


def install_managed_release(
    ctx: Any,
    *,
    current: Optional[str] = None,
    current_version: Optional[str] = None,
    ready: Optional[Callable[[], bool]] = None,
) -> Path:
    """Download the pinned CRC release, verify it, and install it for this OS.

    ``ready`` reports whether the pinned release is now installed. With it, a
    person who installs CRC by hand can retry here instead of starting over.
    """
    release = managed_crc_release()
    system = ctx.env.get("AAP_DEMO_CRC_INSTALL_OS") or platform.system()
    machine = ctx.env.get("AAP_DEMO_CRC_INSTALL_MACHINE") or platform.machine()
    filename = archive_filename(system, machine)
    method = INSTALL_METHODS.get(system, USER_INSTALL)
    work = ctx.paths.cache_dir / "crc-install" / release
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    sums = work / "sha256sum.txt"
    archive = work / filename
    manual = (ctx, method, release, filename, sums, current, ready)
    if method.needs_admin and not _install_now(ctx, release, current_version):
        return _manual_install(*manual)
    _curl(ctx, mirror_url(release, "sha256sum.txt"), sums)
    _curl(ctx, mirror_url(release, filename), archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    expected = parse_sha256sum(sums.read_text(encoding="utf-8"), filename)
    if digest != expected:
        raise AapDemoError(
            "CRC download checksum did not match",
            hint=f"Expected {expected}, got {digest}",
        )
    try:
        return method.install(ctx, archive, release, current)
    except InstallCancelled:
        ctx.console.out("  The installer was cancelled.")
        return _manual_install(*manual)


def _install_now(ctx: Any, release: str, current_version: Optional[str]) -> bool:
    """``--yes`` installs; a terminal asks; anything else prints the steps."""
    if ctx.assume_yes:
        return True
    if not prompts.can_ask(ctx.env):
        return False
    found = f"found {current_version}" if current_version else "not installed"
    ctx.console.out("")
    ctx.console.out(
        f"CRC {release} is required ({found}). Installing it needs administrator rights."
    )
    ctx.console.out("  1) Install it now: download, verify, then run the installer")
    ctx.console.out("     (you will be asked for administrator permission)")
    ctx.console.out("  2) I'll install it myself")
    return prompts.choose("Choice [1]: ", ("1", "2"), default="1") == "1"


def _manual_install(
    ctx: Any,
    method: InstallMethod,
    release: str,
    filename: str,
    sums: Path,
    current: Optional[str],
    ready: Optional[Callable[[], bool]],
) -> Path:
    """Show the steps, then retry until CRC is installed or the person quits.

    Without a terminal (or a way to check), stop so ``create`` can run again later.
    """
    steps = _manual_steps(ctx, method, release, filename, sums)
    if current is None and method.needs_admin:
        steps.append(
            f"{len(steps) + 1}. Sign out and back in (CRC's first install adds you to a group)"
        )
    stop = PrerequisiteError(
        f"Install CRC {release}, then run aap-demo create again",
        hint="\n  ".join(steps + [f"{len(steps) + 1}. Run aap-demo create again"]),
    )
    if ready is None or not prompts.can_ask(ctx.env):
        raise stop
    ctx.console.out("")
    ctx.console.out(f"Install CRC {release} yourself:")
    for step in steps:
        ctx.console.out(f"  {step}")
    while True:
        answer = prompts.choose(
            "Press Enter to retry once CRC is installed, or q to quit: ", ("r", "q"), default="r"
        )
        if answer != "r":
            raise stop
        system_dir = method.system_dir(ctx.env) if method.system_dir else None
        if system_dir is not None and any((system_dir / n).is_file() for n in ("crc", "crc.exe")):
            _prefer_bin_dir(ctx, system_dir)
        if ready():
            ctx.console.out(f"  CRC {release} found.")
            _require_sign_in(release, first_install=current is None)
            return system_dir or Path()
        ctx.console.out(f"  CRC {release} is not installed yet.")


def _manual_steps(
    ctx: Any, method: InstallMethod, release: str, filename: str, sums: Path
) -> List[str]:
    """Numbered steps. The checksum is shown when it can be fetched."""
    expected = ""
    if ctx.runner.run(curl_argv(mirror_url(release, "sha256sum.txt"), str(sums))).ok:
        try:
            expected = parse_sha256sum(sums.read_text(encoding="utf-8"), filename)
        except (AapDemoError, OSError):
            expected = ""
    raw = method.manual_steps(release, filename, expected) if method.manual_steps else []
    return [f"{index}. {step}" for index, step in enumerate(raw, 1)]


def _require_sign_in(release: str, *, first_install: bool) -> None:
    """A first install adds the user to crc-users, which applies at next sign-in."""
    if not first_install:
        return
    raise PrerequisiteError(
        f"CRC {release} is installed. Sign out of Windows and back in before you continue",
        hint="The installer added you to the crc-users group, which applies at your next"
        " sign-in (restart if Windows asks).\n  Then run: aap-demo create",
    )


def _install_from_archive(ctx: Any, archive: Path, release: str, current: Optional[str]) -> Path:
    """Unpack into the cache and publish to ~/.local/bin. No administrator rights needed."""
    filename = archive.name
    install_dir = ctx.paths.cache_dir / "crc" / release
    if install_dir.exists():
        shutil.rmtree(install_dir)
    install_dir.mkdir(parents=True)
    if filename.endswith(".tar.xz"):
        extract_crc_tarball(archive, install_dir)
    elif filename.endswith(".zip"):
        extract_crc_zip(ctx, archive, install_dir)
    else:
        _extract_macos_pkg(ctx, archive, install_dir)
    home = user_home(ctx.env)
    _publish(install_dir, current, home)
    if archive.suffix == ".pkg":
        # macOS setup records the binary path and rejects a different one on restart.
        install_dir = home / ".local" / "bin"
    _prefer_bin_dir(ctx, install_dir)
    _stop_stale_daemon(ctx, home / ".local" / "bin" / "crc")
    ctx.console.out(f"  CRC {release} installed to {install_dir}")
    return install_dir


# Windows Installer and UAC exit codes.
_MSI_REBOOT_REQUIRED = 3010
_MSI_USER_CANCELLED = 1602
_UAC_DECLINED = 1223
WINDOWS_INSTALL_DIR = ("Red Hat OpenShift Local",)


def windows_install_dir(env: Any) -> Path:
    """Where CRC's MSI installs: Program Files (the 64-bit one from a 32-bit process too)."""
    base = env.get("ProgramW6432") or env.get("ProgramFiles") or r"C:\Program Files"
    return Path(base, *WINDOWS_INSTALL_DIR)


def _ps_literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def elevated_msiexec_argv(msi: Path, log: Path) -> List[str]:
    """Run the MSI as administrator. Windows shows its UAC prompt.

    A declined prompt makes ``Start-Process`` throw; that exits 1223, the
    Windows code for a cancelled operation.
    """
    arguments = f'/i "{msi}" /passive /norestart /l*v "{log}"'
    script = (
        "try { $p = Start-Process -FilePath msiexec.exe -ArgumentList "
        + _ps_literal(arguments)
        + " -Verb RunAs -Wait -PassThru -ErrorAction Stop; exit $p.ExitCode }"
        + f" catch {{ exit {_UAC_DECLINED} }}"
    )
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]


def _install_windows_msi(ctx: Any, archive: Path, release: str, current: Optional[str]) -> Path:
    """Install the MSI from the release ZIP, as CRC's own installer does.

    The MSI also creates the crc-users group, the admin helper service, and
    the daemon task. A crc.exe unpacked into the user's profile has none of
    them, and would talk to the daemon of the older CRC that is still installed.
    """
    with zipfile.ZipFile(archive) as bundle:
        names = [
            info.filename for info in bundle.infolist() if info.filename.lower().endswith(".msi")
        ]
        if not names:
            raise AapDemoError("CRC Windows download did not contain an installer (.msi)")
        msi = archive.parent / Path(names[0]).name
        msi.write_bytes(bundle.read(names[0]))
    log = archive.parent / "crc-msi-install.log"
    ctx.console.out(
        "  Running the CRC installer. Approve the Windows permission prompt to continue."
    )
    result = ctx.runner.run(elevated_msiexec_argv(msi, log), timeout=1800)
    code = result.returncode
    if code in (_UAC_DECLINED, _MSI_USER_CANCELLED):
        raise InstallCancelled()
    if code not in (0, _MSI_REBOOT_REQUIRED):
        raise AapDemoError(
            f"The CRC {release} installer failed (msiexec exit {code})",
            hint=f"Installer log: {log}",
        )
    install_dir = windows_install_dir(ctx.env)
    if not (install_dir / "crc.exe").is_file():
        raise AapDemoError(
            f"The CRC installer finished, but {install_dir}\\crc.exe is missing",
            hint=f"Installer log: {log}",
        )
    _prefer_bin_dir(ctx, install_dir)
    _stop_stale_daemon(ctx, install_dir / "crc.exe")
    ctx.console.out(f"  CRC {release} installed to {install_dir}")
    _require_sign_in(release, first_install=current is None or code == _MSI_REBOOT_REQUIRED)
    return install_dir


def _windows_manual_steps(release: str, filename: str, expected: str) -> List[str]:
    check = (
        f"Check it: (Get-FileHash {filename}).Hash should be {expected.upper()}"
        if expected
        else f"Check it against {mirror_url(release, 'sha256sum.txt')}"
    )
    return [
        f"Download {mirror_url(release, filename)}",
        check,
        "Unzip it and run crc-windows-amd64.msi (it asks for administrator rights)",
    ]


USER_INSTALL = InstallMethod(install=_install_from_archive)
INSTALL_METHODS: Dict[str, InstallMethod] = {
    "Windows": InstallMethod(
        install=_install_windows_msi,
        needs_admin=True,
        manual_steps=_windows_manual_steps,
        system_dir=windows_install_dir,
    ),
}


# Recheck the exact executable and command line at stop time. Pass process
# data as environment values so paths never become PowerShell source.
WINDOWS_STOPPER = (
    "powershell",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    "Get-CimInstance Win32_Process -Filter \"Name='crc.exe'\" "
    "| Where-Object { $_.ExecutablePath -eq $env:AAP_STALE_CRC_PATH "
    "-and $_.CommandLine -and $_.CommandLine.Trim() -ceq $env:AAP_STALE_CRC_COMMAND } "
    "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
)
#: A cold PowerShell CIM query can outrun diagnose's probe budget, and an
#: install is already slow, so listing and stopping get a longer leash.
STALE_DAEMON_TIMEOUT_SECONDS = 30.0


def _stop_stale_daemon(ctx: Any, installed: Path) -> None:
    """CRC 2.64's client rejects an older daemon. Stop one left from a previous binary.

    The process listing is the one ``diagnose`` reads, so install and diagnose
    answer "is a daemon running, and from which binary" with one rule instead
    of probing socket files: only a daemon whose binary differs from
    ``installed`` is stale. A host that cannot be listed, or a stop that
    fails, never blocks the install.
    """
    system = ctx.env.get("AAP_DEMO_CRC_INSTALL_OS") or platform.system()
    listing = crc_host.list_processes(ctx.runner, system, timeout=STALE_DAEMON_TIMEOUT_SECONDS)
    if listing is None:
        return
    stale = [
        line
        for line in crc_host.daemon_lines(listing)
        if crc_host.runs_other_binary(line, str(installed), system)
    ]
    for line in stale:
        program, _ = crc_host.split_command(line)
        try:
            if system == "Windows":
                ctx.runner.run(
                    list(WINDOWS_STOPPER),
                    env={"AAP_STALE_CRC_PATH": program, "AAP_STALE_CRC_COMMAND": line},
                    timeout=STALE_DAEMON_TIMEOUT_SECONDS,
                )
            else:
                # Anchor the executable and subcommand, not an arbitrary
                # substring in another process's arguments.
                pattern = "^" + re.escape(program) + "[[:space:]]+daemon([[:space:]]|$)"
                ctx.runner.run(["pkill", "-f", pattern], timeout=STALE_DAEMON_TIMEOUT_SECONDS)
        except Exception:  # best effort, as for the initial listing
            continue


def remove_old_bundle_cache(home: Path, version: str) -> int:
    """Delete cached bundles whose names contain ``version`` (for example 4.21.0)."""
    cache = home / ".crc" / "cache"
    if not version or not cache.is_dir():
        return 0
    removed = 0
    for child in cache.iterdir():
        if version not in child.name:
            continue
        if child.is_dir():
            shutil.rmtree(child, onerror=_remove_readonly_and_retry)
        else:
            child.unlink()
        removed += 1
    return removed


def _remove_readonly_and_retry(function: Any, path: str, exc_info: Any) -> None:
    """Clear CRC's read-only cache-file attribute and retry the removal."""
    os.chmod(path, stat.S_IWRITE)
    function(path)


def _curl(ctx: Any, url: str, dest: Path) -> None:
    result = ctx.runner.run(curl_argv(url, str(dest)))
    if not result.ok or not dest.is_file():
        raise download_failed("CRC", url)


def _extract_macos_pkg(ctx: Any, archive: Path, dest: Path) -> None:
    expanded = archive.parent / "pkg"
    result = ctx.runner.run(["pkgutil", "--expand", str(archive), str(expanded)])
    if not result.ok:
        raise AapDemoError(
            "Could not expand the CRC macOS package",
            hint="pkgutil --expand failed",
        )
    payloads = list(expanded.rglob("Payload"))
    if not payloads:
        raise AapDemoError("CRC macOS package did not contain a Payload")
    staging = archive.parent / "payload"
    staging.mkdir()
    extract_gzip_odc(payloads[0], staging)
    bundled = staging / "usr" / "local" / "crc"
    if not bundled.is_dir():
        raise AapDemoError("CRC macOS package did not contain /usr/local/crc")
    for name in _INSTALL_NAMES:
        source = bundled / name
        if source.is_file():
            _install_file(source, dest / name)
    _require_crc_binary(dest)


def _extract_named_member(member: tarfile.TarInfo, source: Optional[IO[bytes]], dest: Path) -> None:
    name = Path(member.name).name
    if source is None or not member.isfile() or name not in _INSTALL_NAMES:
        return
    if ".." in Path(member.name).parts:
        return
    target = dest / name
    target.write_bytes(source.read())
    target.chmod(0o755)


def _extract_odc(handle: IO[bytes], dest: Path) -> None:
    while True:
        header = _read_exact(handle, 76)
        if header is None:
            break
        if header[:6] != b"070707":
            raise AapDemoError("CRC package payload is not an odc cpio archive")
        mode = int(header[18:24], 8)
        namesize = int(header[59:65], 8)
        filesize = int(header[65:76], 8)
        raw_name = _read_exact(handle, namesize)
        if raw_name is None:
            raise AapDemoError("CRC package payload ended inside a file name")
        name = raw_name.split(b"\0", 1)[0].decode("utf-8", "replace")
        data = _read_exact(handle, filesize)
        if data is None:
            raise AapDemoError("CRC package payload ended inside a file")
        if name == "TRAILER!!!":
            return
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            continue
        target = dest / relative
        if mode & 0o170000 == 0o040000:
            target.mkdir(parents=True, exist_ok=True)
            continue
        if mode & 0o170000 != 0o100000:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _read_exact(handle: IO[bytes], size: int) -> Optional[bytes]:
    if size == 0:
        return b""
    chunks = []
    remaining = size
    while remaining:
        chunk = handle.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _require_crc_binary(dest: Path) -> None:
    if not (dest / "crc").is_file() and not (dest / "crc.exe").is_file():
        raise AapDemoError("CRC archive did not contain a crc binary")


def _publish(install_dir: Path, current: Optional[str], home: Path) -> None:
    """Install binaries where a later shell will find them.

    The directory of the current ``crc`` is often root-owned (``/usr/local/bin``
    on macOS). ``~/.local/bin`` is the writable location pipx already puts first
    on PATH, so the new binary wins over that system symlink.
    """
    targets = [home / ".local" / "bin"]
    if current and os.name != "nt":
        system_dir = Path(current).resolve().parent
        if os.access(system_dir, os.W_OK):
            targets.append(system_dir)
    for target_dir in targets:
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in _INSTALL_NAMES:
            source = install_dir / name
            if source.is_file():
                _install_file(source, target_dir / name)


def _prefer_bin_dir(ctx: Any, bin_dir: Path) -> None:
    from aap_demo.exec.runner import EnvRunner

    prefix = str(bin_dir)
    current = ctx.env.get("PATH", "")
    if not current or current.split(os.pathsep)[0] != prefix:
        ctx.env["PATH"] = prefix + (os.pathsep + current if current else "")
    runner = ctx.runner
    if isinstance(runner, EnvRunner):
        runner.env["PATH"] = ctx.env["PATH"]
    else:
        ctx.runner = EnvRunner(runner, dict(ctx.env))
