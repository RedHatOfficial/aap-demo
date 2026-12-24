"""OLM installation and the AAP operator's CatalogSource/OperatorGroup/Subscription.

Two halves:

* :func:`ensure_installed` installs upstream OLM from manifests shipped in
  the package, the same way on macOS, Linux and Windows (ADR-049). ``olm``
  is a **built-in**, not an addon: MicroShift ships no OLM and nothing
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
  ``g`` and is case-sensitive, so it never touched ``sourceNamespace:``, which
  stayed ``aap-operator`` for any namespace. The port fixes that: the
  Subscription points at the CatalogSource deploy creates in its own
  namespace.
* The OperatorGroup's ``s|- aap|- $NS|`` (no ``g``) rewrites the single
  ``targetNamespaces`` entry.

And **one is deliberately fixed**, exactly as R6 instructs: bash's
``s|channel: stable-2.6|channel: $AAP_CHANNEL|`` is a dead substitution —
``config/olm/subscription.yaml`` has said ``stable-2.7`` since the 2.7 bump,
so asking for any other channel silently installed 2.7. :func:`render_subscription`
sets ``spec.channel`` to the requested channel unconditionally.

The CSV wait is fixed too (#296). Bash's ``grep | head -1`` over
``kubectl get csv`` accepted the first AAP CSV in the namespace, so a channel
switch on a ``--force`` redeploy continued on the previous channel's
already-Succeeded CSV. :func:`wait_for_csv` follows the Subscription's
``status.currentCSV`` instead — the CSV OLM resolved for the channel that was
applied.
"""

from __future__ import annotations

import gzip
import hashlib
import re
import time
from importlib.resources import files
from typing import Any, Callable, Dict, List, Tuple

import yaml

from aap_demo import data
from aap_demo.core import waiting
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError
from aap_demo.exec import kubectl

#: Upstream OLM v0 release shipped in ``data/olm/upstream`` (ADR-049). It is
#: the version ``operator-sdk olm install`` put on macOS and Linux before.
OLM_VERSION = "0.28.0"
#: sha256 of the release's ``crds.yaml`` and ``olm.yaml``, uncompressed, as
#: downloaded from github.com/operator-framework/operator-lifecycle-manager.
OLM_MANIFEST_SHA256 = {
    # pragma: allowlist nextline secret
    "crds.yaml": "bac6ac8812e4113675a0c5b47c2ea53250c5736179e0072fb65dcf9355a88341",
    # pragma: allowlist nextline secret
    "olm.yaml": "08be45b5a68461e7320020d6d33db09fd17e44858db2b7422ea1b9777c2a3919",
}
OLM_APPLY_RETRIES = 2
OLM_APPLY_RETRY_SECONDS = 15
#: OLM's controllers, and the packageserver CSV they create, within ten minutes.
OLM_READY_ATTEMPTS = 60
OLM_READY_PAUSE_SECONDS = 10
OLM_DEPLOYMENTS = ("olm-operator", "catalog-operator")
CRD_ESTABLISHED_SECONDS = 120
SUBSCRIPTION_CRD = "subscriptions.operators.coreos.com"
OLM_NAMESPACE = "olm"
OPERATORS_NAMESPACE = "operators"
#: Ships with upstream OLM, pulls ``catalog:latest`` and cannot start on
#: MicroShift, so it is left out of the applied manifest.
OPERATORHUB_CATALOG = "operatorhubio-catalog"
#: Set on the ``olm`` and ``operators`` namespaces aap-demo creates, so an
#: install of ours that stopped part way is told apart from anyone else's OLM,
#: and on the AAP CatalogSource, OperatorGroup and Subscription, which
#: ``clean`` deletes only when they carry it.
MANAGED_BY_LABEL = "app.kubernetes.io/managed-by"
MANAGED_BY = "aap-demo"
MANAGED_SELECTOR = f"{MANAGED_BY_LABEL}={MANAGED_BY}"
#: catalog-operator's image for ConfigMap catalogs. OLM 0.28.0 names it by the
#: mutable ``latest`` tag; this is the digest that tag has had since 2023-09-05.
CONFIGMAP_SERVER_IMAGE = (
    "quay.io/operator-framework/configmap-operator-registry"
    "@sha256:3e259e1e339ad9d388cb611745312ae1c0390c9338bfd6d9965811e1978d9d1c"
)

CSV_PREFIX = "aap-operator."
#: The Subscription deploy creates, under the name ``data/olm/subscription.yaml``
#: ships. :func:`wait_for_csv` reads it by name; a test pins the constant to
#: the rendered manifest.
SUBSCRIPTION_NAME = "ansible-automation-platform"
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


