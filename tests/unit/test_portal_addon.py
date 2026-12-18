"""Native Automation Portal rendering and MicroShift compatibility seams."""

from __future__ import annotations

import base64
import json
from unittest.mock import Mock

import pytest

from aap_demo.addons import portal
from aap_demo.addons.ao.api import Response
from aap_demo.cluster import bootstrap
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
        "tag": "1.10",
    }
    assert deployment["route"]["host"] == "automation-portal.apps.example.test"
    assert deployment["caCertificates"] == {
        "secretRef": "portal-ingress-ca"  # pragma: allowlist secret
    }
    assert document["spec"]["plugins"]["registry"] == "registry.redhat.io"
    assert document["spec"]["aap"]["checkSSL"] is True


def test_portal_document_uses_the_supported_rhdh_image_on_amd64(app_ctx) -> None:
    app_ctx.env = {"PORTAL_ARCH": "amd64"}

    document = portal._portal_document(
        app_ctx,
        namespace="automation-portal",
        route_host="automation-portal.apps.example.test",
        check_ssl=True,
    )

    assert document["spec"]["deployment"]["image"] == {
        "registry": "registry.redhat.io",
        "repository": "rhdh/rhdh-hub-rhel9",
        "tag": "1.10",
    }
    assert document["spec"]["plugins"]["registry"] == "registry.redhat.io"


def test_portal_document_uses_the_explicit_plugin_catalog_index_image(app_ctx) -> None:
    app_ctx.env = {
        "PORTAL_ARCH": "arm64",
        "PORTAL_PLUGIN_CATALOG_INDEX_IMAGE": "quay.io/rhdh/plugin-catalog-index:2.1",
    }

    document = portal._portal_document(
        app_ctx,
        namespace="automation-portal",
        route_host="automation-portal.apps.example.test",
        check_ssl=True,
    )

    assert (
        document["spec"]["plugins"]["catalogIndexImage"] == "quay.io/rhdh/plugin-catalog-index:2.1"
    )


def test_portal_document_uses_the_pinned_public_arm_plugin_bundle(app_ctx) -> None:
    app_ctx.env = {"PORTAL_ARCH": "arm64"}

    document = portal._portal_document(
        app_ctx,
        namespace="automation-portal",
        route_host="automation-portal.apps.example.test",
        check_ssl=True,
    )

    assert document["spec"]["plugins"]["ociPluginImage"] == portal.ARM_PLUGIN_IMAGE
    assert document["spec"]["plugins"]["tag"] == portal.ARM_PLUGIN_TAG


@pytest.mark.parametrize("tag", ["", portal.ARM_PLUGIN_TAG, "private"])
def test_registry_auth_filters_quay_only_for_pinned_arm_bundle(app_ctx, monkeypatch, tag) -> None:
    app_ctx.env = {"PORTAL_ARCH": "arm64"}
    app_ctx.env["PORTAL_PLUGIN_TAG"] = tag
    payload = {
        "auths": {
            "quay.io": {"auth": "stale"},
            "registry.redhat.io": {"auth": "entitled"},
        }
    }
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    monkeypatch.setattr(
        portal.kube,
        "read_object",
        lambda *_args, **_kwargs: {"data": {".dockerconfigjson": encoded}},
    )

    auth = json.loads(portal._registry_auth(app_ctx, "aap-operator"))

    if tag == "private":
        assert auth == payload
    else:
        assert "quay.io" not in auth["auths"]
    assert auth["auths"]["registry.redhat.io"] == {"auth": "entitled"}


def test_portal_uses_the_rhdh_channel_compatible_with_automation_portal(app_ctx) -> None:
    app_ctx.env = {"PORTAL_ARCH": "amd64"}
    app_ctx.runner.ok(
        "kubectl get packagemanifest",
        json.dumps(
            {
                "metadata": {"labels": {}},
                "status": {
                    "catalogSource": "redhat-operators",
                    "defaultChannel": "fast-2.1",
                    "channels": [
                        {"name": "fast-1.10"},
                        {"name": "fast-2.1"},
                    ],
                },
            }
        ),
    )

    assert portal._rhdh_channel(app_ctx, "aap-operator") == "fast-1.10"


def test_portal_uses_an_explicit_rhdh_channel_override(app_ctx) -> None:
    app_ctx.env = {
        "PORTAL_ARCH": "arm64",
        "PORTAL_OPERATOR_SOURCE": "automation-portal-catalog",
        "PORTAL_RHDH_CHANNEL": "fast-2.1",
    }
    app_ctx.runner.ok(
        "kubectl get packagemanifest",
        json.dumps(
            {
                "metadata": {"labels": {}},
                "status": {
                    "catalogSource": "automation-portal-catalog",
                    "channels": [{"name": "fast-2.1"}],
                },
            }
        ),
    )

    assert portal._rhdh_channel(app_ctx, "aap-operator") == "fast-2.1"


