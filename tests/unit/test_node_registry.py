"""The CRC VM must resolve and trust the AAP registry route to pull job EE images (ADR-049)."""

from __future__ import annotations

import pytest

from aap_demo.cluster import node_registry as nr
from aap_demo.exec.runner import FakeRunner

HOST = "aap-aap-operator.apps.127.0.0.1.nip.io"
CA = "-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n"


@pytest.fixture
def ssh_key(app_ctx, tmp_path):
    machines = tmp_path / ".crc" / "machines" / "crc"
    machines.mkdir(parents=True)
    (machines / "id_ecdsa").write_text("key")
    app_ctx.env = {"HOME": str(tmp_path)}
    return machines / "id_ecdsa"


@pytest.fixture
def no_ca(monkeypatch):
    monkeypatch.setattr(nr.ingress_ca, "fetch_cluster_ca", lambda ctx: None)


@pytest.fixture
def with_ca(monkeypatch):
    monkeypatch.setattr(nr.ingress_ca, "fetch_cluster_ca", lambda ctx: CA)


def _runner(*, ip: str = "10.43.40.87", verdict: str = "CHANGED") -> FakeRunner:
    runner = FakeRunner()
    runner.ok(["kubectl", "get", "svc"], stdout=ip)
    runner.ok(["ssh"], stdout=verdict)
    return runner


def test_route_host_follows_the_namespace() -> None:
    assert nr.route_host("aap-operator") == HOST
    assert nr.route_host("demo") == "aap-demo.apps.127.0.0.1.nip.io"


def test_script_pins_the_host_and_installs_the_ca() -> None:
    script = nr.render_script(HOST, "10.43.40.87", CA)
    assert f"host={HOST}" in script
    assert "ip=10.43.40.87" in script
    assert "/etc/containers/certs.d" in script
    assert CA.strip() in script
    # TLS verification stays on: nothing may relax registries.conf.
    assert "insecure" not in script
    assert "registries.conf" not in script


def test_script_without_a_ca_only_pins_the_host() -> None:
    script = nr.render_script(HOST, "10.43.40.87", None)
    assert "certs.d" not in script
    assert "/etc/hosts" in script


def test_configure_runs_one_ssh_command_and_reports_a_change(app_ctx, ssh_key, with_ca) -> None:
    runner = _runner()
    app_ctx.runner = runner

    assert nr.configure(app_ctx) is True

    ssh_calls = [c for c in runner.commands if c.startswith("ssh")]
    assert len(ssh_calls) == 1
    assert "10.43.40.87" in ssh_calls[0]
    assert HOST in ssh_calls[0]
    assert f"VM can pull images from {HOST}" in app_ctx.console.stdout


def test_configure_is_quiet_when_the_vm_is_already_configured(app_ctx, ssh_key, with_ca) -> None:
    app_ctx.runner = _runner(verdict="UNCHANGED")
    assert nr.configure(app_ctx) is True
    assert "can pull images" not in app_ctx.console.stdout


def test_configure_without_an_ssh_key_does_nothing(app_ctx, tmp_path) -> None:
    app_ctx.env = {"HOME": str(tmp_path)}
    runner = FakeRunner()
    app_ctx.runner = runner
    assert nr.configure(app_ctx) is False
    assert runner.calls == []


def test_configure_warns_when_the_router_does_not_exist_yet(app_ctx, ssh_key, with_ca) -> None:
    app_ctx.runner = _runner(ip="")
    assert nr.configure(app_ctx) is False
    assert "Ingress router not found" in app_ctx.console.stderr
    assert not [c for c in app_ctx.runner.commands if c.startswith("ssh")]


def test_configure_still_pins_the_host_when_the_ca_is_missing(app_ctx, ssh_key, no_ca) -> None:
    runner = _runner()
    app_ctx.runner = runner
    assert nr.configure(app_ctx) is False
    assert "Ingress CA not found" in app_ctx.console.stderr
    ssh_call = next(c for c in runner.commands if c.startswith("ssh"))
    assert "certs.d" not in ssh_call


def test_configure_warns_instead_of_failing_when_ssh_fails(app_ctx, ssh_key, with_ca) -> None:
    runner = FakeRunner()
    runner.ok(["kubectl", "get", "svc"], stdout="10.43.40.87")
    runner.fail(["ssh"])
    app_ctx.runner = runner
    assert nr.configure(app_ctx) is False
    assert "Could not configure the VM" in app_ctx.console.stderr


def test_configure_rejects_an_unexpected_reply(app_ctx, ssh_key, with_ca) -> None:
    app_ctx.runner = _runner(verdict="???")
    assert nr.configure(app_ctx) is False
    assert "Unexpected response" in app_ctx.console.stderr


def test_check_reports_a_missing_pin(app_ctx, ssh_key) -> None:
    runner = FakeRunner()
    runner.ok(["kubectl", "get", "svc"], stdout="10.43.40.87")
    runner.fail(["ssh"])
    app_ctx.runner = runner
    assert nr.check(app_ctx) is False


def test_check_without_an_ssh_key_is_unknown(app_ctx, tmp_path) -> None:
    app_ctx.env = {"HOME": str(tmp_path)}
    app_ctx.runner = FakeRunner()
    assert nr.check(app_ctx) is None
