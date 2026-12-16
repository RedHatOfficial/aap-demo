"""The local issuer setup is explicit, reversible and scoped to CRC."""

from __future__ import annotations

import json
import ssl
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from aap_demo.addons import keycloak_crc as crc
from aap_demo.cluster import coredns
from aap_demo.core.errors import AddonError

HOST = "keycloak.apps.127.0.0.1.nip.io"
CORE = """.:5353 {
    log
    kubernetes cluster.local in-addr.arpa ip6.arpa {
        pods insecure
    }
    forward . /etc/resolv.conf
    reload
}
"""
CA = (Path(__file__).resolve().parents[1] / "fixtures/certs/new-ca.crt").read_text()


def test_local_requires_both_the_default_route_and_a_local_api(app_ctx):
    app_ctx.runner.ok("kubectl config view", "https://localhost:6443")
    assert not crc.local(app_ctx, "keycloak.example.org")
    assert not app_ctx.runner.calls
    assert crc.local(app_ctx, HOST)
    assert crc.local(app_ctx, "keycloak.apps.crc.testing")
    assert all(call.timeout == crc.KUBECTL_TIMEOUT for call in app_ctx.runner.calls)


def test_remote_context_is_untouched(app_ctx):
    app_ctx.runner.ok("kubectl config view", "https://api.remote.example.org:6443")
    assert not crc.local(app_ctx, HOST)


def test_missing_ca_stops_before_writes(app_ctx, monkeypatch):
    monkeypatch.setattr(crc.ingress_ca, "fetch_cluster_ca", lambda ctx: None)
    with pytest.raises(AddonError, match="ingress CA"):
        crc.router_ca(app_ctx)


def test_only_exact_dns_rule_is_added_and_removed(app_ctx, monkeypatch):
    cm = {"data": {"Corefile": CORE}}
    monkeypatch.setattr(crc.kube, "read_object", lambda *args, **kw: cm)
    runner = app_ctx.runner.ok("kubectl patch configmap")
    crc.dns(app_ctx, HOST)
    guard, change = json.loads(runner.calls[-1].argv[-1])
    assert guard == {"op": "test", "path": "/data/Corefile", "value": CORE}
    rendered = change["value"]
    assert f"name exact {HOST} router-internal-default." in rendered
    assert coredns.needs_configuration(rendered)
    assert not coredns.rewrite_covers(rendered, coredns.NIPIO_ROUTE_DOMAIN)
    cm["data"]["Corefile"] = rendered + "# concurrent edit\n"
    crc.dns(app_ctx, HOST)
    assert len(runner.calls) == 1
    crc.dns(app_ctx, HOST, remove=True)
    assert json.loads(runner.calls[-1].argv[-1])[1]["value"] == CORE + "# concurrent edit\n"


def test_respect_existing_route_rewrite_and_refuse_unknown_layout(app_ctx, monkeypatch):
    cm = {"data": {"Corefile": coredns.render_corefile(coredns.NIPIO_ROUTE_DOMAIN)}}
    monkeypatch.setattr(crc.kube, "read_object", lambda *args, **kw: cm)
    crc.dns(app_ctx, HOST)
    crc.dns(app_ctx, HOST, remove=True)
    cm["data"]["Corefile"] = ".:53 { forward . /etc/resolv.conf }"
    with pytest.raises(AddonError, match="DNS rule"):
        crc.dns(app_ctx, HOST)
    assert not app_ctx.runner.calls


@pytest.fixture
def backend(app_ctx, monkeypatch):
    app_ctx.runner.ok("kubectl replace").ok("kubectl rollout status")
    backend = {
        "name": "backend",
        "image": "ao:fixture",
        "env": [{"name": "OTHER", "value": "keep"}],
        "volumeMounts": [{"name": "original", "mountPath": "/etc/original"}],
    }
    pod = {
        "containers": [{"name": "sidecar"}, backend],
        "volumes": [{"name": "original"}],
        "initContainers": [{"name": "existing"}],
    }
    original = {
        "metadata": {"resourceVersion": "77", "annotations": {"other": "keep"}},
        "spec": {"template": {"spec": pod}},
    }
    monkeypatch.setattr(crc.kube, "read_object", lambda *args, **kw: original)
    return original


def test_ao_trust_retries_and_cleanup_preserve_unrelated_settings(app_ctx, backend):
    before = json.loads(json.dumps(backend))
    crc.ao_trust(app_ctx, HOST, CA)
    assert app_ctx.runner.calls[0].timeout == crc.KUBECTL_TIMEOUT
    saved = json.loads(app_ctx.runner.calls[0].input)
    assert saved == backend and saved["metadata"]["resourceVersion"] == "77"
    pod = backend["spec"]["template"]["spec"]
    init = pod["initContainers"][-1]
    assert init["image"] == "ao:fixture"
    assert ssl.PEM_cert_to_DER_cert(init["env"][0]["value"]) == ssl.PEM_cert_to_DER_cert(CA)
    assert pod["containers"][1]["volumeMounts"][-1]["readOnly"]
    crc.ao_trust(app_ctx, HOST, CA)
    assert len([c for c in app_ctx.runner.calls if c.argv[1] == "replace"]) == 1
    crc.ao_trust(app_ctx, HOST, "", remove=True)
    assert backend == before
    count = len(app_ctx.runner.calls)
    crc.ao_trust(app_ctx, HOST, "", remove=True)
    assert len(app_ctx.runner.calls) == count