def test_portal_waits_for_initial_rollout_before_patching_host_aliases(
    app_ctx, monkeypatch
) -> None:
    app_ctx.env = {"PORTAL_ARCH": "amd64"}
    state = {
        "aap_namespace": "aap-operator",
        "aap_name": "aap",
        "portal_name": "portal",
        "resources": {},
        "credentials": {},
    }
    events = []

    for name, value in {
        "_cpu_preflight": lambda *_args: None,
        "_namespace": lambda *_args: "automation-portal",
        "_load_state": lambda *_args: state,
        "_validate_state": lambda *_args, **_kwargs: None,
        "_rhdh_channel": lambda *_args: "fast-1.10",
        "_save_state": lambda *_args: None,
        "_ensure_namespace": lambda *_args: None,
        "_prepare_catalog_source": lambda *_args: "automation-portal",
        "_ensure_rhdh_namespace": lambda *_args: None,
        "_install_operator": lambda *_args, **_kwargs: None,
        "_configure_rhdh_subscription": lambda *_args, **_kwargs: None,
        "_wait_for_rhdh_bundle": lambda *_args, **_kwargs: None,
        "_route_host": lambda *_args: "automation-portal.apps.example.test",
        "_ensure_organization": lambda *_args: "1",
        "_ensure_credentials": lambda *_args, **_kwargs: {"oauth_app_id": "1"},
        "_apply_portal_secrets": lambda *_args, **_kwargs: None,
        "_check_plugin_schema": Mock(),
        "_portal_document": lambda *_args, **_kwargs: {"kind": "AutomationPortal"},
        "_apply_owned_document": lambda *_args, **_kwargs: None,
        "_wait_for_deployment": lambda *_args, **_kwargs: "backstage-portal",
        "_patch_router_host_alias": lambda *_args, **_kwargs: events.append("host-alias"),
        "_wait_for_rollout": lambda *_args, **_kwargs: events.append("rollout"),
        "_wait_for_portal": lambda *_args, **_kwargs: None,
        "_patch_oauth_redirect": lambda *_args, **_kwargs: None,
        "_remember": lambda *_args: None,
        "_say": lambda *_args, **_kwargs: None,
    }.items():
        monkeypatch.setattr(portal, name, value)
    monkeypatch.setattr(portal.gateway, "aap_namespace", lambda *_args: "aap-operator")
    monkeypatch.setattr(portal.gateway, "gateway_url", lambda *_args, **_kwargs: "https://aap")
    monkeypatch.setattr(portal.aap_mod, "admin_password", lambda *_args: "password")

    assert portal.PortalAddon().enable(app_ctx, None) == 0
    assert events == ["rollout", "host-alias", "rollout"]


def test_portal_namespace_uses_restricted_psa_without_group_scc_grants(
    app_ctx, monkeypatch
) -> None:
    applied = []
    monkeypatch.setattr(
        portal,
        "_apply_owned_document",
        lambda _ctx, _state, document, **_kwargs: applied.append(document),
    )
    app_ctx.runner.fail("kubectl get clusterrolebinding", stderr="NotFound")

    portal._ensure_namespace(app_ctx, portal.NAMESPACE, {"resources": {}})

    assert applied[0]["metadata"]["labels"] == {
        portal.OWNER_LABEL: portal.OWNER,
        "pod-security.kubernetes.io/enforce": "restricted",
        "pod-security.kubernetes.io/audit": "restricted",
        "pod-security.kubernetes.io/warn": "restricted",
    }
    assert not any(document["kind"] == "ClusterRoleBinding" for document in applied)


@pytest.mark.parametrize("subject_fields", [{}, {"apiGroup": "rbac.authorization.k8s.io"}])
def test_portal_namespace_removes_owned_legacy_scc_bindings(
    app_ctx, monkeypatch, subject_fields
) -> None:
    legacy = [
        {
            "metadata": {"labels": {portal.OWNER_LABEL: portal.OWNER}},
            "roleRef": {"name": f"system:openshift:scc:{scc}"},
            "subjects": [
                {
                    "kind": "Group",
                    "name": f"system:serviceaccounts:{portal.NAMESPACE}",
                    **subject_fields,
                }
            ],
        }
        for scc in portal.LEGACY_SCCS
    ]
    monkeypatch.setattr(portal, "_apply_owned_document", Mock())
    monkeypatch.setattr(portal.kube, "read_object", Mock(side_effect=legacy))
    app_ctx.runner.ok("kubectl delete clusterrolebinding")

    portal._ensure_namespace(app_ctx, portal.NAMESPACE, {"resources": {}})

    assert [call.argv[3] for call in app_ctx.runner.calls] == [
        f"aap-demo-portal-scc-{scc}-{portal.NAMESPACE}-group" for scc in portal.LEGACY_SCCS
    ]


