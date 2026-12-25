"""Host-side CRC checks for ``aap-demo diagnose``.

The cluster checks look from kubectl inward, so they cannot tell a missing
cluster from a VM that CRC cannot reach. These checks look at the host: the
``crc`` binary, whether ``crc status`` answers, the ``crc daemon`` that carries
the VM's network, the stale ``docker.sock`` an interrupted start leaves behind,
and (on macOS) the SSH forward it serves on 127.0.0.1:2222.
"""

from __future__ import annotations

import ntpath
import os
import platform
import posixpath
import shlex
import shutil
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from aap_demo.infra import crc as infra_crc

#: ``crc`` forwards the VM's SSH here on macOS (vfkit, user-mode networking).
SSH_FORWARD = ("127.0.0.1", 2222)
#: Bound on ``crc version`` and ``ps`` so a stuck host cannot hang diagnose.
PROBE_TIMEOUT_SECONDS = 6.0
#: How to list running crc processes with their command lines, per OS.
#: Every other OS has ``ps``. Windows has no ``ps``, so ask CIM, and only for
#: crc.exe: the daemon and any ``crc start`` or ``stop`` all run as crc.exe.
DEFAULT_PROCESS_LISTER: Tuple[str, ...] = ("ps", "-axo", "command=")
PROCESS_LISTERS: Dict[str, Tuple[str, ...]] = {
    "Windows": (
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Get-CimInstance Win32_Process -Filter \"Name='crc.exe'\" "
        "| ForEach-Object { $_.CommandLine }",
    ),
}
FIX_HINT = (
    "Check for a running 'crc start' and let it finish. If CRC is not set up, "
    "run 'crc setup', check 'crc status', then run 'aap-demo start'."
)


def list_processes(
    runner: Any, system: Optional[str] = None, *, timeout: float = PROBE_TIMEOUT_SECONDS
) -> Optional[str]:
    """Command lines of every running process, or None when the host cannot be listed.

    ``diagnose`` and the CRC installer share this, so one per-OS lister answers
    "what is running" for both.
    """
    lister = list(PROCESS_LISTERS.get(system or platform.system(), DEFAULT_PROCESS_LISTER))
    if shutil.which(lister[0]) is None:
        return None
    try:
        result = runner.run(lister, timeout=timeout)
    except Exception:  # noqa: BLE001 - a hung or failing lister must not hang the caller
        return None
    return result.stdout if result.ok else None


@dataclass
class HostProbe:
    """What the checks read from the host. Tests pass stand-ins."""

    system: str
    which_crc: Callable[[], Optional[str]]
    crc_version: Callable[[], str]
    status: Callable[[], Dict[str, Any]]
    machine_exists: Callable[[], bool]
    #: Command lines of running ``crc daemon`` processes, or None when the
    #: processes could not be listed.
    daemons: Callable[[], Optional[List[str]]]
    port_open: Callable[[str, int], bool]
    resolve: Callable[[str], str] = os.path.realpath
    active_operation: Callable[[], bool] = lambda: False
    #: Evidence that ~/.crc/machines/crc/docker.sock is stale and blocks the
    #: next start (issue #398), or None when the socket is healthy or absent.
    stale_socket: Callable[[], Optional[Dict[str, str]]] = lambda: None

    @classmethod
    def live(cls, runner: Any, home: Path, *, system: Optional[str] = None) -> "HostProbe":
        system = system or platform.system()

        def version() -> str:
            try:
                result = runner.run(["crc", "version"], timeout=PROBE_TIMEOUT_SECONDS)
            except Exception:  # noqa: BLE001 - a hung crc must not hang diagnose
                return ""
            return result.stdout if result.ok else ""

        def processes() -> Optional[str]:
            return list_processes(runner, system)

        def daemons() -> Optional[List[str]]:
            listing = processes()
            return None if listing is None else daemon_lines(listing)

        def active_operation() -> bool:
            listing = processes() or ""
            return any(_is_crc_operation(line) for line in listing.splitlines())

        return cls(
            system=system,
            which_crc=lambda: shutil.which("crc"),
            crc_version=version,
            status=lambda: infra_crc.status_json(runner),
            machine_exists=lambda: infra_crc.machine_exists(home),
            daemons=daemons,
            port_open=_port_open,
            active_operation=active_operation,
            stale_socket=lambda: infra_crc.stale_docker_socket(runner, home),
        )


def split_command(line: str) -> Tuple[str, List[str]]:
    """A process command line as (program, arguments).

    Windows quotes a program path that has spaces, for example
    ``"C:\\Program Files\\Red Hat OpenShift Local\\crc.exe" daemon``.
    """
    line = line.strip()
    if line.startswith('"'):
        program, _, rest = line[1:].partition('"')
        return program, rest.split()
    parts = line.split()
    return (parts[0], parts[1:]) if parts else ("", [])


def _is_crc(program: str) -> bool:
    # ntpath.basename splits on both / and \, so one rule serves every OS.
    return ntpath.basename(program).lower() in {"crc", "crc.exe"}


