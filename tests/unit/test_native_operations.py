"""Regression coverage for the standalone native commands and their ownership boundaries."""

from __future__ import annotations

import argparse
import hashlib
import json

import pytest

from aap_demo.addons import ao_pr_testing as pr
from aap_demo.addons import keycloak_configure as kc
from aap_demo.addons.ao.api import Response
from aap_demo.addons.fleet import qemu
from aap_demo.cli import maintenance
from aap_demo.cli.main import run
from aap_demo.cluster import ingress_ca
from aap_demo.core.errors import AapDemoError, AddonError, UsageError


def test_storage_rolls_back_after_crc_rejects_second_setting(app_ctx, monkeypatch):
    monkeypatch.setattr(maintenance.shutil, "which", lambda _: "crc")
    app_ctx.runner.ok("crc config get disk-size", "disk-size : 80")
    app_ctx.runner.fail(
        "crc config get persistent-volume-size",
        stderr="Configuration property 'persistent-volume-size' is not set",
    )
    app_ctx.runner.ok("crc config set disk-size 110")
    app_ctx.runner.fail("crc config set persistent-volume-size 60")
    app_ctx.runner.ok("crc config set disk-size 80")
    with pytest.raises(AapDemoError, match="rejected"):
        maintenance.storage(app_ctx, argparse.Namespace(disk=110, pv=60))
    assert app_ctx.runner.calls[-1].argv == ("crc", "config", "set", "disk-size", "80")
    assert not app_ctx.paths.config_file.exists()


@pytest.mark.parametrize("disk,pv", [(30, 15), (60, 10), (60, 60), (60, 61)])
def test_storage_rejects_invalid_disk_without_crc(app_ctx, disk, pv):
    with pytest.raises(UsageError):
        maintenance.storage(app_ctx, argparse.Namespace(disk=disk, pv=pv))
    assert not app_ctx.runner.calls


def test_saved_storage_roundtrip_without_crc(app_ctx, monkeypatch):
    monkeypatch.setattr(maintenance.shutil, "which", lambda _: None)
    maintenance.storage(app_ctx, argparse.Namespace(disk=79, pv=42))
    import yaml

    crc = yaml.safe_load(app_ctx.paths.config_file.read_text())["crc"]
    assert (crc["disk_gb"], crc["pv_size_gb"]) == (79, 42)


def test_wire_uses_native_cluster_services(app_ctx, monkeypatch):
    actions = []
    monkeypatch.setattr(
        maintenance, "read_object", lambda *a, **k: {"spec": {"host": "gateway.test"}}
    )
    monkeypatch.setattr(maintenance.wiring, "_secret", lambda *a: "test-only")
    monkeypatch.setattr(
        maintenance.subscription, "ensure", lambda ctx, **k: actions.append(k["route"])
    )
    monkeypatch.setattr(maintenance.coredns, "read_corefile", lambda ctx: "")
    monkeypatch.setattr(maintenance.coredns, "needs_configuration", lambda cfg: True)
    monkeypatch.setattr(maintenance.coredns, "configure", lambda ctx: actions.append("dns") or True)
    monkeypatch.setattr(maintenance.wiring, "wire", lambda *a: actions.append("ao"))
    assert maintenance.wire(app_ctx, argparse.Namespace(auto_attach_subscription=False)) == 0
    assert actions == ["gateway.test", "dns", "ao"]


def test_windows_root_selector_uses_exact_certificate(app_ctx, tmp_path):
    cert = tmp_path / "test root.crt"
    cert.write_text("-----BEGIN CERTIFICATE-----\nZm9v\n-----END CERTIFICATE-----\n")
    digest = hashlib.sha1(b"foo", usedforsecurity=False).hexdigest()
    app_ctx.runner.ok(["certutil.exe", "-user", "-addstore", "Root", str(cert)])
    app_ctx.runner.ok(["certutil.exe", "-user", "-store", "Root", digest])
    assert ingress_ca._import(app_ctx, cert, system="Windows") == []
    assert len(app_ctx.runner.calls) == 2


def test_keycloak_foreign_namespace_stops_before_reading_secrets(app_ctx, monkeypatch):
    monkeypatch.setattr(kc.kube, "read_object", lambda *a: {"metadata": {"labels": {}}})
    with pytest.raises(AddonError, match="unowned"):
        kc.configure(app_ctx, argparse.Namespace(target="aap", apply=True, map_groups=True))


