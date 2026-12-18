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
def host(monkeypatch: pytest.MonkeyPatch) -> Dict[str, str]:
    """Control which tools exist; no real PATH lookups, no oc resolution."""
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