def _crc_subcommand(line: str) -> str:
    program, args = split_command(line)
    return args[0] if args and _is_crc(program) else ""


def daemon_lines(ps_output: str) -> List[str]:
    """Process command lines whose program is ``crc`` running ``daemon``."""
    return [line.strip() for line in ps_output.splitlines() if _crc_subcommand(line) == "daemon"]


def _is_crc_operation(line: str) -> bool:
    """Whether a process line is an in-progress ``crc start`` or ``stop``."""
    return _crc_subcommand(line) in {"start", "stop"}


def _is_absolute(path: str) -> bool:
    # Either form: a test or a report may describe a host other than this one.
    return posixpath.isabs(path) or ntpath.isabs(path)


def same_file(a: str, b: str, system: str) -> bool:
    # Windows ignores case: which() can say crc.EXE where the process says crc.exe.
    if system == "Windows":
        return ntpath.normcase(a) == ntpath.normcase(b)
    return a == b


def runs_other_binary(line: str, installed: str, system: str) -> bool:
    """Whether a ``crc daemon`` process line runs a binary other than ``installed``.

    The installer asks this of every daemon it finds, so install and diagnose
    judge staleness with one rule. A bare program name (launched through PATH)
    cannot be tied to a binary, so it is never stale; an absolute path is
    resolved first because ``crc setup`` links the daemon through
    ``~/.crc/bin/crc``.
    """
    program = split_command(line)[0]
    if not _is_absolute(program):
        return False
    return not same_file(os.path.realpath(program), os.path.realpath(installed), system)


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


@dataclass
class HostFindings:
    """What the cluster section needs to word its own result."""

    unresponsive: bool = False
    crc_state: str = infra_crc.STATE_NOT_CREATED
    crc_status: str = "Unknown"


def check(probe: HostProbe, rec: Any) -> HostFindings:
    """Record the ``OpenShift Local host`` section on ``rec``."""
    findings = HostFindings()
    rec.start("OpenShift Local host")
    crc = probe.which_crc()
    if crc is None:
        rec.fail("crc not found on PATH — run: aap-demo create (it installs CRC)")
        return findings
    client = infra_crc.crc_client_version(probe.crc_version()) or "version unknown"
    rec.ok(f"crc {client}: {crc}")

    data = probe.status()
    exists = probe.machine_exists()
    failed = False
    crc_status = str(data.get("crcStatus", "Unknown"))
    findings.crc_status = crc_status
    state = infra_crc.state_from_status(data)
    findings.crc_state = state
    if exists and crc_status in {"Starting", "Stopping"}:
        rec.info(f"CRC is {crc_status.lower()}; wait for the transition to finish")
    elif exists and state == infra_crc.STATE_NOT_CREATED and not probe.active_operation():
        findings.unresponsive = True
        failed = True
        rec.fail("CRC does not answer 'crc status', but a VM exists — a 'crc start' may be hung")
    elif exists and state == infra_crc.STATE_NOT_CREATED:
        rec.info("crc start/stop is still running; CRC status may be temporarily unknown")

    lines = probe.daemons()
    if lines is None:
        rec.info("crc daemon: could not list running processes")
    elif not lines:
        if exists:
            failed = True
            rec.fail("crc daemon is not running")
        else:
            rec.info("crc daemon is not running (no VM yet)")
    else:
        # On macOS and Linux `crc setup` links ~/.crc/bin/crc to the crc it ran
        # from, and the daemon runs through that link. A link left from another
        # install (bash, an older pkg, a removed binary) gives the VM a stale
        # daemon. On Windows the daemon runs crc.exe from where it is installed.
        program = split_command(lines[0])[0]
        daemon_target, crc_target = probe.resolve(program), probe.resolve(crc)
        if _is_absolute(program) and not same_file(daemon_target, crc_target, probe.system):
            failed = True
            rec.fail(
                f"crc daemon runs {program} ({daemon_target}), "
                f"but crc on PATH is {crc} ({crc_target})"
            )
        else:
            rec.ok("crc daemon running")

    stale = probe.stale_socket()
    if stale is not None:
        failed = True
        rec.fail(f"Stale docker.sock blocks 'crc start': {stale['path']}")
        rec.info(
            "The VM and its data are intact. Remove only the socket, then start again:"
            f"  rm {shlex.quote(stale['path'])}"
        )

    running = state == infra_crc.STATE_RUNNING
    if probe.system == "Darwin" and (running or findings.unresponsive):
        host, port = SSH_FORWARD
        if probe.port_open(host, port):
            rec.ok(f"VM SSH forward {host}:{port} answers")
        else:
            failed = True
            rec.fail(f"Nothing answers on {host}:{port}, the VM's SSH forward")

    if failed:
        rec.info(FIX_HINT)
    return findings


__all__ = ["HostProbe", "HostFindings", "check", "daemon_lines", "FIX_HINT"]
