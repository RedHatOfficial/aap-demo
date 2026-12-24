"""CSV resolution against a real cluster — the #296 regression, live.

Two kinds of test here:

1. **Read-only against a deployed AAP** — ``subscription_csvs()`` and
   ``wait_for_csv()`` must return exactly the CSV the Subscription names.
   Skipped when nothing is deployed, so the file is useful on a bare cluster.
2. **A live channel switch** — the #296 scenario end-to-end: install on
   ``CHANNEL_FIRST``, re-apply the Subscription on ``CHANNEL_SECOND``, and the
   wait must resolve to the new CSV even while the old one is still in the
   namespace (and still first in ``kubectl get csv`` sorted order — the
   ``head -1`` trap). Creates and deletes its own scratch namespace;
   cleans up after itself.

The switch test is the expensive one — a catalog sync, an operator install
and a channel switch. Minutes on a warm CRC, longer on a cold one. Like the
rest of the integration suite it is deselected by default; run it explicitly
with ``pytest -m integration tests/integration/test_olm_live.py`` after
touching the OLM wait path. If a channel is retired from the catalog, update
the ``CHANNEL_*`` constants below.
"""

from __future__ import annotations

import time
import uuid
from typing import List

import pytest

from aap_demo.cluster import catalog_signature, olm, pull_secret, scc
from aap_demo.cluster import namespace as ns_mod
from aap_demo.core.context import AppContext
from aap_demo.exec import kubectl

from .conftest import TEST_NAMESPACE

pytestmark = pytest.mark.integration

DEFAULT_NAMESPACE = "aap-operator"
CATALOG_CHANNEL = "4.22"
CHANNEL_FIRST = "stable-2.6"
CHANNEL_SECOND = "stable-2.7"


def _aap_csvs(ctx: AppContext, ns: str) -> List[str]:
    """CSV names in *ns*, in ``kubectl get csv`` (sorted) order."""
    done = ctx.runner.run(["kubectl", "get", "csv", "-n", ns, "-o", "name"])
    if not done.ok:
        return []
    return [
        line.split("/")[-1]
        for line in done.stdout.splitlines()
        if "aap-operator" in line and line.strip()
    ]


@pytest.fixture
def deployed_csv(live_ctx: AppContext) -> str:
    """The CSV the deployed AAP's Subscription names; skip when absent."""
    current, _ = olm.subscription_csvs(live_ctx, DEFAULT_NAMESPACE)
    if not current:
        pytest.skip(f"no AAP Subscription in {DEFAULT_NAMESPACE} — run a deploy first")
    return current


def test_live_subscription_csvs_read_the_real_status(
    live_ctx: AppContext, deployed_csv: str
) -> None:
    """subscription_csvs() parses the live Subscription's status correctly."""
    current, installed = olm.subscription_csvs(live_ctx, DEFAULT_NAMESPACE)
    assert current == deployed_csv
    # Cross-check against the raw jsonpath the function itself uses.
    raw = kubectl.jsonpath(
        live_ctx.runner,
        "subscription",
        olm.SUBSCRIPTION_NAME,
        "-n",
        DEFAULT_NAMESPACE,
        path="{.status.currentCSV},{.status.installedCSV}",
    )
    assert current == raw.partition(",")[0]
    print(f"\nlive: currentCSV={current} installedCSV={installed}")


def test_live_wait_for_csv_returns_the_named_csv(live_ctx: AppContext, deployed_csv: str) -> None:
    """wait_for_csv() returns exactly the CSV the live Subscription names."""
    csv = olm.wait_for_csv(live_ctx, DEFAULT_NAMESPACE, attempts=5, interval=2)
    assert csv == deployed_csv, (
        f"wait_for_csv returned {csv!r}, subscription names {deployed_csv!r}"
    )
    assert kubectl.exists(live_ctx.runner, "csv", csv, "-n", DEFAULT_NAMESPACE)
    print(f"\nlive: wait_for_csv -> {csv}")


