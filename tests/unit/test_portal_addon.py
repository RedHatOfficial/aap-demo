"""Native Automation Portal rendering and MicroShift compatibility seams."""

from __future__ import annotations

import json

import pytest

from aap_demo.addons import portal
from aap_demo.core.errors import AddonError
from aap_demo.exec.runner import FakeRunner


def test_portal_document_uses_the_arm_image_profile_and_product_route(app_ctx) -> None:
    app_ctx.env = {"PORTAL_ARCH": "arm64"}

    document = portal._portal_document(
        app_ctx,
        namespace="automation-portal",
        route_host="automation-portal.apps.example.test",
        check_ssl=True,
    )

    deployment = document["spec"]["deployment"]
    assert deployment["image"] == {
        "registry": "quay.io",
        "repository": "rhdh-community/rhdh",
        "tag": "next-2.1",
    }
    assert deployment["route"]["host"] == "automation-portal.apps.example.test"
    assert deployment["caCertificates"] == {"secretRef": "portal-ingress-ca"}
    assert document["spec"]["aap"]["checkSSL"] is True


def test_route_host_rejects_paths_and_derives_automation_portal_name(app_ctx) -> None:
    assert portal._route_host(app_ctx, "https://aap.apps.example.test") == (
        "automation-portal.apps.example.test"
    )

    app_ctx.env = {"PORTAL_ROUTE_HOST": "automation-portal.apps.example.test/path"}
    with pytest.raises(AddonError, match="PORTAL_ROUTE_HOST"):
        portal._route_host(app_ctx, "https://aap.apps.example.test")


def test_cluster_architecture_detection_fails_closed(app_ctx) -> None:
    app_ctx.runner = FakeRunner().fail(["kubectl", "get", "nodes"], stderr="forbidden")

    with pytest.raises(AddonError, match="cluster architecture"):
        portal._cluster_arch(app_ctx)


def test_cpu_preflight_reports_low_headroom_without_mutating_workloads(app_ctx) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "node"],
        stdout="4",
    )
    app_ctx.runner.ok(
        ["kubectl", "get", "pods"],
        stdout=json.dumps(
            {
                "items": [
                    {
                        "status": {"phase": "Running"},
                        "spec": {"containers": [{"resources": {"requests": {"cpu": "2500m"}}}]},
                    }
                ]
            }
        ),
    )

    portal._cpu_preflight(app_ctx)

    assert "1500m" in app_ctx.console.stderr
    assert not any(call.argv[:2] == ("kubectl", "scale") for call in app_ctx.runner.calls)


def test_router_alias_patch_points_aap_route_at_the_ingress_router(app_ctx) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "service", "router-internal-default"],
        stdout=json.dumps({"spec": {"clusterIP": "10.0.0.42"}}),
    )
    app_ctx.runner.ok(
        ["kubectl", "get", "deployment"],
        stdout=json.dumps(
            {
                "metadata": {"name": "backstage-portal"},
                "spec": {"template": {"spec": {"hostAliases": []}}},
            }
        ),
    )
    app_ctx.runner.ok(["kubectl", "patch", "deployment"])

    portal._patch_router_host_alias(
        app_ctx,
        "backstage-portal",
        "https://aap.apps.example.test",
        "automation-portal",
    )

    patch = next(
        call for call in app_ctx.runner.calls if call.argv[:3] == ("kubectl", "patch", "deployment")
    )
    payload = json.loads(patch.argv[-1])
    assert payload["spec"]["template"]["spec"]["hostAliases"] == [
        {"ip": "10.0.0.42", "hostnames": ["aap.apps.example.test"]}
    ]


def test_disable_without_ownership_state_does_not_delete_resources(app_ctx) -> None:
    assert portal.PortalAddon(sleep=lambda _seconds: None).disable(app_ctx, None) == 0
    assert app_ctx.runner.calls == []
