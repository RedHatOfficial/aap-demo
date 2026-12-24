"""``infra/crc.py`` over realistic ``crc status -o json`` captures."""

from __future__ import annotations

import json
import shutil
import socket
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from aap_demo.core.errors import AapDemoError
from aap_demo.exec.runner import CompletedCommand, FakeRunner
from aap_demo.infra import crc as infra_crc

FIXTURES = Path(__file__).parent.parent / "fixtures" / "crc"


def _load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_start_keeps_the_native_crc_merge_out_of_the_users_kubeconfig(app_ctx, tmp_path) -> None:
    selected = tmp_path / "shared"
    selected.write_text("keep this context", encoding="utf-8")
    app_ctx.env = {"KUBECONFIG": str(selected)}
    app_ctx.runner = FakeRunner().ok("crc start")

    assert infra_crc.start_vm(app_ctx).ok

    child_env = app_ctx.runner.calls[-1].env
    assert child_env is not None
    scratch = Path(child_env["KUBECONFIG"].strip('"'))
    assert scratch != selected
    assert not scratch.parent.exists()
    assert selected.read_text(encoding="utf-8") == "keep this context"
    assert app_ctx.env == {"KUBECONFIG": str(selected)}


@pytest.mark.parametrize(
    ("system", "tty", "detached"),
    [
        ("Darwin", False, True),
        ("Darwin", True, False),
        ("Linux", False, False),
        ("Windows", False, False),
    ],
)
def test_start_vm_keeps_noninteractive_macos_vm_in_its_own_session(
    app_ctx, monkeypatch, system, tty, detached
) -> None:
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("os.isatty", lambda fd: tty)
    app_ctx.runner = Mock()
    result = infra_crc.start_vm(app_ctx, "-p", "pull.json", timeout=600)
    args, kwargs = app_ctx.runner.run.call_args
    assert args == (["crc", "start", "-p", "pull.json"],)
    assert kwargs.get("detach", False) is detached
    assert "KUBECONFIG" in kwargs["env"]
    assert kwargs["timeout"] == 600
    assert result is app_ctx.runner.run.return_value


def _vm_home(tmp_path: Path, bundle_name: str) -> Path:
    """A CRC machine directory whose config.json records the VM's bundle (#534)."""
    import json

    home = tmp_path / "home"
    machine = home / ".crc" / "machines" / "crc"
    machine.mkdir(parents=True)
    (machine / "config.json").write_text(
        json.dumps({"Driver": {"BundleName": bundle_name}}), encoding="utf-8"
    )
    return home


def _crc_version_text(microshift: str) -> str:
    return f"CRC version: 2.66.0+abc\nMicroShift version: {microshift}\n"


def test_start_bundle_is_none_when_the_machine_directory_holds_no_vm(app_ctx, tmp_path) -> None:
    # An unregistered FakeRunner fails the test if `crc version` runs at all.
    app_ctx.runner = FakeRunner()
    assert infra_crc.start_bundle(app_ctx, home=tmp_path / "empty") is None


def test_start_bundle_is_none_when_crc_already_bundles_the_vms_version(app_ctx, tmp_path) -> None:
    home = _vm_home(tmp_path, "crc_microshift_vfkit_4.22.13_arm64.crcbundle")
    app_ctx.runner = FakeRunner().ok("crc version", stdout=_crc_version_text("4.22.13"))
    assert infra_crc.start_bundle(app_ctx, home=home) is None


def test_start_bundle_is_none_for_another_patch_of_the_same_minor(app_ctx, tmp_path) -> None:
    home = _vm_home(tmp_path, "crc_microshift_vfkit_4.22.9_arm64.crcbundle")
    app_ctx.runner = FakeRunner().ok("crc version", stdout=_crc_version_text("4.22.13"))
    assert infra_crc.start_bundle(app_ctx, home=home) is None


def test_start_bundle_fetches_the_vms_version_when_crc_defaults_newer(
    app_ctx, tmp_path, monkeypatch
) -> None:
    home = _vm_home(tmp_path, "crc_microshift_vfkit_4.22.13_arm64.crcbundle")
    app_ctx.runner = FakeRunner().ok("crc version", stdout=_crc_version_text("5.0.0"))
    fetched: list = []
    bundle = tmp_path / "vm.crcbundle"
    monkeypatch.setattr(
        "aap_demo.infra.bundle_fetch.ensure_bundle",
        lambda _ctx, version: fetched.append(version) or bundle,
    )
    assert infra_crc.start_bundle(app_ctx, home=home) is bundle
    assert fetched == ["4.22.13"]


