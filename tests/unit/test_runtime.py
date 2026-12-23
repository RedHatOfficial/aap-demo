"""Day-2 cluster operations over FakeRunner."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from aap_demo.cluster import runtime
from aap_demo.core.errors import AapDemoError
from aap_demo.exec.runner import CompletedCommand, FakeRunner


def test_stop_fails_when_crc_stop_fails(app_ctx) -> None:
    app_ctx.runner = FakeRunner().fail("crc stop", stderr="VM still running")
    with pytest.raises(AapDemoError, match="crc stop failed") as exc:
        runtime.stop(app_ctx)
    assert "CRC cluster stopped" not in app_ctx.console.stdout
    assert "VM still running" in (exc.value.hint or "")


def test_stop_reports_success_when_crc_stop_succeeds(app_ctx) -> None:
    app_ctx.runner = FakeRunner().ok("crc stop")
    runtime.stop(app_ctx)
    assert "CRC cluster stopped" in app_ctx.console.stdout


def test_idle_shows_the_current_state(app_ctx) -> None:
    runner = FakeRunner()
    runner.ok(
        ["kubectl", "get", "aap", "-n", "aap-operator", "-o"],
        stdout="demo",
    )
    runner.ok(
        ["kubectl", "get", "aap", "demo", "-n", "aap-operator", "-o"],
        stdout="false",
    )
    app_ctx.runner = runner
    assert runtime.idle(app_ctx, None) == 0
    assert "AAP 'demo' is running" in app_ctx.console.stdout


def test_idle_patches_the_cr_when_scaling_down(app_ctx) -> None:
    runner = FakeRunner()
    runner.ok(["kubectl", "get", "aap", "-n", "aap-operator", "-o"], stdout="demo")
    runner.ok(["kubectl", "get", "aap", "demo", "-n", "aap-operator", "-o"], stdout="false")
    runner.ok("kubectl patch")
    app_ctx.runner = runner
    assert runtime.idle(app_ctx, "true") == 0
    assert runner.called("kubectl patch aap demo")
    assert "set to idle" in app_ctx.console.stdout


def test_idle_fails_when_no_aap_exists(app_ctx) -> None:
    app_ctx.runner = FakeRunner().ok("kubectl get aap", stdout="")
    assert runtime.idle(app_ctx, None) == 1
    assert "No AAP instance" in app_ctx.console.stderr


def test_repair_stops_when_an_scc_grant_fails(app_ctx) -> None:
    app_ctx.runner = FakeRunner().fail("oc adm policy", stderr="forbidden")
    with pytest.raises(AapDemoError, match="Failed to grant anyuid and privileged SCC"):
        runtime.repair(
            app_ctx,
            sleep=lambda _s: None,
            which=lambda name: "oc" if name == "oc" else None,
        )
    assert "In-cluster repair complete" not in app_ctx.console.stdout
    assert not app_ctx.runner.called("kubectl get pods")


def test_repair_deletes_crashloop_pods(app_ctx) -> None:
    runner = FakeRunner()
    runner.ok("oc adm policy")
    runner.ok("kubectl get configmap", stdout="")
    runner.ok(
        "kubectl get pods",
        stdout="gateway-0 0/1 CrashLoopBackOff 3 1m\napi-0 1/1 Running 0 1m\n",
    )
    runner.ok("kubectl delete pod")
    app_ctx.runner = runner
    runtime.repair(
        app_ctx,
        sleep=lambda _s: None,
        which=lambda name: "oc" if name == "oc" else None,
    )
    assert runner.called("kubectl delete pod gateway-0")
    assert "In-cluster repair complete" in app_ctx.console.stdout


def test_must_gather_keeps_local_files_when_oc_fails(app_ctx, tmp_path) -> None:
    app_ctx.paths.config_file.parent.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.config_file.write_text("preset: microshift\n", encoding="utf-8")
    runner = FakeRunner()
    runner.ok("crc status", stdout="CRC VM: Running\n")
    runner.ok("crc version", stdout="CRC version: 2.58.0\n")
    runner.ok("kubectl", stdout="ok\n")
    runner.fail("oc adm must-gather", returncode=2, stderr="image pull failed")
    app_ctx.runner = runner
    dest = tmp_path / "gather"
    assert runtime.must_gather(app_ctx, str(dest)) == 0
    assert (dest / "aap-demo" / "crc-status.txt").read_text(encoding="utf-8") == "CRC VM: Running\n"
    assert "still collected" in app_ctx.console.stdout


def test_watch_prints_the_success_summary(app_ctx) -> None:
    password = base64.b64encode(b"secret").decode("ascii")
    runner = FakeRunner()
    runner.ok(
        ["kubectl", "get", "aap", "-n", "aap-operator", "-o"],
        stdout="True",
    )
    runner.register(
        "kubectl get route",
        lambda argv: CompletedCommand(argv=argv, returncode=0, stdout="aap.apps.127.0.0.1.nip.io"),
    )
    runner.register(
        "kubectl get csv",
        lambda argv: CompletedCommand(argv=argv, returncode=0, stdout="aap-operator.v2.7.0"),
    )
    runner.register(
        "kubectl get secret",
        lambda argv: CompletedCommand(argv=argv, returncode=0, stdout=password),
    )
    app_ctx.runner = runner
    assert runtime.watch(app_ctx, sleep=lambda _s: None) == 0
    assert "AAP deployment successful" in app_ctx.console.stdout
    assert "Password: secret" in app_ctx.console.stdout


def _starting(app_ctx, monkeypatch, status: str) -> FakeRunner:
    monkeypatch.setattr(runtime.preflight, "setup_kubeconfig", lambda ctx: None)
    monkeypatch.setattr(runtime.coredns, "configure", lambda ctx, sleep: True)
    app_ctx.env = {
        # Isolated so start_bundle never reads a real ~/.crc when deciding on -b (#534).
        "HOME": str(Path(app_ctx.paths.cache_dir) / "no-vm-home"),
        "AAP_DEMO_CRC_STABILITY_ATTEMPTS": "3",
        "AAP_DEMO_CRC_STABILITY_SLEEP": "0",
    }
    monkeypatch.setattr(runtime.ssh_mod, "detect_ssh_key", lambda _: Path("/tmp/fake-crc-key"))
    runner = FakeRunner().ok("crc start")
    runner.ok(
        "ssh",
        stdout=(
            "apiVersion: v1\nkind: Config\nclusters:\n- name: microshift\n"
            '  cluster: {server: "https://localhost:6443", certificate-authority-data: QQ==}\n'
            "contexts:\n- name: microshift\n  context: {cluster: microshift, user: user}\n"
            "users:\n- name: user\n  user: {token: token}\n"
        ),
    )
    runner.ok("crc status", stdout=json.dumps({"crcStatus": status, "openshiftStatus": "Running"}))
    runner.ok(
        "kubectl --kubeconfig",
        stdout='{"items":[{"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}',
    )
    runner.ok("kubectl")
    app_ctx.runner = runner
    return runner


def test_start_reports_success_once_crc_stays_up(app_ctx, monkeypatch) -> None:
    runner = _starting(app_ctx, monkeypatch, "Running")
    runtime.start(app_ctx, sleep=lambda _s: None)
    assert "crc start" in runner.commands
    assert "CRC cluster started" in app_ctx.console.stdout


def test_start_uses_the_configured_pull_secret_for_crc(app_ctx, monkeypatch, tmp_path) -> None:
    runner = _starting(app_ctx, monkeypatch, "Running")
    secret = tmp_path / "pull secret.json"
    secret.write_text("{}")
    app_ctx.config.set("deploy.pull_secret_path", str(secret))

    runtime.start(app_ctx, sleep=lambda _s: None)

    assert runner.called(["crc", "start", "--pull-secret-file", str(secret)])


def test_start_fails_when_crc_start_fails(app_ctx, monkeypatch) -> None:
    runner = _starting(app_ctx, monkeypatch, "Running")
    runner._rules.insert(0, (("crc", "start"), CompletedCommand(argv=(), returncode=3)))
    with pytest.raises(AapDemoError) as excinfo:
        runtime.start(app_ctx, sleep=lambda _s: None)
    assert "exit 3" in excinfo.value.message
    assert "CRC cluster started" not in app_ctx.console.stdout


def test_start_fails_when_crc_exits_zero_and_then_stops(app_ctx, monkeypatch) -> None:
    _starting(app_ctx, monkeypatch, "Stopped")
    with pytest.raises(AapDemoError) as excinfo:
        runtime.start(app_ctx, sleep=lambda _s: None)
    assert "did not stay healthy" in excinfo.value.message
    assert "CRC cluster started" not in app_ctx.console.stdout


def test_idle_reports_a_rejected_patch(app_ctx) -> None:
    runner = FakeRunner()
    runner.ok(["kubectl", "get", "aap", "-n", "aap-operator", "-o"], stdout="demo")
    runner.ok(["kubectl", "get", "aap", "demo", "-n", "aap-operator", "-o"], stdout="false")
    runner.fail("kubectl patch", stderr="admission webhook denied")
    app_ctx.runner = runner
    with pytest.raises(AapDemoError, match="Could not set idle_aap") as caught:
        runtime.idle(app_ctx, "true")
    assert "admission webhook denied" in (caught.value.hint or "")
    assert "set to idle" not in app_ctx.console.stdout


def test_start_checks_health_after_coredns_before_success(app_ctx, monkeypatch) -> None:
    _starting(app_ctx, monkeypatch, "Running")
    events = []
    monkeypatch.setattr(
        runtime.preflight, "setup_kubeconfig", lambda ctx: events.append("kubeconfig")
    )
    monkeypatch.setattr(runtime.coredns, "configure", lambda ctx, sleep: events.append("dns"))
    monkeypatch.setattr(
        runtime.infra_crc,
        "wait_until_stable",
        lambda *args, **kwargs: events.append("health") or events.count("health") == 1,
    )
    with pytest.raises(AapDemoError):
        runtime.start(app_ctx, sleep=lambda _: None)
    assert events == ["kubeconfig", "health", "dns", "health"]
    assert "CRC cluster started" not in app_ctx.console.stdout


def test_start_bounds_coredns_commands_and_reports_timeouts(app_ctx, monkeypatch) -> None:
    runner = _starting(app_ctx, monkeypatch, "Running")

    def configure(ctx, sleep):
        ctx.runner.run(["kubectl", "get", "configmap"])
        raise AapDemoError("command timed out")

    monkeypatch.setattr(runtime.coredns, "configure", configure)
    with pytest.raises(AapDemoError) as excinfo:
        runtime.start(app_ctx, sleep=lambda _: None)
    assert runner.calls[-1].timeout is not None
    assert "github.com/crc-org/crc/issues" in excinfo.value.hint
    assert "CRC cluster started" not in app_ctx.console.stdout


def test_start_rechecks_target_after_kubeconfig_context_changes(app_ctx, monkeypatch):
    _starting(app_ctx, monkeypatch, "Running")
    calls = []

    def guard(ctx):
        calls.append("guard")
        if calls.count("guard") == 2:
            raise AapDemoError("Kubeconfig points at a remote cluster")

    monkeypatch.setattr(runtime.preflight, "require_local_kubeconfig", guard)
    monkeypatch.setattr(runtime.preflight, "setup_kubeconfig", lambda ctx: calls.append("setup"))
    with pytest.raises(AapDemoError, match="remote cluster"):
        runtime.start(app_ctx, sleep=lambda _: None)
    assert calls == ["guard", "setup", "guard"]


def test_start_uses_vm_kubeconfig_for_dns_and_health(app_ctx, monkeypatch, tmp_path):
    runner = _starting(app_ctx, monkeypatch, "Running")
    key = tmp_path / "key"
    key.write_text("fake")
    monkeypatch.setattr(runtime.ssh_mod, "detect_ssh_key", lambda _: key)
    raw = """apiVersion: v1
