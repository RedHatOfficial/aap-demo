"""Native operating-system integration. Each run owns an isolated disk or certificate."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import socket
import ssl
import subprocess
import sys
import uuid

import pytest

from aap_demo.cluster import ingress_ca
from aap_demo.exec.runner import SubprocessRunner


@pytest.mark.skipif(os.environ.get("AAP_DEMO_TEST_QEMU") != "1", reason="needs host QEMU")
def test_qemu_cli_starts_lists_and_removes_real_process(tmp_path):
    import psutil
    import pycdlib

    root = tmp_path / "fleet data"
    image = tmp_path / "blank.qcow2"
    subprocess.run(["qemu-img", "create", "-f", "qcow2", str(image), "16M"], check=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = dict(
        os.environ,
        AAP_DEMO_DIR=str(root),
        AAP_DEMO_SKIP_MIGRATION="1",
        FLEET_NODE_COUNT="1",
        FLEET_NODE_PORT_BASE=str(port - 1),
        FLEET_QEMU_ACCEL="tcg",
        FLEET_NODE_MEM="256",
        FLEET_SSH_TIMEOUT="0",
    )

    def cli(*args):
        return subprocess.run(
            [sys.executable, "-m", "aap_demo", *args],
            env=env,
            text=True,
            capture_output=True,
            check=True,
            timeout=120,
        ).stdout

    node = root / "fleet" / "node-1"
    try:
        cli("enable", "fleet", "--backend", "qemu", "--no-import", "--image", str(image))
        rows = json.loads(cli("fleet", "list", "--backend", "qemu", "--output", "json"))
        assert rows == [{"name": "aap-fleet-node-1", "port": port, "running": True}]
        pid = int((node / "qemu.pid").read_text())
        assert psutil.Process(pid).name().lower().startswith("qemu-")
        iso = pycdlib.PyCdlib()
        iso.open(str(node / "cloud-init.iso"))
        try:
            assert iso.get_record(rr_path="/user-data").data_length > 0
            assert iso.get_record(rr_path="/meta-data").data_length > 0
        finally:
            iso.close()
        cli("fleet", "--backend", "qemu", "remove", "aap-fleet-node-1")
        assert not node.exists() and not psutil.pid_exists(pid)
    finally:
        cli("disable", "fleet", "--backend", "qemu")
    assert image.exists()
    assert json.loads(cli("fleet", "--backend", "qemu", "list", "--output", "json")) == []


@pytest.mark.skipif(platform.system() != "Windows", reason="native Windows certificate store")
def test_windows_trust_import_readback_and_remove(app_ctx, tmp_path):
    path = tmp_path / "unique root.crt"
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(tmp_path / "test.key"),
            "-out",
            str(path),
            "-days",
            "1",
            "-subj",
            "/CN=aap-demo-test-" + uuid.uuid4().hex,
        ],
        check=True,
        capture_output=True,
    )
    thumb = hashlib.sha1(
        ssl.PEM_cert_to_DER_cert(path.read_text()), usedforsecurity=False
    ).hexdigest()
    app_ctx.runner = SubprocessRunner()
    assert not ingress_ca.system_trusts(app_ctx, path)
    try:
        assert ingress_ca._import(app_ctx, path, system="Windows") == []
        assert ingress_ca.system_trusts(app_ctx, path)
    finally:
        subprocess.run(["certutil.exe", "-user", "-delstore", "Root", thumb], check=True)
    assert not ingress_ca.system_trusts(app_ctx, path)
