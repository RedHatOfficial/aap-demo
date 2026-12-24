"""``cluster/host_conflicts.py``: the pre-CRC host conflict checks (#381).

Probes are stand-ins throughout, so the suite never runs ``lsof``, ``ss`` or
``podman``. The live probe is tested against a ``FakeRunner`` with crafted
platform output, including the real ``lsof`` shape captured from a Mac where
the crc daemon holds 2222 and 443.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Sequence

import pytest

from aap_demo.cluster import host_conflicts
from aap_demo.cluster.host_conflicts import ConflictProbe, Listener, check
from aap_demo.core import prompts
from aap_demo.core.errors import AapDemoError
from aap_demo.exec.runner import CompletedCommand, FakeRunner

NGINX = Listener(80, 4321, "nginx")

# Real lsof shape: the crc daemon holds its SSH forward and the HTTPS forward.
LSOF_CLEAN = """\
COMMAND   PID     USER   FD   TYPE            DEVICE SIZE/OFF NODE NAME
crc     26053  cferman   28u  IPv4 0x32dc748fe00dd718      0t0  TCP 127.0.0.1:2222 (LISTEN)
crc     26053  cferman   47u  IPv6 0xb5e577ff262a2cbc      0t0  TCP *:443 (LISTEN)
"""

LSOF_WITH_NGINX = (
    LSOF_CLEAN
    + """\
