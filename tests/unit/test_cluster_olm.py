"""``cluster/olm.py`` — install from packaged manifests, idempotency, CSV waits."""

from __future__ import annotations

import pytest

from aap_demo.cluster import olm
from aap_demo.core.errors import AapDemoError
from aap_demo.exec.runner import CompletedCommand, FakeRunner

NS = "aap-operator"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


# ---------------------------------------------------------------------------
# ensure_installed (ADR-049)
# ---------------------------------------------------------------------------


def _fresh_cluster(runner: FakeRunner, *, phase: str = "Succeeded") -> FakeRunner:
    runner.ok("kubectl cluster-info")
    runner.fail(["kubectl", "get", "crd", olm.SUBSCRIPTION_CRD])
    runner.ok("kubectl apply -f - --server-side")
    runner.ok("kubectl wait")
    runner.ok(["kubectl", "get", "csv", "packageserver"], stdout=phase)
    runner.ok("kubectl delete catsrc")
    return runner


def _applied(runner: FakeRunner) -> list:
    return [c for c in runner.calls if c.argv[:3] == ("kubectl", "apply", "-f")]


def test_packaged_manifests_match_their_pinned_checksums() -> None:
    crds = olm.upstream_manifest("crds.yaml")
    assert "name: subscriptions.operators.coreos.com" in crds
    assert "kind: Deployment" in olm.upstream_manifest("olm.yaml")


def test_a_changed_manifest_is_refused(monkeypatch) -> None:
    monkeypatch.setitem(olm.OLM_MANIFEST_SHA256, "olm.yaml", "0" * 64)
    with pytest.raises(AapDemoError) as excinfo:
        olm.upstream_manifest("olm.yaml")
    assert "checksum" in excinfo.value.message


def test_operatorhub_catalog_is_left_out_of_the_applied_manifest() -> None:
    """It pulls catalog:latest and cannot start on MicroShift."""
    assert olm.OPERATORHUB_CATALOG in olm.upstream_manifest("olm.yaml")
    kept = olm.controller_documents()
    assert not any(doc["kind"] == "CatalogSource" for doc in kept)
    assert any(
        doc["kind"] == "ClusterServiceVersion" and doc["metadata"]["name"] == "packageserver"
        for doc in kept
    )


def test_the_configmap_registry_image_is_pinned_to_a_digest() -> None:
    """OLM 0.28.0 names it by the mutable ``latest`` tag."""
    assert "configmap-operator-registry:latest" in olm.upstream_manifest("olm.yaml")
    args = [
        arg
        for doc in olm.controller_documents()
        if doc["kind"] == "Deployment"
        for container in doc["spec"]["template"]["spec"]["containers"]
        for arg in container.get("args") or []
    ]
    assert f"--configmapServerImage={olm.CONFIGMAP_SERVER_IMAGE}" in args
    assert "@sha256:" in olm.CONFIGMAP_SERVER_IMAGE
    assert not any(":latest" in str(arg) for arg in args)


def test_the_namespaces_we_create_carry_our_label() -> None:
    namespaces = [doc for doc in olm.controller_documents() if doc["kind"] == "Namespace"]
    assert sorted(doc["metadata"]["name"] for doc in namespaces) == ["olm", "operators"]
    for doc in namespaces:
        assert doc["metadata"]["labels"][olm.MANAGED_BY_LABEL] == "aap-demo"


def test_already_installed_short_circuits_on_the_subscription_crd(app_ctx) -> None:
    runner = FakeRunner()
    runner.ok("kubectl cluster-info")
    runner.ok(["kubectl", "get", "crd", olm.SUBSCRIPTION_CRD])
    runner.ok(["kubectl", "get", "namespace", olm.OLM_NAMESPACE], stdout="aap-demo")
    runner.ok(["kubectl", "get", "csv", "packageserver"], stdout="Succeeded")
    app_ctx.runner = runner

    assert olm.ensure_installed(app_ctx) is True
    assert not _applied(runner)
    assert "already installed" in app_ctx.console.stdout


def test_an_unready_olm_that_is_not_ours_is_left_alone(app_ctx) -> None:
    """No label: another tool's OLM, which aap-demo must not overwrite."""
    runner = FakeRunner()
    runner.ok("kubectl cluster-info")
    runner.ok(["kubectl", "get", "crd", olm.SUBSCRIPTION_CRD])
    runner.ok(["kubectl", "get", "namespace", olm.OLM_NAMESPACE], stdout="")
    runner.ok(["kubectl", "get", "csv", "packageserver"], stdout="Installing")
    app_ctx.runner = runner

    assert olm.ensure_installed(app_ctx) is True
    assert not _applied(runner)