@pytest.mark.parametrize("change", ["group", "extra_subject", "owner", "uid"])
def test_portal_rejects_foreign_legacy_scc_binding(app_ctx, monkeypatch, change):
    namespace = portal.NAMESPACE
    name = f"aap-demo-portal-scc-anyuid-{namespace}-group"
    subject = {
        "kind": "Group",
        "name": f"system:serviceaccounts:{namespace}",
        "apiGroup": "rbac.authorization.k8s.io",
    }
    binding = {
        "metadata": {"uid": "original", "labels": {portal.OWNER_LABEL: portal.OWNER}},
        "roleRef": {"name": "system:openshift:scc:anyuid"},
        "subjects": [subject],
    }
    if change == "group":
        subject["apiGroup"] = "other.example.test"
    elif change == "extra_subject":
        binding["subjects"].append({"kind": "Group", "name": "other"})
    elif change == "owner":
        binding["metadata"]["labels"].clear()
    else:
        binding["metadata"]["uid"] = "replacement"
    key = portal._resource_key("clusterrolebinding", name)
    state = {"resources": {key: {"uid": "original"}}}
    monkeypatch.setattr(portal, "_apply_owned_document", Mock())
    monkeypatch.setattr(portal.kube, "read_object", Mock(return_value=binding))
    with pytest.raises(AddonError, match="refusing to remove"):
        portal._ensure_namespace(app_ctx, namespace, state)
    assert not app_ctx.runner.calls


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
        ["kubectl", "get", "backstage"],
        stdout=json.dumps(
            {
                "metadata": {
                    "name": "portal",
                    "namespace": "automation-portal",
                    "resourceVersion": "7",
                    "ownerReferences": [{"kind": "AutomationPortal", "name": "portal"}],
                },
                "spec": {
                    "deployment": {"patch": {"spec": {"strategy": {"type": "RollingUpdate"}}}}
                },
            }
        ),
    )
    app_ctx.runner.ok(["kubectl", "patch", "backstage"])

    portal._patch_router_host_alias(
        app_ctx,
        "backstage-portal",
        "https://aap.apps.example.test",
        "automation-portal",
    )

    patch = next(
        call for call in app_ctx.runner.calls if call.argv[:3] == ("kubectl", "patch", "backstage")
    )
    payload = json.loads(patch.argv[-1])
    assert payload["metadata"]["resourceVersion"] == "7"
    assert payload["spec"]["deployment"]["patch"]["spec"]["strategy"] == {
        "$patch": "replace",
        "type": "Recreate",
    }
    assert payload["spec"]["deployment"]["patch"]["spec"]["template"]["spec"]["hostAliases"] == [
        {"ip": "10.0.0.42", "hostnames": ["aap.apps.example.test"]}
    ]


def test_router_alias_patch_keeps_existing_alias_without_duplicate_hosts(app_ctx) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "service", "router-internal-default"],
        stdout=json.dumps({"spec": {"clusterIP": "10.0.0.42"}}),
    )
    app_ctx.runner.ok(
        ["kubectl", "get", "backstage"],
        stdout=json.dumps(
            {
                "metadata": {
                    "name": "portal",
                    "namespace": "automation-portal",
                    "resourceVersion": "7",
                    "ownerReferences": [{"kind": "AutomationPortal", "name": "portal"}],
                },
                "spec": {
                    "deployment": {
                        "patch": {
                            "spec": {
                                "strategy": {"type": "RollingUpdate"},
                                "template": {
                                    "spec": {
                                        "hostAliases": [
                                            {
                                                "ip": "10.0.0.42",
                                                "hostnames": ["aap.apps.example.test"],
                                            }
                                        ]
                                    }
                                },
                            }
                        }
                    },
                },
            }
        ),
    )
    app_ctx.runner.ok(["kubectl", "patch", "backstage"])

    portal._patch_router_host_alias(
        app_ctx,
        "backstage-portal",
        "https://aap.apps.example.test",
        "automation-portal",
    )

    patch = next(
        call for call in app_ctx.runner.calls if call.argv[:3] == ("kubectl", "patch", "backstage")
    )
    payload = json.loads(patch.argv[-1])
    assert payload["spec"]["deployment"]["patch"]["spec"]["strategy"] == {
        "$patch": "replace",
        "type": "Recreate",
    }
    assert payload["spec"]["deployment"]["patch"]["spec"]["template"]["spec"]["hostAliases"] == [
        {"ip": "10.0.0.42", "hostnames": ["aap.apps.example.test"]}
    ]


def test_disable_without_ownership_state_does_not_delete_resources(app_ctx) -> None:
    assert portal.PortalAddon(sleep=lambda _seconds: None).disable(app_ctx, None) == 0
    assert app_ctx.runner.calls == []


def test_owned_resource_guard_refuses_an_unowned_existing_object(app_ctx) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "secret", "secrets-rhaap-portal"],
        stdout=json.dumps(
            {
                "metadata": {
                    "name": "secrets-rhaap-portal",
                    "namespace": "automation-portal",
                    "uid": "external-uid",
                    "labels": {"app.kubernetes.io/managed-by": "another-addon"},
                }
            }
        ),
    )
    state = {"resources": {}}

    with pytest.raises(AddonError, match="unowned"):
        portal._apply_owned_document(
            app_ctx,
            state,
            portal._secret_document(
                "automation-portal", "secrets-rhaap-portal", {"aap-token": "redacted"}
            ),
            message="should not apply",
        )

    assert not app_ctx.runner.called(["kubectl", "apply"])


