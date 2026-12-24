"""Host-level conflicts that make ``crc start`` fail (#381).

CRC's VM needs the host ports 2222 (its SSH forward) and 80/443 (the HTTP and
HTTPS forwards), and a vfkit VM whose network does not collide with another VM
on the host. A running Podman machine is the classic collision: its vfkit VM
shared MAC ``5a:94:ef:e4:0c:ee`` with CRC's and took the vfkit API down
(crc-org/crc#3996), and a process already holding one of these ports makes
``crc start`` fail late and confusingly (crc-org/crc#3255, crc-org/crc#3855).

``create`` and ``start`` call :func:`check` before they touch CRC. The probes
are injectable like ``diagnostics.crc_host.HostProbe``: unit tests pass
stand-ins and never run ``lsof``, ``ss`` or ``podman``.

CRC has no setting to change these ports (``crc config`` exposes no port keys),
so an interactive run offers to stop the conflicting process or Podman machine,
and every other run fails with the command that fixes it. Ownership is judged
only where the host names the holding process; where it cannot, the port is
reported as a warning so an unidentified listener cannot block startup.
"""

from __future__ import annotations

import json
import ntpath
import platform
import re
import shutil
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from aap_demo.core import prompts
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError
from aap_demo.core.output import is_structured

#: The host ports CRC's VM needs: its SSH forward, then the HTTP/HTTPS forwards.
REQUIRED_PORTS: Tuple[int, ...] = (2222, 80, 443)
#: Bounds on every probe, so a stuck host tool cannot hang create or start.
PROBE_TIMEOUT_SECONDS = 6.0
#: Seconds to wait after a kill before re-checking the port.
KILL_GRACE_SECONDS = 2.0

_MAC_RE = re.compile(r"(?:--mac-address[= ]|mac=)([0-9a-fA-F:]{17})")
_PID_RE = re.compile(r"pid=(\d+)")
_USER_RE = re.compile(r'\(\("([^"]+)"')
_PORT_TAIL_RE = re.compile(r":(\d+)$")

__all__ = [
    "KILL_GRACE_SECONDS",
    "PROBE_TIMEOUT_SECONDS",
    "REQUIRED_PORTS",
    "ConflictProbe",
    "Listener",
    "check",
    "is_crc_program",
    "parse_lsof",
    "parse_powershell_listeners",
    "parse_process_listing",
    "parse_ss",
]


@dataclass(frozen=True)
class Listener:
    """One host TCP listener on a port CRC needs, with its owner if named.

    ``pid`` and ``program`` stay ``None``/empty when the platform would not
    say who holds the socket (another user's process without root, say).
    """

    port: int
    pid: Optional[int]
    program: str


#: PowerShell that prints ``<pid>\t<command line>`` rows for every process.
_WINDOWS_PROCESSES: Tuple[str, ...] = (
    "powershell",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    'Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId)`t$($_.CommandLine)" }',
)


@dataclass
class ConflictProbe:
    """What the checks read from the host. Tests pass stand-ins.

    Every reader returns ``None`` for "the probe failed" and an empty
    container for "it ran and found nothing", so a broken host tool warns
    instead of inventing a conflict.
    """

    system: str
    listeners: Callable[[], Optional[List[Listener]]]
    processes: Callable[[], Optional[Dict[int, str]]]
    has_podman: Callable[[], bool]
    podman_machines: Callable[[], Optional[List[Dict[str, Any]]]]
    kill: Callable[[int], bool]
    stop_podman: Callable[[str], bool]
    sleep: Callable[[float], None] = time.sleep

    @classmethod
    def live(
        cls,
        runner: Any,
        *,
        system: Optional[str] = None,
        ports: Sequence[int] = REQUIRED_PORTS,
    ) -> "ConflictProbe":
        """A probe that shells out through ``runner``, per platform."""
        system = system or platform.system()

        def attempt(argv: Sequence[str]) -> Optional[Any]:
            try:
                return runner.run(list(argv), timeout=PROBE_TIMEOUT_SECONDS)
            except Exception:  # noqa: BLE001 - a stuck or missing host tool must not hang create
                return None

        def listeners() -> Optional[List[Listener]]:
            if system == "Windows":
                result = attempt(_windows_listeners_argv(ports))
                if result is None or not result.ok:
                    return None
                return parse_powershell_listeners(result.stdout or "", ports)
            if shutil.which("lsof") is not None:
                result = attempt(
                    ["lsof", "-nP"] + [f"-iTCP:{port}" for port in ports] + ["-sTCP:LISTEN"]
                )
                if result is not None and (result.ok or result.returncode == 1):
                    # lsof exits 1 with no output when nothing listens: a pass.
                    return parse_lsof(result.stdout or "", ports)
            if shutil.which("ss") is not None:
                result = attempt(["ss", "-H", "-ltnp"])
                if result is not None and result.ok:
                    return parse_ss(result.stdout or "", ports)
            return None

        def processes() -> Optional[Dict[int, str]]:
            if system == "Windows":
                result = attempt(_WINDOWS_PROCESSES)
            elif shutil.which("ps") is not None:
                result = attempt(["ps", "-axo", "pid=,command="])
            else:
                result = None
            if result is None or not result.ok:
                return None
            return parse_process_listing(result.stdout or "")

        def podman_machines() -> Optional[List[Dict[str, Any]]]:
            result = attempt(["podman", "machine", "list", "--format", "json"])
            if result is None or not result.ok:
                return None
            try:
                data = json.loads(result.stdout or "[]")
            except ValueError:
                return None
            return data if isinstance(data, list) else None

        def kill(pid: int) -> bool:
            argv = (
                ["taskkill", "/PID", str(pid), "/F"] if system == "Windows" else ["kill", str(pid)]
            )
            result = attempt(argv)
            return result is not None and result.ok

        def stop_podman(name: str) -> bool:
            result = attempt(["podman", "machine", "stop", name])
            return result is not None and result.ok

        return cls(
            system=system,
            listeners=listeners,
            processes=processes,
            has_podman=lambda: shutil.which("podman") is not None,
            podman_machines=podman_machines,
            kill=kill,
            stop_podman=stop_podman,
        )