def _mark_ours(document: Dict[str, Any]) -> Dict[str, Any]:
    document.setdefault("metadata", {}).setdefault("labels", {})[MANAGED_BY_LABEL] = MANAGED_BY
    return document


def render_catalogsource(namespace: str, ocp_version: str) -> str:
    """``sed -e s|redhat-operator-index:v[0-9.]*|…| -e s|namespace: aap-operator|…|``."""
    document = _load(data.OLM, "catalogsource.yaml")
    document["metadata"]["namespace"] = namespace
    document["spec"]["image"] = _INDEX_TAG_RE.sub(
        f"redhat-operator-index:v{ocp_version}", document["spec"]["image"]
    )
    return _dump(_mark_ours(document))


def render_operatorgroup(namespace: str) -> str:
    """``sed -e s|namespace: aap|…|g -e s|name: aap-og|…| -e s|- aap|…|``."""
    document = _load(data.OLM, "operatorgroup.yaml")
    document["metadata"]["name"] = f"{namespace}-og"
    document["metadata"]["namespace"] = namespace
    document["spec"]["targetNamespaces"] = [namespace]
    return _dump(_mark_ours(document))


def render_subscription(namespace: str, channel: str) -> str:
    """``sed -e s|namespace: aap|…| -e s|channel: stable-2.6|…|`` — with two fixes.

    ``spec.channel`` is set unconditionally, which the sed only *appeared* to
    do, and ``spec.sourceNamespace`` is the namespace the CatalogSource is
    created in, which the sed never changed (see the module docstring).
    """
    document = _load(data.OLM, "subscription.yaml")
    document["metadata"]["namespace"] = namespace
    document["spec"]["channel"] = channel
    document["spec"]["sourceNamespace"] = namespace
    return _dump(_mark_ours(document))


# ---------------------------------------------------------------------------
# OLM itself
# ---------------------------------------------------------------------------


def is_installed(ctx: AppContext) -> bool:
    """Any OLM: ours, or the one OpenShift ships, which is never replaced."""
    return kubectl.exists(ctx.runner, "crd", SUBSCRIPTION_CRD)


def upstream_manifest(name: str) -> str:
    """One of the shipped OLM manifests, checked against its pinned sha256."""
    packed = files(data.OLM).joinpath("upstream").joinpath(f"{name}.gz").read_bytes()
    raw = gzip.decompress(packed)
    digest = hashlib.sha256(raw).hexdigest()
    if digest != OLM_MANIFEST_SHA256[name]:
        raise AapDemoError(
            f"The packaged OLM {name} does not match its checksum",
            hint="Reinstall aap-demo: pipx install --force aap-demo",
        )
    return raw.decode("utf-8")


def controller_documents() -> List[Dict[str, Any]]:
    """``olm.yaml`` without ``operatorhubio-catalog``, its namespaces labelled as ours."""
    documents = []
    for doc in yaml.safe_load_all(upstream_manifest("olm.yaml")):
        if not doc:
            continue
        metadata = doc.setdefault("metadata", {})
        if doc.get("kind") == "CatalogSource" and metadata.get("name") == OPERATORHUB_CATALOG:
            continue
        if doc.get("kind") == "Namespace":
            metadata.setdefault("labels", {})[MANAGED_BY_LABEL] = MANAGED_BY
        if doc.get("kind") == "Deployment":
            _pin_configmap_server_image(doc)
        documents.append(doc)
    return documents


def _pin_configmap_server_image(deployment: Dict[str, Any]) -> None:
    for container in deployment["spec"]["template"]["spec"]["containers"]:
        container["args"] = [
            f"--configmapServerImage={CONFIGMAP_SERVER_IMAGE}"
            if str(arg).startswith("--configmapServerImage=")
            else arg
            for arg in container.get("args") or []
        ]


def crd_names() -> List[str]:
    """Every CRD in the packaged ``crds.yaml``."""
    return [
        doc["metadata"]["name"]
        for doc in yaml.safe_load_all(upstream_manifest("crds.yaml"))
        if doc and doc.get("kind") == "CustomResourceDefinition"
    ]


#: What deploy creates for the AAP operator and ``clean`` removes, in order.
#: The Subscription goes first so OLM does not reinstall the CSV meanwhile;
#: its InstallPlans are owned by it and go with it.
AAP_OLM_RESOURCES = (
    SUBSCRIPTION_CRD,
    "catalogsources.operators.coreos.com",
    "operatorgroups.operators.coreos.com",
)


