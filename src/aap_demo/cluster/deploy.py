"""The deploy orchestration — one entry point ``cli/`` and ``gui/`` share.

Ports ``cmd_deploy`` and ``deploy_latest``
 as one ordered sequence. The order is bash's and is
not rearranged, except
for the NFS step, which bash leaves to ``create``:

    OVN → disk space → NFS storage → namespace (SCCs, PSA, pull secret) → CoreDNS →
    signature policy → CatalogSource → catalog wait → OperatorGroup →
    Subscription → CSV appears → CSV Succeeded → AAP CR → gateway patch →
    readiness

Two things bash does here are deliberately **not** ported:

* ``_load_local_cache``. It is removed
  from the deploy path outright — image caching becomes a day-2 operation
 and the deploy path stops branching on whether an addon is enabled.
* ``_aap_demo_run_addon_wire``. Addon wiring belongs to
  the addon registry, not the deploy path.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from aap_demo.addons.common import gateway
from aap_demo.cluster import aap as aap_mod
from aap_demo.cluster import bootstrap, catalog_signature, coredns, olm, runtime, subscription
from aap_demo.cluster import namespace as namespace_mod
from aap_demo.cluster import pull_secret as pull_secret_mod
from aap_demo.core.console import format_elapsed
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, ClusterUnreachableError, env_number
from aap_demo.core.paths import user_home
from aap_demo.exec import kubectl
from aap_demo.exec import ssh as ssh_mod
from aap_demo.infra import crc as infra_crc
from aap_demo.infra import ocp_version

#: ``_check_disk_space`` thresholds.
DISK_ERROR_PERCENT = 95
DISK_WARN_PERCENT = 80

#: ``_wait_for_ovn_ready``.
OVN_NAMESPACE = "openshift-ovn-kubernetes"
OVN_TIMEOUT_SECONDS = 180
OVN_POLL_SECONDS = 5


@dataclass
class DeployResult:
    aap_name: str = ""
    csv: str = ""
    route: str = ""
    ready: bool = False
    skipped_existing: bool = False
    trust_pending: bool = False
    warnings: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "aap_name": self.aap_name,
            "csv": self.csv,
            "route": self.route,
            "ready": self.ready,
            "skipped_existing": self.skipped_existing,
            "warnings": list(self.warnings),
        }


def check_disk_space(ctx: AppContext) -> bool:
    """Ports ``_check_disk_space`` — False means "stop, the VM is out of room".

    Any inability to read the figure is *not* a failure: bash returns 0 when
    the SSH probe produces nothing, because a deploy should not be blocked by
    a diagnostic that could not run.
    """
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        return True
    result = ssh_mod.exec_remote(
        ctx.runner,
        key,
        "bash",
        "-c",
        "df /var --output=pcent 2>/dev/null | tail -1 | tr -d ' %'",
        sudo=False,
    )
    if not result.ok:
        return True
    try:
        usage = int(result.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return True

    if usage >= DISK_ERROR_PERCENT:
        ctx.console.out("")
        ctx.console.failure(f"Cluster VM disk is {usage}% full")
        ctx.console.out("")
        ctx.console.out("  Free space by pruning unused container images:")
        ctx.console.out("    aap-demo ssh")
        ctx.console.out("    sudo crictl rmi --prune")
        ctx.console.out("")
        ctx.console.out("  Or destroy and recreate with a larger disk:")
        ctx.console.out("    aap-demo destroy && aap-demo create")
        return False
    if usage >= DISK_WARN_PERCENT:
        ctx.console.out("")
        ctx.console.warn(f"Cluster VM disk is {usage}% full")
        ctx.console.out("  Consider pruning unused images: aap-demo ssh && sudo crictl rmi --prune")
        ctx.console.out("")
    return True


def _daemonset_ready(ctx: AppContext, name: str) -> Tuple[int, int]:
    """``(ready, desired)`` pods, with an unreadable figure as 0."""

    def read(field_name: str) -> int:
        raw = kubectl.jsonpath(
            ctx.runner,
            "daemonset",
            name,
            "-n",
            OVN_NAMESPACE,
            path=f"{{.status.{field_name}}}",
        )
        return int(raw) if raw.isdigit() else 0

    return read("numberReady"), read("desiredNumberScheduled")


def wait_for_ovn(
    ctx: AppContext,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Ports ``_wait_for_ovn_ready``.

    The API can answer while OVN is still crash-looping, and pods then cannot
    get a sandbox. Stop here rather than in a long operator or AAP wait.
    """
    if not kubectl.exists(ctx.runner, "namespace", OVN_NAMESPACE):
        raise AapDemoError(
            f"OVN namespace '{OVN_NAMESPACE}' was not found",
            hint="The cluster network is not ready for AAP deployment.",
        )
    timeout = int(env_number(ctx.env, "AAP_OVN_TIMEOUT", OVN_TIMEOUT_SECONDS))
    started = clock()
    while True:
        node_ready, node_desired = _daemonset_ready(ctx, "ovnkube-node")
        master_ready, master_desired = _daemonset_ready(ctx, "ovnkube-master")
        if 0 < node_desired == node_ready and 0 < master_desired == master_ready:
            ctx.console.checkpoint("OVN networking is ready")
            return
        if clock() - started >= timeout:
            raise AapDemoError(
                f"OVN networking was not ready after {timeout}s",
                hint=f"Check: kubectl get pods -n {OVN_NAMESPACE} -o wide",
            )
        ctx.console.progress(
            f"Waiting for OVN: node {node_ready}/{node_desired}, "
            f"master {master_ready}/{master_desired}"
        )
        sleep(OVN_POLL_SECONDS)


