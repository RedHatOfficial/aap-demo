"""``diagnostics/crc_host.py``: host-side CRC checks for ``aap-demo diagnose``."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from aap_demo.diagnostics import checks as diagnose_checks
from aap_demo.diagnostics import crc_host

CRC = "/usr/local/bin/crc"


def _probe(**overrides: Any) -> crc_host.HostProbe:
    values: Dict[str, Any] = dict(
        system="Darwin",
        which_crc=lambda: CRC,
        crc_version=lambda: "CRC version: 2.64.0+abc\nMicroShift version: 4.22.13\n",
        status=lambda: {"crcStatus": "Running"},
        machine_exists=lambda: True,
        daemons=lambda: [f"{CRC} daemon --log-level debug"],
        port_open=lambda host, port: True,
        resolve=lambda path: path,
    )
    values.update(overrides)
    return crc_host.HostProbe(**values)


def _run(probe: crc_host.HostProbe) -> List[Any]:
    rec = diagnose_checks._Recorder()
    crc_host.check(probe, rec)
    return rec.section.checks


def _levels(checks: List[Any]) -> List[str]:
    return [c.level for c in checks]


def _text(checks: List[Any]) -> str:
    return "\n".join(c.message for c in checks)


def test_a_healthy_host_passes_every_check() -> None:
    checks = _run(_probe())
    assert _levels(checks) == ["pass", "pass", "pass"]
    assert "crc 2.64.0+abc: /usr/local/bin/crc" in _text(checks)
    assert crc_host.FIX_HINT not in _text(checks)


def test_missing_crc_stops_the_section() -> None:
    checks = _run(_probe(which_crc=lambda: None))
    assert _levels(checks) == ["fail"]
    assert "crc not found on PATH" in _text(checks)


def test_a_hung_crc_with_a_vm_is_reported_with_the_fix() -> None:
    # Brian's case: `crc start` stuck on SSH, so `crc status` never answers.
    checks = _run(_probe(status=lambda: {}, daemons=lambda: [], port_open=lambda h, p: False))
    text = _text(checks)
    assert "a 'crc start' may be hung" in text
    assert "crc daemon is not running" in text
    assert "Nothing answers on 127.0.0.1:2222" in text
    assert crc_host.FIX_HINT in text


def test_unknown_crc_status_with_a_vm_is_unresponsive_and_checks_ssh() -> None:
    checks = _run(_probe(status=lambda: {"crcStatus": "Unknown"}, port_open=lambda h, p: False))
    text = _text(checks)
    assert "a 'crc start' may be hung" in text
    assert "Nothing answers on 127.0.0.1:2222" in text
    assert crc_host.FIX_HINT in text


def test_unknown_crc_status_during_start_or_stop_is_not_reported_as_hung() -> None:
    checks = _run(
        _probe(
            status=lambda: {"crcStatus": "Unknown"},
            active_operation=lambda: True,
            port_open=lambda h, p: False,
        )
    )
    text = _text(checks)
    assert "crc start/stop is still running" in text
    assert "a 'crc start' may be hung" not in text
    assert "Nothing answers on 127.0.0.1:2222" not in text
    assert crc_host.FIX_HINT not in text


@pytest.mark.parametrize("status", ["Starting", "Stopping"])
def test_crc_transition_status_is_reported_as_in_progress(status: str) -> None:
    checks = _run(
        _probe(
            status=lambda: {"crcStatus": status},
            active_operation=lambda: True,
            port_open=lambda h, p: False,
        )
    )
    text = _text(checks)
    assert f"CRC is {status.lower()}" in text
    assert "a 'crc start' may be hung" not in text
    assert "Nothing answers on 127.0.0.1:2222" not in text


def test_a_daemon_from_another_crc_binary_fails() -> None:
    checks = _run(_probe(daemons=lambda: ["/Users/me/.local/bin/crc daemon"]))
    text = _text(checks)
    assert "crc daemon runs /Users/me/.local/bin/crc" in text
    assert "but crc on PATH is /usr/local/bin/crc" in text
    assert crc_host.FIX_HINT in text


def test_the_daemon_link_crc_setup_made_matches_crc() -> None:
    # `crc setup` links ~/.crc/bin/crc to the crc on PATH; the daemon runs that link.
    real = "/usr/local/crc/crc"
    link = "/Users/me/.crc/bin/crc"
    targets = {CRC: real, link: real, real: real}
    checks = _run(_probe(daemons=lambda: [f"{link} daemon"], resolve=lambda p: targets.get(p, p)))
    assert "fail" not in _levels(checks)


def test_a_daemon_link_left_by_another_install_fails() -> None:
    link = "/Users/me/.crc/bin/crc"
    targets = {CRC: "/usr/local/crc/crc", link: "/Users/me/old/crc"}
    checks = _run(_probe(daemons=lambda: [f"{link} daemon"], resolve=lambda p: targets.get(p, p)))
    assert "(/Users/me/old/crc)" in _text(checks)
    assert crc_host.FIX_HINT in _text(checks)


def test_no_vm_and_no_daemon_is_not_a_problem() -> None:
    stopped = _probe(
        status=lambda: {"crcStatus": "Stopped"}, machine_exists=lambda: False, daemons=lambda: []
    )
    checks = _run(stopped)
    assert "fail" not in _levels(checks)
    assert "no VM yet" in _text(checks)


def test_the_ssh_forward_is_only_checked_on_macos() -> None:
    called: List[Optional[int]] = []

    def port_open(host: str, port: int) -> bool:
        called.append(port)
        return False

    checks = _run(_probe(system="Linux", port_open=port_open))
    assert called == []
    assert "fail" not in _levels(checks)


def test_a_host_whose_processes_cannot_be_listed_skips_the_daemon_check() -> None:
    checks = _run(_probe(system="Linux", daemons=lambda: None))
    assert "crc daemon: could not list running processes" in _text(checks)
    assert "fail" not in _levels(checks)


WIN_CRC = r"C:\Program Files\Red Hat OpenShift Local\crc.exe"


def test_the_windows_daemon_from_the_installed_crc_passes() -> None:
    # which() reports PATHEXT's case; the process reports the file's.
    checks = _run(
        _probe(
            system="Windows",
            which_crc=lambda: WIN_CRC.replace("crc.exe", "crc.EXE"),
            daemons=lambda: [f'"{WIN_CRC}" daemon'],
            resolve=lambda p: p,
        )
    )
    assert "crc daemon running" in _text(checks)
    assert "fail" not in _levels(checks)


def test_paths_differing_only_in_case_are_different_files_off_windows() -> None:
    checks = _run(_probe(daemons=lambda: ["/usr/local/bin/CRC daemon"]))
    assert "crc daemon runs /usr/local/bin/CRC" in _text(checks)


def test_a_windows_daemon_from_another_install_fails() -> None:
    old = r"C:\Users\me\old-crc\crc.exe"
    checks = _run(
        _probe(system="Windows", which_crc=lambda: WIN_CRC, daemons=lambda: [f'"{old}" daemon'])
    )
    assert f"crc daemon runs {old}" in _text(checks)
    assert crc_host.FIX_HINT in _text(checks)


def test_a_stopped_windows_daemon_with_a_vm_fails() -> None:
    checks = _run(_probe(system="Windows", which_crc=lambda: WIN_CRC, daemons=lambda: []))
    assert "crc daemon is not running" in _text(checks)


def test_split_command_reads_quoted_windows_paths() -> None:
    assert crc_host.split_command(f'"{WIN_CRC}" daemon --log-level debug') == (
        WIN_CRC,
        ["daemon", "--log-level", "debug"],
    )
    assert crc_host.split_command("/usr/local/crc/crc daemon") == (
        "/usr/local/crc/crc",
        ["daemon"],
    )
    assert crc_host.split_command("   ") == ("", [])


def test_daemon_lines_reads_the_windows_process_list() -> None:
    listing = "\r\n".join(
        [
            f'"{WIN_CRC}" daemon',
            r'"C:\Program Files\Red Hat OpenShift Local\crc-background-launcher.exe" daemon',
            "crc.exe  start",
            "",
        ]
    )
    assert crc_host.daemon_lines(listing) == [f'"{WIN_CRC}" daemon']
    assert crc_host._is_crc_operation("CRC.EXE stop")


def test_each_os_lists_processes_its_own_way(tmp_path: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(crc_host.shutil, "which", lambda name: f"/usr/bin/{name}")
    seen: Dict[str, List[str]] = {}

    class _Runner:
        def __init__(self, system: str) -> None:
            self.system = system

        def run(self, argv: List[str], **_: Any) -> Any:
            seen[self.system] = list(argv)
            return type("R", (), {"ok": True, "stdout": f'"{WIN_CRC}" daemon\n'})()

    for system in ("Windows", "Linux", "Darwin"):
        assert crc_host.HostProbe.live(_Runner(system), tmp_path, system=system).daemons() == [
            f'"{WIN_CRC}" daemon'
        ]
    assert seen["Windows"][0] == "powershell"
    assert "crc.exe" in seen["Windows"][-1]
    assert seen["Linux"] == seen["Darwin"] == list(crc_host.DEFAULT_PROCESS_LISTER)


def test_daemon_lines_matches_only_the_crc_daemon() -> None:
    ps = "\n".join(
        [
            "/usr/local/crc/crc daemon --log-level debug",
            "/usr/local/crc/vfkit --cpus 12",
            "grep crc daemon",
            "crc start",
        ]
    )
    assert crc_host.daemon_lines(ps) == ["/usr/local/crc/crc daemon --log-level debug"]


def test_diagnose_without_a_host_probe_keeps_the_old_sections(fake_runner: Any) -> None:
    fake_runner.fail("crc status -o json")
    fake_runner.fail("kubectl cluster-info")
    report = diagnose_checks.run(fake_runner, "aap-operator")
    assert [s.name for s in report.sections] == ["Cluster"]


class _HangingRunner:
    """Every command times out, as a stuck host would."""

    def __init__(self) -> None:
        self.timeouts: List[Optional[float]] = []

    def run(self, argv: List[str], timeout: Optional[float] = None, **_: Any) -> Any:
        self.timeouts.append(timeout)
        raise TimeoutError(" ".join(argv))


def test_live_probes_are_bounded_and_survive_a_hang(tmp_path: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(crc_host.shutil, "which", lambda name: f"/usr/bin/{name}")
    runner = _HangingRunner()
    probe = crc_host.HostProbe.live(runner, tmp_path)

    assert probe.crc_version() == ""
    assert probe.daemons() is None
    assert probe.status() == {}
    assert runner.timeouts and all(t is not None for t in runner.timeouts)


def test_a_stale_docker_socket_blocks_the_start_with_the_removal() -> None:
    checks = _run(
        _probe(
            status=lambda: {"crcStatus": "Stopped"},
            stale_socket=lambda: {
                "path": "/Users/brian/.crc/machines/crc/docker.sock",
                "state": "stopped",
                "detail": "lsof lists no process using the socket",
            },
        )
    )
    text = _text(checks)
    assert "fail" in _levels(checks)
    assert (
        "Stale docker.sock blocks 'crc start': /Users/brian/.crc/machines/crc/docker.sock" in text
    )
    assert "rm /Users/brian/.crc/machines/crc/docker.sock" in text
    assert "VM and its data are intact" in text


def test_a_healthy_host_gains_no_stale_socket_line() -> None:
    # The default probe has no stale socket: the healthy report must not
    # change shape for issue #398.
    checks = _run(_probe())
    assert "Stale docker.sock" not in _text(checks)
    assert _levels(checks) == ["pass", "pass", "pass"]
