"""Read-only TLS regressions to run immediately after a fresh local CRC create.

Run this before any CRC restart can refresh the machine kubeconfig::

    AAP_DEMO_TEST_LOCAL_CRC=1 python -m pytest -m integration tests/integration/test_create_live.py

Set ``AAP_DEMO_TEST_KUBECONFIG`` to the demo kubeconfig if create used a nondefault path.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import ssl
from pathlib import Path

import pytest

from aap_demo.cluster import aap, ingress_ca
from aap_demo.exec import kubectl
from aap_demo.exec.runner import EnvRunner, SubprocessRunner
from aap_demo.infra import crc

from .conftest import _kubeconfig

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("AAP_DEMO_TEST_LOCAL_CRC") != "1",
        reason="requires a freshly created local CRC MicroShift cluster",
    ),
]


@pytest.fixture
def demo_kubeconfig() -> Path:
    path = _kubeconfig()
    assert path is not None, "Set AAP_DEMO_TEST_KUBECONFIG to the demo kubeconfig"
    return path


def test_crc_and_demo_kubeconfigs_reach_the_api_with_tls(demo_kubeconfig: Path) -> None:
    runner = SubprocessRunner()
    status = crc.status_json(runner)
    # CRC checks the API with its copied machine kubeconfig and dials the VM IP directly.
    assert status.get("crcStatus") == "Running", status
    assert status.get("openshiftStatus") == "Running", status

    machine = Path.home() / ".crc" / "machines" / "crc" / "kubeconfig"
    assert machine.is_file(), f"CRC kubeconfig missing at {machine}"
    for kubeconfig in (machine, demo_kubeconfig):
        result = kubectl.run(
            runner, "--kubeconfig", str(kubeconfig), "config", "view", "--minify", "-o", "json"
        )
        assert result.ok, result.stderr
        settings = json.loads(result.stdout)["clusters"][0]["cluster"]
        assert not settings.get("insecure-skip-tls-verify"), f"TLS disabled in {kubeconfig}"
        assert settings.get("certificate-authority-data") or settings.get("certificate-authority")

    assert crc.node_blocker(runner, demo_kubeconfig) is None


def test_router_serves_a_trusted_certificate_for_the_demo_route(demo_kubeconfig: Path) -> None:
    runner = EnvRunner(SubprocessRunner(), {"KUBECONFIG": str(demo_kubeconfig)})
    encoded = kubectl.jsonpath(
        runner,
        "secret",
        ingress_ca.ROUTER_SECRET,
        "-n",
        ingress_ca.ROUTER_NAMESPACE,
        path=r"{.data.tls\.crt}",
    )
    assert encoded, "MicroShift did not publish a router certificate"
    chain = ingress_ca.pem_certificates(base64.b64decode(encoded).decode())
    assert len(chain) >= 2, "The router certificate did not include its CA"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=chain[-1])
    route_host = aap.route_host_for("aap-operator")
    with socket.create_connection(("127.0.0.1", 443), timeout=10) as connection:
        with context.wrap_socket(connection, server_hostname=route_host) as tls:
            assert tls.getpeercert()
