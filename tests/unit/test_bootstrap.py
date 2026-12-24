"""MicroShift create and destroy over FakeRunner."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

from aap_demo.cluster import bootstrap
from aap_demo.core.errors import AapDemoError
from aap_demo.exec.runner import CompletedCommand, FakeRunner
from aap_demo.infra.crc import managed_crc_release


def test_metrics_server_manifest_is_a_pinned_release() -> None:
    assert "/releases/latest/" not in bootstrap.METRICS_SERVER_URL
    assert bootstrap.METRICS_SERVER_URL.endswith(
        f"/releases/download/{bootstrap.METRICS_SERVER_VERSION}/components.yaml"
    )


KUBECONFIG = """\
apiVersion: v1
kind: Config
clusters:
- name: microshift
  cluster:
    certificate-authority-data: QQ==
    server: https://127.0.0.1:6443
contexts:
- name: microshift
  context:
    cluster: microshift
    user: user
users:
- name: user
  user:
    token: token
"""


@pytest.fixture(autouse=True)
def _resolve_oc(monkeypatch):
    monkeypatch.setattr(bootstrap.scc_mod, "resolve_oc", lambda _env: "oc")


def _ssh(argv):
    text = "ok"
    joined = " ".join(argv)
    if "kubeconfig" in joined:
        text = KUBECONFIG
    elif "echo configured" in joined:
        text = "configured\n"
    return CompletedCommand(argv=tuple(argv), returncode=0, stdout=text)


def _status(argv):
    del argv
    body = '{"crcStatus": "Running", "openshiftStatus": "Running"}'
    return CompletedCommand(argv=(), returncode=0, stdout=body)


def _crc_version_text(microshift: str, crc_release: str | None = None) -> str:
    release = crc_release or managed_crc_release()
    return (
        f"CRC version: {release}+abc\nOpenShift version: 4.22.7\nMicroShift version: {microshift}\n"
    )


def _prepare(
    app_ctx,
    tmp_path: Path,
    *,
    first_status: str,
    microshift: str = "4.22.0",
    version=None,
) -> FakeRunner:
    home = tmp_path / "home"
    keydir = home / ".crc" / "machines" / "crc"
    keydir.mkdir(parents=True)
    (keydir / "id_ecdsa").write_text("key")
    secret = tmp_path / "pull-secret.txt"
    secret.write_text("{}\n")
    app_ctx.env = {"HOME": str(home), "AAP_DEMO_CRC_STABILITY_ATTEMPTS": "5"}
    app_ctx.config.set("deploy.pull_secret_path", str(secret))
    app_ctx.assume_yes = True

    calls = {"n": 0}

    def status(argv):
        calls["n"] += 1
        if calls["n"] == 1:
            body = first_status
        else:
            body = '{"crcStatus": "Running", "openshiftStatus": "Running"}'
        return CompletedCommand(argv=tuple(argv), returncode=0, stdout=body)

    runner = FakeRunner()
    runner.register("crc status -o json", status)
    if version is None:
        runner.ok("crc version", stdout=_crc_version_text(microshift))
    else:
        runner.register("crc version", version)
    runner.ok("crc")
    runner.register("ssh", _ssh)
    runner.ok("kubectl get configmap", stdout="router-internal-default nip.io")
    runner.ok("kubectl get sc nfs-local-rwx")
    runner.ok("kubectl wait --for=condition=Available deployment/nfs-server")
    runner.ok("kubectl get deployment metrics-server")
    runner.ok(
        "kubectl --kubeconfig",
        stdout='{"items":[{"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}',
    )
    runner.ok("kubectl")
    runner.ok("oc")
    runner.ok("podman")
    app_ctx.runner = runner
    return runner


@pytest.mark.parametrize("supported", [True, False])
def test_a_new_vm_gets_host_network_access_where_crc_supports_it(
    app_ctx, tmp_path, monkeypatch, supported
) -> None:
    import platform

    systems = (platform.system(),) if supported else ()
    monkeypatch.setattr(bootstrap, "HOST_NETWORK_SYSTEMS", systems)
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    bootstrap.create(
        app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
    )
    setting = "crc config set host-network-access true"
    assert runner.called(setting) is supported
    if supported:
        # CRC reads it when crc setup runs, before the VM exists.
        assert runner.index_of(setting) < runner.index_of("crc setup")
        out = app_ctx.console.stdout + app_ctx.console.stderr
        assert "can reach services on this host" in out
        assert "AAP_DEMO_HOST_NETWORK_ACCESS=false" in out


@pytest.mark.parametrize("value", ["false", "0", "No", "off"])
def test_host_network_access_can_be_turned_off(app_ctx, tmp_path, monkeypatch, value) -> None:
    import platform

    monkeypatch.setattr(bootstrap, "HOST_NETWORK_SYSTEMS", (platform.system(),))
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.env = {**app_ctx.env, bootstrap.HOST_NETWORK_ENV: value}
    bootstrap.create(
        app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
    )
    # Set explicitly, so an earlier crc config set ... true does not carry over.
    setting = "crc config set host-network-access false"
    assert runner.index_of(setting) < runner.index_of("crc setup")
    assert not runner.called("crc config set host-network-access true")
    assert "AO_LLM_PROVIDER=external" in app_ctx.console.stdout + app_ctx.console.stderr


@pytest.mark.parametrize("value", ["true", "false"])
def test_a_failed_host_network_access_setting_is_reported(
    app_ctx, tmp_path, monkeypatch, value
) -> None:
    import platform

    monkeypatch.setattr(bootstrap, "HOST_NETWORK_SYSTEMS", (platform.system(),))
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    setting = ("crc", "config", "set", "host-network-access", value)
    runner._rules.insert(
        0, (setting, CompletedCommand(argv=setting, returncode=1, stderr="config is read-only"))
    )
    app_ctx.env = {**app_ctx.env, bootstrap.HOST_NETWORK_ENV: value}

    def create() -> None:
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
        )

    if value == "false":
        # Never create a VM the user asked to keep off the host.
        with pytest.raises(AapDemoError, match="Could not turn off"):
            create()
        assert not runner.called("crc setup")
    else:
        create()
        out = app_ctx.console.stdout + app_ctx.console.stderr
        assert "Could not turn on CRC host-network-access" in out
        assert "config is read-only" in out
        assert "CRC host network access: on" not in out


def test_create_stops_before_any_crc_work_when_host_conflicts_block_it(
    app_ctx, tmp_path, monkeypatch
) -> None:
    # #381: the host conflict check runs before crc setup/start, so a held
    # port fails early instead of after the bundle download and crc setup.
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')

    def boom(ctx):
        raise AapDemoError("CRC cannot start: host port(s) in use: 2222 (node, pid 9)")

    monkeypatch.setattr(bootstrap.host_conflicts, "check", boom)
    with pytest.raises(AapDemoError, match="host port"):
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
        )
    assert "crc setup" not in runner.commands
    assert "crc start" not in runner.commands


def test_create_refuses_a_cluster_that_is_already_running(app_ctx, tmp_path) -> None:
    _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Running"}')
    try:
        bootstrap.create(
            app_ctx,
            sleep=lambda _s: None,
            host=(8, 32768),
            which=lambda _n: "/bin/crc",
        )
    except AapDemoError as exc:
        assert "already running" in exc.message
    else:
        raise AssertionError("create should refuse a running cluster")


def test_create_refuses_the_openshift_preset(app_ctx) -> None:
    app_ctx.config.set("crc.preset", "openshift")
    try:
        bootstrap.create(app_ctx, sleep=lambda _s: None, which=lambda _n: "/bin/crc")
    except AapDemoError as exc:
        assert "OpenShift preset" in exc.message
    else:
        raise AssertionError("openshift preset must be refused")


def test_create_starts_microshift_and_waits_for_stability(app_ctx, tmp_path) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.env = {**app_ctx.env, "KUBECONFIG": str(tmp_path / "legacy.yaml")}
    bootstrap.create(
        app_ctx,
        sleep=lambda _s: None,
        host=(8, 32768),
        which=lambda name: "/bin/" + name,
    )
    assert app_ctx.paths.kubeconfig.is_file()
    assert app_ctx.kubeconfig.is_file()
    assert "MicroShift: 4.22.0" in app_ctx.console.stdout
    assert runner.called("crc config set preset microshift")
    assert runner.called("crc config set modify-hosts-file false")
    assert not runner.called("crc oc-env")
    commands = runner.commands
    hosts = commands.index("crc config set modify-hosts-file false")
    start = next(i for i, command in enumerate(commands) if command.startswith("crc start -p"))
    assert hosts < start
    assert runner.called("crc start -p")
    stdout = app_ctx.console.stdout
    assert "Podman remote connection registered" in stdout
    assert (
        "podman --connection aap-demo build ."
        not in stdout.split("Podman remote connection registered", 1)[-1]
    )
    assert "MicroShift API is ready" in stdout
    assert runner.called("crc setup")
    assert "nip.io" in " ".join(runner.commands)
    assert "Host has 8 CPUs and 32GB RAM" in app_ctx.console.stdout
    assert "Completed Preflight" in app_ctx.console.stdout
    assert "Pull secret:" in app_ctx.console.stdout
    assert "CRI-O pull secret is configured" in app_ctx.console.stdout
    assert "Creating aap-demo crc cluster" in app_ctx.console.stdout
    assert "Next:" in app_ctx.console.stdout
    assert "aap-demo deploy" in app_ctx.console.stdout
    assert "aap-demo oc cluster-info" in app_ctx.console.stdout
    assert "MicroShift cluster ready" not in app_ctx.console.stdout
    assert "Resources:" in stdout
    assert "inotify limits configured" in stdout


def test_create_stops_when_a_vm_size_setting_fails(app_ctx, tmp_path) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    cpus = str(app_ctx.config.get("crc.cpus"))
    setting = ("crc", "config", "set", "cpus", cpus)
    runner._rules.insert(
        0, (setting, CompletedCommand(argv=setting, returncode=1, stderr="rejected"))
    )
    with pytest.raises(AapDemoError, match="Could not set CRC cpus") as exc:
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
        )
    assert "rejected" in (exc.value.hint or "")
    assert "Resources:" not in app_ctx.console.stdout
    assert not runner.called("crc start")


def test_create_does_not_claim_a_podman_connection_that_failed(app_ctx, tmp_path) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    runner._rules.insert(
        0,
        (
            ("podman", "system", "connection", "add"),
            CompletedCommand(argv=("podman",), returncode=1, stderr="connection refused"),
        ),
    )
    bootstrap.create(
        app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
    )
    text = app_ctx.console.stdout + app_ctx.console.stderr
    assert "Could not register the podman connection" in text
    assert "connection refused" in text
    assert "Podman remote connection registered" not in text
    assert "Resources:" in app_ctx.console.stdout


def test_create_does_not_claim_inotify_limits_that_were_not_set(app_ctx, tmp_path) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')

    def ssh_result(argv):
        if any("sysctl" in part for part in argv):
            return CompletedCommand(argv=tuple(argv), returncode=1, stderr="sysctl: denied")
        return _ssh(argv)

    runner._rules.insert(0, (("ssh",), ssh_result))
    bootstrap.create(
        app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
    )
    text = app_ctx.console.stdout + app_ctx.console.stderr
    assert "Could not set inotify limits" in text
    assert "sysctl: denied" in text
    assert "inotify limits configured" not in text
    assert "Next:" in app_ctx.console.stdout


def _record_upgrade_bundle(tmp_path, monkeypatch):
    # The VM records its own bundle version.
    machine = tmp_path / "home" / ".crc" / "machines" / "crc"
    (machine / "config.json").write_text(
        json.dumps({"Driver": {"BundleName": "crc_microshift_vfkit_4.21.0_arm64.crcbundle"}})
    )
    fetched: list = []
    bundle = tmp_path / "vm-bundle.crcbundle"
    monkeypatch.setattr(
        "aap_demo.infra.bundle_fetch.ensure_bundle",
        lambda _ctx, v: fetched.append(v) or bundle,
    )
    return fetched, bundle


def test_create_upgrade_keeps_the_existing_vm_and_its_bundle(
    app_ctx, tmp_path, monkeypatch
) -> None:
    # The binary's version only changes once the managed release is actually
    # installed, so report by install state, not by call count: any number of
    # `crc version` probes (host fit, the disk warning, the upgrade check)
    # must see the old release until the install happens.
    state = {"installed": False}

    def version(_argv):
        text = (
            _crc_version_text("4.22.13")
            if state["installed"]
            else _crc_version_text("4.21.0", crc_release="2.58.0")
        )
        return CompletedCommand(argv=tuple(_argv), returncode=0, stdout=text)

    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Stopped"}', version=version)
    fetched, bundle = _record_upgrade_bundle(tmp_path, monkeypatch)
    installed: list = []

    def fake_install(ctx, **_kw):
        state["installed"] = True
        installed.append(ctx)
        return tmp_path

    monkeypatch.setattr("aap_demo.infra.crc_install.install_managed_release", fake_install)

    bootstrap.create(
        app_ctx,
        sleep=lambda _s: None,
        host=(8, 32768),
        which=lambda _n: "/bin/crc",
    )

    assert installed
    assert not runner.called("crc delete")
    assert runner.called("crc setup")
    assert fetched == ["4.21.0"]
    assert runner.called(["crc", "setup", "-b", str(bundle)])
    assert runner.called(
        ["crc", "start", "-p", str(tmp_path / "pull-secret.txt"), "-b", str(bundle)]
    )
    assert "MicroShift: 4.21.0" in app_ctx.console.stdout
    assert "The existing cluster is kept" in app_ctx.console.stdout


@pytest.mark.parametrize("status", ["Stopped", "Unknown"])
def test_create_existing_vm_starts_on_its_bundle_when_crc_defaults_newer(
    app_ctx, tmp_path, monkeypatch, status
) -> None:
    runner = _prepare(
        app_ctx,
        tmp_path,
        first_status=json.dumps({"crcStatus": status}),
        microshift="5.0.0",
    )
    machine = tmp_path / "home" / ".crc" / "machines" / "crc"
    (machine / "config.json").write_text(
        json.dumps({"Driver": {"BundleName": "crc_microshift_vfkit_4.22.13_arm64.crcbundle"}})
    )
    fetched: list = []
    bundle = tmp_path / "vm-bundle.crcbundle"
    monkeypatch.setattr(
        "aap_demo.infra.bundle_fetch.ensure_bundle",
        lambda _ctx, v: fetched.append(v) or bundle,
    )

    bootstrap.create(app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda _n: "/bin/crc")

    assert not runner.called("crc delete")
    assert runner.called("crc setup") == (status == "Unknown")
    assert fetched == ["4.22.13"]
    assert runner.called(
        ["crc", "start", "-p", str(tmp_path / "pull-secret.txt"), "-b", str(bundle)]
    )
    assert "MicroShift: 4.22.13" in app_ctx.console.stdout


def test_create_with_a_configured_version_still_needs_destroy_for_an_existing_vm(
    app_ctx, tmp_path
) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Stopped"}')
    machine = tmp_path / "home" / ".crc" / "machines" / "crc"
    (machine / "config.json").write_text(
        json.dumps({"Driver": {"BundleName": "crc_microshift_vfkit_4.22.13_arm64.crcbundle"}})
    )
    app_ctx.config.set("crc.ocp_version", "5")
    with pytest.raises(AapDemoError) as excinfo:
        bootstrap.create(
            app_ctx,
            sleep=lambda _s: None,
            host=(8, 32768),
            which=lambda _n: "/bin/crc",
        )
    assert "not 5" in excinfo.value.message
    assert "destroy" in (excinfo.value.hint or "")
    assert not runner.called("crc delete")


def test_create_refuses_a_channel_the_target_cannot_deploy(app_ctx, tmp_path, monkeypatch) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.config.set("crc.ocp_version", "5")
    app_ctx.config.set("deploy.channel", "stable-2.6")
    fetched: list = []
    monkeypatch.setattr(
        bootstrap.bundle_fetch, "ensure_bundle", lambda ctx, version: fetched.append(version)
    )
    with pytest.raises(AapDemoError) as excinfo:
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda _n: "/bin/crc"
        )
    assert "stable-2.6 is not available on OpenShift 5" in excinfo.value.message
    assert "stable-2.7" in (excinfo.value.hint or "")
    # The refusal lands before the bundle download and any CRC work (#697).
    assert fetched == []
    assert not runner.called("crc setup")


def test_create_builds_a_v5_cluster_when_the_channel_fits(app_ctx, tmp_path, monkeypatch) -> None:
    _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.config.set("crc.ocp_version", "5")
    bundle = tmp_path / "crc_microshift_vfkit_5.0.0_arm64.crcbundle"
    monkeypatch.setattr(bootstrap.bundle_fetch, "ensure_bundle", lambda ctx, version: bundle)
    bootstrap.create(app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda _n: "/bin/crc")
    out = app_ctx.console.stdout + app_ctx.console.stderr
    assert "not available on OpenShift" not in out
    assert "MicroShift: 5.0.0" in out


def test_force_downgrades_the_channel_refusal_to_a_warning(app_ctx, tmp_path, monkeypatch) -> None:
    _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.config.set("crc.ocp_version", "5")
    app_ctx.config.set("deploy.channel", "stable-2.6")
    app_ctx.force = True
    bundle = tmp_path / "crc_microshift_vfkit_5.0.0_arm64.crcbundle"
    monkeypatch.setattr(bootstrap.bundle_fetch, "ensure_bundle", lambda ctx, version: bundle)
    bootstrap.create(app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda _n: "/bin/crc")
    out = app_ctx.console.stdout + app_ctx.console.stderr
    assert "stable-2.6 is not available on OpenShift 5" in out
    assert "MicroShift: 5.0.0" in out


def test_create_allows_an_older_bundle_when_the_floor_is_lowered(app_ctx, tmp_path) -> None:
    runner = _prepare(
        app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}', microshift="4.21.0"
    )
    app_ctx.env = {**app_ctx.env, "CRC_VERSION": "4.21"}
    bootstrap.create(
        app_ctx,
        sleep=lambda _s: None,
        host=(8, 32768),
        which=lambda name: "/bin/" + name,
    )
    assert runner.called("crc setup")


def test_create_requires_a_pull_secret(app_ctx, tmp_path) -> None:
    _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.config.set("deploy.pull_secret_path", "")
    try:
        bootstrap.create(
            app_ctx,
            sleep=lambda _s: None,
            host=(8, 32768),
            which=lambda _n: "/bin/crc",
        )
    except AapDemoError as exc:
        assert "Pull secret" in exc.message
        assert "config set pull-secret" in (exc.hint or "")
        assert str(app_ctx.paths.config_dir / "pull-secret.txt") in (exc.hint or "")
    else:
        raise AssertionError("missing pull secret must fail")


def test_missing_pull_secret_stops_create_before_crc_changes(
    app_ctx, tmp_path, monkeypatch
) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.config.set("deploy.pull_secret_path", "")
    upgraded = []
    monkeypatch.setattr(
        bootstrap.infra_crc, "ensure_managed_crc", lambda *a, **k: upgraded.append(1)
    )
    with pytest.raises(AapDemoError, match="Pull secret is not set"):
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda _n: "/bin/crc"
        )
    assert upgraded == []
    assert not any(c[:2] in (["crc", "setup"], ["crc", "config"]) for c in runner.commands)


@pytest.mark.parametrize("ready", [False, True])
def test_create_waits_for_api_before_configuring_cluster(app_ctx, tmp_path, ready):
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    probes = 0

    def ssh(argv):
        nonlocal probes
        if "cluster-info" in " ".join(argv):
            probes += 1
            if not ready or probes < bootstrap.API_ATTEMPTS:
                return CompletedCommand(tuple(argv), 1, stderr="connection refused")
        return _ssh(argv)

    runner._rules.insert(0, (("ssh",), ssh))

    def create():
        bootstrap.create(app_ctx, sleep=lambda _: None, host=(8, 32768), which=lambda n: n)

    if ready:
        create()
    else:
        with pytest.raises(AapDemoError, match="MicroShift API not ready") as exc:
            create()
        assert "connection refused" in exc.value.hint
        assert "journalctl" in exc.value.hint
        assert "aap-demo stop" in exc.value.hint
    assert probes == bootstrap.API_ATTEMPTS
    assert app_ctx.paths.kubeconfig.exists() is ready
    for operation in ("get deployment metrics-server", "get sc nfs-local-rwx", "get configmap"):
        assert runner.called("kubectl " + operation) is ready


def test_api_wait_limits_slow_probes_to_remaining_budget(app_ctx, tmp_path, monkeypatch):
    elapsed = [0.0]

    def advance(seconds):
        elapsed[0] += seconds

    def ssh(argv):
        if "cluster-info" in " ".join(argv):
            advance(app_ctx.runner.calls[-1].timeout)
            raise AapDemoError("command timed out")
        return _ssh(argv)

    monkeypatch.setattr(bootstrap.time, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(bootstrap, "API_WAIT_SECONDS", 22)
    app_ctx.runner = FakeRunner().register("ssh", ssh)
    with pytest.raises(AapDemoError, match="MicroShift API not ready") as exc:
        bootstrap._configure_nipio(app_ctx, tmp_path / "key", sleep=advance)
    assert "timed out" in exc.value.hint
    assert [c.timeout for c in app_ctx.runner.calls[2:]] == [15, 2]
    assert elapsed[0] == 22


def test_create_uses_a_state_pull_secret_without_config(app_ctx, tmp_path) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.config.set("deploy.pull_secret_path", "")
    secret = app_ctx.paths.state_dir / "pull-secret.txt"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("{}\n")
    bootstrap.create(
        app_ctx,
        sleep=lambda _s: None,
        host=(8, 32768),
        which=lambda _n: "/bin/crc",
    )
    assert runner.called(["crc", "start", "-p", str(secret)])
    assert f"Pull secret: {secret}" in app_ctx.console.stdout


def test_crio_pull_secret_is_installed_when_the_probe_fails(app_ctx, tmp_path) -> None:
    secret = tmp_path / "pull-secret.txt"
    secret.write_text('{"auths":{"registry.redhat.io":{"auth":"dGVzdA=="}}}\n', encoding="utf-8")
    key = tmp_path / "id_ecdsa"
    key.write_text("key", encoding="utf-8")
    probes = {"n": 0}

    def ssh(argv):
        joined = " ".join(argv)
        if "echo configured" in joined:
            probes["n"] += 1
            text = "" if probes["n"] == 1 else "configured\n"
            code = 1 if probes["n"] == 1 else 0
            return CompletedCommand(argv=tuple(argv), returncode=code, stdout=text)
        return CompletedCommand(argv=tuple(argv), returncode=0, stdout="")

    runner = FakeRunner()
    runner.register("ssh", ssh)
    app_ctx.runner = runner

    bootstrap.ensure_crio_pull_secret(app_ctx, key, secret)

    install = next(call for call in runner.calls if call.input)
    assert "registry.redhat.io" in install.input
    assert "registry.redhat.io" not in app_ctx.console.stdout
    assert "CRI-O pull secret is configured" in app_ctx.console.stdout


def test_crio_pull_secret_assert_fails_when_the_file_stays_missing(app_ctx, tmp_path) -> None:
    secret = tmp_path / "pull-secret.txt"
    secret.write_text('{"auths":{"registry.redhat.io":{"auth":"dGVzdA=="}}}\n', encoding="utf-8")
    key = tmp_path / "id_ecdsa"
    runner = FakeRunner()
    runner.fail("ssh")
    app_ctx.runner = runner
    try:
        bootstrap.ensure_crio_pull_secret(app_ctx, key, secret)
    except AapDemoError as exc:
        assert "not configured" in exc.message
    else:
        raise AssertionError("missing CRI-O pull secret must fail create")


def test_crio_pull_secret_rejects_a_file_without_auths(app_ctx, tmp_path) -> None:
    secret = tmp_path / "pull-secret.txt"
    secret.write_text("{}\n", encoding="utf-8")
    key = tmp_path / "id_ecdsa"
    runner = FakeRunner()
    runner.fail("ssh")
    app_ctx.runner = runner
    try:
        bootstrap.ensure_crio_pull_secret(app_ctx, key, secret)
    except AapDemoError as exc:
        assert "registry auth file" in exc.message
    else:
        raise AssertionError("a pull secret without auths must be rejected")
    assert all(call.input is None for call in runner.calls)


def test_destroy_refuses_before_the_warning_when_no_cluster_exists(app_ctx, tmp_path) -> None:
    runner = FakeRunner()
    runner.ok(
        "crc status -o json",
        stdout='{"success": true, "crcStatus": "Stopped", "openshiftStatus": "Stopped"}',
    )
    app_ctx.runner = runner
    app_ctx.env = {"HOME": str(tmp_path)}
    app_ctx.assume_yes = False
    try:
        bootstrap.destroy(app_ctx, sleep=lambda _s: None, which=lambda _n: "/bin/crc")
    except AapDemoError as exc:
        assert exc.message == "No CRC cluster to delete"
    else:
        raise AssertionError("destroy must stop when CRC has no VM")
    assert "WARNING" not in app_ctx.console.stdout
    assert not runner.called("crc delete")


def test_destroy_waits_before_showing_the_delete_spinner(app_ctx, tmp_path) -> None:
    app_ctx.env = {"HOME": str(tmp_path)}
    runner = FakeRunner()
    runner.ok(
        "crc status -o json",
        stdout='{"crcStatus": "Running", "openshiftVersion": "4.22.13"}',
    )
    runner.ok("crc delete -f")
    runner.ok("podman system connection remove aap-demo")
    app_ctx.runner = runner
    app_ctx.assume_yes = False
    during: dict[str, str] = {}

    def wait(seconds: float) -> None:
        during["stdout"] = app_ctx.console.stdout
        assert seconds == 10

    bootstrap.destroy(app_ctx, sleep=wait, which=lambda name: "/bin/" + name)
    assert "WARNING" in during["stdout"]
    assert "Deleting" not in during["stdout"]
    assert "CRC cluster deleted" in app_ctx.console.stdout
    assert app_ctx.console.task_states() == [
        ("Deleting the CRC cluster", "done"),
        ("Removing the podman connection", "done"),
    ]


def test_destroy_deletes_the_vm_without_a_prompt_when_assumed_yes(app_ctx, tmp_path) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Running"}')
    app_ctx.assume_yes = True
    bootstrap.destroy(app_ctx, sleep=lambda _s: None, which=lambda name: "/bin/" + name)
    assert runner.called("crc delete -f")
    assert "CRC cluster deleted" in app_ctx.console.stdout


NODE = {"name": "fleet-ubi9", "os": "ubi9"}


def test_destroy_forgets_what_described_the_old_cluster(app_ctx, tmp_path) -> None:
    _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Running"}')
    app_ctx.assume_yes = True
    fleet = {"namespace": "fleet", "namespace_token": "t", "namespace_uid": "u"}
    fleet.update({"runner_namespace_uid": "r", "import": True, "nodes": [NODE]})
    app_ctx.config.set("addons.options", {"fleet": fleet})
    app_ctx.config.set("addons.enabled", ["fleet", "other"])

    bootstrap.destroy(app_ctx, sleep=lambda _s: None, which=lambda name: "/bin/" + name)

    assert app_ctx.config.get("addons.options")["fleet"] == {
        "namespace": "fleet",
        "nodes": [NODE],
    }
    assert app_ctx.config.get("addons.enabled") == []
    assert "Cleared the addons recorded for the old cluster (fleet, other)" in (
        app_ctx.console.stdout + app_ctx.console.stderr
    )


def _with_addons(app_ctx) -> None:
    app_ctx.config.set("addons.enabled", ["mcp-server", "ao"])
    app_ctx.config.set("addons.options", {"ao": {"ollama_model": "granite:8b"}})


@pytest.mark.parametrize(
    "first_status",
    ['{"crcStatus": "Unknown"}', '{"crcStatus": "Stopped"}', "{}"],
)
def test_create_on_a_new_vm_clears_the_old_addon_list(app_ctx, tmp_path, first_status) -> None:
    _prepare(app_ctx, tmp_path, first_status=first_status)
    _with_addons(app_ctx)
    bootstrap.create(
        app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
    )
    assert app_ctx.config.get("addons.enabled") == []
    assert app_ctx.config.get("addons.options") == {"ao": {"ollama_model": "granite:8b"}}
    assert "Cleared the addons recorded for the old cluster (mcp-server, ao)" in (
        app_ctx.console.stdout + app_ctx.console.stderr
    )


@pytest.mark.parametrize(
    "first_status",
    ['{"crcStatus": "Stopped", "openshiftVersion": "4.22.0"}', '{"crcStatus": "Unknown"}'],
)
def test_create_starting_an_existing_vm_keeps_the_addon_list(
    app_ctx, tmp_path, first_status
) -> None:
    _prepare(app_ctx, tmp_path, first_status=first_status)
    # CRC did not answer for the second case, but its machine directory holds a VM.
    (tmp_path / "home" / ".crc" / "machines" / "crc" / "config.json").write_text("{}")
    _with_addons(app_ctx)
    try:
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
        )
    except AapDemoError:
        pass  # Whether the start succeeds is not what this checks.
    assert app_ctx.config.get("addons.enabled") == ["mcp-server", "ao"]


def _vm_on_disk(app_ctx, tmp_path) -> Path:
    app_ctx.env = {"HOME": str(tmp_path)}
    machine = tmp_path / ".crc" / "machines" / "crc"
    machine.mkdir(parents=True)
    (machine / "config.json").write_text("{}")
    return machine


def test_destroy_preserves_config_when_delete_fails(app_ctx, tmp_path) -> None:
    _vm_on_disk(app_ctx, tmp_path)
    runner = FakeRunner()
    runner.ok(
        "crc status -o json",
        stdout='{"crcStatus": "Stopped", "openshiftVersion": "4.22.13"}',
    )
    runner.fail(
        "crc delete -f",
        stderr="Cannot remove machine: Driver cannot remove machine: machine in invalid state",
    )
    runner.ok("crc stop -f")
    app_ctx.runner = runner
    app_ctx.assume_yes = True
    with pytest.raises(AapDemoError) as excinfo:
        bootstrap.destroy(app_ctx, which=lambda _n: "/bin/crc")
    assert "CRC delete failed" in excinfo.value.message
    assert "machine in invalid state" in (excinfo.value.hint or "")
    assert "CRC cluster deleted" not in app_ctx.console.stdout
    # One stop, then a second -f delete. Never the bare `crc delete`, which
    # cannot be answered without a terminal.
    assert [c for c in runner.commands if c.startswith("crc delete")] == [
        "crc delete -f",
        "crc delete -f",
    ]
    assert runner.called("crc stop -f")


def test_destroy_does_not_report_success_while_the_vm_is_still_there(app_ctx, tmp_path) -> None:
    """crc exited 0 but the VM remains: the case that printed a false ✓ on Windows."""
    _vm_on_disk(app_ctx, tmp_path)
    runner = FakeRunner()
    runner.ok("crc status -o json", stdout='{"crcStatus": "Running", "openshiftVersion": "4.22"}')
    runner.ok("crc delete -f")
    app_ctx.runner = runner
    app_ctx.assume_yes = True
    with pytest.raises(AapDemoError, match="VM still exists"):
        bootstrap.destroy(app_ctx, which=lambda _n: "/bin/crc")
    assert "CRC cluster deleted" not in app_ctx.console.stdout


def test_destroy_retries_after_stopping_a_vm_that_was_still_shutting_down(
    app_ctx, tmp_path
) -> None:
    machine = _vm_on_disk(app_ctx, tmp_path)
    attempts = {"n": 0}

    def delete(argv):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return CompletedCommand(argv=tuple(argv), returncode=1, stderr="invalid state")
        (machine / "config.json").unlink()
        return CompletedCommand(argv=tuple(argv), returncode=0)

    runner = FakeRunner()
    runner.ok("crc status -o json", stdout='{"crcStatus": "Running", "openshiftVersion": "4.22"}')
    runner.register("crc delete -f", delete)
    runner.ok("crc stop -f")
    app_ctx.runner = runner
    app_ctx.assume_yes = True
    only_crc = lambda name: "/bin/crc" if name == "crc" else None  # noqa: E731
    bootstrap.destroy(app_ctx, sleep=lambda _s: None, which=only_crc)
    assert attempts["n"] == 2
    assert "CRC cluster deleted" in app_ctx.console.stdout


def test_nipio_restart_stays_under_the_domain_step(app_ctx, tmp_path) -> None:
    key = tmp_path / "id_ecdsa"
    key.write_text("key")
    runner = FakeRunner()
    runner.ok("ssh")
    app_ctx.runner = runner
    app_ctx.console.tasks(["Configuring the nip.io base domain", "Waiting for the MicroShift API"])
    bootstrap._configure_nipio(app_ctx, key, sleep=lambda _s: None)
    titles = [title for title, _state in app_ctx.console.task_states()]
    assert titles == [
        "Configuring the nip.io base domain",
        "Waiting for the MicroShift API",
    ]
    assert "Restarting MicroShift with the nip.io domain" in app_ctx.console.stdout
    assert any(call.argv[-1] == "sudo systemctl restart microshift" for call in runner.calls)
    assert all("rm -rf" not in call.argv[-1] for call in runner.calls)


@pytest.mark.parametrize(
    ("stdout", "stderr", "hint"),
    [
        ("", "MicroShift failed to start\n", "MicroShift failed to start"),
        ("SSH connection closed\n", "", "SSH connection closed"),
        ("", "", "sudo journalctl -u microshift -b"),
    ],
)
def test_failed_domain_restart_stops_before_api_checks(app_ctx, tmp_path, stdout, stderr, hint):
    def ssh_result(argv):
        if argv[-1] == "sudo systemctl restart microshift":
            return CompletedCommand(argv=argv, returncode=1, stdout=stdout, stderr=stderr)
        return CompletedCommand(argv=argv, returncode=0)

    app_ctx.runner = FakeRunner().register("ssh", ssh_result)
    with pytest.raises(AapDemoError, match="Could not restart MicroShift") as exc:
        bootstrap._configure_nipio(app_ctx, tmp_path / "id_ecdsa", sleep=lambda _: None)
    assert hint in (exc.value.hint or "")
    assert len(app_ctx.runner.calls) == 2


@pytest.mark.parametrize(
    ("system", "expected", "absent"),
    [
        ("Linux", ("setcap", "CAP_NET_BIND_SERVICE", "sudo"), ("CRC_VERSION=4.21",)),
        ("Darwin", ("admin helper",), ("setcap", "sudo", "CRC_VERSION=4.21")),
        ("Windows", ("aap-demo create",), ("setcap", "sudo", "CRC_VERSION=4.21")),
    ],
)
def test_create_stops_when_crc_setup_fails(
    app_ctx, tmp_path, monkeypatch, system, expected, absent
) -> None:
    """A failed setup must not continue, and the hint must match the host."""
    monkeypatch.setattr(bootstrap.platform, "system", lambda: system)
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    runner._rules.insert(
        0,
        (
            ("crc", "setup"),
            CompletedCommand(
                argv=("crc", "setup"),
                returncode=1,
                stderr="setup failed\n",
            ),
        ),
    )

    try:
        bootstrap.create(
            app_ctx,
            sleep=lambda _s: None,
            host=(8, 32768),
            which=lambda name: "/bin/" + name,
        )
    except AapDemoError as exc:
        assert "crc setup failed" in exc.message
        hint = exc.hint or ""
        for phrase in expected:
            assert phrase in hint
        for phrase in absent:
            assert phrase not in hint
    else:
        raise AssertionError("failed crc setup must stop create")

    assert not runner.called("crc start")
    assert not any("setcap" in command for command in runner.commands)


def test_a_failed_setup_names_the_bundle_in_its_hint(app_ctx, tmp_path, monkeypatch) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    runner._rules.insert(0, (("crc", "setup"), CompletedCommand(argv=("crc",), returncode=1)))
    app_ctx.config.set("crc.ocp_version", "5")
    bundle = tmp_path / "crc_microshift_vfkit_5.0.0_arm64.crcbundle"
    monkeypatch.setattr(bootstrap.bundle_fetch, "ensure_bundle", lambda ctx, version: bundle)

    with pytest.raises(AapDemoError) as excinfo:
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
        )
    assert (
        f"Run `{bootstrap._shell_command(['crc', 'setup', '-b', str(bundle)])}` in a terminal"
        in (excinfo.value.hint or "")
    )


@pytest.mark.parametrize(
    ("path", "windows", "posix"),
    [
        (r"C:\Users\a\x.crcbundle", r"C:\Users\a\x.crcbundle", r"'C:\Users\a\x.crcbundle'"),
        (r"C:\Users\A B\x.crcbundle", r'"C:\Users\A B\x.crcbundle"', r"'C:\Users\A B\x.crcbundle'"),
        (r"C:\R&D\x.crcbundle", r'"C:\R&D\x.crcbundle"', r"'C:\R&D\x.crcbundle'"),
        ("/Users/a/x.crcbundle", "/Users/a/x.crcbundle", "/Users/a/x.crcbundle"),
    ],
)
def test_the_setup_hint_quotes_paths_for_the_hosts_shell(path, windows, posix) -> None:
    argv = ["crc", "setup", "-b", path]
    assert bootstrap._shell_command(argv, windows=True) == f"crc setup -b {windows}"
    assert bootstrap._shell_command(argv, windows=False) == f"crc setup -b {posix}"


def test_create_keeps_an_older_bundle_when_config_lowers_the_floor(app_ctx, tmp_path) -> None:
    runner = _prepare(
        app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}', microshift="4.21.0"
    )
    app_ctx.env.pop("CRC_VERSION", None)
    app_ctx.config.set("crc.version", "4.21")

    bootstrap.create(
        app_ctx,
        sleep=lambda _s: None,
        host=(8, 32768),
        which=lambda name: "/bin/" + name,
    )

    assert "Installing CRC" not in app_ctx.console.stdout
    assert runner.called("crc setup")


def test_metrics_server_verifies_download_before_apply(app_ctx, monkeypatch):
    data = b"kind: Deployment"
    responses = iter([None, data])

    def download(url, timeout):
        assert url == bootstrap.METRICS_SERVER_URL
        result = next(responses)
        if result is None:
            raise OSError("interrupted")
        return io.BytesIO(result)

    monkeypatch.setattr(bootstrap.urllib.request, "urlopen", download)
    monkeypatch.setattr(bootstrap, "METRICS_SERVER_SHA256", hashlib.sha256(data).hexdigest())
    runner = FakeRunner().fail("kubectl get").ok("kubectl apply -f -").ok("kubectl patch")
    app_ctx.runner = runner
    slept = []
    bootstrap._install_metrics(app_ctx, sleep=slept.append)
    assert runner.calls[1].input == data.decode()
    assert slept == [bootstrap.METRICS_APPLY_RETRY_SECONDS]


def test_metrics_server_rejects_changed_content_and_skips_existing(app_ctx, monkeypatch):
    monkeypatch.setattr(bootstrap.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b"bad"))
    app_ctx.runner = FakeRunner().fail("kubectl get")
    with pytest.raises(AapDemoError, match="checksum mismatch"):
        bootstrap._install_metrics(app_ctx)
    assert not app_ctx.runner.called("kubectl apply")
    app_ctx.runner = FakeRunner().ok("kubectl get")
    bootstrap._install_metrics(app_ctx)
    assert len(app_ctx.runner.calls) == 1


def test_metrics_server_survives_a_brief_network_problem(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(bootstrap, "_metrics_manifest", lambda sleep: "verified")
    results = iter([1, 0])
    runner = FakeRunner().fail("kubectl get deployment metrics-server")
    runner.register(
        ["kubectl", "apply", "-f"],
        lambda argv, **_: CompletedCommand(argv=tuple(argv), returncode=next(results)),
    )
    runner.ok("kubectl patch")
    app_ctx.runner = runner
    slept = []
    bootstrap._install_metrics(app_ctx, sleep=slept.append)
    assert slept == [bootstrap.METRICS_APPLY_RETRY_SECONDS]


def test_metrics_server_still_fails_when_the_network_stays_down(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(bootstrap, "_metrics_manifest", lambda sleep: "verified")
    runner = FakeRunner().fail("kubectl get deployment metrics-server")
    runner.fail(["kubectl", "apply", "-f"], stderr="lookup github.com: no such host")
    app_ctx.runner = runner
    with pytest.raises(AapDemoError, match="no such host"):
        bootstrap._install_metrics(app_ctx, sleep=lambda _s: None)


def test_crio_pull_secret_rejects_a_file_without_registry_redhat_io(app_ctx, tmp_path) -> None:
    secret = tmp_path / "auth.json"
    secret.write_text('{"auths":{"quay.io":{"auth":"dGVzdA=="}}}\n', encoding="utf-8")
    key = tmp_path / "id_ecdsa"
    runner = FakeRunner()
    runner.fail("ssh")
    app_ctx.runner = runner

    with pytest.raises(AapDemoError, match="no registry.redhat.io credential"):
        bootstrap.ensure_crio_pull_secret(app_ctx, key, secret)
    assert all(call.input is None for call in runner.calls)


@pytest.mark.parametrize(
    ("auths", "configured"),
    [
        ({"registry.redhat.io": {"auth": "dGVzdA=="}}, True),
        ({"registry.redhat.io": {"identitytoken": "t"}}, True),
        ({"quay.io": {"auth": "dGVzdA=="}}, False),
        ({"registry.redhat.io": {}}, False),
        ({}, False),
    ],
)
def test_node_probe_needs_a_registry_redhat_io_credential(tmp_path, auths, configured) -> None:
    node_file = tmp_path / "openshift-pull-secret"
    node_file.write_text(json.dumps({"auths": auths}), encoding="utf-8")
    probe = subprocess.run(
        [sys.executable, "-c", bootstrap._REGISTRY_PROBE, str(node_file)], check=False, timeout=30
    )
    assert (probe.returncode == 0) is configured
    assert bootstrap._has_required_registry(auths) is configured


@pytest.mark.skipif(sys.platform == "win32", reason="the probe runs on the Linux CRC node")
def test_node_probe_runs_through_the_remote_shell(app_ctx, tmp_path) -> None:
    """The probe survives bash -c quoting, as CRI-O's file is checked over ssh."""
    node_file = tmp_path / "openshift-pull-secret"
    node_file.write_text('{"auths":{"quay.io":{"auth":"dGVzdA=="}}}', encoding="utf-8")
    seen = []

    def ssh(argv):
        # The last token is the quoted remote command line, ``sudo bash -c '...'``.
        remote = argv[-1].removeprefix("sudo ")
        script = remote.replace(bootstrap.CRIO_PULL_SECRET, str(node_file))
        seen.append(script)
        done = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, check=False, timeout=30
        )
        return CompletedCommand(argv=tuple(argv), returncode=done.returncode, stdout=done.stdout)

    runner = FakeRunner()
    runner.register("ssh", ssh)
    app_ctx.runner = runner

    assert bootstrap._crio_pull_secret_configured(app_ctx, tmp_path / "key") is False
    node_file.write_text('{"auths":{"registry.redhat.io":{"auth":"dGVzdA=="}}}', encoding="utf-8")
    assert bootstrap._crio_pull_secret_configured(app_ctx, tmp_path / "key") is True
    assert seen


