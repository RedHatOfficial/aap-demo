"""``aap-demo doctor`` — host prerequisites in one read-only pass (#513)."""

from __future__ import annotations

import argparse
import json
from typing import Dict

import pytest

from aap_demo.cli import ops
from aap_demo.exec import oc as oc_mod

PRESENT = {
    "kubectl": "/usr/local/bin/kubectl",
    "crc": "/usr/local/bin/crc",
    "podman": "/usr/bin/podman",
}


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, app_ctx, tmp_path) -> Dict[str, str]:
    """Control which tools exist; no real PATH lookups, no oc resolution."""
    app_ctx.env["HOME"] = str(tmp_path)
    found: Dict[str, str] = {}
    monkeypatch.setattr("shutil.which", lambda name: found.get(name))
    monkeypatch.setattr(oc_mod, "resolve_oc", lambda env: None)
    monkeypatch.setattr(oc_mod, "bundled_oc", lambda env: None)
    return found


def test_doctor_lists_every_missing_prerequisite_at_once(app_ctx, host) -> None:
    assert ops.doctor(app_ctx, argparse.Namespace()) == 1

    out = app_ctx.console.stdout
    assert "kubectl or oc: missing" in out
    assert "crc: missing" in out
    assert "podman: missing" in out
    assert "console.redhat.com/openshift/create/local" in out
    assert "podman.io" in out
    assert "kubernetes.io/docs/tasks/tools" in out


def test_doctor_exits_zero_when_everything_is_present(app_ctx, host, fake_runner) -> None:
    host.update(PRESENT)
    fake_runner.ok(f"{PRESENT['kubectl']} version --client", "Client Version: v1.35.12")
    fake_runner.ok("/usr/local/bin/crc version", "crc version 2.64.0")
    fake_runner.ok("/usr/bin/podman --version", "podman version 4.9.4")

    assert ops.doctor(app_ctx, argparse.Namespace()) == 0

    out = app_ctx.console.stdout
    assert "kubectl or oc: present (Client Version: v1.35.12)" in out
    assert "crc: present (crc version 2.64.0)" in out
    assert "podman: present (podman version 4.9.4)" in out


def test_doctor_notes_the_bundled_oc_handoff(app_ctx, host, fake_runner, monkeypatch) -> None:
    host.update(PRESENT)
    bundled = "/home/tester/.crc/bin/oc/oc"
    monkeypatch.setattr(oc_mod, "resolve_oc", lambda env: bundled)
    monkeypatch.setattr(oc_mod, "bundled_oc", lambda env: bundled)
    fake_runner.ok(f"{PRESENT['kubectl']} version --client", "Client Version: v1.35.12")
    fake_runner.ok("/usr/local/bin/crc version", "crc version 2.64.0")
    fake_runner.ok("/usr/bin/podman --version", "podman version 4.9.4")

    assert ops.doctor(app_ctx, argparse.Namespace()) == 0
    assert "oc PATH hand-off (crc oc-env): present" in app_ctx.console.stdout
    assert "eval $(crc oc-env)' is not required" in app_ctx.console.stdout


@pytest.mark.parametrize("client", ["/opt/bin/oc", "/home/tester/.crc/bin/oc/oc"])
def test_doctor_uses_resolved_oc_without_kubectl(app_ctx, host, fake_runner, monkeypatch, client):
    host.update(crc=PRESENT["crc"], podman=PRESENT["podman"])
    monkeypatch.setattr(oc_mod, "resolve_oc", lambda env: client)
    fake_runner.ok([client, "version", "--client"], "oc version")
    fake_runner.ok("/usr/local/bin/crc version")
    fake_runner.ok("/usr/bin/podman --version")
    assert ops.doctor(app_ctx, argparse.Namespace()) == 0
    assert "kubectl or oc: present (oc version)" in app_ctx.console.stdout


def test_doctor_tolerates_a_failing_version_call(app_ctx, host, fake_runner) -> None:
    host.update(PRESENT)
    fake_runner.fail(f"{PRESENT['kubectl']} version --client")
    fake_runner.ok("/usr/local/bin/crc version", "crc version 2.64.0")
    fake_runner.ok("/usr/bin/podman --version", "podman version 4.9.4")

    assert ops.doctor(app_ctx, argparse.Namespace()) == 0

    assert "kubectl or oc: present (/usr/local/bin/kubectl)" in app_ctx.console.stdout


def test_doctor_json_reports_ok_and_every_check(app_ctx, host) -> None:
    app_ctx.output = "json"

    assert ops.doctor(app_ctx, argparse.Namespace()) == 1

    data = json.loads(app_ctx.console.stdout_lines[0])
    assert data["ok"] is False
    assert [check["name"] for check in data["checks"]] == [
        "kubectl or oc",
        "crc",
        "podman",
        "oc PATH hand-off (crc oc-env)",
    ]
    assert data["checks"][0]["blocking"] is True
    assert data["checks"][3]["blocking"] is False


# -- opt-in installer (#514) -------------------------------------------------