def test_ao_maps_keep_provider_settings_and_do_not_echo_secrets(app_ctx, monkeypatch, tmp_path):
    writes = []

    class AO:
        def login(self, _password):
            pass

        def get(self, url):
            if url == "/identity_providers":
                return Response(200, {"resources": [], "next": "second"})
            if url.startswith("/identity_providers?"):
                return Response(200, {"resources": [{"name": "Keycloak lab", "id": "idp"}]})
            if url == "/identity_providers/idp":
                return Response(
                    200, {"configuration": {"custom": True, "client_secret": "redacted"}}
                )
            assert url == "/groups"
            return Response(200, {"resources": [{"name": g, "id": g} for g in kc.GROUPS]})

        def call(self, method, url, body):
            writes.append((method, url, body))
            return Response(200, {"id": "idp"})

    monkeypatch.setattr(kc, "AoClient", lambda *args: AO())
    monkeypatch.setattr(kc, "_password", lambda *args: "fixture")
    (tmp_path / "ao-client-secret").write_text("fixture")
    for _ in range(2):
        kc._ao(app_ctx, None, tmp_path, "issuer", "ao.test", "callback", True, True)
    assert writes[0] == writes[1]
    method, url, body = writes[0]
    assert (method, url) == ("PATCH", "/identity_providers/idp")
    config = body["configuration"]
    assert config["custom"] and "client_secret" not in config
    assert {m["mapped_group_id"] for m in config["group_mapping_entries"]} == set(kc.GROUPS)
    assert not config["allow_all_authenticated"]


def test_native_pr_workflow_validates_publishes_and_reuses_id(app_ctx, tmp_path, monkeypatch):
    from types import SimpleNamespace

    install = object.__new__(pr.Install)
    install.ctx, install.state, install.workflow = app_ctx, tmp_path, "test workflow"
    install.routes = SimpleNamespace(aap="aap", ao="ao")
    work = {}

    def find(path, name):
        return work.get(name) if path == "/workflows" else {"id": "aap-id"}

    install.ao = SimpleNamespace(login=lambda x: None, find=find, default_project=lambda: "project")
    monkeypatch.setattr(pr.wiring, "_secret", lambda *a: "fixture")
    monkeypatch.setattr(install, "provision_jobs", lambda: (12, 14))
    monkeypatch.setattr(install, "install_mcp", lambda: ("route", "mcp-id"))
    monkeypatch.setattr(install, "webhook", lambda: "webhook-id")
    calls = []

    def request(method, path, body=None):
        calls.append((method, path))
        if path == "/workflows/validate":
            definition = body["workflow_definition"]
            assert [n["parameters"]["job_template_id"] for n in definition["nodes"]] == [12, 14]
            assert definition["triggers"][0]["parameters"]["authorized_service_account_ids"] == [
                "webhook-id"
            ]
        if path == "/workflows" or method == "PATCH":
            work[install.workflow] = dict(body, id="saved", current_version=1)
        return {"id": "saved", "current_version": 1}

    install.ao_request = request
    install.enable()
    install.enable()
    assert calls.count(("POST", "/workflows")) == 1
    assert calls.count(("PATCH", "/workflows/saved")) == 1
    assert calls.count(("POST", "/workflows/saved/versions/1/publish")) == 2
    assert json.loads((tmp_path / "state.json").read_text())["workflow_id"] == "saved"
    values = json.loads((pr.HERE / "chart-values.json").read_text())
    assert values["config"]["read_only"] and values["config"]["disable_destructive"]
    assert {"Secret", "ConfigMap", "ClusterRole"} <= {
        r["kind"] for r in values["config"]["deniedResources"]
    }


def test_unrelated_node_directory_and_pid_are_never_destroyed(app_ctx, monkeypatch):
    pytest.importorskip("pycdlib")
    root = app_ctx.paths.legacy_dir / "fleet"
    foreign = root / "node-1"
    foreign.mkdir(parents=True)
    (foreign / "meta").write_text("HOSTNAME=other")
    (foreign / "disk.qcow2").touch()
    (root / "base.qcow2").touch()
    assert qemu.run(app_ctx, argparse.Namespace(), "destroy") == 0
    assert foreign.is_dir() and (root / "base.qcow2").exists()
    import os

    import psutil

    (foreign / "qemu.pid").write_text(str(os.getpid()))
    with pytest.raises(AddonError, match="another process"):
        qemu._stop(foreign, psutil)


@pytest.mark.parametrize(
    "args",
    [
        ["fleet", "add", "2"],
        ["fleet", "add", "--backend", "qemu", "--os", "ubi9"],
        ["enable", "keycloak", "--backend", "qemu"],
        ["enable", "fleet", "--image", "guest.qcow2"],
    ],
)
def test_invalid_backend_options_fail_before_contacting_cluster(app_ctx, args):
    with pytest.raises(UsageError):
        run(args, env={"AAP_DEMO_DIR": str(app_ctx.paths.state_dir)}, runner=app_ctx.runner)
    assert not app_ctx.runner.calls