nginx    4321      root    6u  IPv4 0xdeadbeefcafe0001      0t0  TCP 127.0.0.1:80 (LISTEN)
"""
)

SS_OUTPUT = """\
LISTEN 0    4096       127.0.0.1:2222        0.0.0.0:*    users:(("crc",pid=26053,fd=28))
LISTEN 0    511            0.0.0.0:80        0.0.0.0:*    users:(("nginx",pid=4321,fd=6))
LISTEN 0    128               [::1]:443           [::]:*
"""

POWERSHELL_LISTENERS = "2222 26053 crc\n443 26053 crc\n"
POWERSHELL_PROCS = "26053\tC:\\crc\\bin\\crc.exe daemon --log-level=debug\n"


def _as_callable(value: Any) -> Callable[[], Any]:
    """``None`` means "the probe failed"; callables are used as-is; anything
    else is copied per call so a test can mutate the held state."""
    if callable(value):
        return value
    if value is None:
        return lambda: None
    return lambda: type(value)(value)


def _probe(
    *,
    listeners: Any = (),
    processes: Any = None,
    machines: Any = None,
    has_podman: bool = False,
    kill_ok: bool = True,
    stop_ok: bool = True,
    system: str = "Darwin",
    **overrides: Any,
) -> Any:
    """A stand-in probe. ``None`` means the probe failed; ``()``/``{}``/``[]``
    mean it ran and found nothing. ``kill``/``stop`` record their arguments."""
    calls: Dict[str, List[Any]] = {"kill": [], "stop": []}
    values: Dict[str, Any] = {
        "system": system,
        "listeners": _as_callable(listeners),
        "processes": _as_callable(processes),
        "has_podman": lambda: has_podman,
        "podman_machines": _as_callable(machines),
        "kill": lambda pid: calls["kill"].append(pid) or kill_ok,
        "stop_podman": lambda name: calls["stop"].append(name) or stop_ok,
        "sleep": lambda _seconds: None,
    }
    values.update(overrides)
    return ConflictProbe(**values), calls


def _force_which(
    monkeypatch: pytest.MonkeyPatch, present: Sequence[str] = ("lsof", "ps", "podman")
) -> None:
    monkeypatch.setattr(
        host_conflicts.shutil, "which", lambda name: f"/usr/bin/{name}" if name in present else None
    )


def _interactive(app_ctx: Any, monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    app_ctx.env = {"AAP_DEMO_INTERACTIVE": "1"}
    # confirm captures read=input at def time, so patch the seam itself.
    monkeypatch.setattr(prompts, "can_ask", lambda _env: True)
    monkeypatch.setattr(
        prompts, "confirm", lambda _question, **_kw: answer.strip().lower() in ("y", "yes")
    )


# --- parsing ---------------------------------------------------------------


def test_parse_lsof_reads_port_and_owner_and_skips_the_header() -> None:
    listeners = {
        item.port: (item.pid, item.program)
        for item in host_conflicts.parse_lsof(LSOF_WITH_NGINX, (2222, 80, 443))
    }
    assert listeners == {
        2222: (26053, "crc"),
        443: (26053, "crc"),
        80: (4321, "nginx"),
    }


def test_parse_lsof_ignores_ports_outside_the_query() -> None:
    assert host_conflicts.parse_lsof(LSOF_WITH_NGINX, (8080,)) == []


def test_parse_ss_reads_the_owner_only_when_the_host_shows_one() -> None:
    listeners = {item.port: item for item in host_conflicts.parse_ss(SS_OUTPUT, (2222, 80, 443))}
    assert (listeners[2222].pid, listeners[2222].program) == (26053, "crc")
    assert (listeners[80].pid, listeners[80].program) == (4321, "nginx")
    # Another user's listener shows without an owner: the port still counts.
    assert listeners[443].pid is None
    assert listeners[443].program == ""


def test_parse_powershell_listeners_reads_port_pid_and_name() -> None:
    listeners = {
        item.port: item
        for item in host_conflicts.parse_powershell_listeners(
            "2222 1234 crc\n80 4321 nginx\nnot-a-row\n", (2222, 80, 443)
        )
    }
    assert listeners[2222] == Listener(2222, 1234, "crc")
    assert listeners[80] == Listener(80, 4321, "nginx")


def test_parse_process_listing_accepts_ps_and_cim_rows() -> None:
    processes = host_conflicts.parse_process_listing(
        "26053 /Users/x/.crc/bin/crc daemon --log-level=debug\n"
        "92439\tC:\\podman\\vfkit.exe --mac-address 5A:94:EF:E4:0C:EE\n"
    )
    assert processes[26053].startswith("/Users/x/.crc/bin/crc")
    assert "vfkit.exe" in processes[92439]


def test_is_crc_program_accepts_both_spellings_only_for_crc() -> None:
    assert host_conflicts.is_crc_program("crc")
    assert host_conflicts.is_crc_program("C:\\\\crc\\\\bin\\\\crc.exe")
    assert not host_conflicts.is_crc_program("nginx")
    assert not host_conflicts.is_crc_program("vfkit")


# --- ownership -------------------------------------------------------------


def test_crcs_own_listeners_are_never_a_conflict(app_ctx) -> None:
    probe, _ = _probe(
        listeners=[Listener(2222, 1, "crc"), Listener(80, 2, "crc.exe"), Listener(443, 3, "vfkit")],
        processes={3: "/opt/crc/.crc/machines/crc/vfkit --mac=5a:94:ef:e4:0c:ee"},
    )
    check(app_ctx, probe=probe)
    assert "CRC host ports clear" in app_ctx.console.stdout


def test_a_foreign_vfkit_is_a_conflict(app_ctx) -> None:
    # #381: Podman's vfkit held a port CRC needs, with its own .crc absent.
    probe, _ = _probe(
        listeners=[Listener(2222, 92439, "vfkit")],
        processes={92439: "/opt/podman/libexec/vfkit --mac-address 5a:94:ef:e4:0c:ee"},
    )
    with pytest.raises(AapDemoError) as caught:
        check(app_ctx, probe=probe)
    assert "vfkit" in caught.value.message
    assert "2222" in caught.value.message


# --- port checks -----------------------------------------------------------


def test_free_ports_pass(app_ctx) -> None:
    probe, _ = _probe(listeners=[])
    check(app_ctx, probe=probe)
    assert "CRC host ports clear: 2222, 80, 443" in app_ctx.console.stdout


def test_an_occupied_port_fails_early_with_the_owner(app_ctx) -> None:
    probe, _ = _probe(listeners=[NGINX])
    with pytest.raises(AapDemoError) as caught:
        check(app_ctx, probe=probe)
    assert "80" in caught.value.message
    assert "nginx (pid 4321)" in caught.value.message
    assert "kill 4321" in (caught.value.hint or "")


def test_every_held_port_is_reported_together(app_ctx) -> None:
    probe, _ = _probe(listeners=[Listener(80, 1, "nginx"), Listener(2222, 2, "node")])
    with pytest.raises(AapDemoError) as caught:
        check(app_ctx, probe=probe)
    assert "80" in caught.value.message
    assert "2222" in caught.value.message


def test_a_held_port_with_an_unknown_owner_names_a_finder(app_ctx) -> None:
    probe, _ = _probe(listeners=[Listener(443, None, "")], system="Linux")
    check(app_ctx, probe=probe)
    assert "unknown owner" in app_ctx.console.stderr
    assert "ss -ltnp" in app_ctx.console.stderr


@pytest.mark.parametrize("pid, system", [(0, "Linux"), (1, "Darwin"), (4, "Windows")])
def test_system_processes_are_never_stop_targets(app_ctx, monkeypatch, pid, system):
    probe, calls = _probe(listeners=[Listener(80, pid, "system")], system=system)
    _interactive(app_ctx, monkeypatch, "y")
    with pytest.raises(AapDemoError) as caught:
        check(app_ctx, probe=probe)
    assert not calls["kill"]
    assert "system services" in caught.value.hint


def test_recheck_after_confirmation_protects_reused_pid(app_ctx, monkeypatch):
    readings = iter([[NGINX], [Listener(80, 4321, "other")]])
    probe, calls = _probe(listeners=lambda: next(readings))
    _interactive(app_ctx, monkeypatch, "y")
    with pytest.raises(AapDemoError, match="changed owners"):
        check(app_ctx, probe=probe)
    assert not calls["kill"]


def test_yes_never_authorizes_stopping_a_process(app_ctx, monkeypatch):
    probe, calls = _probe(listeners=[NGINX])
    _interactive(app_ctx, monkeypatch, "y")
    app_ctx.assume_yes = True
    with pytest.raises(AapDemoError):
        check(app_ctx, probe=probe)
    assert not calls["kill"]


def test_a_listener_probe_that_fails_warns_and_lets_the_run_continue(app_ctx) -> None:
    probe, _ = _probe(listeners=None)
    check(app_ctx, probe=probe)  # no raise: a broken probe must not block create
    assert "were not checked" in app_ctx.console.stderr


def test_an_interactive_run_offers_to_kill_the_holder(app_ctx, monkeypatch) -> None:
    held = [Listener(80, 4321, "nginx")]
    killed: List[int] = []

    def kill(pid: int) -> bool:
        killed.append(pid)
        held.clear()
        return True

    probe, _ = _probe(listeners=lambda: list(held), kill=kill)
    _interactive(app_ctx, monkeypatch, "y")
    check(app_ctx, probe=probe)
    assert killed == [4321]


def test_declining_the_kill_fails_with_the_manual_fix(app_ctx, monkeypatch) -> None:
    probe, _ = _probe(listeners=[NGINX])
    _interactive(app_ctx, monkeypatch, "n")
    with pytest.raises(AapDemoError) as caught:
        check(app_ctx, probe=probe)
    assert "kill 4321" in (caught.value.hint or "")


def test_a_failed_kill_still_fails(app_ctx, monkeypatch) -> None:
    probe, _ = _probe(listeners=[NGINX], kill_ok=False)
    _interactive(app_ctx, monkeypatch, "y")
    with pytest.raises(AapDemoError):
        check(app_ctx, probe=probe)


def test_a_holder_that_survives_the_kill_is_reported(app_ctx, monkeypatch) -> None:
    # kill says yes but the port stays bound, say a supervisor restarted it.
    probe, _ = _probe(listeners=[NGINX], kill_ok=True)
    _interactive(app_ctx, monkeypatch, "y")
    with pytest.raises(AapDemoError, match="still held"):
        check(app_ctx, probe=probe)


def test_a_quiet_run_fails_instead_of_asking(app_ctx, monkeypatch) -> None:
    app_ctx.env = {"AAP_DEMO_INTERACTIVE": "1"}
    app_ctx.config.set("core.quiet", True)
    monkeypatch.setattr(prompts, "confirm", lambda _q, **_kw: pytest.fail("must not prompt"))
    probe, _ = _probe(listeners=[NGINX])
    with pytest.raises(AapDemoError):
        check(app_ctx, probe=probe)


def test_structured_output_fails_instead_of_asking(app_ctx, monkeypatch) -> None:
    app_ctx.env = {"AAP_DEMO_INTERACTIVE": "1"}
    app_ctx.output = "json"
    monkeypatch.setattr(prompts, "confirm", lambda _q, **_kw: pytest.fail("must not prompt"))
    probe, _ = _probe(listeners=[NGINX])
    with pytest.raises(AapDemoError):
        check(app_ctx, probe=probe)


# --- Podman machine checks --------------------------------------------------


def test_a_running_podman_machine_warns_with_its_stop_command(app_ctx) -> None:
    probe, _ = _probe(
        has_podman=True, machines=[{"Name": "podman-machine-default", "Running": True}]
    )
    check(app_ctx, probe=probe)
    assert "podman machine stop podman-machine-default" in app_ctx.console.stderr


def test_an_interactive_run_offers_to_stop_the_podman_machine(app_ctx, monkeypatch) -> None:
    probe, calls = _probe(
        has_podman=True,
        machines=[{"Name": "podman-machine-default", "Running": True}],
    )
    _interactive(app_ctx, monkeypatch, "y")
    check(app_ctx, probe=probe)
    assert calls["stop"] == ["podman-machine-default"]


def test_a_failed_podman_stop_warns(app_ctx, monkeypatch) -> None:
    probe, calls = _probe(
        has_podman=True,
        stop_ok=False,
        machines=[{"Name": "m", "Running": True}],
    )
    _interactive(app_ctx, monkeypatch, "y")
    check(app_ctx, probe=probe)
    assert calls["stop"] == ["m"]
    assert "podman machine stop m" in app_ctx.console.stderr


def test_declining_to_stop_the_podman_machine_only_warns(app_ctx, monkeypatch) -> None:
    probe, calls = _probe(has_podman=True, machines=[{"Name": "m", "Running": True}])
    _interactive(app_ctx, monkeypatch, "")  # Enter is no
    check(app_ctx, probe=probe)
    assert calls["stop"] == []
    assert "podman machine stop m" in app_ctx.console.stderr


def test_a_failed_podman_listing_warns(app_ctx) -> None:
    probe, _ = _probe(has_podman=True, machines=None)
    check(app_ctx, probe=probe)
    assert "Could not list Podman machines" in app_ctx.console.stderr


def test_no_podman_means_no_podman_check(app_ctx) -> None:
    probe, _ = _probe(has_podman=False, machines=None)
    check(app_ctx, probe=probe)
    assert app_ctx.console.stderr == ""


# --- shared MAC check --------------------------------------------------------


def test_two_vfkit_vms_on_one_mac_warn(app_ctx) -> None:
    probe, _ = _probe(
        processes={
            10: "/opt/crc/.crc/bin/vfkit --mac=5a:94:ef:e4:0c:ee",
            11: "/opt/podman/vfkit --mac-address 5A:94:EF:E4:0C:EE",
        }
    )
    check(app_ctx, probe=probe)
    assert "share MAC 5a:94:ef:e4:0c:ee" in app_ctx.console.stderr


def test_one_vfkit_on_a_mac_is_fine(app_ctx) -> None:
    probe, _ = _probe(processes={10: "/opt/crc/.crc/bin/vfkit --mac=5a:94:ef:e4:0c:ee"})
    check(app_ctx, probe=probe)
    assert app_ctx.console.stderr == ""


# --- the live probe's command construction -----------------------------------


def test_the_unix_probe_asks_lsof_and_ps(app_ctx, monkeypatch) -> None:
    _force_which(monkeypatch)
    runner = FakeRunner()
    runner.ok("ps -axo", stdout="26053 /Users/x/.crc/bin/crc daemon\n")
    runner.ok("lsof -nP", stdout=LSOF_CLEAN)
    check(app_ctx, probe=ConflictProbe.live(runner, system="Darwin"))
    lsof_calls = [call for call in runner.calls if call.argv[0] == "lsof"]
    assert lsof_calls and "-iTCP:2222" in lsof_calls[0].argv
    assert "CRC host ports clear" in app_ctx.console.stdout


def test_lsof_exit_1_means_nothing_listens(app_ctx, monkeypatch) -> None:
    _force_which(monkeypatch)
    runner = FakeRunner()
    runner.ok("ps -axo", stdout="")
    runner.register("lsof", CompletedCommand(argv=("lsof",), returncode=1, stdout=""))
    check(app_ctx, probe=ConflictProbe.live(runner, system="Darwin"))
    assert "CRC host ports clear" in app_ctx.console.stdout


def test_the_unix_probe_falls_back_to_ss_without_lsof(app_ctx, monkeypatch) -> None:
    _force_which(monkeypatch, present=("ps", "ss"))
    runner = FakeRunner()
    runner.ok("ps -axo", stdout="")
    runner.ok("ss -H -ltnp", stdout=SS_OUTPUT)
    with pytest.raises(AapDemoError) as caught:
        check(app_ctx, probe=ConflictProbe.live(runner, system="Darwin"))
    assert any(call.argv[0] == "ss" for call in runner.calls)
    assert "nginx" in caught.value.message


def test_the_windows_probe_asks_powershell(app_ctx, monkeypatch) -> None:
    _force_which(monkeypatch, present=("powershell",))

    def powershell(argv: Sequence[str]) -> CompletedCommand:
        script = argv[-1]
        stdout = POWERSHELL_LISTENERS if "Get-NetTCPConnection" in script else POWERSHELL_PROCS
        return CompletedCommand(argv=tuple(argv), returncode=0, stdout=stdout)

    runner = FakeRunner()
    runner.register("powershell", powershell)
    check(app_ctx, probe=ConflictProbe.live(runner, system="Windows"))
    scripts = [call.argv[-1] for call in runner.calls if call.argv[0] == "powershell"]
    assert any(
        "Get-NetTCPConnection" in script and "-in 2222, 80, 443" in script for script in scripts
    )
    assert any("Get-CimInstance" in script for script in scripts)
    assert "CRC host ports clear" in app_ctx.console.stdout


def test_unrelated_interface_does_not_block_crc_ssh():
    assert host_conflicts.parse_ss("LISTEN 0 8 192.0.2.2:2222 0.0.0.0:*", (2222,)) == []
    row = "other 123 user 4u IPv4 TCP 192.0.2.2:2222 (LISTEN)"
    assert host_conflicts.parse_lsof(row, (2222,)) == []
    assert host_conflicts.parse_lsof(row.replace("192.0.2.2", "*"), (2222,)) == [
        Listener(2222, 123, "other")
    ]
