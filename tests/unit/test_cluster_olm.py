"""``cluster/olm.py`` — install from packaged manifests, idempotency, CSV waits."""

from __future__ import annotations

import pytest
import yaml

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
# CSV waits — the Subscription names the CSV, not the first listing row (#296)
# ---------------------------------------------------------------------------

SUB_READ = "kubectl get subscription ansible-automation-platform"


def _subscription(runner: FakeRunner, *statuses: str) -> FakeRunner:
    """Register the Subscription status read; each call returns the next pair."""
    rows = iter(statuses)
    return runner.register(
        SUB_READ,
        lambda argv: CompletedCommand(
            argv=argv, returncode=0, stdout=next(rows, statuses[-1] if statuses else "")
        ),
    )


def _csv_exists(runner: FakeRunner, name: str) -> FakeRunner:
    return runner.register(
        ["kubectl", "get", "csv", name],
        lambda argv: CompletedCommand(argv=argv, returncode=0),
    )


def test_the_subscription_name_matches_the_rendered_manifest() -> None:
    """``SUBSCRIPTION_NAME`` is read by name; the packaged manifest decides it."""
    rendered = yaml.safe_load(olm.render_subscription(NS, "stable-2.7"))
    assert rendered["metadata"]["name"] == olm.SUBSCRIPTION_NAME


def test_subscription_csvs_reads_both_status_fields(app_ctx) -> None:
    app_ctx.runner = FakeRunner().ok(SUB_READ, stdout="aap-operator.v2.7.0,aap-operator.v2.6.0")
    assert olm.subscription_csvs(app_ctx, NS) == ("aap-operator.v2.7.0", "aap-operator.v2.6.0")


def test_subscription_csvs_reads_empty_before_the_subscription_exists(app_ctx) -> None:
    app_ctx.runner = FakeRunner().fail(SUB_READ, stderr="not found")
    assert olm.subscription_csvs(app_ctx, NS) == ("", "")


def test_subscription_csvs_tolerates_a_half_filled_status(app_ctx) -> None:
    app_ctx.runner = FakeRunner().ok(SUB_READ, stdout="aap-operator.v2.7.0,")
    assert olm.subscription_csvs(app_ctx, NS) == ("aap-operator.v2.7.0", "")


def test_wait_for_csv_returns_empty_on_timeout(app_ctx) -> None:
    """Ten minutes of nothing must not read as success (R5)."""
    clock = Clock()
    app_ctx.runner = FakeRunner().fail(SUB_READ, stderr="not found")
    assert (
        olm.wait_for_csv(app_ctx, NS, attempts=3, interval=1, sleep=clock.sleep, clock=clock) == ""
    )


def test_wait_for_csv_returns_the_subscription_csv_once_it_exists(app_ctx) -> None:
    """A fresh deploy: the Subscription resolves, then the CSV object appears."""
    clock = Clock()
    runner = FakeRunner()
    _subscription(runner, "", "", "aap-operator.v2.7.0,aap-operator.v2.7.0")
    _csv_exists(runner, "aap-operator.v2.7.0")
    app_ctx.runner = runner
    assert (
        olm.wait_for_csv(app_ctx, NS, attempts=10, interval=1, sleep=clock.sleep, clock=clock)
        == "aap-operator.v2.7.0"
    )


def test_a_channel_switch_waits_for_the_new_csv(app_ctx) -> None:
    """The #296 repro: 2.6 deployed, channel set to 2.7, ``--force`` redeploy.

    The first poll still sees the old channel's CSV because OLM has not
    reconciled yet, and the old CSV exists and is Succeeded — neither may
    satisfy the wait. The bare ``kubectl get csv`` listing is deliberately not
    registered: a regression to first-row matching fails on the unregistered
    call instead of quietly picking the wrong operator.
    """
    clock = Clock()
    old, new = "aap-operator.v2.6.0", "aap-operator.v2.7.0"
    runner = FakeRunner()
    _subscription(runner, f"{old},{old}", f"{new},{old}")
    _csv_exists(runner, old)
    _csv_exists(runner, new)
    app_ctx.runner = runner
    assert (
        olm.wait_for_csv(
            app_ctx, NS, previous_csv=old, attempts=10, interval=1, sleep=clock.sleep, clock=clock
        )
        == new
    )