def test_start_bundle_fetches_5x_for_a_vm_when_crc_bundles_4x(
    app_ctx, tmp_path, monkeypatch
) -> None:
    home = _vm_home(tmp_path, "crc_microshift_vfkit_5.0.0_arm64.crcbundle")
    app_ctx.runner = FakeRunner().ok("crc version", stdout=_crc_version_text("4.22.13"))
    fetched: list = []
    bundle = tmp_path / "vm.crcbundle"
    monkeypatch.setattr(
        "aap_demo.infra.bundle_fetch.ensure_bundle",
        lambda _ctx, version: fetched.append(version) or bundle,
    )
    assert infra_crc.start_bundle(app_ctx, home=home) is bundle
    assert fetched == ["5.0.0"]


def test_start_bundle_reports_non_destructive_guidance_when_no_bundle_matches(
    app_ctx, tmp_path, monkeypatch
) -> None:
    home = _vm_home(tmp_path, "crc_microshift_vfkit_4.19.9_arm64.crcbundle")
    app_ctx.runner = FakeRunner().ok("crc version", stdout=_crc_version_text("5.0.0"))

    def boom(_ctx, _version):
        raise AapDemoError("No MicroShift bundle is published for this host")

    monkeypatch.setattr("aap_demo.infra.bundle_fetch.ensure_bundle", boom)
    with pytest.raises(AapDemoError) as excinfo:
        infra_crc.start_bundle(app_ctx, home=home)
    assert "MicroShift 4.19.9" in excinfo.value.message
    hint = excinfo.value.hint or ""
    assert "nothing was deleted" in hint
    assert "ocp-version-list" in hint
    assert infra_crc.CRC_DOWNLOAD_URL in hint
    # Destroy is the last option, never the first (#534).
    assert hint.index("destroy") > hint.index("ocp-version-list")


def test_start_bundle_is_none_when_crc_version_cannot_be_read(app_ctx, tmp_path) -> None:
    home = _vm_home(tmp_path, "crc_microshift_vfkit_4.22.13_arm64.crcbundle")
    app_ctx.runner = FakeRunner().fail("crc version", stderr="crc: command not found")
    assert infra_crc.start_bundle(app_ctx, home=home) is None


def test_get_state_running_from_real_crc_json(fake_runner: FakeRunner) -> None:
    fake_runner.ok("crc status -o json", stdout=_load("status_running.json"))
    assert infra_crc.get_state(fake_runner) == infra_crc.STATE_RUNNING


def test_get_state_stopped_from_real_crc_json(fake_runner: FakeRunner) -> None:
    fake_runner.ok("crc status -o json", stdout=_load("status_stopped.json"))
    assert infra_crc.get_state(fake_runner) == infra_crc.STATE_STOPPED


def test_get_state_not_created_when_crc_status_fails(fake_runner: FakeRunner) -> None:
    fake_runner.fail("crc status -o json", stderr="machine does not exist")
    assert infra_crc.get_state(fake_runner) == infra_crc.STATE_NOT_CREATED


def test_status_json_bounds_a_hung_crc_daemon(fake_runner: FakeRunner) -> None:
    fake_runner.ok("crc status -o json", stdout=_load("status_running.json"))
    infra_crc.status_json(fake_runner)
    assert fake_runner.calls[-1].timeout == infra_crc.STATUS_TIMEOUT_SECONDS


def test_get_state_not_created_when_crc_status_times_out(fake_runner: FakeRunner) -> None:
    fake_runner.register(
        "crc status -o json",
        AapDemoError("command timed out after 2.0s: crc status -o json"),
    )
    assert infra_crc.status_json(fake_runner) == {}
    assert infra_crc.get_state(fake_runner) == infra_crc.STATE_NOT_CREATED


def test_get_state_not_created_when_crc_binary_missing(fake_runner: FakeRunner) -> None:
    fake_runner.register("crc status -o json", FileNotFoundError())
    assert infra_crc.get_state(fake_runner) == infra_crc.STATE_NOT_CREATED


def test_get_state_tolerates_invalid_json(fake_runner: FakeRunner) -> None:
    fake_runner.ok("crc status -o json", stdout="not json")
    assert infra_crc.get_state(fake_runner) == infra_crc.STATE_NOT_CREATED