def _wait_for_crds(ctx: AppContext) -> None:
    """All of OLM's CRDs, not only the Subscription one, before its controllers start."""
    waited = kubectl.run(
        ctx.runner,
        "wait",
        "--for=condition=Established",
        *(f"crd/{name}" for name in crd_names()),
        f"--timeout={CRD_ESTABLISHED_SECONDS}s",
    )
    if not waited.ok:
        raise AapDemoError(
            f"OLM's CRDs were not established within {CRD_ESTABLISHED_SECONDS} seconds",
            hint=(
                f"{(waited.stderr or waited.stdout or '').strip()[-500:]}\n"
                "Check them with: kubectl get crd | grep operators.coreos.com. "
                "Then run aap-demo deploy again; it continues the install."
            ).strip(),
        )


def _dump_all(documents: List[Dict[str, Any]]) -> str:
    return yaml.safe_dump_all(documents, sort_keys=False)


def _ours_incomplete(ctx: AppContext) -> bool:
    """An earlier install of ours stopped before OLM was ready.

    Only a labelled ``olm`` namespace is ours. It is applied first, so an
    install that stopped after the CRDs is found too.
    """
    owner = kubectl.jsonpath(
        ctx.runner,
        "namespace",
        OLM_NAMESPACE,
        path="{.metadata.labels.app\\.kubernetes\\.io/managed-by}",
    )
    if owner != MANAGED_BY:
        return False
    return _packageserver_phase(ctx) != "Succeeded"


def _packageserver_phase(ctx: AppContext) -> str:
    return kubectl.jsonpath(
        ctx.runner, "csv", "packageserver", "-n", OLM_NAMESPACE, path="{.status.phase}"
    )


def _apply_olm(ctx: AppContext, manifest: str, what: str, sleep: Callable[[float], None]) -> None:
    """Server-side apply: the CRDs are too large for client-side annotations."""
    applied = kubectl.apply_stdin(ctx.runner, manifest, "--server-side", "--force-conflicts")
    for _attempt in range(OLM_APPLY_RETRIES):
        if applied.ok:
            return
        ctx.console.progress(f"Applying {what} failed. Trying again")
        sleep(OLM_APPLY_RETRY_SECONDS)
        applied = kubectl.apply_stdin(ctx.runner, manifest, "--server-side", "--force-conflicts")
    if not applied.ok:
        raise AapDemoError(
            f"Could not apply OLM {what}",
            hint=(applied.stderr or applied.stdout or "").strip()[-500:] or None,
        )


def _wait_ready(ctx: AppContext, sleep: Callable[[float], None]) -> None:
    """Both controllers available, then the packageserver CSV Succeeded."""
    ctx.console.progress("Waiting for the OLM controllers")
    for _attempt in range(OLM_READY_ATTEMPTS):
        rolled = ctx.runner.run(
            [
                "kubectl",
                "wait",
                "--for=condition=Available",
                *(f"deployment/{name}" for name in OLM_DEPLOYMENTS),
                "-n",
                OLM_NAMESPACE,
                f"--timeout={OLM_READY_PAUSE_SECONDS}s",
            ]
        )
        if rolled.ok and _packageserver_phase(ctx) == "Succeeded":
            return
        sleep(OLM_READY_PAUSE_SECONDS)
    minutes = OLM_READY_ATTEMPTS * OLM_READY_PAUSE_SECONDS * 2 // 60
    raise AapDemoError(
        f"OLM did not become ready within about {minutes} minutes",
        hint=(
            f"Check the OLM pods: kubectl get pods -n {OLM_NAMESPACE}. "
            "Then run aap-demo deploy again; it continues the install."
        ),
    )


def ensure_installed(ctx: AppContext, *, sleep: Callable[[float], None] = time.sleep) -> bool:
    """Install upstream OLM from the packaged manifests, on every platform (ADR-049).

    A cluster whose Subscription CRD exists already has an OLM, possibly
    OpenShift's own, and is left alone. The one exception is an install of
    ours that stopped part way: the ``olm`` namespace carries our label but
    the packageserver CSV never succeeded. Applying again is safe, since
    server-side apply only changes what differs.
    """
    if not kubectl.cluster_reachable(ctx.runner):
        raise AapDemoError(
            "kubectl not connected to cluster",
            hint="Make sure your cluster is running: crc start",
        )

    if is_installed(ctx) and not _ours_incomplete(ctx):
        ctx.console.checkpoint("OLM is already installed")
        return True

    ctx.console.progress(f"Installing OLM {OLM_VERSION}")
    controllers = controller_documents()
    namespaces = [doc for doc in controllers if doc["kind"] == "Namespace"]
    _apply_olm(ctx, _dump_all(namespaces), "namespaces", sleep)
    _apply_olm(ctx, upstream_manifest("crds.yaml"), "CRDs", sleep)
    _wait_for_crds(ctx)
    _apply_olm(ctx, _dump_all(controllers), "controllers", sleep)
    _wait_ready(ctx, sleep)
    # Releases before this one installed OLM with operator-sdk, which created it.
    _delete_operatorhub_catalog(ctx)
    return True