def test_openshifts_own_olm_is_left_alone(app_ctx) -> None:
    """OpenShift ships OLM in openshift-operator-lifecycle-manager, not olm."""
    runner = FakeRunner()
    runner.ok("kubectl cluster-info")
    runner.ok(["kubectl", "get", "crd", olm.SUBSCRIPTION_CRD])
    runner.fail(["kubectl", "get", "namespace", olm.OLM_NAMESPACE])
    app_ctx.runner = runner

    assert olm.ensure_installed(app_ctx) is True
    assert not _applied(runner)


def test_fresh_install_applies_crds_then_controllers_server_side(app_ctx) -> None:
    runner = _fresh_cluster(FakeRunner())
    app_ctx.runner = runner

    assert olm.ensure_installed(app_ctx, sleep=lambda _s: None) is True
    namespaces, crds, controllers = _applied(runner)
    assert "kind: Namespace" in namespaces.input
    assert "CustomResourceDefinition" not in namespaces.input
    assert "--server-side" in crds.argv
    assert "CustomResourceDefinition" in crds.input
    assert "olm-operator" in controllers.input
    assert olm.OPERATORHUB_CATALOG not in controllers.input
    established = runner.index_of(["kubectl", "wait", "--for=condition=Established"])
    assert runner.calls.index(crds) < established < runner.calls.index(controllers)
    assert runner.called("kubectl delete catsrc operatorhubio-catalog -n olm --ignore-not-found")
    assert not runner.called("operator-sdk")


def test_every_olm_crd_is_waited_for(app_ctx) -> None:
    runner = _fresh_cluster(FakeRunner())
    app_ctx.runner = runner

    olm.ensure_installed(app_ctx, sleep=lambda _s: None)
    wait = runner.calls[runner.index_of(["kubectl", "wait", "--for=condition=Established"])]
    names = olm.crd_names()
    assert len(names) == 8 and olm.SUBSCRIPTION_CRD in names
    assert [a for a in wait.argv if a.startswith("crd/")] == [f"crd/{n}" for n in names]


def test_crds_that_never_establish_stop_the_install(app_ctx) -> None:
    runner = FakeRunner()
    runner.fail(
        ["kubectl", "wait", "--for=condition=Established"], stderr="timed out waiting for crd"
    )
    app_ctx.runner = _fresh_cluster(runner)

    with pytest.raises(AapDemoError) as excinfo:
        olm.ensure_installed(app_ctx, sleep=lambda _s: None)
    assert "were not established" in excinfo.value.message
    assert "timed out waiting for crd" in (excinfo.value.hint or "")
    assert len(_applied(runner)) == 2  # namespaces and CRDs, never the controllers


def test_an_install_that_stopped_part_way_is_applied_again(app_ctx) -> None:
    phases = iter(["Installing", "Succeeded"])
    runner = FakeRunner()
    runner.ok("kubectl cluster-info")
    runner.ok(["kubectl", "get", "crd", olm.SUBSCRIPTION_CRD])
    runner.ok(["kubectl", "get", "namespace", olm.OLM_NAMESPACE], stdout="aap-demo")
    runner.register(
        ["kubectl", "get", "csv", "packageserver"],
        lambda argv, **_: CompletedCommand(argv=tuple(argv), returncode=0, stdout=next(phases)),
    )
    runner.ok("kubectl apply -f - --server-side")
    runner.ok("kubectl wait")
    runner.ok("kubectl delete catsrc")
    app_ctx.runner = runner

    assert olm.ensure_installed(app_ctx, sleep=lambda _s: None) is True
    assert len(_applied(runner)) == 3


def test_a_brief_apply_failure_is_retried(app_ctx) -> None:
    results = iter([1, 0, 0, 0])
    runner = _fresh_cluster(FakeRunner())
    runner._rules.insert(
        0,
        (
            ("kubectl", "apply", "-f", "-", "--server-side"),
            lambda argv, **_: CompletedCommand(argv=tuple(argv), returncode=next(results)),
        ),
    )
    app_ctx.runner = runner
    slept = []
    assert olm.ensure_installed(app_ctx, sleep=slept.append) is True
    assert slept == [olm.OLM_APPLY_RETRY_SECONDS]


def test_an_apply_that_keeps_failing_is_fatal_with_kubectls_error(app_ctx) -> None:
    runner = FakeRunner()
    runner.ok("kubectl cluster-info")
    runner.fail(["kubectl", "get", "crd", olm.SUBSCRIPTION_CRD])
    runner.fail("kubectl apply", stderr="the server rejected our request")
    app_ctx.runner = runner

    with pytest.raises(AapDemoError) as excinfo:
        olm.ensure_installed(app_ctx, sleep=lambda _s: None)
    assert excinfo.value.message == "Could not apply OLM namespaces"
    assert "the server rejected our request" in (excinfo.value.hint or "")
    assert len(_applied(runner)) == 1 + olm.OLM_APPLY_RETRIES