kind: Config
clusters:
- name: microshift
  cluster:
    server: https://localhost:6443
    certificate-authority-data: QQ==
contexts:
- name: microshift
  context: {cluster: microshift, user: user}
users:
- name: user
  user: {token: token}
"""
    runner.ok("ssh", stdout=raw)
    seen = []
    monkeypatch.setattr(
        runtime.coredns, "configure", lambda ctx, sleep: seen.append(ctx.kubeconfig)
    )
    monkeypatch.setattr(
        runtime.infra_crc,
        "wait_until_stable",
        lambda runner, **kw: seen.append(kw["kubeconfig"]) or True,
    )
    runtime.start(app_ctx, sleep=lambda _: None)
    assert len(seen) == 3 and seen[0] == seen[1] == seen[2]
    assert seen[0] != app_ctx.kubeconfig
    assert not seen[0].exists()


def test_start_reports_unreachable_vm_kubeconfig(app_ctx, monkeypatch):
    runner = _starting(app_ctx, monkeypatch, "Running")
    runner._rules.insert(0, (("ssh",), AapDemoError("command timed out")))
    with pytest.raises(AapDemoError) as caught:
        runtime.start(app_ctx, sleep=lambda _: None)
    assert "timed out" in caught.value.message
    assert "github.com/crc-org/crc/issues" in caught.value.hint
    assert "CRC cluster started" not in app_ctx.console.stdout
    assert next(call for call in runner.calls if call.argv[0] == "ssh").timeout == 15


def test_start_checks_stability_before_mutating_dns(app_ctx, monkeypatch):
    _starting(app_ctx, monkeypatch, "Running")
    events = []
    monkeypatch.setattr(
        runtime.infra_crc, "wait_until_stable", lambda *args, **kw: events.append("health") or False
    )
    monkeypatch.setattr(runtime.coredns, "configure", lambda *args, **kw: events.append("dns"))
    with pytest.raises(AapDemoError):
        runtime.start(app_ctx, sleep=lambda _: None)
    assert events == ["health"]
    assert "CRC cluster started" not in app_ctx.console.stdout


def _vm_home(app_ctx) -> Path:
    """A CRC machine directory under the isolated HOME that _starting set up."""
    home = Path(app_ctx.env["HOME"])
    machine = home / ".crc" / "machines" / "crc"
    machine.mkdir(parents=True)
    return home


def test_start_passes_the_vms_own_bundle_when_crc_defaults_newer(app_ctx, monkeypatch) -> None:
    runner = _starting(app_ctx, monkeypatch, "Running")
    home = _vm_home(app_ctx)
    (home / ".crc" / "machines" / "crc" / "config.json").write_text(
        json.dumps({"Driver": {"BundleName": "crc_microshift_vfkit_4.22.13_arm64.crcbundle"}})
    )
    runner.ok("crc version", stdout="CRC version: 2.66.0+abc\nMicroShift version: 5.0.0\n")
    bundle = home / "vm-bundle.crcbundle"
    monkeypatch.setattr("aap_demo.infra.bundle_fetch.ensure_bundle", lambda _ctx, _v: bundle)

    runtime.start(app_ctx, sleep=lambda _s: None)

    assert runner.called(["crc", "start", "-b", str(bundle)])
    assert "expected its own bundle version" in app_ctx.console.stdout


def test_start_leaves_the_bundle_to_crc_when_the_minor_matches(app_ctx, monkeypatch) -> None:
    runner = _starting(app_ctx, monkeypatch, "Running")
    home = _vm_home(app_ctx)
    (home / ".crc" / "machines" / "crc" / "config.json").write_text(
        json.dumps({"Driver": {"BundleName": "crc_microshift_vfkit_4.22.9_arm64.crcbundle"}})
    )
    runner.ok("crc version", stdout="CRC version: 2.66.0+abc\nMicroShift version: 4.22.13\n")
    monkeypatch.setattr(
        "aap_demo.infra.bundle_fetch.ensure_bundle",
        lambda *args, **kwargs: pytest.fail("a matching minor needs no fetch"),
    )

    runtime.start(app_ctx, sleep=lambda _s: None)

    assert "crc start" in runner.commands
