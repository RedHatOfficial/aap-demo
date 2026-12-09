"""OLM installation and the AAP operator's CatalogSource/OperatorGroup/Subscription.

Two halves:

* :func:`ensure_installed` ports ``addons/olm/deploy.sh``. Per the design's
  three-tier model ``olm`` is a **built-in**, not an addon, so it lands
  here rather than as an addon plugin — MicroShift ships no OLM and nothing
  else in the deploy path works without it.
* :func:`install_operator` ports the OLM half of ``deploy_latest``:
  render and apply the three manifests, wait for the
  catalog, wait for the CSV.

**The renderers below are structural on purpose.** Bash patches these manifests with
``sed`` on substrings. That is reproduced here as real YAML manipulation,
and the golden-file tests in
``tests/unit/test_olm_render.py`` pin every rendered document against what
bash's ``sed`` pipeline actually emits.

Two bash behaviors are preserved on purpose because they are *properties of
the sed*, not accidents of it:

* ``sed -e "s|namespace: aap|namespace: $NS|"`` on the Subscription has no
  ``g`` and is case-sensitive, so it never touches ``sourceNamespace:``. The
  YAML version sets ``metadata.namespace`` only, leaving ``sourceNamespace``
  at its hardcoded ``aap-operator``. That is a latent bug for a non-default
  namespace, but it is bash's behavior and fixing it is not in R6's brief.
* The OperatorGroup's ``s|- aap|- $NS|`` (no ``g``) rewrites the single
  ``targetNamespaces`` entry.

And **one is deliberately fixed**, exactly as R6 instructs: bash's
``s|channel: stable-2.6|channel: $AAP_CHANNEL|`` is a dead substitution —
``config/olm/subscription.yaml`` has said ``stable-2.7`` since the 2.7 bump,
so asking for any other channel silently installed 2.7. :func:`render_subscription`
sets ``spec.channel`` to the requested channel unconditionally.
"""

from __future__ import annotations

import platform
import re
import time
from typing import Any, Callable, Dict, List, Optional

import yaml

from aap_demo import data
from aap_demo.core import waiting
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError
from aap_demo.exec import kubectl
from aap_demo.exec import operator_sdk as sdk

OLM_INSTALL_RETRIES = 2
OLM_INSTALL_RETRY_SECONDS = 15
SUBSCRIPTION_CRD = "subscriptions.operators.coreos.com"
OLM_NAMESPACE = "olm"
OPERATORS_NAMESPACE = "operators"
OLM_RELEASE_URL = (
    "https://github.com/operator-framework/operator-lifecycle-manager/releases/download/v0.28.0"
)
#: Ships with upstream OLM and cannot start on MicroShift, so bash removes it.
OPERATORHUB_CATALOG = "operatorhubio-catalog"

CSV_PREFIX = "aap-operator."
#: ``for i in $(seq 1 60)`` at 10s — ten minutes.
CSV_APPEAR_ATTEMPTS = 60
CSV_APPEAR_INTERVAL = 10
#: ``kubectl wait --timeout=600s``.
CSV_SUCCEED_TIMEOUT = 600

_INDEX_TAG_RE = re.compile(r"redhat-operator-index:v[0-9.]*")


# ---------------------------------------------------------------------------
# Manifest rendering
# ---------------------------------------------------------------------------


def _load(package: str, name: str) -> Dict[str, Any]:
    return yaml.safe_load(data.read(package, name))


def _dump(document: Dict[str, Any]) -> str:
    return yaml.safe_dump(document, sort_keys=False, default_flow_style=False)


def render_catalogsource(namespace: str, ocp_version: str) -> str:
    """``sed -e s|redhat-operator-index:v[0-9.]*|…| -e s|namespace: aap-operator|…|``."""
    document = _load(data.OLM, "catalogsource.yaml")
    document["metadata"]["namespace"] = namespace
    document["spec"]["image"] = _INDEX_TAG_RE.sub(
        f"redhat-operator-index:v{ocp_version}", document["spec"]["image"]
    )
    return _dump(document)


def render_operatorgroup(namespace: str) -> str:
    """``sed -e s|namespace: aap|…|g -e s|name: aap-og|…| -e s|- aap|…|``."""
    document = _load(data.OLM, "operatorgroup.yaml")
    document["metadata"]["name"] = f"{namespace}-og"
    document["metadata"]["namespace"] = namespace
    document["spec"]["targetNamespaces"] = [namespace]
    return _dump(document)


