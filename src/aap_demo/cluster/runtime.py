"""Day-2 cluster operations that are not deploy or create.

``start`` and ``stop`` move the CRC VM. ``idle`` scales the AAP CR.
``repair`` re-grants SCCs, fixes CoreDNS, and restarts stuck pods.
``must-gather`` writes a local diagnostic bundle and then runs
``oc adm must-gather``. ``watch`` waits for the AAP Successful condition.
"""

from __future__ import annotations

import platform
import shlex
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional

from aap_demo.cluster import aap as aap_mod
from aap_demo.cluster import coredns, host_conflicts, kubeconfig, preflight, pull_secret
from aap_demo.cluster import scc as scc_mod
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, env_number
from aap_demo.core.paths import user_home
from aap_demo.exec import kubectl
from aap_demo.exec import ssh as ssh_mod
from aap_demo.exec.runner import EnvRunner
from aap_demo.infra import crc as infra_crc

MUST_GATHER_IMAGE = "registry.redhat.io/ansible-automation-platform-26/aap-must-gather-rhel9:latest"
PROBLEM_POD_TOKENS = ("CrashLoopBackOff", "Error", "ImagePullBackOff")


class _BoundedRunner:
    """Bound setup commands, including SSH and kubectl, when the VM disappears."""

    def __init__(self, inner):
        self.inner = inner

    def run(self, argv, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = 70
        return self.inner.run(argv, **kwargs)


@contextmanager
def _vm_kubeconfig(ctx: AppContext):
    """Use the kubeconfig obtained from this VM for lifecycle setup and checks."""
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        raise AapDemoError(
            "CRC SSH key not found", hint=infra_crc.health_failure_hint(ctx.env, platform.system())
        )
    try:
        result = ssh_mod.exec_remote(
            ctx.runner, key, "cat", kubeconfig.REMOTE_KUBECONFIG_PATH, sudo=True, timeout=15
        )
        if not result.ok or not result.stdout.strip():
            raise AapDemoError("Could not obtain the CRC VM kubeconfig")
        rendered = kubeconfig.render(result.stdout)
    except AapDemoError as exc:
        raise AapDemoError(
            f"Could not read CRC VM kubeconfig: {exc.message}",
            hint=infra_crc.health_failure_hint(ctx.env, platform.system()),
        ) from exc
    with tempfile.TemporaryDirectory(prefix="aap-demo-crc-") as directory:
        path = kubeconfig.write_private(Path(directory) / "kubeconfig", rendered)
        old_override, old_runner = ctx.kubeconfig_override, ctx.runner
        ctx.kubeconfig_override = path
        ctx.runner = EnvRunner(old_runner, ctx.kube_env())
        try:
            yield
        finally:
            ctx.kubeconfig_override, ctx.runner = old_override, old_runner


def _stale_socket_hint(stale: dict[str, str]) -> str:
    """The issue #398 remediation: remove only the socket, never the VM."""
    return (
        f"{stale['path']} is a leftover socket from an earlier failed or interrupted CRC start.\n"
        f"  The VM and its data are intact ({stale['detail']}).\n"
        "  Remove only the stale socket, then start again:\n"
        f"    rm {shlex.quote(stale['path'])}\n"
        "    aap-demo start\n"
        "  Do not run 'crc cleanup', 'crc delete', or 'aap-demo destroy' for this symptom."
    )


def start(ctx: AppContext, *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Start CRC, re-apply CoreDNS, then check that the cluster stayed healthy.

    CRC can exit 0 and stop seconds later, so the exit status alone does not
    show that the cluster started.
    """
    preflight.require_local_kubeconfig(ctx)
    host_conflicts.check(ctx)
    ctx.console.out("")
    ctx.console.step("aap-demo start - Starting CRC cluster...")
    stale = infra_crc.stale_docker_socket(ctx.runner, user_home(ctx.env))
    if stale is not None:
        raise AapDemoError(
            "CRC start is blocked by a stale docker.sock", hint=_stale_socket_hint(stale)
        )
    secret = pull_secret.discover(ctx)
    args: List[str] = []
    if secret is not None:
        args += ["--pull-secret-file", str(secret)]
    # An existing VM keeps its own MicroShift version even when the installed
    # CRC defaults to a newer bundle (#534, #166).
    bundle = infra_crc.start_bundle(ctx)
    if bundle is not None:
        ctx.console.note(
            "CRC will warn that it expected its own bundle version. aap-demo checked this "
            "bundle against Red Hat's signed checksum before starting it."
        )
        args += ["-b", str(bundle)]
    started = infra_crc.start_vm(ctx, *args)
    if not started.ok:
        hint = (
            "Check: crc status; run aap-demo diagnose for host checks.\n"
            "  If CRC says it is not set up, run: crc setup"
        )
        output = f"{started.stdout}\n{started.stderr}"
        if "docker.sock" in output and "address already in use" in output:
            # The socket appeared between the preflight and the bind, or a
            # competing start just failed and left it behind: say so plainly.
            stale = infra_crc.stale_docker_socket(ctx.runner, user_home(ctx.env))
            if stale is not None:
                hint = _stale_socket_hint(stale)
        raise AapDemoError(f"crc start failed (exit {started.returncode})", hint=hint)
    preflight.setup_kubeconfig(ctx)
    preflight.require_local_kubeconfig(ctx)
    with _vm_kubeconfig(ctx):

        def require_stable() -> None:
            if not infra_crc.wait_until_stable(
                ctx.runner,
                kubeconfig=ctx.kubeconfig,
                attempts=int(
                    env_number(
                        ctx.env, "AAP_DEMO_CRC_STABILITY_ATTEMPTS", infra_crc.STABILITY_ATTEMPTS
                    )
                ),
                sleep_seconds=env_number(
                    ctx.env, "AAP_DEMO_CRC_STABILITY_SLEEP", infra_crc.STABILITY_SLEEP_SECONDS
                ),
                sleep=sleep,
            ):
                raise AapDemoError(
                    "CRC did not stay healthy after start",
                    hint=infra_crc.health_failure_hint(ctx.env, platform.system()),
                )

        require_stable()
        runner = ctx.runner
        ctx.runner = _BoundedRunner(runner)
        try:
            coredns.configure(ctx, sleep=sleep)
        except AapDemoError as exc:
            raise AapDemoError(
                f"CoreDNS setup failed: {exc.message}",
                hint=infra_crc.health_failure_hint(ctx.env, platform.system()),
            ) from exc
        finally:
            ctx.runner = runner
        require_stable()
    ctx.console.success("CRC cluster started")
    ctx.console.out("")
    ctx.console.out("Run 'aap-demo status' to check cluster health")


def stop(ctx: AppContext) -> None:
    """Stop the local cluster. A failed ``crc stop`` leaves the VM running."""
    ctx.console.out("")
    ctx.console.step("aap-demo stop - Stopping CRC cluster...")
    result = ctx.runner.run(["crc", "stop"], sink=ctx.console.log_sink(verbose=ctx.verbose))
    if not result.ok:
        detail = (result.stderr or result.stdout or "").strip()
        raise AapDemoError(
            "crc stop failed",
            hint=detail or "The cluster may still be running. Run aap-demo status.",
        )
    ctx.console.success("CRC cluster stopped")
    ctx.console.out("To restart: aap-demo start")


def idle(ctx: AppContext, state: Optional[str]) -> int:
    """Ports ``cmd_idle``. No argument prints the current idle state."""
    ns = ctx.namespace
    name = kubectl.jsonpath(ctx.runner, "aap", "-n", ns, path="{.items[0].metadata.name}")
    if not name:
        ctx.console.failure(f"No AAP instance found in namespace {ns}")
        return 1
    current = kubectl.jsonpath(ctx.runner, "aap", name, "-n", ns, path="{.spec.idle_aap}")
    if not state:
        if current == "true":
            ctx.console.out(f"AAP '{name}' is idle (scaled down)")
            ctx.console.out("  Resume with: aap-demo idle false")
        else:
            ctx.console.out(f"AAP '{name}' is running")
            ctx.console.out("  Scale down with: aap-demo idle true")
        return 0
    if state == "true":
        if current == "true":
            ctx.console.out(f"AAP '{name}' is already idle")
            return 0
        ctx.console.out("")
        ctx.console.step("aap-demo idle true - Scaling down AAP deployment...")
        _patch_idle(ctx, name, ns, True)
        ctx.console.out("")
        ctx.console.success(f"AAP '{name}' set to idle")
        ctx.console.out("  The operator will scale down all components (this may take a minute)")
        ctx.console.out("  Resume with: aap-demo idle false")
        return 0
    if current != "true":
        ctx.console.out(f"AAP '{name}' is already running")
        return 0
    ctx.console.out("")
    ctx.console.step("aap-demo idle false - Scaling up AAP deployment...")
    _patch_idle(ctx, name, ns, False)
    ctx.console.out("")
    ctx.console.success(f"AAP '{name}' waking up")
    ctx.console.out("  The operator will scale up all components (this may take a few minutes)")
    ctx.console.out("  Monitor with: aap-demo watch")
    return 0


def _patch_idle(ctx: AppContext, name: str, namespace: str, idle_aap: bool) -> None:
    payload = "true" if idle_aap else "false"
    patched = ctx.runner.run(
        [
            "kubectl",
            "patch",
            "aap",
            name,
            "-n",
            namespace,
            "--type",
            "merge",
            "-p",
            f'{{"spec":{{"idle_aap":{payload}}}}}',
        ]
    )
    if not patched.ok:
        raise AapDemoError(
            f"Could not set idle_aap to {payload} on AAP '{name}'",
            hint=patched.stderr.strip() or f"Check: kubectl get aap {name} -n {namespace}",
        )


def repair(
    ctx: AppContext,
    *,
    sleep: Callable[[float], None] = time.sleep,
    which: Optional[Callable[[str], Optional[str]]] = None,
) -> None:
    """Ports ``cmd_repair``: SCCs, CoreDNS, and a restart of stuck pods.

    Ingress CA trust is installed by create and deploy, not here.
    """
    ctx.console.out("Running repair...")
    ctx.console.out("")
    scc_mod.require_namespace_sccs(ctx, which=which)
    coredns.verify(ctx, sleep=sleep)
    listing = ctx.runner.run(["kubectl", "get", "pods", "-n", ctx.namespace, "--no-headers"])
    restarted = False
    for line in (listing.stdout or "").splitlines():
        if not any(token in line for token in PROBLEM_POD_TOKENS):
            continue
        pod = line.split()[0]
        if not restarted:
            ctx.console.out("  Restarting problem pods...")
            restarted = True
        ctx.runner.run(["kubectl", "delete", "pod", pod, "-n", ctx.namespace])
    ctx.console.out("")
    ctx.console.success("In-cluster repair complete")
    ctx.console.out("")
    ctx.console.out("If issues persist (ImagePullBackOff, NFS/storage, wedged VM):")
    ctx.console.out("  crc stop && crc start")


def watch(
    ctx: AppContext,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Ports ``watch_aap``'s completion wait and its success summary.

    The bash dashboard clears the terminal every interval. This prints progress
    through the event sink and the same success or timeout summary.
    """
    readiness = aap_mod.wait_ready(ctx, sleep=sleep, clock=clock)
    if not readiness.ready:
        ctx.console.warn("Deployment not complete after 60 minutes")
        ctx.console.out(f"Check: kubectl get aap -n {ctx.namespace} -o yaml")
        return 1
    ctx.console.success("AAP deployment successful!")
    ctx.console.out("")
    if readiness.csv:
        ctx.console.out(f"CSV: {readiness.csv}")
    ctx.console.out(f"Namespace: {ctx.namespace}")
    ctx.console.out("")
    ctx.console.out(f"AAP UI: https://{readiness.route or '(route not found)'}")
    ctx.console.out("")
    ctx.console.out("Username: admin")
    if readiness.password:
        ctx.console.out(f"Password: {readiness.password}")
    else:
        ctx.console.out(
            "Password: (run: kubectl get secret -n "
            f"{ctx.namespace} aap-admin-password -o jsonpath='{{.data.password}}' | base64 -d)"
        )
    return 0


def must_gather(ctx: AppContext, dest: Optional[str] = None) -> int:
    """Ports ``cmd_must_gather``. Local files are always collected.

    ``oc adm must-gather`` failing does not discard that bundle. Bash ends on
    the directory listing, so this returns 0 after a failed image gather too.
    """
    ctx.console.out("")
    ctx.console.step("aap-demo must-gather - Collecting diagnostic information...")
    ctx.console.out("")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    dest_dir = Path(dest) if dest else Path(f"must-gather.local.{stamp}")
    bundle = dest_dir / "aap-demo"
    bundle.mkdir(parents=True, exist_ok=True)
    ctx.console.out(f"Output directory: {dest_dir}")
    ctx.console.out("")
    ctx.console.out("Collecting aap-demo diagnostics...")

    config_path = ctx.paths.config_file
    if config_path.is_file():
        (bundle / "config").write_text(config_path.read_text(encoding="utf-8"), encoding="utf-8")
    _capture(ctx, bundle / "crc-status.txt", ["crc", "status"])
    _capture(ctx, bundle / "crc-version.txt", ["crc", "version"])
    ns = ctx.namespace
    _capture(ctx, bundle / "storageclasses.yaml", ["kubectl", "get", "sc", "-o", "yaml"])
    _capture(ctx, bundle / "pvcs.yaml", ["kubectl", "get", "pvc", "-n", ns, "-o", "yaml"])
    _capture(ctx, bundle / "pods.txt", ["kubectl", "get", "pods", "-n", ns, "-o", "wide"])
    _capture(
        ctx,
        bundle / "events.txt",
        ["kubectl", "get", "events", "-n", ns, "--sort-by=.lastTimestamp"],
    )
    _capture(ctx, bundle / "aap-cr.yaml", ["kubectl", "get", "aap", "-n", ns, "-o", "yaml"])
    _capture(
        ctx,
        bundle / "nfs-pods.txt",
        ["kubectl", "get", "pods", "-n", "nfs-storage", "-o", "wide"],
    )
    _capture(
        ctx,
        bundle / "coredns-config.yaml",
        ["kubectl", "get", "configmap", "-n", "openshift-dns", "dns-default", "-o", "yaml"],
    )
    ctx.console.out("  ✓ aap-demo diagnostics collected")
    ctx.console.out("")
    ctx.console.out("Running AAP must-gather...")
    ctx.console.out("  This will launch a pod to collect AAP-specific diagnostics.")
    ctx.console.out("  It may take several minutes to complete.")
    ctx.console.out("")
    gathered = ctx.runner.run(
        [
            "oc",
            "adm",
            "must-gather",
            f"--image={MUST_GATHER_IMAGE}",
            f"--dest-dir={dest_dir}",
        ]
    )
    for line in (gathered.stdout or "").splitlines():
        ctx.console.out(f"  {line}")
    ctx.console.out("")
    if gathered.ok:
        ctx.console.success(f"Must-gather complete: {dest_dir}")
    else:
        ctx.console.warn(f"AAP must-gather failed (exit code: {gathered.returncode})")
        ctx.console.out("  aap-demo diagnostics were still collected successfully.")
    ctx.console.out("")
    ctx.console.out("Contents:")
    for child in sorted(dest_dir.iterdir()):
        ctx.console.out(f"  {child.name}")
    ctx.console.out("")
    ctx.console.out(f"To share: tar czf must-gather.tar.gz {dest_dir}")
    return 0


def _capture(ctx: AppContext, path: Path, argv: list) -> None:
    result = ctx.runner.run(argv)
    text = result.stdout or ""
    if not result.ok and result.stderr:
        text = text + result.stderr
    path.write_text(text, encoding="utf-8")