def test_route_change_blocks_reconfiguration_but_allows_disable(app_ctx, backend, monkeypatch):
    import argparse

    from aap_demo.addons import keycloak

    original = json.loads(json.dumps(backend))
    crc.ao_trust(app_ctx, "keycloak.apps.crc.testing", CA)
    with pytest.raises(AddonError, match="another Keycloak route"):
        crc.ao_trust(app_ctx, HOST, CA)
    assert backend["metadata"]["annotations"][crc.OWNER] == "keycloak.apps.crc.testing"

    meta = {
        "labels": {
            "app.kubernetes.io/managed-by": keycloak.OWNER,
            "app.kubernetes.io/part-of": keycloak.PART_OF,
        },
        "annotations": {crc.OWNER: HOST, crc.OWNER_AO: HOST},
    }
    runner = app_ctx.runner
    runner.ok("kubectl cluster-info").ok("kubectl get namespace", json.dumps({"metadata": meta}))
    runner.ok("kubectl config view", "https://localhost:6443").ok("kubectl delete namespace")
    monkeypatch.setattr(crc, "dns", MagicMock())
    assert keycloak.KeycloakAddon().disable(app_ctx, argparse.Namespace()) == 0
    assert runner.called("kubectl delete namespace")
    assert backend == original


def test_ao_preserves_foreign_ca_mount_and_environment(app_ctx, backend):
    container = backend["spec"]["template"]["spec"]["containers"][1]
    container["env"].append({"name": "SSL_CERT_FILE", "value": "/custom.crt"})
    with pytest.raises(AddonError, match="conflicts"):
        crc.ao_trust(app_ctx, HOST, CA)
    assert not app_ctx.runner.calls


def test_discovery_failure_is_actionable(app_ctx, monkeypatch):
    monkeypatch.setattr(crc, "wait_for", MagicMock(return_value=MagicMock(ok=False)))
    with pytest.raises(AddonError, match="Cannot verify Keycloak discovery") as failure:
        crc.verify(app_ctx, f"https://{HOST}/realms/aap-lab", ao=True)
    assert "CA trust" in failure.value.hint


def test_reapply_handles_api_defaults_and_ca_rotation(app_ctx, backend):
    crc.ao_trust(app_ctx, HOST, CA)
    pod = backend["spec"]["template"]["spec"]
    pod["initContainers"][-1]["imagePullPolicy"] = "IfNotPresent"
    crc.ao_trust(app_ctx, HOST, CA)
    assert sum(c.argv[1] == "replace" for c in app_ctx.runner.calls) == 1
    other = (Path(__file__).resolve().parents[1] / "fixtures/certs/old-ca.crt").read_text()
    crc.ao_trust(app_ctx, HOST, other)
    assert sum(c.argv[1] == "replace" for c in app_ctx.runner.calls) == 2
    assert len(pod["initContainers"]) == 2
    assert ssl.PEM_cert_to_DER_cert(
        pod["initContainers"][-1]["env"][0]["value"]
    ) == ssl.PEM_cert_to_DER_cert(other)


def test_disable_preserves_unowned_trust(app_ctx, backend):
    backend["spec"]["template"]["spec"]["volumes"].append({"name": crc.VOLUME})
    crc.ao_trust(app_ctx, HOST, "", remove=True)
    assert not app_ctx.runner.calls
    with pytest.raises(AddonError, match="conflicts"):
        crc.ao_trust(app_ctx, HOST, CA)
    assert not app_ctx.runner.calls


@pytest.mark.parametrize("ao", [False, True])
def test_probe_runs_inside_the_selected_consumer(app_ctx, ao):
    runner = app_ctx.runner.ok("kubectl exec")
    issuer = f"https://{HOST}/realms/aap-lab"
    crc.verify(app_ctx, issuer, ao=ao)
    (call,) = runner.calls
    assert call.argv[-1] == issuer
    assert (
        "deployment/automation-orchestrator-backend" if ao else "deployment/aap-gateway"
    ) in call.argv


def test_cleanup_after_partial_install_does_not_need_a_live_route(app_ctx, monkeypatch):
    import argparse

    from aap_demo.addons import keycloak

    meta = {
        "labels": {
            "app.kubernetes.io/managed-by": keycloak.OWNER,
            "app.kubernetes.io/part-of": keycloak.PART_OF,
        },
        "annotations": {crc.OWNER: HOST, crc.OWNER_AO: HOST},
    }
    runner = app_ctx.runner
    runner.ok("kubectl cluster-info").ok("kubectl get namespace", json.dumps({"metadata": meta}))
    runner.ok("kubectl config view", "https://localhost:6443").ok("kubectl delete namespace")
    dns, trust = MagicMock(), MagicMock()
    monkeypatch.setattr(crc, "dns", dns)
    monkeypatch.setattr(crc, "ao_trust", trust)
    assert keycloak.KeycloakAddon().disable(app_ctx, argparse.Namespace()) == 0
    trust.assert_called_once_with(app_ctx, HOST, "", remove=True)
    dns.assert_called_once_with(app_ctx, HOST, remove=True)