def _delete_operatorhub_catalog(ctx: AppContext) -> None:
    kubectl.delete(
        ctx.runner, "catsrc", OPERATORHUB_CATALOG, "-n", OLM_NAMESPACE, "--ignore-not-found"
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


def subscription_csvs(ctx: AppContext, namespace: str) -> Tuple[str, str]:
    """The AAP Subscription's ``(currentCSV, installedCSV)``.

    ``currentCSV`` is the CSV OLM resolved for the channel the Subscription
    asks for; ``installedCSV`` is the one that finished installing. Either is
    empty while the Subscription is missing or has no status yet, which is how
    a fresh deploy reads.
    """
    current, _, installed = kubectl.jsonpath(
        ctx.runner,
        "subscription",
        SUBSCRIPTION_NAME,
        "-n",
        namespace,
        path="{.status.currentCSV},{.status.installedCSV}",
    ).partition(",")
    return current, installed


def subscription_snapshot(ctx: AppContext, namespace: str) -> Tuple[str, str]:
    """Read channel and prior CSV together before changing the Subscription.

    Only a missing resource is a fresh install. Propagate API errors so a failed
    read cannot accidentally disable the channel-switch guard.
    """
    result = ctx.runner.run(
        [
            "kubectl",
            "get",
            "subscription",
            SUBSCRIPTION_NAME,
            "-n",
            namespace,
            "--ignore-not-found",
            "-o",
            "jsonpath={.spec.channel},{.status.currentCSV},{.status.installedCSV}",
        ]
    )
    result.check()
    row = result.stdout.strip()
    if not row:
        return "", ""
    channel, current, installed = row.split(",", 2)
    return channel, current or installed


def wait_for_csv(
    ctx: AppContext,
    namespace: str,
    *,
    previous_csv: str = "",
    channel_changed: bool = True,
    attempts: int = CSV_APPEAR_ATTEMPTS,
    interval: float = CSV_APPEAR_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Wait for the CSV the Subscription names. Empty means timeout.

    The bash wait took the first AAP CSV in the namespace, so a ``--force``
    redeploy on a new channel continued on the previous channel's
    already-Succeeded CSV (#296). The Subscription's ``status.currentCSV`` is
    the CSV OLM resolved for the applied channel, so the wait follows that,
    and only once the CSV object exists.

    ``previous_csv`` is the ``currentCSV`` the caller read before re-applying
    the Subscription, and ``channel_changed`` says whether the re-apply moved
    to a different ``spec.channel``. The two modes differ in how they treat a
    read that still names ``previous_csv``:

    * ``channel_changed`` (the default): never accept it. OLM's resolution of
      a new channel lags the spec change by an indeterminate amount — live
      testing saw ~7 minutes on a small node while the OLM pods were
      restart-flapping — and no confirmation window can tell "still
      resolving" from "nothing to do". The wait runs to its budget and
      returns empty, which the caller turns into a hard error; settling on
      the previous channel's CSV is exactly the #296 failure.
    * not ``channel_changed``: a same-channel redeploy has nothing to
      reconcile, so a CSV equal to ``previous_csv`` is accepted after two
      consecutive polls confirming the read is stable.
    """
    ctx.console.progress("Waiting for CSV to be created")
    confirmed_previous = 0

    def attempt(_n: int) -> str:
        nonlocal confirmed_previous
        current, _installed = subscription_csvs(ctx, namespace)
        if not current:
            confirmed_previous = 0
            return ""
        if current == previous_csv:
            if channel_changed:
                return ""
            confirmed_previous += 1
            if confirmed_previous < 2:
                return ""
        else:
            confirmed_previous = 0
        if not kubectl.exists(ctx.runner, "csv", current, "-n", namespace):
            return ""
        return current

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
    "is_installed",
    "render_catalogsource",
    "render_operatorgroup",
    "render_subscription",
    "subscription_csvs",
    "subscription_snapshot",
    "wait_csv_succeeded",
    "wait_for_csv",
]