# --- --ocp-version (ADR-041) -----------------------------------------------


def test_create_ocp_5_starts_the_verified_bundle(app_ctx, tmp_path, monkeypatch) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.config.set("crc.ocp_version", "5")
    bundle = tmp_path / "crc_microshift_vfkit_5.0.0_arm64.crcbundle"
    fetched: list = []
    monkeypatch.setattr(
        bootstrap.bundle_fetch,
        "ensure_bundle",
        lambda ctx, version: fetched.append(version) or bundle,
    )

    bootstrap.create(
        app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
    )

    assert fetched == ["5.0.0"]
    # setup gets the same file, so CRC does not download the bundle it ships.
    assert f"crc setup -b {bundle}" in runner.commands
    start = next(c for c in runner.commands if c.startswith("crc start -p"))
    assert start.endswith(f"-b {bundle}")
    assert "MicroShift: 5.0.0" in app_ctx.console.stdout
    assert "checked this bundle against Red Hat's signed checksum" in app_ctx.console.stdout


def test_an_unreachable_mirror_is_a_retry_message(app_ctx, tmp_path, monkeypatch) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.config.set("crc.ocp_version", "4.21")

    def offline(**_kwargs):
        raise urllib.error.URLError("no route to host")

    monkeypatch.setattr(bootstrap.bundle_mirror, "host_versions", offline)
    with pytest.raises(AapDemoError, match="Could not read the MicroShift versions") as excinfo:
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
        )
    assert "no route to host" in excinfo.value.hint
    assert not any(c.startswith(("crc start", "crc config set")) for c in runner.commands)