def _windows_listeners_argv(ports: Sequence[int]) -> List[str]:
    """PowerShell that prints ``<port> <pid> <process name>`` rows."""
    joined = ", ".join(str(port) for port in ports)
    script = (
        "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue"
        f" | Where-Object {{ $_.LocalPort -in {joined} }}"
        " | Where-Object { $_.LocalPort -ne 2222 -or "
        "$_.LocalAddress -in '127.0.0.1','0.0.0.0','::','::ffff:127.0.0.1' }"
        " | ForEach-Object { $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue;"
        ' "$($_.LocalPort) $($_.OwningProcess) $($p.ProcessName)" }'
    )
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]


def _listener_port(endpoint: str, ports: Sequence[int]) -> Optional[int]:
    match = _PORT_TAIL_RE.search(endpoint)
    if not match:
        return None
    port = int(match.group(1))
    # CRC forwards SSH on IPv4 loopback. A different interface can use
    # the same port without conflicting with that forward.
    if port == 2222 and endpoint[: match.start()] not in {
        "*",
        "0.0.0.0",
        "127.0.0.1",
        "[::]",
        "[::ffff:127.0.0.1]",
    }:
        return None
    return port if port in ports else None


def parse_lsof(text: str, ports: Sequence[int]) -> List[Listener]:
    """``lsof -nP -iTCP:<port> -sTCP:LISTEN`` rows to listeners.

    The NAME column ends in ``:<port>`` for every form lsof prints
    (``127.0.0.1:2222``, ``*:443``, ``[::1]:80``), so the port comes from the
    column and never from the query.
    """
    listeners: List[Listener] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 2 or not fields[1].isdigit():
            continue  # the header, or a row lsof could not fully read
        for name_field in fields[3:]:
            port = _listener_port(name_field, ports)
            if port is not None:
                listeners.append(Listener(port, int(fields[1]), fields[0]))
                break
    return listeners


def parse_ss(text: str, ports: Sequence[int]) -> List[Listener]:
    """``ss -H -ltnp`` rows to listeners.

    Only the socket owner's own processes show a ``users:`` column without
    root, so another user's listener keeps its port and loses its owner.
    """
    listeners: List[Listener] = []
    for line in text.splitlines():
        fields = line.split()
        # ss -H -ltnp prints state, queues, local endpoint, then peer.
        port = _listener_port(fields[3], ports) if len(fields) >= 5 else None
        if port is None:
            continue
        pid_match = _PID_RE.search(line)
        user_match = _USER_RE.search(line)
        listeners.append(
            Listener(
                port,
                int(pid_match.group(1)) if pid_match else None,
                user_match.group(1) if user_match else "",
            )
        )
    return listeners


def parse_powershell_listeners(text: str, ports: Sequence[int]) -> List[Listener]:
    """``<port> <pid> <process name>`` rows from the Windows probe."""
    listeners: List[Listener] = []
    for line in text.splitlines():
        fields = line.split(None, 2)
        if len(fields) < 2 or not fields[0].isdigit() or not fields[1].isdigit():
            continue
        port = int(fields[0])
        if port in ports:
            listeners.append(
                Listener(port, int(fields[1]), fields[2].strip() if len(fields) > 2 else "")
            )
    return listeners