def test_doctor_without_the_flag_never_installs(app_ctx, host, monkeypatch) -> None:
    calls: list = []

    def refuse(ctx, **kwargs):
        calls.append("called")
        raise AssertionError("install must never run without --install-tools")

    monkeypatch.setattr(ops.toolchain, "install_clients", refuse)
    monkeypatch.setattr(ops.toolchain, "install_crc", refuse)
    monkeypatch.setattr(ops.toolchain, "install_podman", refuse)

    assert ops.doctor(app_ctx, argparse.Namespace()) == 1
    assert calls == []


def test_doctor_install_tools_provisions_missing_tools_then_rechecks(
    app_ctx, host, fake_runner, monkeypatch
) -> None:
    calls: list = []
    provisioned = {
        "kubectl or oc": PRESENT["kubectl"],
        "crc": PRESENT["crc"],
        "podman": PRESENT["podman"],
    }

    def installer(name, path):
        def run(ctx, **kwargs):
            calls.append(name)
            host["kubectl" if name == "kubectl or oc" else name] = path
            from aap_demo.infra.toolchain import InstallOutcome

            return [InstallOutcome(name, "installed")]

        return run

    monkeypatch.setattr(
        ops.toolchain, "install_clients", installer("kubectl or oc", provisioned["kubectl or oc"])
    )
    monkeypatch.setattr(ops.toolchain, "install_crc", installer("crc", provisioned["crc"]))
    monkeypatch.setattr(ops.toolchain, "install_podman", installer("podman", provisioned["podman"]))
    fake_runner.ok(f"{PRESENT['kubectl']} version --client", "Client Version: v1.35.12")
    fake_runner.ok("/usr/local/bin/crc version", "crc version 2.64.0")
    fake_runner.ok("/usr/bin/podman --version", "podman version 4.9.4")

    args = argparse.Namespace(install_tools=True)
    assert ops.doctor(app_ctx, args) == 0

    assert calls == ["kubectl or oc", "crc"]
    out = app_ctx.console.stdout
    assert "install kubectl or oc: installed" in out
    assert "install podman: installed" not in out
    assert "kubectl or oc: present" in out  # the re-check sees the new binaries


def test_doctor_install_tools_json_reports_outcomes(app_ctx, host, monkeypatch) -> None:
    app_ctx.output = "json"
    outcome = ops.toolchain.InstallOutcome
    monkeypatch.setattr(
        ops.toolchain,
        "install_clients",
        lambda ctx, **kw: [outcome("kubectl or oc", "manual", "winget was not found")],
    )
    monkeypatch.setattr(
        ops.toolchain,
        "install_crc",
        lambda ctx, **kw: [outcome("crc", "failed", "sign-in required")],
    )
    monkeypatch.setattr(ops.toolchain, "install_podman", lambda ctx, **kw: [])

    assert ops.doctor(app_ctx, argparse.Namespace(install_tools=True)) == 1

    data = json.loads(app_ctx.console.stdout_lines[0])
    assert data["ok"] is False
    assert [entry["status"] for entry in data["install"]] == ["manual", "failed"]


def test_doctor_install_tools_recheck_sees_binaries_off_path(
    app_ctx, host, fake_runner, tmp_path, monkeypatch
) -> None:
    """Review of #532: the installers write to ~/.local/bin, which this shell's
    PATH need not include. Without a re-check that looks there too, doctor
    prints "installed" and then "missing" and exits 1 on the same screen."""
    from aap_demo.infra.toolchain import InstallOutcome

    home = tmp_path / "home"
    home.mkdir()
    app_ctx.env["HOME"] = str(home)
    bin_dir = home / ".local" / "bin"

    def place(name):
        def run(ctx, **kwargs):
            exe = bin_dir / name
            exe.parent.mkdir(parents=True, exist_ok=True)
            exe.write_text("#!/bin/sh\n")
            exe.chmod(0o755)
            return [InstallOutcome(name, "installed")]

        return run

    # The host fixture keeps shutil.which empty: nothing is on PATH, ever.
    monkeypatch.setattr(ops.toolchain, "install_clients", place("kubectl"))
    monkeypatch.setattr(ops.toolchain, "install_crc", place("crc"))
    monkeypatch.setattr(ops.toolchain, "install_podman", place("podman"))
    fake_runner.ok([str(bin_dir / "kubectl"), "version", "--client"], "Client Version: v1.35.12")
    fake_runner.ok([str(bin_dir / "crc"), "version"], "crc version 2.64.0")
    fake_runner.ok([str(bin_dir / "podman"), "--version"], "podman version 4.9.4")

    assert ops.doctor(app_ctx, argparse.Namespace(install_tools=True)) == 0

    out = app_ctx.console.stdout
    assert "install kubectl: installed" in out
    assert "kubectl or oc: present" in out
    assert "crc: present" in out
    assert "podman: missing" in out
    assert "Install the missing prerequisites" not in out


def test_doctor_allows_create_without_podman(app_ctx, host, fake_runner) -> None:
    host.update(kubectl=PRESENT["kubectl"], crc=PRESENT["crc"])
    fake_runner.ok(f"{PRESENT['kubectl']} version --client", "Client Version: v1.35.12")
    fake_runner.ok("/usr/local/bin/crc version", "crc version 2.64.0")

    assert ops.doctor(app_ctx, argparse.Namespace()) == 0
    assert "podman: missing" in app_ctx.console.stdout