def test_disable_uses_persisted_resource_identity_not_current_environment(
    app_ctx, monkeypatch
) -> None:
    identity = {"cluster_uid": "cluster", "aap_name": "aap", "aap_uid": "instance"}
    monkeypatch.setattr(portal, "_identity", Mock(return_value=identity))
    app_ctx.runner.fail("kubectl get namespace safe-ns", stderr="NotFound")
    key = portal._resource_key("secret", "secrets-rhaap-portal", "safe-ns")
    portal._save_state(
        app_ctx,
        {
            **identity,
            "version": portal.STATE_VERSION,
            "namespace": "safe-ns",
            "portal_name": "portal",
            "operator_package": "automation-portal-operator",
            "aap_namespace": "aap-ns",
            "credentials": {"oauth_app_owned": False, "api_token_owned": False},
            "resources": {
                key: {
                    "kind": "secret",
                    "name": "secrets-rhaap-portal",
                    "namespace": "safe-ns",
                    "uid": "owned-uid",
                    "created": True,
                    "managed": True,
                    "delete": True,
                }
            },
        },
    )
    app_ctx.env = {"PORTAL_NAMESPACE": "different-ns"}
    app_ctx.runner.ok(
        ["kubectl", "get", "secret", "secrets-rhaap-portal"],
        stdout=json.dumps(
            {
                "metadata": {
                    "name": "secrets-rhaap-portal",
                    "namespace": "safe-ns",
                    "uid": "owned-uid",
                }
            }
        ),
    )
    app_ctx.runner.ok(["kubectl", "delete", "secret", "secrets-rhaap-portal"])

    assert portal.PortalAddon(sleep=lambda _seconds: None).disable(app_ctx, None) == 0
    delete = next(
        call for call in app_ctx.runner.calls if call.argv[:3] == ("kubectl", "delete", "secret")
    )
    assert "safe-ns" in delete.argv
    assert "different-ns" not in delete.argv


@pytest.fixture
def clean_cluster(app_ctx, monkeypatch):
    app_ctx.runner.ok("kubectl get namespace kube-system", '{"metadata":{"uid":"cluster"}}')
    app_ctx.runner.ok("kubectl get aap aap", '{"metadata":{"uid":"instance"}}')
    app_ctx.runner.fail("kubectl get", stderr="NotFound")
    monkeypatch.setattr(portal.aap_mod, "instance_name", Mock(return_value="aap"))
    return app_ctx


def test_clean_cluster_reaches_operator_install_before_crd_exists(clean_cluster, monkeypatch):
    ctx = clean_cluster
    ctx.env = {"SKIP_CPU_PREFLIGHT": "true"}
    addon = portal.PortalAddon()
    assert addon.status(ctx, None) == 1
    assert "absent" in ctx.console.stdout
    monkeypatch.setattr(portal.gateway, "gateway_url", Mock(return_value="https://aap.apps.test"))
    monkeypatch.setattr(portal.aap_mod, "admin_password", Mock(return_value="test"))
    for helper in ("_ensure_namespace", "_prepare_catalog_source", "_ensure_rhdh_namespace"):
        monkeypatch.setattr(portal, helper, Mock())
    install = Mock(side_effect=AddonError("reached OLM"))
    monkeypatch.setattr(portal, "_install_operator", install)
    with pytest.raises(AddonError, match="reached OLM"):
        addon.enable(ctx, None)
    install.assert_called_once()
    assert ctx.runner.called(["kubectl", "get", "crd", portal.PORTAL_CRD])
    assert not ctx.runner.called(["kubectl", "get", "automationportal"])


@pytest.mark.parametrize("error", ["Forbidden", "connection refused"])
def test_crd_errors_are_fatal(app_ctx, error):
    app_ctx.runner.fail("kubectl get crd", stderr=error)
    with pytest.raises(AddonError, match="could not read crd"):
        portal.PortalAddon().status(app_ctx, None)


@pytest.mark.parametrize(
    "change", ["cluster_uid", "aap_uid", "namespace", "oauth_app_id", "api_token_id", "destroy"]
)
def test_replacement_never_receives_old_deletes(clean_cluster, monkeypatch, change):
    ctx = clean_cluster
    state = portal._capture_state(ctx, portal.NAMESPACE)
    saved = {"oauth_app_id": "11", "api_token_id": "12"}
    state["credentials"].update(saved, oauth_app_owned=True, api_token_owned=True)
    if change in saved:
        saved[change] = "99"
    elif change == "namespace":
        ctx.runner = FakeRunner().ok("kubectl get namespace", '{"metadata":{"uid":"replacement"}}')
        monkeypatch.setattr(
            portal,
            "_identity",
            Mock(return_value={k: state[k] for k in ("cluster_uid", "aap_name", "aap_uid")}),
        )
    elif change != "destroy":
        state[change] = "old"
    portal._save_state(ctx, state)
    ctx.secrets.scoped(portal.NAME).set(portal.SECRET_KEY, json.dumps(saved))
    gateway = Mock()
    monkeypatch.setattr(portal.gateway, "gateway_url", gateway)
    if change == "destroy":
        bootstrap._forget_old_cluster(ctx)
        assert not portal._load_state(ctx) and not portal._load_credentials(ctx)
        assert portal.PortalAddon().disable(ctx, None) == 0
    else:
        with pytest.raises(AddonError, match="replacement|credential IDs"):
            portal.PortalAddon().disable(ctx, None)
        assert portal._load_credentials(ctx) == saved
    gateway.assert_not_called()
    assert not ctx.runner.called(["kubectl", "delete"])