# --- waiting for the node before scheduling anything ---------------------------

_TAINTED = json.dumps(
    {
        "items": [
            {
                "metadata": {"name": "api.crc.testing"},
                "spec": {
                    "taints": [{"key": "node.kubernetes.io/not-ready", "effect": "NoSchedule"}]
                },
                "status": {"conditions": [{"type": "Ready", "status": "False"}]},
            }
        ]
    }
)
_READY = '{"items":[{"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}'


def _nodes(*bodies: str):
    """``kubectl --kubeconfig ... get nodes`` answers in order, then the last one."""
    seen = {"n": 0}

    def answer(argv):
        body = bodies[min(seen["n"], len(bodies) - 1)]
        seen["n"] += 1
        return CompletedCommand(argv=tuple(argv), returncode=0, stdout=body)

    return answer


def test_create_waits_for_the_node_before_nfs(app_ctx, tmp_path) -> None:
    # On a fresh VM the API answered ~10 minutes before the node took pods,
    # and NFS's 240s wait failed (2026-12-08).
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    runner._rules.insert(0, (("kubectl", "--kubeconfig"), _nodes(_TAINTED, _TAINTED, _READY)))
    slept: list = []

    bootstrap.create(
        app_ctx, sleep=slept.append, host=(8, 32768), which=lambda name: "/bin/" + name
    )

    assert slept.count(bootstrap.NODE_READY_PAUSE_SECONDS) == 2
    out = app_ctx.console.stdout
    assert "api.crc.testing is not Ready" in out
    assert "Node is ready for pods" in out
    commands = runner.commands
    first_ready = [i for i, c in enumerate(commands) if c.startswith("kubectl --kubeconfig")][2]
    nfs = next(i for i, c in enumerate(commands) if "deployment/nfs-server" in c)
    assert first_ready < nfs