def test_get_state_tolerates_empty_stdout(fake_runner: FakeRunner) -> None:
    fake_runner.ok("crc status -o json", stdout="")
    assert infra_crc.get_state(fake_runner) == infra_crc.STATE_NOT_CREATED


@pytest.mark.parametrize("preset", ["microshift", "openshift"])
def test_get_name_formats_crc_dash_preset(preset: str) -> None:
    assert infra_crc.get_name(preset) == f"crc-{preset}"


def test_disk_usage_percent_from_real_crc_json() -> None:
    import json

    data = json.loads(_load("status_running.json"))
    # 32212254720 / 107374182400 == 0.3
    assert infra_crc.disk_usage_percent(data) == 30


def test_disk_usage_percent_zero_division_is_safe() -> None:
    assert infra_crc.disk_usage_percent({"diskUse": 5, "diskSize": 0}) == 0


def test_disk_usage_percent_truncates_after_scaling() -> None:
    assert infra_crc.disk_usage_percent({"diskUsage": 29, "diskSize": 100}) == 29


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"diskUsage": 5},
        {"diskUsage": 5, "diskSize": 0},
        {"diskUsage": 5, "diskSize": -1},
        {"diskUsage": -1, "diskSize": 100},
        {"diskUsage": None, "diskSize": 100},
    ],
)
def test_disk_usage_percent_defaults_to_zero_on_unavailable_values(data) -> None:
    assert infra_crc.disk_usage_percent(data) == 0


@pytest.mark.parametrize(("current", "expected"), [(75, 75), (0, 0), (None, 25)])
def test_disk_usage_percent_prefers_current_field(current, expected) -> None:
    assert infra_crc.disk_usage_percent({"diskUsage": current, "diskUse": 25, "diskSize": 100}) == (
        expected
    )
    assert infra_crc.disk_usage_percent({"diskUsage": current}) == 0


def test_release_is_newer_compares_numeric_crc_versions() -> None:
    assert infra_crc.release_is_newer("v2.65.0", "2.64.0")
    assert infra_crc.release_is_newer("2.10.0", "2.9.0")
    assert not infra_crc.release_is_newer("2.64.0", "2.64.0")
    assert not infra_crc.release_is_newer("2.63.0", "v2.64.0")
    assert infra_crc.normalize_release("2.58.0+bf65c3") == "2.58.0"
    assert infra_crc.managed_crc_release()
    with pytest.raises(ValueError):
        infra_crc.normalize_release("2.65.0-rc.1")


def test_bundled_microshift_version_prefers_the_microshift_line() -> None:
    text = "CRC version: 2.63.0\nOpenShift version: 4.22.7\nMicroShift version: 4.22.0\n"
    assert infra_crc.bundled_microshift_version(text) == "4.22.0"
    assert infra_crc.bundled_microshift_version("OpenShift version: 4.21.0\n") == "4.21.0"
    assert infra_crc.bundled_microshift_version("no version here") is None


def test_verify_version_accepts_the_recommended_release(app_ctx) -> None:
    app_ctx.runner = FakeRunner().ok("crc status -o json", stdout='{"openshiftVersion": "4.22.5"}')
    assert infra_crc.verify_version(app_ctx) is True
    assert app_ctx.console.stderr == ""


def test_verify_version_warns_and_rejects_below_the_minimum(app_ctx) -> None:
    app_ctx.runner = FakeRunner().ok("crc status -o json", stdout='{"openshiftVersion": "4.21.0"}')
    assert infra_crc.verify_version(app_ctx) is False
    assert "below the recommended version" in app_ctx.console.stderr
    assert "CRC version too old" in app_ctx.console.stderr


def test_verify_version_warns_but_allows_an_explicit_lower_minimum(app_ctx) -> None:
    app_ctx.env = {"CRC_VERSION": "4.21"}
    app_ctx.runner = FakeRunner().ok("crc status -o json", stdout='{"openshiftVersion": "4.21.9"}')
    assert infra_crc.verify_version(app_ctx) is True
    assert "below the recommended version" in app_ctx.console.stderr
    assert "too old" not in app_ctx.console.stderr


def test_verify_version_fails_when_crc_does_not_report_one(app_ctx) -> None:
    app_ctx.runner = FakeRunner().ok("crc status -o json", stdout='{"crcStatus": "Running"}')
    assert infra_crc.verify_version(app_ctx) is False
    assert "Could not detect CRC version" in app_ctx.console.stderr


