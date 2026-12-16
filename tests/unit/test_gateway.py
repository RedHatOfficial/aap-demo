"""CRC gateway discovery when only the Route and Service have AAP owners."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from aap_demo.addons import apme_eap, monitoring, monitoring_credential, opa
from aap_demo.addons.common import gateway
from aap_demo.addons.fleet import runner
from aap_demo.cluster import aap, deploy
from aap_demo.core.errors import AddonError
from aap_demo.exec.runner import CompletedCommand

HOST = "aap.apps.127.0.0.1.nip.io"
URL = f"https://{HOST}"


@pytest.fixture
def crc(app_ctx):
    def resource(name, owner=None, **spec):
        meta = {"name": name, "uid": f"{name}-uid"}
        if owner:
            kind, parent = owner
            ref = {"kind": kind, "name": parent, "uid": f"{parent}-uid"}
            if kind != "AnsibleAutomationPlatform":
                ref["controller"] = True
            meta["ownerReferences"] = [ref]
        return {"metadata": meta, "spec": spec}

    labels = {
        "app.kubernetes.io/name": "aap",
        "app.kubernetes.io/component": "aap-gateway",
        "app.kubernetes.io/managed-by": "aap-operator",
    }
    platform = resource("aap")
    platform["status"] = {"URL": URL}
    owner = ("AnsibleAutomationPlatform", "aap")
    pod = resource("aap-gateway-rs-pod", ("ReplicaSet", "aap-gateway-rs"))
    pod["metadata"]["labels"] = labels.copy()
    pod["status"] = {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}
    endpoint = {"kind": "Pod", "name": "aap-gateway-rs-pod", "uid": "aap-gateway-rs-pod-uid"}
    items = {
        "aap": [platform],
        "deploy": [resource("aap-gateway", selector={"matchLabels": labels})],
        "rs": [resource("aap-gateway-rs", ("Deployment", "aap-gateway"))],
        "pods": [pod],
        "svc": [resource("gateway-service", owner, selector=labels.copy(), clusterIP="10.43.5.4")],
        "route": [
            resource(
                "aap-route", owner, host=HOST, to={"kind": "Service", "name": "gateway-service"}
            )
        ],
    }

    def read(argv):
        if argv[2] == "endpoints":
            assert argv[3] == "gateway-service"
            payload = {"subsets": [{"addresses": addresses}]}
        else:
            payload = {"items": items[argv[2]]}
        return CompletedCommand(tuple(argv), 0, json.dumps(payload))

    addresses = [{"targetRef": endpoint}]
    app_ctx.runner.register("kubectl get", read)
    return SimpleNamespace(**items, endpoint=endpoint, addresses=addresses)


def test_crc_gateway_requires_unique_platform_unless_selected(app_ctx, crc):
    assert gateway.gateway_route(app_ctx) == (HOST, "10.43.5.4")
    crc.aap.append({"metadata": {"name": "other", "uid": "other-uid"}})
    with pytest.raises(AddonError):
        gateway.gateway_url(app_ctx)
    assert gateway.gateway_url(app_ctx, platform_name="aap") == URL
    with pytest.raises(AddonError):
        gateway.gateway_url(app_ctx, platform_name="other")


def test_owned_deployment_keeps_existing_route_discovery(app_ctx, crc):
    crc.deploy[0]["metadata"]["ownerReferences"] = crc.svc[0]["metadata"].pop("ownerReferences")
    del crc.route[0]["metadata"]["ownerReferences"]
    del crc.aap[0]["status"]
    del crc.svc[0]["spec"]["clusterIP"]
    assert gateway.gateway_route(app_ctx) == (HOST, "")
    assert gateway.gateway_url(app_ctx) == URL


@pytest.mark.parametrize("kind", ["deploy", "rs", "pods", "svc", "route"])
def test_crc_rejects_wrong_owner_uid(app_ctx, crc, kind):
    meta = getattr(crc, kind)[0]["metadata"]
    if kind == "deploy":
        meta["ownerReferences"] = [{"kind": "AnsibleAutomationPlatform", "name": "aap"}]
    meta["ownerReferences"][0]["uid"] = "stale"
    with pytest.raises(AddonError):
        gateway.gateway_url(app_ctx)


@pytest.mark.parametrize("kind", ["route", "svc"])
def test_crc_rejects_missing_platform_owner(app_ctx, crc, kind):
    del getattr(crc, kind)[0]["metadata"]["ownerReferences"]
    with pytest.raises(AddonError):
        gateway.gateway_url(app_ctx)


@pytest.mark.parametrize(
    "change",
    [
        lambda c: c.aap[0]["status"].clear(),
        lambda c: c.aap[0]["status"].update(URL="https://different.test"),
        lambda c: c.deploy.append({**c.deploy[0], "metadata": {"name": "other"}}),
        lambda c: c.deploy[0]["spec"]["selector"]["matchLabels"].pop("app.kubernetes.io/name"),
        lambda c: c.deploy[0]["metadata"].update(deletionTimestamp="now"),
        lambda c: c.aap[0]["metadata"].update(deletionTimestamp="now"),
        lambda c: c.svc[0]["metadata"].update(deletionTimestamp="now"),
        lambda c: c.route[0]["metadata"].update(deletionTimestamp="now"),
        lambda c: c.pods[0]["status"].update(conditions=[]),
        lambda c: c.endpoint.update(uid="other-pod"),
        lambda c: c.addresses.insert(0, {"targetRef": {**c.endpoint, "uid": "stale"}}),
        lambda c: c.route.append({"spec": {"host": HOST, "to": {"name": "other"}}}),
        lambda c: c.route[0]["spec"].update(alternateBackends=[{"name": "other"}]),
        lambda c: c.route[0]["spec"].update(path="/other"),
        lambda c: c.route[0]["spec"]["to"].update(name="other"),
    ],
)
def test_crc_rejects_incomplete_or_ambiguous_chain(app_ctx, crc, change):
    change(crc)
    with pytest.raises(AddonError):
        gateway.gateway_url(app_ctx)


def test_crc_gateway_consumers(app_ctx, crc, monkeypatch):
    sentinel = "fixture"
    monkeypatch.setattr(aap, "admin_password", lambda *_: sentinel)
    monkeypatch.setattr(opa.ee, "discover_image", lambda *a, **kw: "image")
    monkeypatch.setattr(monitoring_credential, "ensure_reader", lambda *_: "reader")
    app_ctx.env.update(
        APME_EAP_OPENSHIFT_API_URL="https://api.example.test",
        APME_EAP_AAP_CR_NAME="aap",
        APME_EAP_AAP_PASSWORD=sentinel,
        APME_EAP_CLUSTER_DOMAIN="apps.example.test",
        APME_EAP_REGISTRY_HOST="registry.example.test",
    )
    assert apme_eap._discover_vars(app_ctx)["aap_host"] == URL
    assert monitoring._gateway_credential(app_ctx)[2] == URL
    for state in ("present", "absent"):
        values = runner.import_vars(app_ctx, [], state=state, private_key="", manage_inventory=True)
        assert values["aap_hostname"] == URL
        job = opa._bootstrap_job(app_ctx, opa._options(app_ctx), state)
        assert job.extra_vars["gateway_url"] == URL

    ensure = Mock()
    monkeypatch.setattr(deploy.subscription, "ensure", ensure)
    readiness = SimpleNamespace(ready=True, route="unverified.example.test", password=sentinel)
    deploy._ensure_subscription(app_ctx, readiness, True)
    assert ensure.call_args.kwargs["route"] == HOST
    crc.route[0]["metadata"].clear()
    deploy._ensure_subscription(app_ctx, readiness, True)
    assert ensure.call_count == 1