def test_create_stops_when_the_node_never_takes_pods(app_ctx, tmp_path, monkeypatch) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    runner._rules.insert(0, (("kubectl", "--kubeconfig"), _nodes(_TAINTED)))
    monkeypatch.setattr(bootstrap, "NODE_READY_ATTEMPTS", 3)

    with pytest.raises(AapDemoError, match="not ready for pods after 0 minutes") as excinfo:
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
        )
    assert "api.crc.testing is not Ready" in excinfo.value.message
    assert "kubectl describe nodes" in excinfo.value.hint
    assert not any("metrics-server" in c or "nfs-server" in c for c in runner.commands)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('{"items": []}', "no node has registered yet"),
        ("not json", "the API did not list the nodes"),
        (_TAINTED, "api.crc.testing is not Ready"),
        (
            json.dumps(
                {
                    "items": [
                        {
                            "metadata": {"name": "n1"},
                            "spec": {"taints": [{"key": "k", "effect": "NoSchedule"}]},
                            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
                        }
                    ]
                }
            ),
            "n1 has the taint k",
        ),
        (
            json.dumps(
                {
                    "items": [
                        {
                            "spec": {"taints": [{"key": "k", "effect": "PreferNoSchedule"}]},
                            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
                        }
                    ]
                }
            ),
            None,
        ),
        (
            json.dumps(
                {
                    "items": [
                        {
                            "metadata": {"name": "n1"},
                            "spec": {"unschedulable": True},
                            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
                        }
                    ]
                }
            ),
            "n1 is cordoned",
        ),
        (_READY, None),
    ],
    ids=["none", "garbage", "not-ready", "no-schedule", "prefer-no-schedule", "cordoned", "ready"],
)
def test_node_blocker(tmp_path, body, expected) -> None:
    from aap_demo.infra import crc as infra_crc

    runner = FakeRunner().ok("kubectl", stdout=body)
    assert infra_crc.node_blocker(runner, tmp_path / "kubeconfig") == expected