def test_wait_until_stable_needs_consecutive_healthy_samples() -> None:
    samples = iter(
        [
            '{"crcStatus": "Running", "openshiftStatus": "Running"}',
            '{"crcStatus": "Stopped", "openshiftStatus": "Stopped"}',
            '{"crcStatus": "Running", "openshiftStatus": "Running"}',
            '{"crcStatus": "Running", "openshiftStatus": "Running"}',
            '{"crcStatus": "Running", "openshiftStatus": "Running"}',
        ]
    )
    runner = FakeRunner()
    runner.register(
        "crc status -o json",
        lambda argv: CompletedCommand(argv=argv, returncode=0, stdout=next(samples)),
    )
    runner.ok(
        "kubectl", stdout='{"items":[{"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}'
    )
    slept = []
    assert infra_crc.wait_until_stable(
        runner,
        kubeconfig=Path("/tmp/config"),
        samples=3,
        attempts=6,
        sleep_seconds=5,
        sleep=slept.append,
    )
    assert slept == [5, 5, 5, 5]


def test_wait_until_stable_accepts_an_unreachable_status_when_the_api_answers() -> None:
    runner = FakeRunner()
    runner.ok(
        "crc status -o json",
        stdout='{"crcStatus": "Running", "openshiftStatus": "Unreachable"}',
    )
    runner.ok(
        "kubectl", stdout='{"items":[{"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}'
    )
    assert infra_crc.wait_until_stable(
        runner, kubeconfig=Path("/tmp/config"), samples=1, attempts=1, sleep=lambda _s: None
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('{"items":[{"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}', True),
        ('{"items":[]}', False),
        ('{"items":[{"status":{"conditions":[{"type":"Ready","status":"False"}]}}]}', False),
        ('{"items":[{"status":{"conditions":[{"type":"Ready","status":"Unknown"}]}}]}', False),
        ('{"items":[{"status":{}}]}', False),
        ('{"items":[null]}', False),
        ("invalid", False),
    ],
)
def test_stability_requires_api_and_ready_node(body, expected, tmp_path) -> None:
    runner = FakeRunner().ok(
        "crc status", stdout='{"crcStatus":"Running","openshiftStatus":"Running"}'
    )
    runner.ok("kubectl", stdout=body)
    assert (
        infra_crc.wait_until_stable(
            runner, kubeconfig=tmp_path / "config", samples=1, attempts=1, sleep=lambda _: None
        )
        is expected
    )
    call = runner.calls[-1]
    assert str(tmp_path / "config") in call.argv
    assert "--request-timeout=5s" in call.argv
    assert call.timeout == 7


def test_health_failure_guidance_includes_platform_logs(tmp_path) -> None:
    mac = infra_crc.health_failure_hint({"HOME": str(tmp_path)}, "Darwin")
    assert "crc status --log-level debug" in mac
    assert str(tmp_path / ".crc/machines/crc/vfkit.log") in mac
    assert "github.com/crc-org/crc/issues" in mac
    assert "if present" in mac
    linux = infra_crc.health_failure_hint({"HOME": str(tmp_path)}, "Linux")
    assert "crc status --log-level debug" in linux
    assert "vfkit.log" not in linux


def test_stability_rejects_timed_out_api(tmp_path) -> None:
    runner = FakeRunner().ok(
        "crc status", stdout='{"crcStatus":"Running","openshiftStatus":"Running"}'
    )
    runner.register("kubectl", AapDemoError("timed out"))
    assert not infra_crc.wait_until_stable(
        runner, kubeconfig=tmp_path / "config", samples=1, attempts=1
    )


def test_node_readiness_loss_resets_stability_window(tmp_path) -> None:
    ready = '{"items":[{"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}'
    responses = iter([ready, '{"items":[]}', ready, ready, ready])
    runner = FakeRunner().ok(
        "crc status", stdout='{"crcStatus":"Running","openshiftStatus":"Running"}'
    )
    runner.register(
        "kubectl", lambda argv: CompletedCommand(argv=argv, returncode=0, stdout=next(responses))
    )
    sleeps = []
    assert infra_crc.wait_until_stable(
        runner, kubeconfig=tmp_path / "config", samples=3, attempts=5, sleep=sleeps.append
    )
    assert len(sleeps) == 4


# --- issue #398: stale docker.sock detection -----------------------------------