def _check_ocp_version(ctx: AppContext) -> None:
    """``--ocp-version`` and ``--channel`` against the running cluster (ADR-041)."""
    version = infra_crc.openshift_version(ctx.runner)
    channel = str(ctx.config.get("deploy.channel", "stable-2.7") or "stable-2.7")
    index = str(ctx.env.get("AAP_OCP_VERSION", "") or "").strip()
    value = ocp_version.requested(ctx)
    if not version:
        # Nothing to match the cluster against, but a configured version still
        # names the profile the channel must fit (#697). Refusing here beats
        # finding the mismatch when OLM applies the Subscription.
        if value:
            profile = ocp_version.load_profiles().get(ocp_version.parse(value)[0])
            ocp_version.check_channel(profile, channel)
        return
    ocp_version.check_cluster(value, version, channel=channel, index=index)


def _preset(ctx: AppContext) -> str:
    return str(ctx.config.get("crc.preset", "microshift") or "microshift")


def _report_vm_size(ctx: AppContext) -> None:
    """Show the resolved size. Config loading already rejected values below the schema minimums."""
    cpus = ctx.config.get("crc.cpus")
    memory_mb = ctx.config.get("crc.memory_mb")
    ctx.console.note(f"Resolved VM size: {cpus} CPUs, {memory_mb} MB memory")
    ctx.console.note("An existing VM keeps the size it was created with")


def _ensure_node_pull_secret(ctx: AppContext) -> None:
    """Make sure CRI-O can pull AAP's images. A cluster may not have been made by ``create``.

    CRI-O's global auth file covers every pod on the node, so nothing has to add
    a pull secret to the AAP resource or its service accounts.
    """
    secret = pull_secret_mod.discover(ctx)
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if secret is None or key is None:
        return
    bootstrap.ensure_crio_pull_secret(ctx, key, secret)