def test_node_blocker_when_the_api_does_not_answer(tmp_path) -> None:
    from aap_demo.infra import crc as infra_crc

    runner = FakeRunner().fail("kubectl", stderr="connection refused")
    assert infra_crc.node_blocker(runner, tmp_path / "kubeconfig") == (
        "the API did not list the nodes"
    )


def test_create_default_downloads_nothing(app_ctx, tmp_path, monkeypatch) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')

    def no_download(ctx, version):
        raise AssertionError("the default version must not be downloaded")

    monkeypatch.setattr(bootstrap.bundle_fetch, "ensure_bundle", no_download)
    bootstrap.create(
        app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
    )
    start = next(c for c in runner.commands if c.startswith("crc start -p"))
    assert " -b " not in start
    assert "crc setup" in runner.commands
    assert not any(c.startswith("crc setup -b") for c in runner.commands)


def test_create_refuses_an_existing_vm_of_another_version(app_ctx, tmp_path) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Stopped"}')
    config = tmp_path / "home" / ".crc" / "machines" / "crc" / "config.json"
    config.write_text('{"Driver": {"BundleName": "crc_microshift_vfkit_4.22.13_arm64.crcbundle"}}')
    app_ctx.config.set("crc.ocp_version", "5")

    with pytest.raises(AapDemoError, match="runs MicroShift 4.22.13, not 5"):
        bootstrap.create(
            app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
        )
    assert not any(
        c.startswith(("crc start", "crc config set", "crc delete")) for c in runner.commands
    )