@pytest.mark.parametrize("race", ["existing", "late", "create", "owned"])
def test_shared_subscription_requires_create_receipt(app_ctx, race, monkeypatch):
    key = portal._resource_key("subscription", "rhdh", portal.RHDH_NAMESPACE)
    entry = {
        "kind": "subscription",
        "name": "rhdh",
        "namespace": portal.RHDH_NAMESPACE,
        "created": race != "existing",
        "delete": True,
        "uid": "",
    }
    state = {"resources": {key: entry}}
    runner = app_ctx.runner
    if race in ("existing", "late"):
        runner.ok(
            "kubectl get subscription", '{"metadata":{"uid":"other"},"spec":{"name":"other"}}'
        )
    else:
        runner.fail("kubectl get subscription", stderr="NotFound")
    if race == "owned":
        runner.ok("kubectl create", '{"metadata":{"uid":"created"}}')
        portal._configure_rhdh_subscription(app_ctx, "aap-operator", state, channel="fast-2.1")
        assert portal._load_state(app_ctx)["resources"][key]["uid"] == "created"
        saved = json.loads(runner.calls[-1].input)
        saved["metadata"]["uid"] = "created"
        app_ctx.env = {"PORTAL_OPERATOR_SOURCE": "changed"}
        monkeypatch.setattr(portal.kube, "read_object", Mock(return_value=saved))
        with pytest.raises(AddonError, match="source"):
            portal._configure_rhdh_subscription(app_ctx, "aap-operator", state, channel="fast-2.1")
        app_ctx.env = {}
        with pytest.raises(AddonError, match="channel"):
            portal._configure_rhdh_subscription(app_ctx, "aap-operator", state, channel="fast-1.10")
        return
    if race == "create":
        runner.fail("kubectl create", stderr="AlreadyExists")
    with pytest.raises(AddonError, match="Subscription"):
        portal._configure_rhdh_subscription(app_ctx, "aap-operator", state, channel="fast-2.1")
    portal._delete_owned_resource(app_ctx, state, key)
    for verb in ("patch", "apply", "delete"):
        assert not runner.called(["kubectl", verb])


@pytest.fixture
def oauth(app_ctx, monkeypatch):
    http = Mock()
    monkeypatch.setattr(portal, "Http", Mock(return_value=http))
    monkeypatch.setattr(portal, "tls_context", Mock())
    state = {"credentials": {}}

    def ensure():
        return portal._ensure_credentials(
            app_ctx,
            "https://gateway.test",
            "test",
            namespace=portal.NAMESPACE,
            organization="1",
            state=state,
        )

    app = {
        "name": portal.OAUTH_APP_NAME,
        "id": 11,
        "client_id": "client",
        "client_secret": "example",  # pragma: allowlist secret
    }
    return http, ensure, app, state


def test_token_failure_resumes_at_checkpoint(app_ctx, oauth):
    http, ensure, app, _ = oauth
    http.call.side_effect = [
        Response(200, {}),
        Response(201, app),
        Response(403, {}),
        Response(200, {"results": [app]}),
        Response(201, {"id": 12, "token": "example"}),
    ]
    with pytest.raises(AddonError, match="catalog token"):
        ensure()
    assert portal._load_credentials(app_ctx)["client_secret"] == app["client_secret"]
    assert ensure()["api_token_id"] == "12"
    assert [
        call.args[1].split("/")[-2] for call in http.call.call_args_list if call.args[0] == "POST"
    ] == ["applications", "tokens", "tokens"]


@pytest.mark.parametrize("resource", ["applications/11", "tokens/12"])
def test_store_failure_revokes_only_new_object(app_ctx, oauth, monkeypatch, resource):
    http, ensure, app, state = oauth
    responses = [Response(200, {}), Response(201, app)]
    store = app_ctx.secrets.scoped(portal.NAME)
    monkeypatch.setattr(app_ctx.secrets, "scoped", lambda _: store)
    write = store.set

    def fail(key, value):
        if resource.startswith("applications") or "api_token" in json.loads(value):
            raise OSError("unavailable")
        write(key, value)

    monkeypatch.setattr(store, "set", fail)
    if resource.startswith("tokens"):
        responses.append(Response(201, {"id": 12, "token": "example"}))
    http.call.side_effect = [*responses, Response(204, {})]
    with pytest.raises(AddonError, match="persist"):
        ensure()
    assert http.call.call_args.args[:2] == (
        "DELETE",
        f"https://gateway.test/api/gateway/v1/{resource}/",
    )
    assert bool(portal._load_credentials(app_ctx)) == resource.startswith("tokens")
    assert not state["credentials"].get("api_token_owned")