def parse_process_listing(text: str) -> Dict[int, str]:
    """``ps -axo pid=,command=`` or the Windows CIM rows to ``{pid: command line}``."""
    processes: Dict[int, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("\t", 1) if "\t" in line else line.split(None, 1)
        if len(parts) == 2 and parts[0].strip().isdigit():
            processes[int(parts[0].strip())] = parts[1].strip()
    return processes


def is_crc_program(program: str) -> bool:
    """Whether a process name is CRC itself (``ntpath.basename`` splits on / and \\)."""
    return ntpath.basename(program).lower() in {"crc", "crc.exe"}


def _crc_owned(listener: Listener, processes: Optional[Dict[int, str]]) -> bool:
    """Whether a listener belongs to CRC itself.

    The crc daemon holds 2222/80/443 whenever it runs, with or without a VM,
    so its own listeners are never a conflict. A vfkit process is CRC's only
    when its command line comes from the ``.crc`` machine directory; any other
    vfkit belongs to Podman or to a stale run, and is a conflict.
    """
    if is_crc_program(listener.program):
        return True
    if ntpath.basename(listener.program).lower() in {"vfkit", "vfkit.exe"}:
        command = (processes or {}).get(listener.pid or -1, "")
        return ".crc" in command
    return False


def check(
    ctx: AppContext,
    *,
    probe: Optional[ConflictProbe] = None,
    ports: Sequence[int] = REQUIRED_PORTS,
) -> None:
    """Fail before CRC when the host cannot give its VM what it needs (#381).

    A process holding one of ``ports`` stops ``crc start`` from binding it, and
    a running Podman machine can share CRC's vfkit MAC. Interactive runs are
    offered the fix (kill the holder, stop the machine); quiet, structured and
    unattended runs fail with the command to run instead. A probe that cannot
    read the host warns and lets the run continue. An explicit ``probe`` must
    itself cover ``ports``, or ``check`` never asks about them.
    """
    p = probe if probe is not None else ConflictProbe.live(ctx.runner, ports=ports)
    processes = p.processes()
    _check_ports(ctx, p, ports, processes)
    _check_podman(ctx, p)
    _warn_shared_macs(ctx.console, processes)


def _can_ask(ctx: AppContext) -> bool:
    """Like ``bootstrap._ask_vm_size``: questions only where someone can answer."""
    if ctx.assume_yes or ctx.quiet or is_structured(ctx.output):
        return False
    return prompts.can_ask(ctx.env)


def _check_ports(
    ctx: AppContext,
    p: ConflictProbe,
    ports: Sequence[int],
    processes: Optional[Dict[int, str]],
) -> None:
    listeners = p.listeners()
    if listeners is None:
        ctx.console.warn(
            "Could not list host TCP listeners, so the ports CRC needs ("
            + ", ".join(str(port) for port in ports)
            + ") were not checked"
        )
        return
    conflicts = sorted(
        (
            listener
            for listener in listeners
            if listener.port in ports and not _crc_owned(listener, processes)
        ),
        key=lambda listener: listener.port,
    )
    confirmed = []
    for listener in conflicts:
        if (
            listener.pid is None
            or not listener.program
            or (
                listener.program.lower() in {"vfkit", "vfkit.exe"}
                and not (processes or {}).get(listener.pid)
            )
        ):
            ctx.console.warn(
                f"Port {listener.port} has an unknown owner. Check with: "
                f"{_finder(listener.port, p.system)}"
            )
        else:
            confirmed.append(listener)
    if not conflicts:
        ctx.console.progress("CRC host ports clear: " + ", ".join(str(port) for port in ports))
        return
    stuck = [
        listener for listener in dict.fromkeys(confirmed) if not _resolve_port(ctx, p, listener)
    ]
    if stuck:
        raise AapDemoError(
            "CRC cannot start: host port(s) in use: "
            + ", ".join(f"{listener.port} ({_describe(listener)})" for listener in stuck),
            hint=_port_hint(stuck, p.system),
        )


def _resolve_port(ctx: AppContext, p: ConflictProbe, listener: Listener) -> bool:
    """Free one held port, interactively. True when it is free afterwards."""
    label = _describe(listener)
    if listener.pid is None or _protected(listener, p.system) or not _can_ask(ctx):
        return False
    question = (
        f"Port {listener.port} is held by {label}, and CRC needs it for its VM. "
        f"Kill {label}? [y/N] "
    )
    if not prompts.confirm(question):
        return False
    # A prompt can stay open while the listener exits or its PID is reused.
    current = p.listeners()
    if current is None:
        raise AapDemoError(f"Could not recheck port {listener.port}. No process was stopped.")
    if listener not in current:
        if any(item.port == listener.port for item in current):
            raise AapDemoError(
                f"Port {listener.port} changed owners. Check it again before stopping anything."
            )
        return True
    if not p.kill(listener.pid):
        return False
    p.sleep(KILL_GRACE_SECONDS)
    if _still_holds(p, listener.port):
        raise AapDemoError(
            f"Port {listener.port} is still held or could not be verified",
            hint=f"Recheck the current owner with: {_finder(listener.port, p.system)}",
        )
    return True


def _still_holds(p: ConflictProbe, port: int) -> bool:
    listeners = p.listeners()
    return listeners is None or any(listener.port == port for listener in listeners)


def _describe(listener: Listener) -> str:
    if listener.pid is not None:
        return f"{listener.program or 'an unknown process'} (pid {listener.pid})"
    return listener.program or "an unknown process"


def _finder(port: int, system: str) -> str:
    if system == "Windows":
        return f"Get-NetTCPConnection -State Listen -LocalPort {port}"
    if system == "Darwin":
        return f"sudo lsof -nP -iTCP:{port} -sTCP:LISTEN"
    return f"sudo ss -ltnp 'sport = :{port}'"


def _protected(listener: Listener, system: str) -> bool:
    return listener.pid in {0, 1} or (system == "Windows" and listener.pid == 4)


def _port_hint(conflicts: Sequence[Listener], system: str) -> str:
    """How to free the ports by hand. CRC has no setting to change them."""
    ports = ", ".join(str(listener.port) for listener in conflicts)
    if any(_protected(item, system) for item in conflicts):
        return f"Check the system services using port(s) {ports}. Do not stop system processes."
    if len(conflicts) == 1 and conflicts[0].pid is not None:
        listener = conflicts[0]
        action = (
            f"Stop-Process -Id {listener.pid}" if system == "Windows" else f"kill {listener.pid}"
        )
        return (
            f"{action}, or stop the application that holds port {listener.port}, then run "
            f"the command again. CRC has no setting to change its ports. "
            "See docs/guides/first-deploy.md."
        )
    if len(conflicts) == 1:
        return (
            f"Find the holder with: {_finder(conflicts[0].port, system)}, stop it, then run "
            "the command again. CRC has no setting to change its ports. "
            "See docs/guides/first-deploy.md."
        )
    stop = "run 'Stop-Process -Id <pid>'" if system == "Windows" else "run 'kill <pid>'"
    return (
        f"Free port(s) {ports} (stop the applications that hold them, or {stop}), then run "
        "the command again. CRC has no setting to change its ports. "
        "See docs/guides/first-deploy.md."
    )


def _check_podman(ctx: AppContext, p: ConflictProbe) -> None:
    """A running Podman machine can share CRC's vfkit MAC (crc-org/crc#3996)."""
    if not p.has_podman():
        return
    machines = p.podman_machines()
    if machines is None:
        ctx.console.warn("Could not list Podman machines; a running one can conflict with CRC")
        return
    for machine in machines:
        if not isinstance(machine, dict):
            continue
        running = machine.get("Running", machine.get("running", False)) is True
        if not running:
            continue
        name = str(machine.get("Name") or machine.get("name") or "")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
            ctx.console.warn("Check the running Podman machine with: podman machine list")
            continue
        if _can_ask(ctx) and prompts.confirm(
            f"Podman machine '{name}' is running. A Podman VM shared a MAC address with "
            f"CRC's and broke its vfkit API (crc-org/crc#3996). Stop '{name}'? [y/N] "
        ):
            if p.stop_podman(name):
                ctx.console.progress(f"Stopped Podman machine '{name}'")
            else:
                ctx.console.warn(
                    f"Could not stop Podman machine '{name}'. Run: podman machine stop {name}"
                )
        else:
            ctx.console.warn(
                f"Podman machine '{name}' is running. If CRC fails to start, stop it with: "
                f"podman machine stop {name}"
            )


def _warn_shared_macs(console: Any, processes: Optional[Dict[int, str]]) -> None:
    """Two live vfkit VMs on one MAC break both (crc-org/crc#3996)."""
    if not processes:
        return
    holders: Dict[str, List[int]] = {}
    for pid, command in processes.items():
        parts = command.split()
        if not parts or ntpath.basename(parts[0]).lower() not in {"vfkit", "vfkit.exe"}:
            continue
        for mac in {value.lower() for value in _MAC_RE.findall(command)}:
            holders.setdefault(mac, []).append(pid)
    for mac, pids in holders.items():
        if len(pids) > 1:
            console.warn(
                "vfkit processes "
                + ", ".join(str(pid) for pid in sorted(pids))
                + f" share MAC {mac}. Two VMs on one MAC break CRC's; stop the other VM first"
            )