def render_subscription(namespace: str, channel: str) -> str:
    """``sed -e s|namespace: aap|…| -e s|channel: stable-2.6|…|`` — with R6's fix.

    ``sourceNamespace`` is untouched, matching the non-global, case-sensitive
    sed; ``spec.channel`` is set unconditionally, which the sed only *appeared*
    to do (see the module docstring).
    """
    document = _load(data.OLM, "subscription.yaml")
    document["metadata"]["namespace"] = namespace
    document["spec"]["channel"] = channel
    return _dump(document)


# ---------------------------------------------------------------------------
# OLM itself
# ---------------------------------------------------------------------------


def is_installed(ctx: AppContext) -> bool:
    return kubectl.exists(ctx.runner, "crd", SUBSCRIPTION_CRD)


def _manifest_install_is_ready(ctx: AppContext) -> bool:
    """Check the CRD and both OLM controllers for the Windows manifest path."""
    if not is_installed(ctx):
        return False
    return _wait_for_manifest_controllers(ctx).ok


def _wait_for_manifest_controllers(ctx: AppContext) -> Any:
    result = None
    for deployment in ("catalog-operator", "olm-operator"):
        result = ctx.runner.run(
            [
                "kubectl",
                "rollout",
                "status",
                f"deployment/{deployment}",
                "-n",
                OLM_NAMESPACE,
                "--timeout=120s",
            ]
        )
        if not result.ok:
            return result
    return result


def _delete_operatorhub_catalog(ctx: AppContext) -> None:
    kubectl.delete(ctx.runner, "catsrc", OPERATORHUB_CATALOG, "-n", OLM_NAMESPACE)


def _install_from_manifests(ctx: AppContext) -> Any:
    """Install OLM through kubectl when operator-sdk has no Windows binary.

    ``apply`` keeps retries safe after the CRD manifest has succeeded but the
    controller manifest failed. Server-side apply avoids storing each large
    CRD document in the last-applied annotation, which can exceed Kubernetes'
    annotation size limit.
    """
    crds_url = f"{OLM_RELEASE_URL}/crds.yaml"
    olm_url = f"{OLM_RELEASE_URL}/olm.yaml"
    installed_crds = ctx.runner.run(["kubectl", "apply", "--server-side", "-f", crds_url])
    if not installed_crds.ok:
        return installed_crds
    established = ctx.runner.run(
        [
            "kubectl",
            "wait",
            "--for=condition=Established",
            "--timeout=120s",
            f"crd/{SUBSCRIPTION_CRD}",
        ]
    )
    if not established.ok:
        return established
    applied_olm = ctx.runner.run(["kubectl", "apply", "--server-side", "-f", olm_url])
    if not applied_olm.ok:
        return applied_olm
    return _wait_for_manifest_controllers(ctx)