@pytest.mark.parametrize("mode", ["app", "token", "invalid"])
def test_scm_only_uses_selected_secrets(app_ctx, monkeypatch, tmp_path, mode):
    path = tmp_path / "key"
    if mode == "app":
        path.write_text("example", encoding="utf-8")
    app_ctx.env = dict(
        PORTAL_GITHUB_ENABLED="true",
        PORTAL_GITHUB_AUTH_TYPE=mode,
        GITHUB_TOKEN="example",
        GITHUB_APP_ID="1",
        GITHUB_APP_CLIENT_ID="client",
        GITHUB_APP_CLIENT_SECRET="example",  # pragma: allowlist secret
        GITHUB_APP_PRIVATE_KEY_PATH=str(path),
    )
    apply = Mock()
    monkeypatch.setattr(portal, "_apply_owned_document", apply)
    if mode == "invalid":
        with pytest.raises(AddonError, match="PORTAL_GITHUB_AUTH_TYPE"):
            portal._apply_scm_secret(app_ctx, portal.NAMESPACE, {})
        apply.assert_not_called()
        return
    portal._apply_scm_secret(app_ctx, portal.NAMESPACE, {})
    keys = set(apply.call_args.args[2]["stringData"])
    assert keys == (
        {"github-token"}
        if mode == "token"
        else {
            "github-app-id",
            "github-app-client-id",
            "github-app-client-secret",
            "github-app-private-key",
        }
    )


def test_switching_scm_mode_replaces_owned_secret_without_merging_stale_keys(app_ctx):
    app_ctx.env = {
        "PORTAL_GITHUB_ENABLED": "true",
        "PORTAL_GITHUB_AUTH_TYPE": "token",
        "GITHUB_TOKEN": "example",
    }
    previous = {
        "metadata": {
            "uid": "old",
            "resourceVersion": "7",
            "labels": {portal.OWNER_LABEL: portal.OWNER},
        },
        "data": {"github-app-private-key": "old"},
    }
    app_ctx.runner.ok("kubectl get secret", json.dumps(previous)).ok("kubectl replace", "old")
    portal._apply_scm_secret(app_ctx, portal.NAMESPACE, {"resources": {}})
    replacement = json.loads(app_ctx.runner.calls[-1].input)
    assert replacement["metadata"]["resourceVersion"] == "7"
    assert set(replacement["stringData"]) == {"github-token"}
    assert "data" not in replacement


def test_unsupported_operator_preflight_is_read_only(clean_cluster, monkeypatch):
    clean_cluster.env = {"SKIP_CPU_PREFLIGHT": "true", "PORTAL_ARCH": "arm64"}
    package = {
        "metadata": {"labels": {"operatorframework.io/arch.arm64": "unsupported"}},
        "status": {"catalogSource": portal.OPERATOR_SOURCE},
    }
    monkeypatch.setattr(
        portal, "_capture_state", Mock(return_value={"aap_namespace": "aap-operator"})
    )
    clean_cluster.runner = FakeRunner().ok("kubectl get packagemanifest rhdh", json.dumps(package))
    with pytest.raises(AddonError, match="arm64 as unsupported"):
        portal.PortalAddon().enable(clean_cluster, None)
    assert not portal._load_state(clean_cluster)


@pytest.mark.parametrize("replaced", [False, True])
def test_olm_unpack_binding_removed_even_if_subscription_changes(app_ctx, monkeypatch, replaced):
    key = portal._resource_key("subscription", "rhdh", portal.RHDH_NAMESPACE)
    state = {"resources": {key: {"uid": "sub"}}}
    sub = {
        "metadata": {"uid": "sub"},
        "status": {"currentCSV": "rhdh.v2", "installedCSV": "rhdh.v1"},
    }
    updated = {
        "metadata": {"uid": "other" if replaced else "sub"},
        "status": {"currentCSV": "rhdh.v2", "installedCSV": "rhdh.v2"},
    }
    binding = {"metadata": {"uid": "binding"}}
    monkeypatch.setattr(
        portal.kube, "read_object", Mock(side_effect=[sub, None, None, updated, binding])
    )
    monkeypatch.setattr(portal.kubectl, "jsonpath", Mock(return_value="Succeeded"))
    app_ctx.runner.ok("kubectl create", "binding").ok("kubectl delete rolebinding")

    def wait():
        portal._wait_for_rhdh_bundle(app_ctx, state, sleep=lambda _: None, local_catalog=True)

    if replaced:
        with pytest.raises(AddonError, match="Subscription changed"):
            wait()
    else:
        wait()
    body = json.loads(app_ctx.runner.calls[0].input)
    assert body["roleRef"]["name"] == "system:openshift:scc:nonroot-v2"
    assert body["subjects"] == [
        {"kind": "ServiceAccount", "name": "default", "namespace": portal.RHDH_NAMESPACE}
    ]
    assert app_ctx.runner.called(["kubectl", "delete", "rolebinding", portal.RHDH_UNPACK_BINDING])