def run(
    ctx: AppContext,
    *,
    cr_name: Optional[str] = None,
    auto_attach_subscription: bool = False,
    wait: bool = True,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> DeployResult:
    """Deploy AAP. Raises ``AapDemoError`` where bash called ``exit 1``."""
    ns = ctx.namespace
    result = DeployResult()

    ctx.console.tasks(
        [
            "Infrastructure: OpenShift Local",
            "Connecting to the cluster",
            "Trusting the ingress certificate",
            "Waiting for cluster networking",
            "Checking the CRI-O pull secret",
            "Installing OLM",
            "Setting up NFS storage",
            "Waiting for the operator catalog",
            "Installing the AAP operator",
            "Creating the AAP instance",
            "Waiting for AAP",
        ]
    )
    ctx.console.step("Infrastructure: OpenShift Local")
    _report_vm_size(ctx)
    ctx.console.checkpoint("Infrastructure: OpenShift Local")
    ctx.console.step("Connecting to the cluster")

    if not kubectl.cluster_reachable(ctx.runner):
        raise ClusterUnreachableError(
            "Cannot connect to cluster",
            hint=(
                f"Current context: {kubectl.current_context(ctx.runner) or 'none'}\n"
                "  Check your KUBECONFIG or use --context flag"
            ),
        )
    ctx.console.checkpoint(f"Connected to {kubectl.current_context(ctx.runner)}")
    # Version checks come first: a mismatch stops before the host trust store changes.
    # --ocp-version goes first so a wrong major reads as a mismatch, not "too old".
    _check_ocp_version(ctx)
    if not infra_crc.verify_version(ctx):
        raise AapDemoError("CRC version check failed")

    from aap_demo.cluster import ingress_ca

    result.trust_pending = not ingress_ca.trust_step(ctx)

    ctx.console.step("Waiting for cluster networking")
    wait_for_ovn(ctx, sleep=sleep, clock=clock)

    if not ctx.force:
        existing = aap_mod.existing_instance(ctx, ns)
        if existing:
            ctx.console.out("")
            ctx.console.success(f"AAP instance '{existing}' already exists in namespace {ns}")
            ctx.console.out("  Skipping installation, validating existing deployment...")
            ctx.console.out("  (Use --force to reinstall)")
            ctx.console.out("")
            result.aap_name = existing
            result.skipped_existing = True
            if wait:
                ctx.console.step("Waiting for AAP", timed=True)
                aap_started = clock()
                readiness = aap_mod.wait_ready(ctx, namespace=ns, sleep=sleep, clock=clock)
                aap_elapsed = clock() - aap_started
                result.ready, result.route, result.csv = (
                    readiness.ready,
                    readiness.route,
                    readiness.csv,
                )
                _finish_wait(ctx, readiness)
                _ensure_subscription(ctx, readiness, auto_attach_subscription)
                _report_times(ctx, None, aap_elapsed, readiness.component_times)
            return result

    _ensure_node_pull_secret(ctx)

    ctx.console.step("Installing OLM")
    olm.ensure_installed(ctx)
    ctx.console.checkpoint("OLM is installed")

    if not kubectl.cluster_reachable(ctx.runner):
        # Bash re-runs `_verify_cluster` here because the OLM install can
        # rotate serving certs out from under the current kubeconfig.
        raise ClusterUnreachableError(
            "Cluster is not accessible",
            hint=(
                "Run: aap-demo create   # Create a new cluster\n"
                "  Run: crc start    # Start a stopped cluster\n"
                "  Run: aap-demo status   # Check cluster status"
            ),
        )

    if not check_disk_space(ctx):
        raise AapDemoError("Cluster VM is out of disk space")

    # The AAP CR and its PVCs need nfs-local-rwx. Without it they stay Pending
    # until the readiness wait gives up, so stop before the long waits start.
    bootstrap.install_nfs(ctx)

    channel = str(ctx.config.get("deploy.channel", "stable-2.7") or "stable-2.7")
    ocp_version = catalog_signature.resolve_ocp_version(ctx)

    ctx.console.step("Waiting for the operator catalog")
    namespace_mod.ensure(ctx, ns, sleep=sleep)
    coredns.verify(ctx, sleep=sleep)
    if _preset(ctx) == "microshift" and catalog_signature.needs_relaxation(ocp_version):
        ctx.console.progress("Relaxing container signature policy for registry.redhat.io")
        if not catalog_signature.relax_signature_policy(ctx):
            ctx.console.out("  WARNING: Could not relax signature policy — catalog pull may fail")
            ctx.console.out(
                "  Try: crc start && aap-demo ssh   # verify VM SSH works, then re-run deploy"
            )
            result.warnings.append("signature policy not relaxed")

    olm.apply_catalogsource(ctx, ns, ocp_version)
    _await_catalog(ctx, ns, sleep=sleep, clock=clock)

    ctx.console.step("Installing the AAP operator", timed=True)
    operator_started = clock()
    ctx.console.progress(f"AAP 2.7 in {ns}")
    olm.apply_operatorgroup(ctx, ns)
    # Snapshot before re-applying: until OLM reconciles the new channel the
    # Subscription still names the previous channel's CSV, and that stale
    # read is what ``previous_csv`` guards the wait against (#296). Whether
    # the channel actually moved decides how strictly the wait guards: a real
    # change must never settle on the previous CSV however long OLM takes,
    # while a same-channel redeploy has nothing to reconcile and only needs
    # the read confirmed stable.
    previous_channel, previous_csv = olm.subscription_snapshot(ctx, ns)
    olm.apply_subscription(ctx, ns, channel)

    csv_name = olm.wait_for_csv(
        ctx,
        ns,
        previous_csv=previous_csv,
        channel_changed=previous_channel != channel,
        sleep=sleep,
        clock=clock,
    )
    if not csv_name:
        raise AapDemoError(
            "CSV not found after 10 minutes",
            hint=f"Check: kubectl describe subscription {olm.SUBSCRIPTION_NAME} -n {ns}",
        )
    result.csv = csv_name

    if not olm.wait_csv_succeeded(ctx, ns, csv_name):
        # Bash's `|| true` made this indistinguishable from success.
        ctx.console.warn(f"CSV {csv_name} did not reach Succeeded — continuing as bash did")
        result.warnings.append(f"csv {csv_name} not Succeeded")

    ctx.console.checkpoint("AAP operator is installed")
    operator_elapsed = clock() - operator_started
    ctx.console.step("Creating the AAP instance")
    result.aap_name = aap_mod.create_instance(ctx, cr_name=cr_name, namespace=ns, sleep=sleep)
    ctx.console.checkpoint("AAP instance created")

    if wait:
        ctx.console.step("Waiting for AAP", timed=True)
        aap_started = clock()
        readiness = aap_mod.wait_ready(ctx, namespace=ns, sleep=sleep, clock=clock)
        aap_elapsed = clock() - aap_started
        # The CSV deploy waited for wins over the namespace's first CSV row:
        # after a channel switch both can exist while OLM cleans up (#296).
        result.ready, result.route, result.csv = (
            readiness.ready,
            readiness.route,
            result.csv or readiness.csv,
        )
        _finish_wait(ctx, readiness)
        _ensure_subscription(ctx, readiness, auto_attach_subscription)
        _report_readiness(ctx, readiness, ns, operator_elapsed, aap_elapsed, csv=result.csv)

    return result


def _await_catalog(
    ctx: AppContext,
    ns: str,
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    if catalog_signature.catalog_state(ctx, ns) == "READY":
        ctx.console.checkpoint("CatalogSource already ready")
        return

    ctx.console.progress("The operator index is multi-GB; the first pull can take 10+ minutes")
    outcome = catalog_signature.wait_for_catalog_ready(ctx, ns, sleep=sleep, clock=clock)
    if outcome.ok:
        ctx.console.checkpoint("CatalogSource is ready")
        return
    if outcome.outcome == catalog_signature.SIGNATURE_FAILURE:
        catalog_signature.report_signature_failure(ctx)
        raise AapDemoError("CatalogSource could not pull the operator index")
    if outcome.outcome == catalog_signature.PULL_FAILURE:
        ctx.console.err("ERROR: Catalog pod cannot pull operator index image.")
        if outcome.detail:
            ctx.console.err("  Pod detail:")
            for line in outcome.detail:
                ctx.console.err(f"    {line}")
        raise AapDemoError("CatalogSource could not pull the operator index")
    if outcome.outcome == catalog_signature.SCC_FAILURE:
        raise AapDemoError("CatalogSource pod was rejected by SCC admission")
    raise AapDemoError(
        f"CatalogSource not ready after {catalog_signature.timeout_seconds(ctx)}s",
        hint=(f"Check: kubectl describe pod -n {ns} -l {catalog_signature.CATALOG_SELECTOR}"),
    )


def _finish_wait(ctx: AppContext, readiness: aap_mod.AapReadiness) -> None:
    """Close the timed wait, ready or not, so its duration freezes when ``wait_ready`` returns."""
    if readiness.ready:
        ctx.console.checkpoint("AAP is ready")
    else:
        ctx.console.fail_step("AAP did not become ready")


def _ensure_subscription(
    ctx: AppContext, readiness: aap_mod.AapReadiness, auto_attach_subscription: bool
) -> None:
    if not readiness.ready:
        return
    route = readiness.route
    if auto_attach_subscription:
        # A namespace can have multiple routes signed by the same ingress CA.
        # Resolve the one serving the operator's gateway before sending a login.
        try:
            route = gateway.gateway_url(ctx).removeprefix("https://")
        except Exception:  # noqa: BLE001 - subscription handling must not fail deploy
            ctx.console.warn("Developer subscription skipped. Could not identify the AAP gateway.")
            return
    subscription.ensure(
        ctx,
        route=route,
        password=readiness.password,
        auto_attach_subscription=auto_attach_subscription,
    )


def _report_times(
    ctx: AppContext,
    operator_elapsed: Optional[float],
    aap_elapsed: Optional[float],
    components: Optional[Dict[str, float]] = None,
) -> None:
    """Operator install, AAP reconcile, and the sum of those two.

    Each component shows when it finished, counted from the start of the AAP wait.
    """
    if operator_elapsed is None and aap_elapsed is None:
        return
    ctx.console.out("Installation time")
    if operator_elapsed is not None:
        ctx.console.out(f"  Operator  {format_elapsed(operator_elapsed)}")
    if aap_elapsed is not None:
        ctx.console.out(f"  AAP       {format_elapsed(aap_elapsed)}")
        for name, elapsed in sorted((components or {}).items(), key=lambda item: item[1]):
            ctx.console.out(f"    {name:<10} done at {format_elapsed(elapsed)}")
    measured = [value for value in (operator_elapsed, aap_elapsed) if value is not None]
    ctx.console.out(f"  Total     {format_elapsed(sum(measured))}")
    ctx.console.out("")


def _report_readiness(
    ctx: AppContext,
    readiness: aap_mod.AapReadiness,
    ns: str,
    operator_elapsed: Optional[float] = None,
    aap_elapsed: Optional[float] = None,
    csv: str = "",
) -> None:
    """Ports ``watch_aap``'s terminal summary."""
    if readiness.ready:
        ctx.console.success("AAP deployment successful!")
    else:
        ctx.console.warn("Deployment not complete after 60 minutes")
        ctx.console.out("The AAP instance is installed. Its Successful condition was not True.")
    ctx.console.out("")
    _report_times(ctx, operator_elapsed, aap_elapsed, readiness.component_times)
    if readiness.version:
        ctx.console.out(f"Version: {readiness.version}")
    shown_csv = csv or readiness.csv
    if shown_csv:
        ctx.console.out(f"CSV: {shown_csv}")
    ctx.console.out(f"Namespace: {ns}")
    ctx.console.out("")
    ctx.console.out("Login:")
    ctx.console.out(f"  URL:      https://{readiness.route or '(route not found)'}")
    ctx.console.out(f"  Username: {readiness.username}")
    if readiness.password:
        ctx.console.out(f"  Password: {readiness.password}")
    else:
        ctx.console.out("  Password: (admin secret not found yet)")
        ctx.console.out(
            f"    kubectl get secret -n {ns} aap-admin-password "
            "-o jsonpath='{.data.password}' | base64 -d"
        )
    ctx.console.out("")


def ensure_cluster_running(ctx: AppContext) -> str:
    """Ports ``cmd_deploy``'s opening cluster-state branch.

    A missing cluster is created and a stopped one is started, so ``deploy``
    works from any state. CRC reports ``Stopped`` on a host with no VM, so that
    state alone does not choose between them. A VM whose status cannot be read
    is an error, because creating over it would hide the real problem. Returns
    the state found before that work.
    """
    state = infra_crc.get_state(ctx.runner)
    if state == infra_crc.STATE_RUNNING:
        return state
    home = user_home(ctx.env)
    if not infra_crc.has_instance(ctx.runner, home=home):
        ctx.console.out("No cluster found. Creating one first...")
        bootstrap.create(ctx)
    elif state == infra_crc.STATE_STOPPED:
        ctx.console.out("Cluster is stopped. Starting...")
        runtime.start(ctx)
    else:
        raise ClusterUnreachableError(
            "A CRC VM exists, but its status could not be read",
            hint=(
                "Run: aap-demo diagnose\n"
                "  Check: crc status and which crc is first on PATH.\n"
                "  If CRC says it is not set up, run: crc setup"
            ),
        )
    return state


__all__ = ["DeployResult", "check_disk_space", "ensure_cluster_running", "run", "wait_for_ovn"]