def ensure_installed(
    ctx: AppContext,
    *,
    which: Optional[Callable[[str], Optional[str]]] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Ports ``addons/olm/deploy.sh``'s deploy action.

    The odd-looking "install failed, but check the CRDs anyway" branch is
    bash's and is kept: ``operator-sdk olm install`` has an aggressive
    internal timeout and reports failure for installs that in fact completed.
    The native operator-sdk path keeps Bash's Subscription-CRD timeout
    tolerance. The Windows manifest path also requires both OLM controllers to
    complete their rollout before an existing CRD counts as installed.
    """
    import shutil

    resolve = which if which is not None else shutil.which

    if not kubectl.cluster_reachable(ctx.runner):
        raise AapDemoError(
            "kubectl not connected to cluster",
            hint="Make sure your cluster is running: crc start",
        )

    # operator-sdk does not provide a native Windows executable. Always use
    # kubectl-applied manifests on Windows, even if an unrelated shim or a
    # non-Windows copy happens to be discoverable on PATH.
    use_manifests = platform.system() == "Windows"
    if not use_manifests:
        sdk.ensure_available(ctx, which=resolve)

    already_installed = _manifest_install_is_ready(ctx) if use_manifests else is_installed(ctx)
    if already_installed:
        ctx.console.checkpoint("OLM is already installed")
        if not use_manifests:
            status = sdk.olm_status(ctx)
            for line in (status.stdout or "").splitlines()[:5]:
                if line.startswith("  "):
                    ctx.console.note(line.strip())
        return True

    # operator-sdk looks up the OLM release on GitHub, so a brief network problem
    # fails it within seconds.
    install = _install_from_manifests if use_manifests else sdk.olm_install
    installed = install(ctx)
    for _attempt in range(OLM_INSTALL_RETRIES):
        if installed.ok or (not use_manifests and is_installed(ctx)):
            break
        ctx.console.progress("OLM install failed. Trying again")
        sleep(OLM_INSTALL_RETRY_SECONDS)
        installed = install(ctx)

    if installed.ok:
        _delete_operatorhub_catalog(ctx)
        return True

    ctx.console.warn("OLM install may have issues")
    ctx.console.out("Check: operator-sdk olm status")
    if not use_manifests and is_installed(ctx):
        _delete_operatorhub_catalog(ctx)
        ctx.console.out("OLM CRDs are present — installation likely succeeded despite timeout.")
        return True

    ctx.console.out("ERROR: OLM installation incomplete.")
    if use_manifests:
        ctx.console.out(
            "Leaving OLM namespaces intact so a later run can safely retry the manifests."
        )
    else:
        ctx.console.out("Cleaning up OLM namespaces...")
        kubectl.delete(ctx.runner, "namespace", OLM_NAMESPACE)
        kubectl.delete(ctx.runner, "namespace", OPERATORS_NAMESPACE)
    raise AapDemoError(
        "OLM installation failed",
        hint=(
            f"{(installed.stderr or installed.stdout or '').strip()[-500:]}\n"
            "  OLM is required for AAP deployments. Check the network, then run "
            "aap-demo deploy again."
        ).strip(),
    )


# ---------------------------------------------------------------------------
# The AAP operator's OLM objects
# ---------------------------------------------------------------------------


def _apply(ctx: AppContext, kind: str, manifest: str) -> None:
    """Stop on a rejected manifest. A CSV left by an earlier install would pass the later waits."""
    applied = kubectl.apply_stdin(ctx.runner, manifest)
    if not applied.ok:
        raise AapDemoError(
            f"Could not apply the {kind}",
            hint=applied.stderr.strip() or "Check: kubectl get events -n aap-operator",
        )


def apply_catalogsource(ctx: AppContext, namespace: str, ocp_version: str) -> None:
    ctx.console.progress(f"Creating CatalogSource (OCP {ocp_version})")
    _apply(ctx, "CatalogSource", render_catalogsource(namespace, ocp_version))


def apply_operatorgroup(ctx: AppContext, namespace: str) -> None:
    ctx.console.progress("Creating OperatorGroup")
    _apply(ctx, "OperatorGroup", render_operatorgroup(namespace))


def apply_subscription(ctx: AppContext, namespace: str, channel: str) -> None:
    ctx.console.progress("Creating Subscription")
    _apply(ctx, "Subscription", render_subscription(namespace, channel))


def find_csv(ctx: AppContext, namespace: str) -> str:
    """``kubectl get csv | grep '^aap-operator\\.' | awk '{print $1}' | head -1``."""
    listing = ctx.runner.run(["kubectl", "get", "csv", "-n", namespace])
    if not listing.ok:
        return ""
    for line in listing.stdout.splitlines():
        if line.startswith(CSV_PREFIX):
            return line.split()[0]
    return ""


def wait_for_csv(
    ctx: AppContext,
    namespace: str,
    *,
    attempts: int = CSV_APPEAR_ATTEMPTS,
    interval: float = CSV_APPEAR_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Ports the ``for i in $(seq 1 60)`` CSV-appearance loop. Empty means timeout."""
    ctx.console.progress("Waiting for CSV to be created")

    def attempt(_n: int) -> str:
        return find_csv(ctx, namespace)

    def progress(n: int, _elapsed: float, _value: Any) -> None:
        ctx.events.progress(f"Waiting for CSV... ({n}/{attempts})")

    result = waiting.wait_for(
        attempt,
        timeout=attempts * interval,
        interval=interval,
        description="CSV created",
        on_attempt=progress,
        sleep=sleep,
        clock=clock,
    )
    if not result.ok:
        return ""
    ctx.console.progress(f"Found CSV: {result.value}")
    return str(result.value)


def wait_csv_succeeded(ctx: AppContext, namespace: str, csv_name: str) -> bool:
    """Ports the ``kubectl wait … || true`` on the CSV phase — without the ``|| true``.

    Bash discards this result, so a CSV that never reaches Succeeded
    looks identical to one that did and the failure only surfaces much later
    as a missing operator. The result is returned here and the caller warns.
    """
    ctx.console.progress("Waiting for CSV to reach Succeeded")
    result = ctx.runner.run(
        [
            "kubectl",
            "wait",
            "--for=jsonpath={.status.phase}=Succeeded",
            f"csv/{csv_name}",
            "-n",
            namespace,
            f"--timeout={CSV_SUCCEED_TIMEOUT}s",
        ]
    )
    return bool(result.ok)


__all__: List[str] = [
    "CSV_PREFIX",
    "apply_catalogsource",
    "apply_operatorgroup",
    "apply_subscription",
    "ensure_installed",
    "find_csv",
    "is_installed",
    "render_catalogsource",
    "render_operatorgroup",
    "render_subscription",
    "wait_csv_succeeded",
    "wait_for_csv",
]