def test_a_same_channel_redeploy_accepts_after_one_confirmation(app_ctx) -> None:
    """Nothing to reconcile: the second consecutive read of the same CSV accepts."""
    clock = Clock()
    csv = "aap-operator.v2.7.0"
    runner = FakeRunner()
    _subscription(runner, f"{csv},{csv}")
    _csv_exists(runner, csv)
    app_ctx.runner = runner
    assert (
        olm.wait_for_csv(
            app_ctx,
            NS,
            previous_csv=csv,
            channel_changed=False,
            attempts=10,
            interval=1,
            sleep=clock.sleep,
            clock=clock,
        )
        == csv
    )
    prefix = tuple(SUB_READ.split())
    reads = [c for c in runner.calls if c.argv[: len(prefix)] == prefix]
    assert len(reads) == 2


def test_a_channel_switch_never_settles_on_the_previous_csv(app_ctx) -> None:
    """The #296 wait must time out rather than lock onto the previous CSV.

    Live finding on a loaded node: OLM took ~7 minutes to flip
    ``currentCSV`` after a channel switch (the OLM pods were
    restart-flapping), so any short confirmation window would accept the
    stale CSV again. With ``channel_changed`` the wait keeps polling to its
    budget and returns empty; the caller turns that into a hard error.
    """
    clock = Clock()
    old = "aap-operator.v2.6.0"
    runner = FakeRunner()
    _subscription(runner, f"{old},{old}")
    _csv_exists(runner, old)
    app_ctx.runner = runner
    assert (
        olm.wait_for_csv(
            app_ctx, NS, previous_csv=old, attempts=6, interval=1, sleep=clock.sleep, clock=clock
        )
        == ""
    )


@pytest.mark.parametrize(
    "row, expected",
    [
        ("", ("", "")),
        ("stable-2.6,old,older", ("stable-2.6", "old")),
        ("stable-2.6,,old", ("stable-2.6", "old")),
    ],
)
def test_subscription_snapshot(app_ctx, row, expected) -> None:
    app_ctx.runner = FakeRunner().ok(SUB_READ, stdout=row)
    assert olm.subscription_snapshot(app_ctx, NS) == expected
    assert "--ignore-not-found" in app_ctx.runner.calls[0].argv


def test_failed_snapshot_does_not_look_like_a_fresh_install(app_ctx) -> None:
    app_ctx.runner = FakeRunner().fail(SUB_READ, stderr="API unavailable")
    with pytest.raises(AapDemoError):
        olm.subscription_snapshot(app_ctx, NS)


def test_interrupted_confirmation_needs_two_new_reads(app_ctx) -> None:
    clock = Clock()
    runner = _subscription(FakeRunner(), "old,old", "", "old,old", "new,old")
    _csv_exists(runner, "old")
    _csv_exists(runner, "new")
    app_ctx.runner = runner
    assert (
        olm.wait_for_csv(
            app_ctx,
            NS,
            previous_csv="old",
            channel_changed=False,
            attempts=10,
            interval=1,
            sleep=clock.sleep,
            clock=clock,
        )
        == "new"
    )


def test_the_wait_keeps_going_until_the_named_csv_exists(app_ctx) -> None:
    """The Subscription can name a CSV before OLM has created the object."""
    clock = Clock()
    csv = "aap-operator.v2.7.0"
    runner = FakeRunner()
    _subscription(runner, f"{csv},{csv}")
    appearances = iter([False, True])
    runner.register(
        ["kubectl", "get", "csv", csv],
        lambda argv: CompletedCommand(argv=argv, returncode=0 if next(appearances, True) else 1),
    )
    app_ctx.runner = runner
    assert (
        olm.wait_for_csv(app_ctx, NS, attempts=10, interval=1, sleep=clock.sleep, clock=clock)
        == csv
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