def test_olm_that_never_becomes_ready_times_out_with_a_next_step(app_ctx) -> None:
    runner = _fresh_cluster(FakeRunner(), phase="Installing")
    app_ctx.runner = runner
    slept = []

    with pytest.raises(AapDemoError) as excinfo:
        olm.ensure_installed(app_ctx, sleep=slept.append)
    assert "did not become ready" in excinfo.value.message
    assert "kubectl get pods -n olm" in (excinfo.value.hint or "")
    assert len(slept) == olm.OLM_READY_ATTEMPTS


def test_unreachable_cluster_fails_before_applying_anything(app_ctx) -> None:
    runner = FakeRunner().fail("kubectl cluster-info")
    app_ctx.runner = runner
    with pytest.raises(AapDemoError) as excinfo:
        olm.ensure_installed(app_ctx)
    assert "not connected to cluster" in excinfo.value.message
    assert not _applied(runner)


# ---------------------------------------------------------------------------
# CSV waits
# ---------------------------------------------------------------------------


def test_find_csv_picks_the_aap_operator_row(app_ctx) -> None:
    runner = FakeRunner().ok(
        "kubectl get csv",
        stdout=(
            "NAME                      DISPLAY  VERSION  PHASE\n"
            "other-operator.v1.0.0     Other    1.0.0    Succeeded\n"
            "aap-operator.v2.7.0-0.1   AAP      2.7.0    Installing\n"
        ),
    )
    app_ctx.runner = runner
    assert olm.find_csv(app_ctx, NS) == "aap-operator.v2.7.0-0.1"


def test_wait_for_csv_returns_empty_on_timeout(app_ctx) -> None:
    """Ten minutes of nothing must not read as success (R5)."""
    clock = Clock()
    app_ctx.runner = FakeRunner().ok("kubectl get csv", stdout="")
    assert (
        olm.wait_for_csv(app_ctx, NS, attempts=3, interval=1, sleep=clock.sleep, clock=clock) == ""
    )


def test_wait_for_csv_returns_the_name_once_it_appears(app_ctx) -> None:
    clock = Clock()
    rows = iter(["", "", "aap-operator.v2.7.0 AAP 2.7.0 Installing"])
    runner = FakeRunner()
    runner.register(
        "kubectl get csv",
        lambda argv: CompletedCommand(argv=argv, returncode=0, stdout=next(rows, "")),
    )
    app_ctx.runner = runner
    assert (
        olm.wait_for_csv(app_ctx, NS, attempts=10, interval=1, sleep=clock.sleep, clock=clock)
        == "aap-operator.v2.7.0"
    )


def test_csv_succeeded_wait_reports_its_result_instead_of_swallowing_it(app_ctx) -> None:
    app_ctx.runner = FakeRunner().fail("kubectl wait")
    assert olm.wait_csv_succeeded(app_ctx, NS, "aap-operator.v2.7.0") is False
    app_ctx.runner = FakeRunner().ok("kubectl wait")
    assert olm.wait_csv_succeeded(app_ctx, NS, "aap-operator.v2.7.0") is True


def test_manifests_are_applied_on_stdin_not_from_a_temp_file(app_ctx) -> None:
    runner = FakeRunner().ok("kubectl apply -f -")
    app_ctx.runner = runner
    olm.apply_catalogsource(app_ctx, NS, "4.22")
    olm.apply_operatorgroup(app_ctx, NS)
    olm.apply_subscription(app_ctx, NS, "stable-2.7")
    assert [c.argv for c in runner.calls] == [("kubectl", "apply", "-f", "-")] * 3
    assert all("kind:" in (c.input or "") for c in runner.calls)


@pytest.mark.parametrize(
    ("kind", "apply"),
    [
        ("CatalogSource", lambda ctx: olm.apply_catalogsource(ctx, NS, "4.22")),
        ("OperatorGroup", lambda ctx: olm.apply_operatorgroup(ctx, NS)),
        ("Subscription", lambda ctx: olm.apply_subscription(ctx, NS, "stable-2.7")),
    ],
)
def test_a_rejected_manifest_stops_the_deploy(app_ctx, kind, apply) -> None:
    app_ctx.runner = FakeRunner().fail("kubectl apply -f -", stderr="forbidden")
    with pytest.raises(AapDemoError, match=f"Could not apply the {kind}") as caught:
        apply(app_ctx)
    assert caught.value.hint == "forbidden"