def test_channel_switch_does_not_lock_onto_previous_csv(live_ctx: AppContext) -> None:
    """The #296 scenario: switch channels, the wait must follow currentCSV.

    Installs the operator on ``CHANNEL_FIRST`` in a scratch namespace, waits
    for its CSV, then re-applies the Subscription on ``CHANNEL_SECOND`` —
    exactly what ``deploy.run()`` does on a ``--force`` redeploy with a new
    channel. The old bash-era logic (first ``aap-operator.*`` CSV, ``head
    -1``) would accept the previous channel's CSV that is still in the
    namespace, and a confirmation window alone is not safe either: live
    testing showed OLM leaving ``currentCSV`` on the old channel for ~7
    minutes under load. The fix waits in strict mode — only a different CSV
    is acceptable, or the wait times out and deploy fails loudly.
    """
    # Never delete a pre-existing namespace or another run's resources.
    ns = f"{TEST_NAMESPACE}-switch-{uuid.uuid4().hex[:10]}"
    live_ctx.runner.run(["kubectl", "create", "namespace", ns]).check()
    try:
        # Scope SCC grants to this namespace so deleting it also removes
        # the grants. Deployment's shared cluster bindings outlive namespaces.
        ns_mod.label(live_ctx, ns).check()
        for grant in scc.SCCS:
            live_ctx.runner.run(
                [
                    "kubectl",
                    "create",
                    "rolebinding",
                    f"test-{grant}",
                    "-n",
                    ns,
                    f"--clusterrole=system:openshift:scc:{grant}",
                    f"--group={scc.group_for(ns)}",
                ]
            ).check()
        pull_secret.ensure(live_ctx, ns)
        olm.apply_catalogsource(live_ctx, ns, CATALOG_CHANNEL)
        outcome = catalog_signature.wait_for_catalog_ready(
            live_ctx, ns, sleep=time.sleep, clock=time.monotonic
        )
        assert outcome.ok, f"catalog not ready: {outcome.outcome} {outcome.detail}"
        olm.apply_operatorgroup(live_ctx, ns)
        olm.apply_subscription(live_ctx, ns, CHANNEL_FIRST)

        # Wait until the Subscription names the first channel's CSV.
        old_current = ""
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline and not old_current:
            old_current, _ = olm.subscription_csvs(live_ctx, ns)
            if not old_current:
                time.sleep(5)
        assert old_current, f"no currentCSV for {CHANNEL_FIRST} within 300s"
        print(f"\n{CHANNEL_FIRST} phase: currentCSV={old_current}")

        # The channel switch, exactly as deploy.py does it on --force.
        prior_channel, previous = olm.subscription_snapshot(live_ctx, ns)
        assert (prior_channel, previous) == (CHANNEL_FIRST, old_current)
        olm.apply_subscription(live_ctx, ns, CHANNEL_SECOND)
        # Strict mode with deploy's own budget: the switch must resolve to a
        # different CSV or the wait times out — never settle on old_current.
        new_csv = olm.wait_for_csv(live_ctx, ns, previous_csv=old_current, channel_changed=True)
        after_current, after_installed = olm.subscription_csvs(live_ctx, ns)
        csvs_after = _aap_csvs(live_ctx, ns)
        head1_after = csvs_after[0] if csvs_after else "(none)"

        print(
            f"\nafter switch: new={new_csv} currentCSV={after_current} "
            f"installed={after_installed} head1={head1_after}"
        )

        assert new_csv, f"wait_for_csv timed out after the channel switch to {CHANNEL_SECOND}"
        assert new_csv != old_current, f"wait locked onto the previous CSV {old_current}"
        assert new_csv == after_current, "wait did not return the CSV the Subscription names"
    finally:
        live_ctx.runner.run(["kubectl", "delete", "namespace", ns, "--wait=false"]).check()