def test_create_with_the_old_crc_version_warns_and_keeps_the_old_path(
    app_ctx, tmp_path, monkeypatch
) -> None:
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    app_ctx.env["CRC_VERSION"] = "4.22"
    monkeypatch.setattr(
        bootstrap.bundle_fetch,
        "ensure_bundle",
        lambda ctx, version: (_ for _ in ()).throw(AssertionError("no download")),
    )
    bootstrap.create(
        app_ctx, sleep=lambda _s: None, host=(8, 32768), which=lambda name: "/bin/" + name
    )
    assert "CRC_VERSION is deprecated" in app_ctx.console.stdout + app_ctx.console.stderr
    assert not any(" -b " in c for c in runner.commands)


class _GrowConsole:
    def __init__(self) -> None:
        self.lines: list = []

    def checkpoint(self, text: str) -> None:
        self.lines.append(("ok", text))

    def warn(self, text: str) -> None:
        self.lines.append(("warn", text))


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ("grown\n", [("ok", "CRC root filesystem extended to 40G")]),
        ("unchanged\n", []),
        ("small 19\n", ["warn"]),
    ],
)
def test_grow_root_warns_when_the_volume_group_is_too_small(
    monkeypatch, tmp_path, stdout, expected
) -> None:
    monkeypatch.setattr(
        bootstrap.ssh_mod,
        "exec_remote",
        lambda *args, **kwargs: CompletedCommand(argv=("ssh",), returncode=0, stdout=stdout),
    )
    console = _GrowConsole()
    ctx = type("Ctx", (), {"console": console, "runner": None})()

    bootstrap._grow_root(ctx, tmp_path / "key")

    if expected == ["warn"]:
        assert len(console.lines) == 1 and console.lines[0][0] == "warn"
        assert "stays at 19G" in console.lines[0][1]
    else:
        assert console.lines == expected