def test_portal_operator_unpack_binding_is_temporary(app_ctx, monkeypatch):
    state = {"resources": {}}
    allowed = Mock()
    deleted = Mock()

    def record_binding(ctx, current_state, name, account, *, namespace):
        del ctx, account
        current_state["resources"][portal._resource_key("rolebinding", name, namespace)] = {
            "kind": "rolebinding",
            "name": name,
            "namespace": namespace,
            "created": True,
            "delete": True,
            "uid": "binding",
        }

    allowed.side_effect = record_binding
    monkeypatch.setattr(portal, "_allow_catalog_uid", allowed)
    monkeypatch.setattr(portal, "_apply_owned_document", Mock())
    monkeypatch.setattr(portal, "_delete_owned_resource", deleted)
    monkeypatch.setattr(portal.waiting, "wait_for", Mock(return_value=Mock(ok=True)))

    portal._install_operator(
        app_ctx,
        portal.NAMESPACE,
        portal.NAMESPACE,
        state,
        sleep=lambda _seconds: None,
    )

    allowed.assert_any_call(
        app_ctx,
        state,
        portal.PORTAL_CATALOG_BINDING,
        portal.OPERATOR_SOURCE,
        namespace=portal.NAMESPACE,
    )
    allowed.assert_any_call(
        app_ctx,
        state,
        portal.PORTAL_UNPACK_BINDING,
        "default",
        namespace=portal.NAMESPACE,
    )
    deleted.assert_called_once_with(
        app_ctx,
        state,
        portal._resource_key("rolebinding", portal.PORTAL_UNPACK_BINDING, portal.NAMESPACE),
    )


def test_workload_requires_exact_match_and_refuses_ambiguity(app_ctx):
    def deploy(name):
        return {"metadata": {"name": name, "labels": {"rhdh.redhat.com/app": name}}}

    preview = deploy("backstage-portal-preview")
    other = deploy("backstage-portal")
    other["metadata"]["ownerReferences"] = [{"kind": "Backstage", "name": "portal-preview"}]
    items = [preview, other]

    def find():
        app_ctx.runner = FakeRunner().ok("kubectl get deployment", json.dumps({"items": items}))
        return portal._portal_deployment(app_ctx, portal.NAMESPACE)

    assert not find()
    items.append(deploy("backstage-portal-backstage"))
    assert find() == "backstage-portal-backstage"
    items.append(deploy("backstage-portal"))
    with pytest.raises(AddonError, match="multiple deployments"):
        find()


@pytest.mark.parametrize("case", ["preview", "wrong-service", "duplicate", "custom"])
def test_running_status_requires_exact_route_and_service(app_ctx, case):
    host = "custom.apps.example.test"
    cr = {"spec": {"deployment": {"route": {"host": host}}}, "status": {"phase": "Running"}}
    route = {
        "metadata": {"name": "unrelated-portal-preview"},
        "spec": {"host": host, "to": {"name": "backstage-portal-backstage"}},
    }
    if case == "preview":
        route["spec"]["host"] = "automation-portal.apps.example.test"
    if case == "wrong-service":
        route["spec"]["to"]["name"] = "backstage-portal-preview"
    routes = [route, route] if case == "duplicate" else [route]
    app_ctx.runner.ok("kubectl get crd", "{}").ok("kubectl get automationportal", json.dumps(cr))
    app_ctx.runner.ok("kubectl get route", json.dumps({"items": routes}))
    assert portal.PortalAddon().status(app_ctx, None) == (0 if case == "custom" else 1)
    assert (host in app_ctx.console.stdout) == (case == "custom")