def _plant_docker_socket(tmp_path: Path, monkeypatch) -> Path:
    """Bind a real Unix socket where an interrupted ``crc start`` leaves one.

    The bind goes through a relative path after a chdir: an AF_UNIX address is
    capped near 100 bytes and pytest's tmp_path plus this layout can exceed
    that, while ``is_socket()`` still resolves the long absolute path fine.
    Closing a bound socket does not unlink the file, which is exactly what a
    CRC process that died while holding it leaves behind.
    """
    machines = tmp_path / ".crc" / "machines" / "crc"
    machines.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(".crc/machines/crc/docker.sock")
    sock.close()
    return machines / "docker.sock"


def _no_owner_runner() -> FakeRunner:
    """A stopped VM with lsof and ps both registered, so the verdict never
    depends on which host probes exist: FakeRunner fails on any unregistered
    call, and detection uses whichever probe the host provides."""
    return (
        FakeRunner()
        .ok("crc status", stdout=json.dumps({"crcStatus": "Stopped"}))
        .fail("lsof", returncode=1)
        .ok("ps", stdout="/usr/libexec/login\n/Applications/Safari.app/Contents/MacOS/Safari\n")
    )


def _without_lsof(monkeypatch) -> None:
    """Pretend lsof is not installed, so the process listing decides."""
    real_which = shutil.which
    monkeypatch.setattr(
        infra_crc.shutil, "which", lambda name: None if name == "lsof" else real_which(name)
    )


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_a_stale_socket_is_reported_with_its_evidence(tmp_path, monkeypatch) -> None:
    socket_path = _plant_docker_socket(tmp_path, monkeypatch)

    evidence = infra_crc.stale_docker_socket(_no_owner_runner(), tmp_path)

    assert evidence is not None
    assert evidence["path"] == str(socket_path)
    assert evidence["state"] == infra_crc.STATE_STOPPED
    assert "process" in evidence["detail"]  # lsof or ps wording, host-dependent


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_a_stale_socket_is_found_without_lsof(tmp_path, monkeypatch) -> None:
    _plant_docker_socket(tmp_path, monkeypatch)
    _without_lsof(monkeypatch)
    runner = _no_owner_runner()

    evidence = infra_crc.stale_docker_socket(runner, tmp_path)

    assert evidence is not None
    assert evidence["detail"] == "no crc start/stop or vfkit process is running"
    assert runner.called("ps")
    assert not runner.called("lsof")


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_a_running_crc_start_is_not_flagged(tmp_path, monkeypatch) -> None:
    # The issue's own case: a competing start owns the socket and must never
    # be told to remove it.
    _plant_docker_socket(tmp_path, monkeypatch)
    _without_lsof(monkeypatch)
    runner = (
        FakeRunner()
        .ok("crc status", stdout=json.dumps({"crcStatus": "Stopped"}))
        .ok("ps", stdout="/usr/local/bin/crc start --pull-secret-file /tmp/pull.json\n")
    )
    assert infra_crc.stale_docker_socket(runner, tmp_path) is None


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_a_running_vfkit_is_not_flagged(tmp_path, monkeypatch) -> None:
    _plant_docker_socket(tmp_path, monkeypatch)
    _without_lsof(monkeypatch)
    runner = (
        FakeRunner()
        .ok("crc status", stdout=json.dumps({"crcStatus": "Stopped"}))
        .ok("ps", stdout="/opt/crc/bin/vfkit --name crc --cpus 4\n")
    )
    assert infra_crc.stale_docker_socket(runner, tmp_path) is None


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_a_crc_daemon_alone_does_not_mask_a_stale_socket(tmp_path, monkeypatch) -> None:
    # The daemon carries the VM network but never binds docker.sock: its
    # presence must not turn a stale socket into a false negative.
    _plant_docker_socket(tmp_path, monkeypatch)
    _without_lsof(monkeypatch)
    runner = (
        FakeRunner()
        .ok("crc status", stdout=json.dumps({"crcStatus": "Stopped"}))
        .ok("ps", stdout="/usr/local/bin/crc daemon --log-level debug\n")
    )
    assert infra_crc.stale_docker_socket(runner, tmp_path) is not None


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_a_running_vm_is_never_flagged(tmp_path, monkeypatch) -> None:
    _plant_docker_socket(tmp_path, monkeypatch)
    runner = FakeRunner().ok("crc status", stdout=json.dumps({"crcStatus": "Running"}))

    assert infra_crc.stale_docker_socket(runner, tmp_path) is None
    # No host probe runs once the VM state is known.
    assert not runner.called("lsof")
    assert not runner.called("ps")


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_an_lsof_opener_is_not_flagged(tmp_path, monkeypatch) -> None:
    socket_path = _plant_docker_socket(tmp_path, monkeypatch)
    runner = (
        FakeRunner()
        .ok("crc status", stdout=json.dumps({"crcStatus": "Stopped"}))
        .ok(
            "lsof",
            stdout=(
                "COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME\n"
                f"vfkit 4321 user 7u unix 0x1 0t0 {socket_path}"
            ),
        )
    )
    assert infra_crc.stale_docker_socket(runner, tmp_path) is None


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_lsof_listing_every_socket_still_finds_the_stale_one(tmp_path, monkeypatch) -> None:
    # macOS lsof -U ignores a path filter and prints every unix socket on the
    # host (found during live #398 testing). None of those lines is the
    # machine socket, so the socket is still stale; a near-miss path that
    # merely shares a prefix must not count as an opener either.
    socket_path = _plant_docker_socket(tmp_path, monkeypatch)
    runner = (
        FakeRunner()
        .ok("crc status", stdout=json.dumps({"crcStatus": "Stopped"}))
        .ok(
            "lsof",
            stdout=(
                "COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME\n"
                "loginwindow 425 user 6u unix 0xd878 0t0 ->0x9cf6\n"
                f"crc 26053 user 5u unix 0x3236 0t0 {tmp_path}/.crc/sockets/crc-http.sock\n"
            ),
        )
    )
    evidence = infra_crc.stale_docker_socket(runner, tmp_path)
    assert evidence is not None
    assert evidence["path"] == str(socket_path)


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_a_plain_file_is_not_a_socket(tmp_path) -> None:
    machines = tmp_path / ".crc" / "machines" / "crc"
    machines.mkdir(parents=True)
    (machines / "docker.sock").write_text("left behind as a regular file")
    runner = FakeRunner()

    assert infra_crc.stale_docker_socket(runner, tmp_path) is None
    assert runner.calls == []


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_an_unprobeable_host_is_never_claimed_stale(tmp_path, monkeypatch) -> None:
    # Without lsof or ps the owner is unknown: suggesting 'rm' on a guess is
    # exactly what the issue says not to do.
    _plant_docker_socket(tmp_path, monkeypatch)
    real_which = shutil.which
    monkeypatch.setattr(
        infra_crc.shutil,
        "which",
        lambda name: None if name in {"lsof", "ps"} else real_which(name),
    )
    runner = FakeRunner().ok("crc status", stdout=json.dumps({"crcStatus": "Stopped"}))

    assert infra_crc.stale_docker_socket(runner, tmp_path) is None
    assert not runner.called("lsof")
    assert not runner.called("ps")