@pytest.mark.parametrize(("returncode", "stdout"), [(5, ""), (0, "unknown\n")])
def test_grow_root_warns_when_the_resize_fails(monkeypatch, tmp_path, returncode, stdout) -> None:
    """A failed resize, or a root size the probe couldn't read, both warn."""
    monkeypatch.setattr(
        bootstrap.ssh_mod,
        "exec_remote",
        lambda *args, **kwargs: CompletedCommand(
            argv=("ssh",), returncode=returncode, stdout=stdout
        ),
    )
    console = _GrowConsole()
    ctx = type("Ctx", (), {"console": console, "runner": None})()

    bootstrap._grow_root(ctx, tmp_path / "key")

    assert [kind for kind, _text in console.lines] == ["warn"]
    assert "Could not grow the CRC root filesystem" in console.lines[0][1]


def test_create_checks_health_after_ingress_trust(app_ctx, tmp_path, monkeypatch) -> None:
    from aap_demo.cluster import ingress_ca
    from aap_demo.infra import crc

    _prepare(app_ctx, tmp_path, first_status='{"crcStatus":"Unknown"}')
    app_ctx.config.set("trust.install_ca", True)
    events = []
    monkeypatch.setattr(ingress_ca, "install", lambda ctx, **_kw: events.append("trust") or True)

    def stable(*args, **kwargs):
        events.append("health")
        return len([event for event in events if event == "health"]) == 1

    monkeypatch.setattr(crc, "wait_until_stable", stable)
    with pytest.raises(AapDemoError):
        bootstrap.create(app_ctx, sleep=lambda _: None, host=(8, 32768), which=lambda _: "/bin/crc")
    assert events == ["health", "trust", "health"]
    assert "Next:" not in app_ctx.console.stdout


def test_recovery_restart_timeout_fails_without_another_restart(
    app_ctx, monkeypatch, tmp_path
) -> None:
    from aap_demo.infra import crc

    monkeypatch.setattr(crc, "wait_until_stable", lambda *args, **kwargs: False)
    runner = FakeRunner().register("crc start", AapDemoError("timed out"))
    app_ctx.runner = runner
    with pytest.raises(AapDemoError) as excinfo:
        bootstrap._ensure_stable(app_ctx, tmp_path / "secret", sleep=lambda _: None)
    assert len(runner.calls) == 1
    assert runner.calls[0].timeout is not None
    assert "github.com/crc-org/crc/issues" in excinfo.value.hint


def test_recovery_restart_is_attempted_only_once(app_ctx, monkeypatch, tmp_path) -> None:
    from aap_demo.infra import crc

    samples = iter([False, True])
    monkeypatch.setattr(crc, "wait_until_stable", lambda *args, **kwargs: next(samples))
    runner = FakeRunner().ok("crc start")
    app_ctx.runner = runner
    bootstrap._ensure_stable(app_ctx, tmp_path / "secret", sleep=lambda _: None)
    assert len(runner.calls) == 1


def test_recovery_restart_reports_failure_details(app_ctx, monkeypatch, tmp_path):
    from aap_demo.infra import crc

    monkeypatch.setattr(crc, "wait_until_stable", lambda *args, **kwargs: False)
    app_ctx.runner = FakeRunner().fail("crc start", returncode=7, stderr="hypervisor unavailable")
    with pytest.raises(AapDemoError) as caught:
        bootstrap._ensure_stable(app_ctx, tmp_path / "secret", sleep=lambda _: None)
    assert "exit 7" in caught.value.message
    assert "hypervisor unavailable" in (caught.value.hint or "")


