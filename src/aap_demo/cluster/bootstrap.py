"""MicroShift ``create`` and ``destroy``.

Ports ``includes/crc-create.sh`` for the MicroShift preset and ``cmd_destroy``.
The OpenShift preset is refused here. Step order matches bash,
including the CoreDNS configuration at the end and the post-create stability
wait from upstream #199.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from aap_demo import data as packaged
from aap_demo.cluster import coredns, host_conflicts, preflight, pull_secret
from aap_demo.cluster import kubeconfig as kubeconfig_mod
from aap_demo.cluster import scc as scc_mod
from aap_demo.core import config as config_mod
from aap_demo.core import host as host_facts
from aap_demo.core import prompts
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, PrerequisiteError
from aap_demo.core.output import is_structured
from aap_demo.core.paths import display_path, user_home
from aap_demo.exec import kubectl
from aap_demo.exec import ssh as ssh_mod
from aap_demo.infra import bundle_fetch, bundle_mirror, crc_disk, ocp_version
from aap_demo.infra import crc as infra_crc

CRIO_PULL_SECRET = "/etc/crio/openshift-pull-secret"
SSH_ATTEMPTS = 60
SSH_PAUSE_SECONDS = 3.0
API_ATTEMPTS = 60
API_PAUSE_SECONDS = 5.0
API_WAIT_SECONDS = 300.0
API_PROBE_SECONDS = 15.0
# After the nip.io restart the node can stay not-ready for ~10 minutes on a
# fresh VM, while the API already answers.
NODE_READY_ATTEMPTS = 90
NODE_READY_PAUSE_SECONDS = 10.0
DESTROY_CONFIRM_SECONDS = 10
METRICS_SERVER_VERSION = "v0.9.2"
# SHA-256 of the release's components.yaml. Update alongside the tag.
METRICS_SERVER_SHA256 = (
    "2c8b89d78dadd8e0b73c8d00a684d5e5e067f622616ef0f6af9b0278638cf504"  # pragma: allowlist secret
)
METRICS_SERVER_URL = (
    "https://github.com/kubernetes-sigs/metrics-server/releases/download/"
    f"{METRICS_SERVER_VERSION}/components.yaml"
)
NIPIO_DOMAIN = "127.0.0.1.nip.io"
METRICS_APPLY_RETRIES = 2
METRICS_APPLY_RETRY_SECONDS = 15

#: CRC uses user-mode networking here, where host-network-access applies.
HOST_NETWORK_SYSTEMS = ("Darwin", "Windows")
#: Set to false, 0, no or off to create the VM without host network access.
HOST_NETWORK_ENV = "AAP_DEMO_HOST_NETWORK_ACCESS"

HostResources = host_facts.HostResources


def _which(name: str) -> Optional[str]:
    return shutil.which(name)


def _optional_step(ctx: AppContext, action: Callable[[], Any], message: str) -> bool:
    """Close the active checklist step even when the optional command failed."""
    try:
        result = action()
    except (AapDemoError, OSError) as exc:
        detail = str(exc)
    else:
        if result.ok:
            return True
        detail = result.stderr.strip() or result.stdout.strip()
    ctx.console.fail_step(message)
    if detail:
        ctx.console.warn(detail)
    return False


def _set_crc_config(ctx: AppContext, setting: str, value: str) -> None:
    """Stop create when CRC does not accept a setting. The VM would otherwise
    start at CRC's own defaults while the checklist said the setting applied.
    """
    result = ctx.runner.run(["crc", "config", "set", setting, value])
    if result.ok:
        return
    detail = (result.stderr or result.stdout or "").strip()
    raise AapDemoError(
        f"Could not set CRC {setting}",
        hint=detail or f"Run crc config set {setting} {value}, then aap-demo create again.",
    )


def _positive(name: str, value: int) -> None:
    if value <= 0:
        raise AapDemoError(f"Invalid {name}: '{value}' (must be a positive integer)")


def _resources(ctx: AppContext) -> Tuple[int, int, int, int]:
    cpus = int(ctx.config.get("crc.cpus"))
    memory_mb = int(ctx.config.get("crc.memory_mb"))
    disk_gb = int(ctx.config.get("crc.disk_gb"))
    pv_gb = int(ctx.config.get("crc.pv_size_gb"))
    for name, value in (
        ("crc.cpus", cpus),
        ("crc.memory_mb", memory_mb),
        ("crc.disk_gb", disk_gb),
        ("crc.pv_size_gb", pv_gb),
    ):
        _positive(name, value)
    if pv_gb >= disk_gb:
        raise AapDemoError(
            f"crc.pv_size_gb ({pv_gb}GB) must be less than crc.disk_gb ({disk_gb}GB)"
        )
    return cpus, memory_mb, disk_gb, pv_gb


def _swap_mb() -> int:
    """Swap that counts toward what a VM can use. See ``host.SWAP_READERS``."""
    return host_facts.swap_mb()


def _require_host_fit(cpus: int, memory_mb: int, host: HostResources) -> None:
    """Stop before ``crc start`` when the VM cannot run here. An unread host is not checked."""
    host_cpus, host_memory_mb = host
    if host_cpus <= 0 or host_memory_mb <= 0:
        return
    usable_mb = host_memory_mb + _swap_mb()
    if cpus <= host_cpus and memory_mb <= usable_mb:
        return
    raise AapDemoError(
        f"This VM does not fit this computer: it asks for {cpus} CPUs and {memory_mb} MB, "
        f"and the computer has {host_cpus} CPUs and {usable_mb} MB",
        hint=(
            f"Choose a smaller size: aap-demo create --cpus {min(cpus, host_cpus)} "
            f"--memory {min(memory_mb, host_memory_mb)}. Or change CRC_CPUS and CRC_MEMORY, "
            "or crc.cpus and crc.memory_mb in the config file, if one of those sets it."
        ),
    )


def _warn_crc_disk(ctx: AppContext, home: Path, target: Optional[ocp_version.Resolved]) -> None:
    """Warn before create spends more of the OpenShift Local disk (issue #287).

    Reports the size of ``~/.crc``, the free disk under it, and the cached
    bundles no installed CRC, VM, or requested version uses, with the ``rm``
    command that frees them. Warns and continues: aap-demo removes nothing
    from ``~/.crc`` on its own, and the bundle in use is never named.
    """
    usage = crc_disk.collect(home)
    if not usage.exists:
        return
    requested: List[str] = []
    if target is not None:
        requested.append(target.version)
    requested.append(infra_crc.requested_version(ctx))
    in_use = crc_disk.in_use_versions(
        home,
        crc_version_output=crc_disk.crc_version_output(ctx.runner),
        requested=requested,
    )
    unused = crc_disk.unused_bundles(usage, in_use)
    limit = crc_disk.dir_limit_bytes(ctx.env)
    floor = crc_disk.min_free_bytes(ctx.env)
    free = crc_disk.free_disk_bytes(home)
    over = limit > 0 and usage.total_bytes > limit
    low = floor > 0 and free is not None and free < floor
    if not (over or low or unused):
        return

    crc_dir = display_path(usage.crc_dir, home)
    if over:
        ctx.console.warn(
            f"The OpenShift Local directory {crc_dir} is "
            f"{crc_disk.format_bytes(usage.total_bytes)}, over the "
            f"{crc_disk.format_bytes(limit)} limit ({crc_disk.DIR_LIMIT_ENV})"
        )
        ctx.console.out(
            f"  {crc_disk.format_bytes(usage.cache_bytes)} cache, "
            f"{crc_disk.format_bytes(usage.log_bytes)} logs, "
            f"{crc_disk.format_bytes(usage.machines_bytes)} machines"
        )
    if low and free is not None:
        ctx.console.warn(
            f"Only {crc_disk.format_bytes(free)} free where {crc_dir} lives "
            f"(below the {crc_disk.format_bytes(floor)} floor, {crc_disk.MIN_FREE_ENV}); "
            "create needs room for the bundle and the VM"
        )
    for bundle in unused:
        ctx.console.warn(
            f"Unused bundle: {display_path(bundle.path, home)} "
            f"({crc_disk.format_bytes(bundle.bytes)}); no installed CRC, VM, or "
            "requested version uses it"
        )
    if unused:
        ctx.console.out(
            "  To free the space: "
            + crc_disk.remove_command([bundle.path for bundle in unused], home)
        )
        ctx.console.out("  aap-demo only reports; it removes nothing from ~/.crc itself")


def _ask_vm_size(ctx: AppContext, host: HostResources, *, which: Callable) -> None:
    """Ask before the first VM. Keep the answer for the next ``create``. See ADR-034."""
    if ctx.vm_size_explicit or ctx.quiet or is_structured(ctx.output):
        return
    if not prompts.can_ask(ctx.env):
        return
    home = user_home(ctx.env)
    if which("crc") is not None and infra_crc.has_instance(ctx.runner, home=home):
        return
    current = (int(ctx.config.get("crc.cpus")), int(ctx.config.get("crc.memory_mb")))
    chosen = prompts.vm_size(ctx.console, cpus=current[0], memory_mb=current[1], host=host)
    if chosen == current:
        return
    _require_host_fit(chosen[0], chosen[1], host)
    ctx.config.set("crc.cpus", chosen[0])
    ctx.config.set("crc.memory_mb", chosen[1])
    # Saves these two keys only. Config.save would also write flag and env values.
    path = ctx.config.path or ctx.paths.config_file
    saved = config_mod.read_yaml(path) if path.is_file() else {}
    saved.setdefault("schema_version", config_mod.SCHEMA_VERSION)
    saved.setdefault("crc", {}).update(cpus=chosen[0], memory_mb=chosen[1])
    config_mod.write(path, saved)


def _require_pull_secret(ctx: AppContext, home: Path) -> Path:
    """The pull secret's path. Raises when it is not set or the file is missing."""
    secret = pull_secret.discover(ctx)
    if secret is not None:
        return secret
    configured = pull_secret.configured_path(ctx)
    if configured is None:
        raise AapDemoError("Pull secret is not set", hint=pull_secret.unset_hint(ctx))
    raise AapDemoError(
        f"Pull secret file not found: {display_path(configured, home)}",
        hint=pull_secret.unset_hint(ctx),
    )


def _persistent_store_ok(ctx: AppContext) -> bool:
    """Opt-in host disk. Disabled is success. macOS cannot attach one."""
    if ctx.env.get("AAP_PERSISTENT_IMAGE_STORE", "false") != "true":
        return True
    system = ctx.env.get("AAP_PERSISTENT_IMAGE_STORE_OS") or platform.system()
    if system == "Darwin":
        ctx.console.err(
            "Persistent CRI-O storage is unavailable on macOS/vfkit; using the OCI image cache"
        )
        return True
    ctx.console.warn("Continuing with the OCI image-cache fallback")
    return True


def _start_crc(ctx: AppContext, secret: Path, *, bundle: Optional[Path] = None) -> None:
    ctx.console.step("Starting CRC")
    extra = ["-b", str(bundle)] if bundle is not None else []
    if bundle is not None:
        ctx.console.note(
            "CRC will warn that it expected its own bundle version. aap-demo checked this "
            "bundle against Red Hat's signed checksum before starting it."
        )
    started = infra_crc.start_vm(ctx, "-p", str(secret), *extra)
    if started.ok:
        ctx.console.checkpoint("CRC is running")
        return
    ctx.console.warn("CRC post-start did not finish; retrying")
    retried = infra_crc.start_vm(ctx, "--pull-secret-file", str(secret), *extra)
    if not retried.ok:
        raise AapDemoError("crc start failed", hint="See the crc output above.")
    ctx.console.checkpoint("CRC is running")


def _wait_ssh(ctx: AppContext, key: Path, *, sleep: Callable[[float], None]) -> None:
    ctx.console.step("Waiting for CRC SSH")
    for _attempt in range(SSH_ATTEMPTS):
        result = ssh_mod.exec_remote(ctx.runner, key, "true", sudo=False, connect_timeout=2)
        if result.ok:
            ctx.console.checkpoint("CRC SSH is ready")
            return
        sleep(SSH_PAUSE_SECONDS)
    raise AapDemoError(
        "CRC SSH not available after 3 minutes",
        hint="Check CRC status: crc status",
    )


#: AAP's images come from here. A node auth file without it can't pull them.
REQUIRED_REGISTRY = "registry.redhat.io"
#: Exits 0 when the auth file at ``sys.argv[1]`` has a REQUIRED_REGISTRY credential.
_REGISTRY_PROBE = (
    "import json,sys; d=json.load(open(sys.argv[1])); a=d.get('auths') or {}; "
    f"r=a.get('{REQUIRED_REGISTRY}') if isinstance(a, dict) else None; "
    "sys.exit(0 if isinstance(r, dict) and (r.get('auth') or r.get('identitytoken')) else 1)"
)


def _has_required_registry(auths: object) -> bool:
    entry = auths.get(REQUIRED_REGISTRY) if isinstance(auths, dict) else None
    return isinstance(entry, dict) and bool(entry.get("auth") or entry.get("identitytoken"))


def _crio_pull_secret_configured(ctx: AppContext, key: Path) -> bool:
    """True when CRI-O's global auth file has a registry.redhat.io credential.

    The probe prints ``configured`` or nothing. It does not print the file.
    """
    script = (
        f"f={CRIO_PULL_SECRET}; "
        '[ -s "$f" ] || exit 1; '
        f'python3 -c "{_REGISTRY_PROBE}" "$f" '
        "&& echo configured"
    )
    result = ssh_mod.exec_remote(ctx.runner, key, "bash", "-c", script, sudo=True)
    return bool(result.ok and "configured" in result.stdout)


def ensure_crio_pull_secret(ctx: AppContext, key: Path, secret: Path) -> None:
    """Require CRI-O's global pull secret before create or deploy continues.

    CRC post-start is supposed to write ``/etc/crio/openshift-pull-secret``
    from ``crc start --pull-secret-file``. When that step fails, or CRC was
    started with an auth file that lacks registry.redhat.io, MicroShift still
    boots and AAP's image pulls fail as unauthorized. Install the file from
    the configured pull secret, then fail if it still has no
    registry.redhat.io credential.
    """
    ctx.console.step("Checking the CRI-O pull secret")
    if _crio_pull_secret_configured(ctx, key):
        ctx.console.checkpoint("CRI-O pull secret is configured")
        return
    try:
        payload = secret.read_text(encoding="utf-8")
        parsed = json.loads(payload)
    except (OSError, json.JSONDecodeError) as exc:
        raise AapDemoError(
            "Pull secret is not a registry auth file",
            hint=pull_secret.unset_hint(ctx),
        ) from exc
    auths = parsed.get("auths") if isinstance(parsed, dict) else None
    if not isinstance(auths, dict) or not auths:
        raise AapDemoError(
            "Pull secret is not a registry auth file",
            hint=pull_secret.unset_hint(ctx),
        )
    if not _has_required_registry(auths):
        raise AapDemoError(
            f"The pull secret has no {REQUIRED_REGISTRY} credential, so AAP images can't be pulled",
            hint=pull_secret.unset_hint(ctx),
        )
    ctx.console.progress("Installing the pull secret into CRI-O")
    # CRI-O is not running yet at this point in create, so reload must not
    # decide success. The file is what MicroShift reads when it starts.
    install = f"tee {CRIO_PULL_SECRET} >/dev/null && chmod 600 {CRIO_PULL_SECRET}"
    wrote = ctx.runner.run(
        ssh_mod.remote_argv(key, "bash", "-c", install, sudo=True),
        input=payload,
    )
    ctx.runner.run(
        ssh_mod.remote_argv(
            key,
            "bash",
            "-c",
            "systemctl is-active --quiet crio && systemctl reload crio || true",
            sudo=True,
        )
    )
    if not wrote.ok or not _crio_pull_secret_configured(ctx, key):
        raise AapDemoError(
            "CRI-O global pull secret is not configured",
            hint=f"Expected {CRIO_PULL_SECRET} to contain a {REQUIRED_REGISTRY} credential.",
        )
    ctx.console.checkpoint("CRI-O pull secret is configured")


def _grow_root(ctx: AppContext, key: Path) -> None:
    """Give the CRC root filesystem room for the AAP images.

    The MicroShift disk image leaves the root logical volume near 20G and
    the rest of the volume group free. A full AAP pull, including the
    execution-environment image, does not fit. Extending the root volume
    to 40G uses that free space and does not touch the data volume.
    """
    script = (
        "size=$(sudo lvs --noheadings -o lv_size --units g --nosuffix rhel/root "
        "2>/dev/null | awk '{print int($1)}'); "
        "free=$(sudo vgs --noheadings -o vg_free --units g --nosuffix rhel "
        "2>/dev/null | awk '{print int($1)}'); "
        'if [ -z "$size" ]; then echo unknown; exit 0; fi; '
        'if [ "$size" -ge 40 ]; then echo unchanged; exit 0; fi; '
        'if [ -z "$free" ] || [ "$free" -lt 20 ]; then echo "small $size"; exit 0; fi; '
        "sudo lvextend -L 40G /dev/rhel/root && sudo xfs_growfs /sysroot && echo grown"
    )
    result = ssh_mod.exec_remote(ctx.runner, key, "bash", "-c", script, sudo=False)
    if not result.ok or "unknown" in result.stdout:
        ctx.console.warn(
            "Could not grow the CRC root filesystem to 40G. A full AAP needs about 40G, so image "
            "pulls can fill it. Check with: aap-demo ssh, then df -h /var"
        )
        return
    if "grown" in result.stdout:
        ctx.console.checkpoint("CRC root filesystem extended to 40G")
        return
    small = re.search(r"small (\d+)", result.stdout)
    if small:
        ctx.console.warn(
            f"The CRC root filesystem stays at {small.group(1)}G. A full AAP needs about 40G, "
            "so image pulls can fill it. Raise --disk or lower --pv-size, then destroy and "
            "create again."
        )


def _configure_nipio(ctx: AppContext, key: Path, *, sleep: Callable[[float], None]) -> None:
    ctx.console.step("Configuring the nip.io base domain")
    script = (
        "mkdir -p /etc/microshift/config.d && "
        "tee /etc/microshift/config.d/99-aap-demo-dns.yaml >/dev/null <<'EOF'\n"
        "dns:\n"
        f"  baseDomain: {NIPIO_DOMAIN}\n"
        "EOF"
    )
    wrote = ssh_mod.exec_remote(ctx.runner, key, "bash", "-c", script, sudo=True)
    if not wrote.ok:
        raise AapDemoError(
            "Failed to write nip.io config via SSH",
            hint="Try manually: aap-demo ssh",
        )
    ctx.console.progress("Restarting MicroShift with the nip.io domain")
    # MicroShift reconciles the router certificate for the new domain on restart.
    # Its datastore and API signing CA must survive for CRC and existing clients.
    restarted = ssh_mod.exec_remote(
        ctx.runner, key, "systemctl", "restart", "microshift", sudo=True
    )
    if not restarted.ok:
        detail = restarted.stderr.strip() or restarted.stdout.strip()
        raise AapDemoError(
            "Could not restart MicroShift with the nip.io domain",
            hint=detail or "Use `aap-demo ssh`, then run `sudo journalctl -u microshift -b`.",
        )
    ctx.console.step("Waiting for the MicroShift API")
    remote = "kubectl --kubeconfig /var/lib/microshift/resources/kubeadmin/kubeconfig cluster-info"
    deadline = time.monotonic() + API_WAIT_SECONDS
    last_error = ""
    for _attempt in range(API_ATTEMPTS):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            result = ssh_mod.exec_remote(
                ctx.runner,
                key,
                "bash",
                "-c",
                remote,
                sudo=True,
                timeout=min(API_PROBE_SECONDS, remaining),
            )
        except AapDemoError as exc:
            if not exc.message.startswith("command timed out"):
                raise
            last_error = "The SSH API probe timed out."
        else:
            if result.ok:
                ctx.console.checkpoint("MicroShift API is ready")
                return
            detail = result.stderr.strip() or result.stdout.strip()
            if detail:
                last_error = detail.splitlines()[-1]
        remaining = deadline - time.monotonic()
        if remaining > 0:
            sleep(min(API_PAUSE_SECONDS, remaining))
    raise AapDemoError(
        "MicroShift API not ready after 5 minutes",
        hint=(f"Last probe: {last_error}\n" if last_error else "")
        + "Use `aap-demo ssh`, then run `sudo journalctl -u microshift -b`. "
        "After correcting the problem, run `aap-demo stop` and then `aap-demo create` "
        "to finish setup on the existing VM.",
    )


def _metrics_manifest(sleep: Callable[[float], None]) -> str:
    """Fetch the pinned asset once and pass only verified content to kubectl."""
    for attempt in range(METRICS_APPLY_RETRIES + 1):
        try:
            with urllib.request.urlopen(METRICS_SERVER_URL, timeout=30) as response:
                data = response.read(1024 * 1024)
            break
        except OSError as exc:
            if attempt == METRICS_APPLY_RETRIES:
                raise AapDemoError(f"Could not fetch metrics-server: {exc}") from exc
            sleep(METRICS_APPLY_RETRY_SECONDS)
    if hashlib.sha256(data).hexdigest() != METRICS_SERVER_SHA256:
        raise AapDemoError("metrics-server manifest checksum mismatch. Nothing was applied.")
    return data.decode("utf-8")


def _install_metrics(ctx: AppContext, *, sleep: Callable[[float], None] = time.sleep) -> None:
    ctx.console.step("Installing metrics-server")
    if ctx.runner.run(["kubectl", "get", "deployment", "metrics-server", "-n", "kube-system"]).ok:
        ctx.console.checkpoint("metrics-server already installed")
        return
    manifest = _metrics_manifest(sleep)
    applied = ctx.runner.run(["kubectl", "apply", "-f", "-"], input=manifest)
    for _attempt in range(METRICS_APPLY_RETRIES):
        if applied.ok:
            break
        ctx.console.progress("Could not apply metrics-server. Trying again")
        sleep(METRICS_APPLY_RETRY_SECONDS)
        applied = ctx.runner.run(["kubectl", "apply", "-f", "-"], input=manifest)
    if not applied.ok:
        raise AapDemoError(
            f"Failed to apply metrics-server: {applied.stderr.strip() or applied.stdout.strip()}",
            hint="Check internet access or install metrics-server manually.",
        )
    patched = ctx.runner.run(
        [
            "kubectl",
            "patch",
            "deployment",
            "metrics-server",
            "-n",
            "kube-system",
            "--type=json",
            "-p",
            '[{"op":"add","path":"/spec/template/spec/containers/0/args/-",'
            '"value":"--kubelet-insecure-tls"}]',
        ]
    )
    if not patched.ok:
        raise AapDemoError(
            f"Failed to patch metrics-server: {patched.stderr.strip() or patched.stdout.strip()}",
            hint="Check cluster status or patch metrics-server manually.",
        )
    ctx.console.checkpoint("metrics-server installed")


def _wait_for_node(ctx: AppContext, *, sleep: Callable[[float], None]) -> None:
    """Wait until the node takes pods, before anything is scheduled on it.

    The MicroShift API check only proves the API answers. Without this wait,
    NFS's 240s window ran out while the node was still tainted not-ready.
    """
    ctx.console.step("Waiting for the node")
    shown = ""
    for attempt in range(NODE_READY_ATTEMPTS):
        blocker = infra_crc.node_blocker(ctx.runner, ctx.kubeconfig)
        if blocker is None:
            ctx.console.checkpoint("Node is ready for pods")
            return
        if blocker != shown:
            ctx.console.progress(f"Waiting: {blocker}")
            shown = blocker
        if attempt < NODE_READY_ATTEMPTS - 1:
            sleep(NODE_READY_PAUSE_SECONDS)
    minutes = int(NODE_READY_ATTEMPTS * NODE_READY_PAUSE_SECONDS // 60)
    raise AapDemoError(
        f"The node was not ready for pods after {minutes} minutes: {shown}",
        hint="Check it with: kubectl describe nodes. When it is Ready, run the command again.",
    )


def _nfs_available(ctx: AppContext, *deployments: str, timeout: str) -> bool:
    # Detach so kubectl's watch cannot draw on the terminal and leave a
    # second copy of the live checklist line behind.
    return ctx.runner.run(
        [
            "kubectl",
            "wait",
            "--for=condition=Available",
            *(f"deployment/{name}" for name in deployments),
            "-n",
            "nfs-storage",
            f"--timeout={timeout}",
        ],
        detach=True,
    ).ok


def _require_nfs_deployment(ctx: AppContext, name: str) -> None:
    ctx.console.progress(f"Waiting for {name}")
    # Bash gives nfs-server two 120s windows, which cover a first image pull.
    if not _nfs_available(ctx, name, timeout="240s"):
        raise AapDemoError(
            f"{name} did not become ready, so nfs-local-rwx cannot provision storage",
            hint="Check the NFS pods: kubectl get pods -n nfs-storage",
        )


def _apply_nfs_manifest(ctx: AppContext, manifest: str, name: str) -> None:
    ctx.console.progress(f"Applying {name}")
    applied = kubectl.apply_stdin(ctx.runner, manifest)
    if not applied.ok:
        raise AapDemoError(
            f"Could not apply {name} for nfs-local-rwx",
            hint=(applied.stderr or applied.stdout or "").strip() or None,
        )


def install_nfs(ctx: AppContext) -> None:
    """Ensure ``nfs-local-rwx`` can provision storage, or raise ``AapDemoError``.

    The StorageClass ships in the provisioner manifest, so its presence alone
    does not show that anything is serving it. A class whose deployments stay
    unavailable goes through setup again, which repairs a partial install. The
    full wait comes first, so a slow start after ``crc start`` is not re-applied.
    """
    ctx.console.step("Setting up NFS storage")
    if ctx.runner.run(["kubectl", "get", "sc", "nfs-local-rwx"]).ok and _nfs_available(
        ctx, "nfs-server", "nfs-provisioner", timeout="120s"
    ):
        ctx.console.checkpoint("nfs-local-rwx StorageClass already exists")
        return
    ctx.console.progress("Granting the privileged SCC")
    scc_mod.require_namespace_sccs(ctx, "nfs-storage", required=("privileged",))
    listed = ctx.runner.run(
        [
            "kubectl",
            "get",
            "sc",
            "-o",
            'jsonpath={.items[?(@.metadata.annotations.storageclass\\.kubernetes\\.io/is-default-class=="true")].metadata.name}',
        ]
    )
    storage_class = (listed.stdout or "").split()[0] if (listed.stdout or "").strip() else ""
    if not storage_class:
        storage_class = "topolvm-provisioner"
    server = packaged.read(packaged.MANIFESTS, "nfs-server.yaml").replace(
        "__DEFAULT_SC__", storage_class
    )
    _apply_nfs_manifest(ctx, server, "nfs-server")
    _require_nfs_deployment(ctx, "nfs-server")
    nfs_ip = kubectl.jsonpath(
        ctx.runner,
        "svc",
        "nfs-server",
        "-n",
        "nfs-storage",
        path="{.spec.clusterIP}",
    )
    if not nfs_ip:
        raise AapDemoError("NFS server did not get a ClusterIP")
    provisioner = packaged.read(packaged.MANIFESTS, "nfs-provisioner.yaml").replace(
        "__NFS_SERVER_IP__", nfs_ip
    )
    _apply_nfs_manifest(ctx, provisioner, "nfs-provisioner")
    _require_nfs_deployment(ctx, "nfs-provisioner")
    if not ctx.runner.run(["kubectl", "get", "sc", "nfs-local-rwx"]).ok:
        raise AapDemoError(
            "nfs-local-rwx StorageClass is still missing after NFS setup",
            hint="Check the NFS pods: kubectl get pods -n nfs-storage",
        )
    ctx.console.checkpoint("nfs-local-rwx StorageClass created")


def _ensure_stable(
    ctx: AppContext, secret: Path, *, sleep: Callable[[float], None], bundle: Optional[Path] = None
) -> None:
    attempts = int(ctx.env.get("AAP_DEMO_CRC_STABILITY_ATTEMPTS", infra_crc.STABILITY_ATTEMPTS))
    pause = float(ctx.env.get("AAP_DEMO_CRC_STABILITY_SLEEP", infra_crc.STABILITY_SLEEP_SECONDS))
    if infra_crc.wait_until_stable(
        ctx.runner, kubeconfig=ctx.kubeconfig, attempts=attempts, sleep_seconds=pause, sleep=sleep
    ):
        return
    ctx.console.warn("CRC did not remain healthy after setup; restarting CRC once...")
    try:
        # Allow a slow VM restart while ensuring a stuck recovery eventually fails.
        extra = ["-b", str(bundle)] if bundle is not None else []
        restarted = infra_crc.start_vm(ctx, "-p", str(secret), *extra, timeout=600)
    except AapDemoError as exc:
        raise AapDemoError(
            f"CRC recovery restart failed: {exc.message}",
            hint=infra_crc.health_failure_hint(ctx.env, platform.system()),
        ) from exc
    if not restarted.ok:
        detail = (restarted.stderr or restarted.stdout or "").strip()
        hint = infra_crc.health_failure_hint(ctx.env, platform.system())
        raise AapDemoError(
            f"CRC recovery restart failed (exit {restarted.returncode})",
            hint=f"{detail}\n{hint}" if detail else hint,
        )
    if infra_crc.wait_until_stable(
        ctx.runner,
        kubeconfig=ctx.kubeconfig,
        attempts=attempts,
        sleep_seconds=pause,
        sleep=sleep,
    ):
        return
    raise AapDemoError(
        "CRC did not remain running after create",
        hint=infra_crc.health_failure_hint(ctx.env, platform.system()),
    )


def _mirror_versions(floor: str) -> List[str]:
    """The mirror's versions for this host, or a retry message when it can't be read."""
    try:
        return bundle_mirror.host_versions(minimum=floor)
    except OSError as exc:
        raise AapDemoError(
            "Could not read the MicroShift versions from mirror.openshift.com",
            hint=f"Check the network connection and run create again. ({exc})",
        ) from exc


def _target_version(ctx: AppContext, home: Path, state: str) -> Optional[ocp_version.Resolved]:
    """The ``--ocp-version`` create builds, or None for the old ``CRC_VERSION`` path.

    An existing VM of another version stops here, before any change.
    """
    legacy = ocp_version.legacy_setting(ctx)
    value = ocp_version.requested(ctx)
    if legacy and not value:
        ctx.console.warn(f"{legacy} is deprecated. Use --ocp-version (aap-demo ocp-version-list).")
        return None
    profiles = ocp_version.load_profiles()
    floor = min((p.minimum for p in profiles.values()), key=ocp_version.parse)
    target = ocp_version.resolve(
        value,
        profiles=profiles,
        available=lambda: _mirror_versions(floor),
    )
    if state != infra_crc.STATE_NOT_CREATED:
        existing = infra_crc.machine_bundle_version(home)
        if existing and value and not ocp_version.matches(value, existing):
            raise AapDemoError(
                f"The existing cluster runs MicroShift {existing}, not {value}",
                hint=f"Run aap-demo destroy, then aap-demo create --ocp-version {value}.",
            )
    return target


def _check_channel_fit(ctx: AppContext, target: Optional[ocp_version.Resolved]) -> None:
    """Refuse to build a cluster the configured channel cannot deploy on (#697).

    ``deploy`` already hard-stops on a channel the running cluster's profile
    does not serve (ADR-041). When the target version is known here, the same
    refusal moves ahead of the bundle download and the VM build, so the wait
    ends with the fix instead of after it. ``--force`` downgrades the refusal
    to a warning: the cluster may still be worth building for a channel set
    later.
    """
    if target is None:
        return
    channel = str(ctx.config.get("deploy.channel", "stable-2.7") or "stable-2.7")
    problem = ocp_version.channel_problem(target.profile, channel)
    if problem is None:
        return
    if ctx.force:
        ctx.console.warn(f"{problem[0]}. {problem[1]} --force was given, so create continues.")
        return
    raise AapDemoError(problem[0], hint=problem[1])


def host_network_access(ctx: AppContext) -> bool:
    """Whether a new VM gets CRC host-network-access. On unless turned off."""
    value = (ctx.env.get(HOST_NETWORK_ENV) or "true").strip().lower()
    return value not in {"0", "false", "no", "off"}


_PLAIN_ARG = re.compile(r"[A-Za-z0-9_.:\\/=+-]+")


def _shell_command(argv: List[str], *, windows: Optional[bool] = None) -> str:
    """argv to paste into the user's shell.

    On Windows anything but plain path characters is double-quoted: ``&``,
    ``^`` and spaces are literal inside quotes in both cmd.exe and
    PowerShell, and a Windows path cannot contain ``"``.
    """
    if not (os.name == "nt" if windows is None else windows):
        return shlex.join(argv)
    return " ".join(arg if _PLAIN_ARG.fullmatch(arg) else f'"{arg}"' for arg in argv)


def _crc_setup_hint(setup_argv: List[str]) -> str:
    """Explain a failed ``crc setup`` for this host.

    Linux setup can need sudo and setcap. macOS uses the admin helper.
    Windows uses neither. Do not suggest a MicroShift release below the floor.
    """
    rerun = f"Run `{_shell_command(setup_argv)}` in a terminal, then `aap-demo create` again."
    system = platform.system()
    if system == "Linux":
        return (
            "crc setup uses sudo to run setcap cap_net_bind_service=+ep "
            "on the crc binary (CAP_NET_BIND_SERVICE) so CRC can bind low "
            "ports without staying root. aap-demo does not grant that "
            f"capability. {rerun}"
        )
    if system == "Darwin":
        return f"crc setup uses the macOS admin helper. {rerun}"
    return rerun


def create(
    ctx: AppContext,
    *,
    sleep: Callable[[float], None] = time.sleep,
    host: Optional[HostResources] = None,
    which: Callable[[str], Optional[str]] = _which,
) -> None:
    """Bound create's subprocesses so stalled setup cannot hide the final gate."""

    class CreateRunner:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        def run(self, argv: Any, **kwargs: Any) -> Any:
            if kwargs.get("timeout") is None:
                # CRC setup/start can take much longer than individual probes.
                kwargs["timeout"] = (
                    1200 if list(argv[:2]) in (["crc", "start"], ["crc", "setup"]) else 300
                )
            return self.inner.run(argv, **kwargs)

    runner = ctx.runner
    ctx.runner = CreateRunner(runner)
    try:
        _create(ctx, sleep=sleep, host=host, which=which)
    except AapDemoError as exc:
        if exc.message.startswith("command timed out"):
            raise AapDemoError(
                exc.message, hint=infra_crc.health_failure_hint(ctx.env, platform.system())
            ) from exc
        raise
    finally:
        ctx.runner = runner


def _create(
    ctx: AppContext,
    *,
    sleep: Callable[[float], None] = time.sleep,
    host: Optional[HostResources] = None,
    which: Callable[[str], Optional[str]] = _which,
) -> None:
    """Create a MicroShift CRC cluster. Raises where bash called ``exit 1``."""
    preset = str(ctx.config.get("crc.preset", "microshift") or "microshift")
    if preset != "microshift":
        raise AapDemoError(
            "The OpenShift preset is not available in this release",
            hint="Use the MicroShift preset.",
        )

    preflight.require_local_kubeconfig(ctx)

    home = user_home(ctx.env)
    if platform.system() == "Linux" and not (home / ".crc" / "crc-http.sock").is_socket():
        ctx.console.warn("CRC daemon socket is missing. Start it with: crc daemon")

    status: Dict[str, Any] = {}
    if which("crc") is None:
        state = infra_crc.STATE_NOT_CREATED
    else:
        status = infra_crc.status_json(ctx.runner)
        state = infra_crc.state_from_status(status)
        if state == infra_crc.STATE_RUNNING:
            raise AapDemoError(
                "CRC is already running",
                hint=(
                    "Use 'aap-demo destroy' to remove it first, or 'aap-demo deploy' to deploy AAP"
                ),
            )

    # Local checks first: a missing pull secret must stop create before it asks
    # questions, downloads a bundle, runs crc setup, or upgrades CRC.
    secret = _require_pull_secret(ctx, home)

    # A missing client or failed status probe does not mean the VM disappeared.
    # Keep setup for that case, but select the bundle from the recorded VM.
    existing_vm = state != infra_crc.STATE_NOT_CREATED or infra_crc.machine_exists(home)
    target = _target_version(ctx, home, infra_crc.STATE_STOPPED if existing_vm else state)
    _check_channel_fit(ctx, target)

    host_info = host if host is not None else host_facts.resources()
    _ask_vm_size(ctx, host_info, which=which)
    vm_cpus, vm_memory, disk_gb, pv_gb = _resources(ctx)
    _require_host_fit(vm_cpus, vm_memory, host_info)
    _warn_crc_disk(ctx, home, target)

    host_conflicts.check(ctx)
    bundled, upgraded = infra_crc.ensure_managed_crc(ctx, which=which)
    if upgraded and existing_vm:
        # The VM keeps its own MicroShift bundle (#534). The new CRC binary
        # still needs `crc setup` below, and the start carries the VM's bundle.
        ctx.console.out(
            "CRC was upgraded. The existing cluster is kept and starts on its own"
            " MicroShift bundle."
        )
    if not infra_crc.instance_from_status(status, home):
        # A new VM: what was recorded about the old cluster no longer holds (#387).
        _forget_old_cluster(ctx)
    steps = [
        "Checking host resources",
        "Checking the pull secret",
        "MicroShift",
        "Preflight",
        "Starting CRC",
        "Waiting for CRC SSH",
        "Checking the CRI-O pull secret",
        "Configuring the nip.io base domain",
        "Waiting for the MicroShift API",
        "Configuring kubeconfig",
        "Waiting for the node",
    ]
    if which("podman"):
        steps.append("Registering the podman remote connection")
    steps.extend(
        [
            "Installing metrics-server",
            "Setting up NFS storage",
            "Configuring CoreDNS",
            "Setting inotify limits",
            "Trusting the ingress certificate",
        ]
    )
    ctx.console.tasks(steps, title="Creating aap-demo crc cluster")
    ctx.console.step("Checking host resources")
    cpus, memory_mb = host_info
    if cpus > 0 and memory_mb > 0:
        if cpus < 4 or memory_mb < 10240:
            ctx.console.warn("MicroShift requires at least 4 CPUs and 10GB RAM.")
            ctx.console.note(f"Your host has {cpus} CPUs and {memory_mb // 1024}GB RAM.")
        ctx.console.checkpoint(f"Host has {cpus} CPUs and {memory_mb // 1024}GB RAM")
    else:
        ctx.console.warn(
            "Could not read this computer's CPUs and RAM, so the VM size was not checked"
        )

    ctx.console.step("Checking the pull secret")
    ctx.console.checkpoint(f"Pull secret: {display_path(secret, home)}")

    ctx.console.step("MicroShift")
    bundle_path: Optional[Path] = None
    if not existing_vm:
        if target is not None and not target.builtin:
            bundle_path = bundle_fetch.ensure_bundle(ctx, target.version)
        # CRC's own bundle: report what the installed CRC says it ships.
        shown = target.version if target is not None and not target.builtin else bundled
    else:
        # An existing VM keeps its own MicroShift version even when the
        # installed CRC defaults to a newer bundle (#534, #166).
        shown = infra_crc.machine_bundle_version(home) or bundled
        bundle_path = infra_crc.start_bundle(ctx, home=home)
    if target is not None and not target.stable:
        ctx.console.warn(f"MicroShift {shown} is not a version aap-demo has tested")
    ctx.console.checkpoint(f"MicroShift: {shown}")

    ctx.console.step("Preflight")

    _set_crc_config(ctx, "preset", "microshift")
    ctx.console.progress("CRC preset: microshift")

    if not existing_vm and platform.system() in HOST_NETWORK_SYSTEMS:
        # Lets pods reach the host, such as AO's Ollama (ADR-046). CRC applies
        # it only to a VM it creates after crc setup.
        allow = host_network_access(ctx)
        result = ctx.runner.run(
            ["crc", "config", "set", "host-network-access", "true" if allow else "false"]
        )
        if not result.ok:
            detail = (result.stderr or result.stdout or "").strip()
            if not allow:
                # The user asked for no host access; do not create a VM that may have it.
                raise AapDemoError(
                    "Could not turn off CRC host-network-access",
                    hint=detail
                    or f"Run crc config set host-network-access false, or unset "
                    f"{HOST_NETWORK_ENV}.",
                )
            ctx.console.warn(
                "Could not turn on CRC host-network-access, so AO's ollama provider will not "
                "reach Ollama on this host." + (f" {detail}" if detail else "")
            )
        elif allow:
            ctx.console.progress("CRC host network access: on")
            ctx.console.note(
                "Pods in the VM can reach services on this host's 127.0.0.1, such as Ollama. "
                f"To create the VM without it, set {HOST_NETWORK_ENV}=false."
            )
        else:
            ctx.console.progress(f"CRC host network access: off ({HOST_NETWORK_ENV})")
            ctx.console.note(
                "AO's ollama provider cannot reach Ollama on this host. "
                "Use AO_LLM_PROVIDER=external instead."
            )

    if state == infra_crc.STATE_NOT_CREATED or upgraded:
        # A new VM, or a CRC upgrade: the new binary needs setup even when the
        # VM stays (#166).
        ctx.console.progress("Running CRC setup...")
        # Without -b, setup downloads the bundle this CRC ships even when create
        # starts another one. A local file is extracted, not downloaded.
        setup_argv = ["crc", "setup"]
        if bundle_path is not None:
            setup_argv += ["-b", str(bundle_path)]
        setup = ctx.runner.run(setup_argv, sink=ctx.console.log_sink(verbose=ctx.verbose))
        if not setup.ok:
            release = infra_crc.managed_crc_release()
            raise AapDemoError(
                f"crc setup failed for CRC {release}",
                hint=_crc_setup_hint(setup_argv),
            )

    for setting, value in (
        ("cpus", str(vm_cpus)),
        ("memory", str(vm_memory)),
        ("disk-size", str(disk_gb)),
        ("persistent-volume-size", str(pv_gb)),
    ):
        _set_crc_config(ctx, setting, value)
    ctx.console.progress(
        f"Resources: {vm_cpus} CPUs, {vm_memory // 1024}GB RAM, "
        f"{disk_gb}GB disk ({pv_gb}GB for PVs)"
    )
    # CRC post-start writes api.crc.testing into /etc/hosts with its admin
    # helper. That helper exits 1 on macOS when it cannot authorize, and CRC
    # then stops with "Error running post start: exit status 1". Routes here
    # use nip.io, so those hosts entries are unused.
    _set_crc_config(ctx, "modify-hosts-file", "false")
    ctx.console.checkpoint("Completed Preflight")

    _start_crc(ctx, secret, bundle=bundle_path)
    if not _persistent_store_ok(ctx):
        raise AapDemoError("Persistent CRI-O storage setup failed")

    resolver = Path("/etc/resolver/testing")
    if resolver.is_file() and os.access("/etc/resolver", os.W_OK):
        resolver.unlink()
        ctx.console.note("Removed broken /etc/resolver/testing")

    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        raise AapDemoError("No CRC SSH key found. Cannot configure nip.io baseDomain.")

    _wait_ssh(ctx, key, sleep=sleep)
    ensure_crio_pull_secret(ctx, key, secret)
    _grow_root(ctx, key)
    _configure_nipio(ctx, key, sleep=sleep)

    ctx.console.step("Configuring kubeconfig")
    kubeconfig_mod.sync_local_context(ctx, key)
    ctx.console.checkpoint(f"Kubeconfig saved to {display_path(ctx.kubeconfig, home)}")
    _wait_for_node(ctx, sleep=sleep)

    podman = which("podman")
    if podman:
        ctx.console.step("Registering the podman remote connection")
        if _optional_step(
            ctx,
            lambda: ctx.runner.run(
                [
                    "podman",
                    "system",
                    "connection",
                    "add",
                    "aap-demo",
                    "--identity",
                    str(key),
                    "ssh://core@127.0.0.1:2222/run/podman/podman.sock",
                ]
            ),
            "Could not register the podman connection.",
        ):
            ctx.console.progress("podman --connection aap-demo build .")
            ctx.console.checkpoint("Podman remote connection registered")

    _install_metrics(ctx, sleep=sleep)
    install_nfs(ctx)
    coredns.configure(ctx, sleep=sleep)

    ctx.console.step("Setting inotify limits")
    if _optional_step(
        ctx,
        lambda: ssh_mod.exec_remote(
            ctx.runner,
            key,
            "sysctl",
            "-w",
            "fs.inotify.max_user_watches=2099999999",
            "fs.inotify.max_user_instances=2099999999",
            "fs.inotify.max_queued_events=2099999999",
            sudo=True,
        ),
        "Could not set inotify limits.",
    ):
        ctx.console.checkpoint("inotify limits configured")

    _ensure_stable(ctx, secret, sleep=sleep, bundle=bundle_path)
    from aap_demo.cluster import ingress_ca

    ingress_ca.trust_step(ctx)
    if not infra_crc.wait_until_stable(
        ctx.runner,
        kubeconfig=ctx.kubeconfig,
        attempts=int(ctx.env.get("AAP_DEMO_CRC_STABILITY_ATTEMPTS", infra_crc.STABILITY_ATTEMPTS)),
        sleep_seconds=float(
            ctx.env.get("AAP_DEMO_CRC_STABILITY_SLEEP", infra_crc.STABILITY_SLEEP_SECONDS)
        ),
        sleep=sleep,
    ):
        raise AapDemoError(
            "CRC did not remain healthy after create",
            hint=infra_crc.health_failure_hint(ctx.env, platform.system()),
        )
    ctx.console.finish_checklist()
    ctx.console.next_steps(
        (
            ("aap-demo deploy", "Deploy AAP 2.7"),
            ("aap-demo status", "Show cluster and AAP status"),
            ("aap-demo oc cluster-info", "Run oc against this cluster"),
            ("aap-demo ssh", "Open a shell on the cluster node"),
        )
    )


def _forget_old_cluster(ctx: AppContext) -> None:
    """Drop the addon state that described a VM that no longer exists.

    Fleet's stored UIDs would make it refuse the next cluster, and a stale
    ``addons.enabled`` makes commands skip installs they need (#387).
    """
    from aap_demo.addons.common.state import forget_enabled
    from aap_demo.addons.fleet.state import forget_cluster_state
    from aap_demo.addons.portal import forget_cluster_state as forget_portal_state

    forget_enabled(ctx)
    forget_cluster_state(ctx)
    forget_portal_state(ctx)


def destroy(
    ctx: AppContext,
    *,
    reset: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    which: Callable[[str], Optional[str]] = _which,
) -> None:
    """Delete the CRC VM. ``--reset`` removes the aap-demo config file too."""
    if which("crc") is None:
        raise PrerequisiteError(
            "CRC (OpenShift Local) is required but not found",
            hint="Download from: https://console.redhat.com/openshift/create/local",
        )
    home = user_home(ctx.env)
    if not infra_crc.has_instance(ctx.runner, home=home):
        raise AapDemoError(
            "No CRC cluster to delete",
            hint="Run 'aap-demo create' to create one.",
        )
    ctx.console.out("")
    ctx.console.out("WARNING: This will DELETE the entire CRC cluster!")
    ctx.console.out("")
    ctx.console.out("  • All cluster data will be PERMANENTLY DESTROYED")
    ctx.console.out("  • All PVC storage will be LOST")
    ctx.console.out("  • All deployed applications will be removed")
    ctx.console.out("  • You will need to redeploy AAP from scratch")
    ctx.console.out("")
    if not ctx.quiet and not ctx.assume_yes:
        prompts.timed_continue(ctx.console, seconds=DESTROY_CONFIRM_SECONDS, wait=sleep)

    podman = which("podman")
    steps = ["Deleting the CRC cluster"]
    if podman:
        steps.append("Removing the podman connection")
    ctx.console.tasks(steps)
    ctx.console.step("Deleting the CRC cluster")

    if not _persistent_store_ok(ctx):
        raise AapDemoError(
            "Persistent CRI-O image storage could not be detached — refusing to delete the cluster"
        )

    ctx.console.progress("Deleting the CRC VM")

    def _delete_vm():
        # detach keeps crc off this terminal. Its delete UI opens /dev/tty and
        # erases the live line; a new session cannot open /dev/tty. Only -f is
        # used: without it crc asks to confirm, reads no answer, deletes
        # nothing, and still exits 0.
        deleted_vm = ctx.runner.run(["crc", "delete", "-f"], detach=True)
        if not deleted_vm.ok and infra_crc.machine_exists(home):
            # Hyper-V refuses to remove a VM that is still stopping ("machine in
            # invalid state for action"). Stop it outright, then try once more.
            ctx.runner.run(["crc", "stop", "-f"], detach=True)
            deleted_vm = ctx.runner.run(["crc", "delete", "-f"], detach=True)
        return deleted_vm

    # Paint from this thread. crc holds the wait long enough that the
    # checklist's own refresh thread stops, which is why clean spins and
    # destroy did not.
    deleted = ctx.console.paint_while(_delete_vm)
    # Success is the VM being gone, not crc's exit code.
    if not deleted.ok or infra_crc.machine_exists(home):
        detail = (deleted.stderr or deleted.stdout or "").strip()
        raise AapDemoError(
            "CRC delete failed — the VM still exists; config preserved",
            hint=(f"crc said: {detail[-400:]}\n  " if detail else "")
            + "Try again: aap-demo destroy --yes. "
            + "If it fails again: crc stop -f, then crc delete -f",
        )
    ctx.console.checkpoint("CRC cluster deleted")
    _forget_old_cluster(ctx)

    if podman:
        ctx.console.step("Removing the podman connection")
        ctx.runner.run(["podman", "system", "connection", "remove", "aap-demo"])
        ctx.console.checkpoint("Podman connection removed")
    if reset:
        config_path = ctx.paths.config_file
        if config_path.is_file():
            config_path.unlink()
        ctx.console.success("Config reset — next 'aap-demo create' will start fresh")