def test_portal_lifecycle_with_simulated_olm_and_gateway(app_ctx, oauth, monkeypatch):
    """Exercise the command sequence with the operator and AAP responses simulated."""
    http, _, app, _ = oauth
    http.call.side_effect = [
        Response(200, {}),
        Response(201, app),
        Response(201, {"id": 12, "token": "example"}),
        Response(200, {}),
        Response(200, {"results": [app]}),
        Response(200, {}),
        Response(204, {}),
        Response(204, {}),
    ]
    host = "custom.apps.example.test"
    app_ctx.env = {"SKIP_CPU_PREFLIGHT": "true", "PORTAL_ARCH": "amd64", "PORTAL_ROUTE_HOST": host}
    objects = {
        ("namespace", "kube-system"): {"metadata": {"uid": "cluster"}},
        ("aap", "aap"): {"metadata": {"uid": "instance"}},
    }
    monkeypatch.setattr(
        portal.kube, "read_object", lambda ctx, kind, name, **kw: objects.get((kind, name))
    )
    monkeypatch.setattr(
        portal.gateway, "gateway_url", Mock(return_value="https://aap.apps.example.test")
    )
    monkeypatch.setattr(portal.aap_mod, "instance_name", Mock(return_value="aap"))
    monkeypatch.setattr(portal.aap_mod, "admin_password", Mock(return_value="test"))
    monkeypatch.setattr(portal, "_ensure_organization", Mock(return_value="1"))
    monkeypatch.setattr(
        portal, "_prepare_catalog_source", Mock(return_value="openshift-marketplace")
    )
    for name in (
        "_ensure_namespace",
        "_ensure_rhdh_namespace",
        "_apply_portal_secrets",
        "_wait_for_rollout",
        "_patch_router_host_alias",
    ):
        monkeypatch.setattr(portal, name, Mock())

    def install(*args, **kwargs):
        objects["crd", portal.PORTAL_CRD] = {"metadata": {"uid": "crd"}}

    monkeypatch.setattr(portal, "_install_operator", install)

    def reconcile(ctx, manifest, **kwargs):
        import yaml

        obj = yaml.safe_load(manifest)
        obj["metadata"]["uid"] = "portal"
        obj["status"] = {"phase": "Running"}
        objects["automationportal", "portal"] = obj

    monkeypatch.setattr(portal.kube, "apply_or_raise", reconcile)
    runner = app_ctx.runner
    runner.ok("kubectl create", '{"metadata":{"uid":"sub"}}')
    runner.ok(
        "kubectl get deployment", '{"items":[{"metadata":{"name":"backstage-portal-backstage"}}]}'
    )
    runner.ok(
        "kubectl get route",
        json.dumps(
            {"items": [{"spec": {"host": host, "to": {"name": "backstage-portal-backstage"}}}]}
        ),
    )
    runner.ok("kubectl delete")
    addon = portal.PortalAddon()
    assert addon.status(app_ctx, None) == 1

    def observe(ctx, kind, name, **kw):
        if kind == "subscription" and name == "rhdh" and (kind, name) not in objects:
            created = next((call for call in runner.calls if call.argv[1] == "create"), None)
            if created:
                sub = json.loads(created.input)
                sub["metadata"]["uid"] = "sub"
                sub["status"] = {"installedCSV": "rhdh.v1"}
                objects[kind, name] = sub
        return objects.get((kind, name))

    monkeypatch.setattr(portal.kube, "read_object", observe)
    runner.ok("kubectl get csv", "Succeeded")
    assert addon.enable(app_ctx, None) == 0
    assert runner.called(["kubectl", "get", "csv", "rhdh.v1"])
    assert addon.status(app_ctx, None) == 0
    assert addon.enable(app_ctx, None) == 0
    assert sum(call.argv[1] == "create" for call in runner.calls) == 1
    assert addon.disable(app_ctx, None) == 0
    assert addon.disable(app_ctx, None) == 0
    assert [c.argv[2] for c in runner.calls if c.argv[1] == "delete"] == [
        "automationportal",
        "subscription",
    ]
    assert [c.args[0] for c in http.call.call_args_list] == [
        "GET",
        "POST",
        "POST",
        "PATCH",
        "GET",
        "PATCH",
        "DELETE",
        "DELETE",
    ]
    assert not portal._load_credentials(app_ctx)
    assert not portal._load_state(app_ctx)


def test_plugin_schema_requires_support_for_requested_overrides(app_ctx, monkeypatch):
    app_ctx.env = {
        "PORTAL_ARCH": "arm64",
        "PORTAL_PLUGIN_CATALOG_INDEX_IMAGE": "example.test/index:2",
    }
    document = portal._portal_document(
        app_ctx, namespace="portal", route_host="portal.test", check_ssl=False
    )
    fields = {"ociPluginImage": {}}
    plugins = {"properties": fields}
    root = {"properties": {"spec": {"properties": {"plugins": plugins}}}}
    version = {"name": "v1alpha1", "served": True, "schema": {"openAPIV3Schema": root}}
    monkeypatch.setattr(
        portal.kube, "read_object", Mock(return_value={"spec": {"versions": [version]}})
    )
    with pytest.raises(AddonError, match=r"catalogIndexImage.*plugins.tag"):
        portal._check_plugin_schema(app_ctx, document)
    fields.update(tag={}, catalogIndexImage={})
    portal._check_plugin_schema(app_ctx, document)


def test_marketplace_waits_without_granting_unpack_permissions(app_ctx, monkeypatch):
    key = portal._resource_key("subscription", "rhdh", portal.RHDH_NAMESPACE)
    state = {"resources": {key: {"uid": "sub"}}}
    sub = {"metadata": {"uid": "sub"}, "status": {"installedCSV": "rhdh.v2"}}
    monkeypatch.setattr(portal.kube, "read_object", Mock(return_value=sub))
    phase = Mock(side_effect=["Installing", "Succeeded"])
    monkeypatch.setattr(portal.kubectl, "jsonpath", phase)
    grant = Mock()
    monkeypatch.setattr(portal, "_allow_catalog_uid", grant)
    portal._wait_for_rhdh_bundle(app_ctx, state, sleep=lambda _: None, local_catalog=False)
    assert phase.call_count == 2
    grant.assert_not_called()