@pytest.mark.parametrize("step", ["dns", "trust"])
def test_create_bounds_setup_timeouts_with_diagnostics(app_ctx, tmp_path, monkeypatch, step):
    from aap_demo.cluster import ingress_ca

    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus":"Unknown"}')
    if step == "trust":
        app_ctx.config.set("trust.install_ca", True)

    def stalled(ctx, **kwargs):
        ctx.runner.run(["kubectl", "get", "stalled"])

    if step == "dns":
        monkeypatch.setattr(bootstrap.coredns, "configure", stalled)
    else:
        monkeypatch.setattr(ingress_ca, "install", stalled)
    runner._rules.insert(0, (("kubectl", "get", "stalled"), AapDemoError("command timed out")))
    with pytest.raises(AapDemoError) as caught:
        bootstrap.create(app_ctx, sleep=lambda _: None, host=(8, 32768), which=lambda _: "/bin/crc")
    call = next(c for c in runner.calls if c.argv[:3] == ("kubectl", "get", "stalled"))
    assert call.timeout is not None
    assert "github.com/crc-org/crc/issues" in (caught.value.hint or "")
    assert "Next:" not in app_ctx.console.stdout


@pytest.mark.parametrize("timeout", [True, False])
def test_optional_steps_stay_failed_when_create_advances(app_ctx, tmp_path, monkeypatch, timeout):
    runner = _prepare(app_ctx, tmp_path, first_status='{"crcStatus": "Unknown"}')
    states = {}
    monkeypatch.setattr(
        app_ctx.console, "finish_checklist", lambda: states.update(app_ctx.console.task_states())
    )

    def optional(argv):
        if argv[0] == "podman" or "sysctl" in " ".join(argv):
            if timeout:
                raise AapDemoError("command timed out")
            return CompletedCommand(tuple(argv), 1, stderr="unavailable")
        return _ssh(argv)

    runner._rules[:0] = [(("podman",), optional), (("ssh",), optional)]
    bootstrap.create(app_ctx, sleep=lambda _: None, host=(8, 32768), which=lambda name: name)
    assert states["Registering the podman remote connection"] == "failed"
    assert states["Setting inotify limits"] == "failed"
    assert states["Installing metrics-server"] == "done"
    assert "Next:" in app_ctx.console.stdout


def test_microshift_volume_floor_is_checked_before_crc(app_ctx):
    from aap_demo.core import config
    from aap_demo.core.errors import ConfigError

    for size in (10, 14):
        with pytest.raises(ConfigError, match="pv_size_gb"):
            config.resolve(env={"CRC_PV_SIZE": str(size)})
    assert config.resolve(env={"CRC_PV_SIZE": "15"}).get("crc.pv_size_gb") == 15
    assert not app_ctx.runner.calls


# -- CRC directory warning (issue #287) -------------------------------------


def _size_file(path: Path, size: int) -> Path:
    """Keep fixtures small even on filesystems without sparse files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    assert size <= 65536
    path.write_bytes(bytes(size))
    return path


def _crc_disk_home(tmp_path: Path, version: str = "4.22.13") -> Path:
    """A ``~/.crc`` whose only bundle is the one the VM was built from."""
    _size_file(
        tmp_path / ".crc" / "cache" / f"crc_microshift_vfkit_{version}_arm64.crcbundle",
        2048,
    )
    machine = tmp_path / ".crc" / "machines" / "crc"
    machine.mkdir(parents=True, exist_ok=True)
    (machine / "config.json").write_text(
        json.dumps({"Driver": {"BundleName": f"crc_microshift_vfkit_{version}_arm64.crcbundle"}})
    )
    return tmp_path


def test_warn_crc_disk_names_unused_bundles_and_the_command_that_frees_them(
    app_ctx, tmp_path, monkeypatch
) -> None:
    home = _crc_disk_home(tmp_path)
    _size_file(home / ".crc" / "cache" / "crc_microshift_vfkit_4.21.0_arm64.crcbundle", 3072)
    app_ctx.runner.ok("crc version", stdout="CRC version: 2.64.0\nMicroShift version: 4.22.13\n")
    monkeypatch.setattr(bootstrap.crc_disk, "free_disk_bytes", lambda _path: 500 * 1024**3)

    bootstrap._warn_crc_disk(app_ctx, home, None)

    warnings = "\n".join(app_ctx.console.stderr_lines)
    printed = "\n".join(app_ctx.console.stdout_lines)
    assert "Unused bundle" in warnings
    assert "crc_microshift_vfkit_4.21.0_arm64.crcbundle" in warnings
    assert "rm ~/.crc/cache/crc_microshift_vfkit_4.21.0_arm64.crcbundle" in printed
    assert "aap-demo only reports" in printed
    # The bundle the VM runs is never named, and nothing is deleted.
    assert "4.22.13_arm64.crcbundle" not in warnings
    assert "4.22.13_arm64.crcbundle" not in printed
    assert (home / ".crc" / "cache" / "crc_microshift_vfkit_4.22.13_arm64.crcbundle").exists()


def test_warn_crc_disk_is_quiet_for_a_healthy_directory(app_ctx, tmp_path, monkeypatch) -> None:
    home = _crc_disk_home(tmp_path)
    app_ctx.runner.ok("crc version", stdout="CRC version: 2.64.0\nMicroShift version: 4.22.13\n")
    monkeypatch.setattr(bootstrap.crc_disk, "free_disk_bytes", lambda _path: 500 * 1024**3)

    bootstrap._warn_crc_disk(app_ctx, home, None)

    assert app_ctx.console.stderr_lines == []
    assert app_ctx.console.stdout_lines == []


def test_warn_crc_disk_warns_over_the_size_limit(app_ctx, tmp_path, monkeypatch) -> None:
    home = _crc_disk_home(tmp_path)
    _size_file(home / ".crc" / "machines" / "crc" / "disk.img", 61440)
    monkeypatch.setattr(bootstrap.crc_disk, "dir_limit_bytes", lambda _env: 51200)
    app_ctx.runner.ok("crc version", stdout="CRC version: 2.64.0\nMicroShift version: 4.22.13\n")
    monkeypatch.setattr(bootstrap.crc_disk, "free_disk_bytes", lambda _path: 500 * 1024**3)

    bootstrap._warn_crc_disk(app_ctx, home, None)

    warnings = "\n".join(app_ctx.console.stderr_lines)
    printed = "\n".join(app_ctx.console.stdout_lines)
    assert "over the 51200 B limit (CRC_DIR_SIZE_LIMIT_GB)" in warnings
    config = home / ".crc" / "machines" / "crc" / "config.json"
    assert f"2048 B cache, 0 B logs, {61440 + config.stat().st_size} B machines" in printed


def test_warn_crc_disk_warns_when_free_space_is_low(app_ctx, tmp_path, monkeypatch) -> None:
    home = _crc_disk_home(tmp_path)
    app_ctx.runner.ok("crc version", stdout="CRC version: 2.64.0\nMicroShift version: 4.22.13\n")
    monkeypatch.setattr(bootstrap.crc_disk, "free_disk_bytes", lambda _path: 4 * 1024**3)

    bootstrap._warn_crc_disk(app_ctx, home, None)

    warnings = "\n".join(app_ctx.console.stderr_lines)
    assert "Only 4.0 GiB free" in warnings
    assert "CRC_MIN_FREE_DISK_GB" in warnings
    assert "over the" not in warnings
    assert "Unused bundle" not in warnings


def test_warn_crc_disk_is_silent_without_a_crc_directory(app_ctx, tmp_path) -> None:
    bootstrap._warn_crc_disk(app_ctx, tmp_path, None)

    assert app_ctx.console.stderr_lines == []
    assert app_ctx.console.stdout_lines == []
    assert not app_ctx.runner.calls