@pytest.mark.parametrize(
    ("line", "owner"),
    [
        ("/usr/local/bin/crc start --pull-secret-file /tmp/pull.json", True),
        ("crc stop", True),
        ('"C:\\Program Files\\Red Hat OpenShift Local\\crc.exe" start', True),
        ("/opt/crc/bin/vfkit --name crc --cpus 4", True),
        ("crc daemon --log-level debug", False),
        ("crc status", False),
        ("ssh -N -L 2222:127.0.0.1:22 core@127.0.0.1", False),
        ("/usr/local/bin/mycrc start", False),
    ],
)
def test_socket_owner_lines(line: str, owner: bool) -> None:
    assert bool(infra_crc.socket_owner_lines(line)) is owner


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_unknown_status_does_not_suggest_removing_a_socket(tmp_path, monkeypatch) -> None:
    _plant_docker_socket(tmp_path, monkeypatch)
    runner = FakeRunner().fail("crc status").ok("lsof").ok("ps")
    assert infra_crc.stale_docker_socket(runner, tmp_path) is None


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket files are POSIX-only")
def test_competing_start_is_protected_even_before_bind(tmp_path, monkeypatch) -> None:
    _plant_docker_socket(tmp_path, monkeypatch)
    monkeypatch.setattr(infra_crc.shutil, "which", lambda name: name)
    runner = FakeRunner().ok("crc status", stdout='{"crcStatus":"Stopped"}')
    runner.ok("lsof", stdout="other sockets").ok("ps", stdout="/usr/bin/crc start")
    assert infra_crc.stale_docker_socket(runner, tmp_path) is None
