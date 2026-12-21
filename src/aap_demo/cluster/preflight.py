"""Kubeconfig/context preflight — ports ``setup_kubeconfig`` and
``verify_cluster_type``.

Bash runs ``setup_kubeconfig`` from the dispatch block *before* every command
that touches a cluster: it checks for ``kubectl`` or ``oc``,
exports ``KUBECONFIG`` to the ``--kubeconfig`` override or the resolved
default, re-extracts the kubeconfig over SSH when ``kubectl cluster-info``
fails, and applies ``--context`` with ``kubectl config use-context``. The
non-lifecycle commands additionally get ``verify_cluster_type``'s
"no cluster" / "cluster is stopped" warning.

``oc login`` changes the current context of the kubeconfig, so cluster commands
stop unless the API server is local. That ports ``includes/kubeconfig-guard.sh``.

The ``export`` half is reproduced by wrapping ``ctx.runner`` in an
``EnvRunner`` carrying the resolved ``KUBECONFIG``, so *every* later
subprocess sees it — a Python process cannot export into its own ambient
environment the way a shell script's ``export`` does for the rest of the
script.
"""

from __future__ import annotations

import ipaddress
import os
import platform
import shlex
import shutil
from pathlib import Path
from typing import Any, Callable, List, Mapping, Optional
from urllib.parse import urlsplit

from aap_demo.cluster import kubeconfig as kubeconfig_mod
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, PrerequisiteError
from aap_demo.core.paths import user_home
from aap_demo.exec import ssh as ssh_mod
from aap_demo.exec.runner import EnvRunner, kubectl_client
from aap_demo.infra import crc as infra_crc
from aap_demo.infra import ocp_version

#: Bash uses a 2-second connect timeout for the refresh attempt specifically,
#: not ``CRC_SSH_OPTS``' 10 seconds.
REFRESH_CONNECT_TIMEOUT = 2

#: Set to target a remote API server on purpose. Same name as the bash guard.
ALLOW_REMOTE_ENV = "AAP_DEMO_ALLOW_REMOTE_KUBECONFIG"
ALLOW_REMOTE_VALUES = frozenset({"1", "true", "TRUE", "yes", "YES"})
LOCAL_API_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "api.crc.testing"})
#: ``crc ip`` can hang when the daemon is unhealthy.
CRC_IP_TIMEOUT = 2
LOCAL_CONTEXT_NAMES = ("microshift", "aap-demo")
SERVER_JSONPATH = "jsonpath={.clusters[0].cluster.server}"
ALL_SERVERS_JSONPATH = 'jsonpath={range .clusters[*]}{.cluster.server}{"\\n"}{end}'


def _default_client_versions() -> Optional[tuple[str, str]]:
    """The default ``create`` cluster as (MicroShift minor, Kubernetes version).

    Read from the same profile data as ``--ocp-version`` (ADR-041) so the
    install hints track the default cluster instead of drifting on their own
    (#515). Bump ``kubernetes`` in the profile when ``stable`` moves.
    """
    try:
        profile = ocp_version.default_profile(ocp_version.load_profiles())
    except AapDemoError:
        return None
    if not profile.kubernetes:
        return None
    stable = ocp_version.parse(profile.stable)
    return f"{stable[0]}.{stable[1]}", profile.kubernetes


def kubectl_install_hint(system: Optional[str] = None) -> str:
    """Return copy-pasteable kubectl installation guidance for an OS.

    The pinned commands track the default cluster's Kubernetes version from
    the ``--ocp-version`` profile data instead of hardcoded pins that drift
    (#515). With no profile version, fall back to the official docs only.
    """
    name = system or platform.system()
    install_docs = "https://kubernetes.io/docs/tasks/tools/"
    versions = _default_client_versions()
    if versions is None:
        return (
            f"See {install_docs} for kubectl installation options.\n"
            "Choose a client within one minor version of the cluster's API server,\n"
            "make sure kubectl is on PATH, then run aap-demo again."
        )
    microshift, kubernetes = versions
    minor = kubernetes.rsplit(".", 1)[0]
    cluster = f"Install kubectl for the default MicroShift {microshift} cluster:"
    if name == "Darwin":
        install_docs += "install-kubectl-macos/"
        commands = (
            f"brew install kubernetes-cli@{minor} &&\n"
            f'  export PATH="$(brew --prefix kubernetes-cli@{minor})/bin:$PATH"'
        )
    elif name == "Windows":
        install_docs += "install-kubectl-windows/"
        # WinGet may have a different patch release from the Linux mirror.
        commands = r"""$minor = "@minor@"
$versions = winget show --id Kubernetes.kubectl --exact --versions --source winget
$match = $versions | ForEach-Object { $_.Trim() } |
  Where-Object { $_ -like "$minor.*" -and $_ -match '^\d+\.\d+\.\d+$' } |
  Sort-Object { [version]$_ } -Descending | Select-Object -First 1
if ($match) {
  winget install --id Kubernetes.kubectl --exact --source winget --version $match
} else {
  Write-Warning "No matching kubectl $minor package. See https://kubernetes.io/docs/tasks/tools/install-kubectl-windows/"
}""".replace("@minor@", minor)
    elif name == "Linux":
        install_docs += "install-kubectl-linux/"
        commands = f"""KUBECTL_ARCH="$(uname -m)"
case "$KUBECTL_ARCH" in
  x86_64) KUBECTL_ARCH=amd64 ;;
  aarch64|arm64) KUBECTL_ARCH=arm64 ;;
  *) echo "Unsupported architecture: $KUBECTL_ARCH" >&2; KUBECTL_ARCH="" ;;
esac
if [ -z "$KUBECTL_ARCH" ]; then
  echo "See the official kubectl installation options." >&2
elif KUBECTL_TMP="$(mktemp -d)"; then
  KUBECTL_URL="https://dl.k8s.io/release/v{kubernetes}/bin/linux/$KUBECTL_ARCH/kubectl"
  if curl -fLsS -o "$KUBECTL_TMP/kubectl" "$KUBECTL_URL" &&
    curl -fLsS -o "$KUBECTL_TMP/kubectl.sha256" "$KUBECTL_URL.sha256" &&
    KUBECTL_SHA256="$(cat "$KUBECTL_TMP/kubectl.sha256")" &&
    KUBECTL_ACTUAL="$(sha256sum < "$KUBECTL_TMP/kubectl")" &&
    [ "${{KUBECTL_ACTUAL%% *}}" = "$KUBECTL_SHA256" ] &&
    install -Dm755 "$KUBECTL_TMP/kubectl" "$HOME/.local/bin/kubectl"; then
    export PATH="$HOME/.local/bin:$PATH"
  else
    echo "Could not download, verify, or install kubectl." >&2
  fi
  rm -rf -- "$KUBECTL_TMP"
else
  echo "Could not create a temporary directory for kubectl." >&2
fi"""
    else:
        return (
            f"Unsupported platform: {name}. See {install_docs}\n"
            "Make sure kubectl or oc is on PATH, then run aap-demo again."
        )

    shell_note = "Run these commands in Bash.\n" if name == "Linux" else ""
    terminal_note = "Open a new terminal after installing. " if name == "Windows" else ""
    return (
        f"{cluster}\n"
        f"{shell_note}\n"
        f"{commands}\n\n"
        "The OpenShift CLI (oc) is an acceptable substitute for kubectl.\n"
        f"{terminal_note}Verify the installed client with "
        "kubectl version --client or oc version --client.\n"
        "For another cluster, choose a client within one minor version of its API server.\n"
        f"Other installation options: {install_docs}\n"
        "Once either client is available, run aap-demo again."
    )


def _export(ctx: AppContext) -> None:
    """Bash's ``export KUBECONFIG=...``, for a process that cannot export."""
    inner = ctx.runner.inner if isinstance(ctx.runner, EnvRunner) else ctx.runner
    ctx.env = ctx.kube_env()
    ctx.runner = EnvRunner(inner, ctx.env)


def has_kubectl(
    which: Optional[Callable[[str], Optional[str]]] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    """OpenShift's ``oc`` client also supplies the kubectl commands used here."""
    return kubectl_client(env, which=which) is not None


def _refresh_from_vm(ctx: AppContext, path: Path) -> bool:
    """Ports the SSH re-extraction inside ``setup_kubeconfig``.

    Any failure is silent: the stale kubeconfig is simply left in place for the
    command to fail against on its own. Unlike bash, this writes the same
    ``aap-demo`` file that ``aap-demo kubeconfig`` does, not the raw VM file.
    """
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        return False
    try:
        result = ssh_mod.exec_remote(
            ctx.runner,
            key,
            "cat",
            kubeconfig_mod.REMOTE_KUBECONFIG_PATH,
            sudo=True,
            connect_timeout=REFRESH_CONNECT_TIMEOUT,
            timeout=10,
        )
    except AapDemoError:
        return False
    if not result.ok or not result.stdout.strip():
        return False
    try:
        rendered = kubeconfig_mod.render(result.stdout)
    except AapDemoError:
        return False
    kubeconfig_mod.write_private(path, rendered)
    return True


def _apply_context(ctx: AppContext) -> None:
    """Ports the ``--context`` block."""
    name = ctx.kube_context
    if not name:
        return
    if ctx.runner.run(["kubectl", "config", "use-context", name]).ok:
        return
    listing = ctx.runner.run(["kubectl", "config", "get-contexts", "-o", "name"])
    names = [line.strip() for line in listing.stdout.splitlines() if line.strip()]
    available = "\n".join(f"  {n}" for n in names) if names else "  (none)"
    raise AapDemoError(f"Context '{name}' not found", hint=f"Available contexts:\n{available}")


def _server_host(server: str) -> str:
    """Lowercase host of a kubeconfig server URL, without brackets or port."""
    target = server if "://" in server else f"https://{server}"
    try:
        return (urlsplit(target).hostname or "").lower()
    except ValueError:
        return ""


def _crc_ip(ctx: AppContext, finder: Callable[[str], Optional[str]]) -> Optional[str]:
    if finder("crc") is None:
        return None
    try:
        result = ctx.runner.run(["crc", "ip"], timeout=CRC_IP_TIMEOUT)
    except AapDemoError:
        return None
    if not result.ok:
        return None
    try:
        return str(ipaddress.ip_address(result.stdout.strip()))
    except ValueError:
        return None


def _crc_kubeconfig_hosts(ctx: AppContext) -> List[str]:
    """Hosts from CRC's own kubeconfig. ``oc login`` does not write to that file."""
    path = ssh_mod.crc_machines_dir(ctx.env) / "kubeconfig"
    if not path.is_file() or path.stat().st_size == 0:
        return []
    argv = ["kubectl", "--kubeconfig", str(path), "config", "view", "-o", ALL_SERVERS_JSONPATH]
    listed = ctx.runner.run(argv)
    return [_server_host(line) for line in listed.stdout.splitlines() if line.strip()]


def _host_is_local(ctx: AppContext, host: str, finder: Callable[[str], Optional[str]]) -> bool:
    if not host:
        return False
    if host in LOCAL_API_HOSTS or host == _crc_ip(ctx, finder):
        return True
    return host in _crc_kubeconfig_hosts(ctx)


def _read_config(ctx: AppContext, *args: str) -> str:
    # --kubeconfig accepts one file. Let kubectl merge multi-file environments.
    files = ctx.kubeconfig_files
    select = ["--kubeconfig", str(files[0])] if len(files) == 1 else []
    result = ctx.runner.run(["kubectl", *select, "config", *args], env=ctx.kube_env())
    if (
        not result.ok
        and args[0] == "view"
        and not result.stderr.strip().endswith("current-context must exist in order to minify")
    ):
        raise AapDemoError("Could not read the selected kubeconfig", hint=result.stderr.strip())
    return result.stdout.strip()


def _context_server(ctx: AppContext, context: Optional[str] = None) -> str:
    select = [f"--context={context}"] if context else []
    return _read_config(ctx, "view", *select, "--minify", "-o", SERVER_JSONPATH)


def _local_context_name(ctx: AppContext, finder: Callable[[str], Optional[str]]) -> Optional[str]:
    names = _read_config(ctx, "get-contexts", "-o", "name").split()
    for name in LOCAL_CONTEXT_NAMES:
        if name in names and _host_is_local(ctx, _server_host(_context_server(ctx, name)), finder):
            return name
    return None


def _remote_hint(
    path: Path, context: str, server: str, suggestion: Optional[str], *, multiple: bool
) -> str:
    quoted = shlex.quote(str(path))
    if suggestion:
        name = shlex.quote(suggestion)
        fix = (
            "Switch back to the local context:\n"
            f"    kubectl config use-context {name}\n"
            "  Or run one command with that context:\n"
            f"    aap-demo --context {name} <command>"
        )
    elif multiple:
        fix = "Select a local kubeconfig with aap-demo --kubeconfig <file> <command>."
    else:
        fix = (
            "This file has no local OpenShift Local context. Set it aside, then refresh it:\n"
            f"    mv {quoted} {shlex.quote(f'{path}.remote')}\n"
            "    aap-demo kubeconfig"
        )
    return (
        f"Current context: {context}\n"
        f"  API server: {server}\n"
        f"  Kubeconfig: {path}\n"
        "  oc login updates the current context of this file. aap-demo stopped before it\n"
        "  could read or change that cluster.\n"
        f"  {fix}\n"
        "  To target this API server on purpose:\n"
        f"    {ALLOW_REMOTE_ENV}=true aap-demo <command>"
    )


def _reject_remote(
    ctx: AppContext,
    path: Path,
    finder: Callable[[str], Optional[str]],
    *,
    allow_override: bool = True,
) -> None:
    """Ports ``aap_demo_reject_remote_kubeconfig``."""
    if allow_override and ctx.env.get(ALLOW_REMOTE_ENV, "") in ALLOW_REMOTE_VALUES:
        return
    if not any(p.is_file() and p.stat().st_size for p in ctx.kubeconfig_files):
        return
    server = _context_server(ctx)
    if not server or _host_is_local(ctx, _server_host(server), finder):
        return
    current = _read_config(ctx, "current-context")
    hint = _remote_hint(
        path,
        current or "(unknown)",
        server,
        _local_context_name(ctx, finder),
        multiple=len(ctx.kubeconfig_files) > 1,
    )
    if not allow_override:
        hint = hint.split("  To target this API server on purpose:")[0].rstrip()
    raise AapDemoError(
        "Kubeconfig points at a remote cluster",
        hint=hint,
    )


def require_local_kubeconfig(ctx: AppContext, *, which=None) -> None:
    """Lifecycle operations must not target a remote cluster, even with opt-in."""
    _reject_remote(
        ctx, ctx.kubeconfig, shutil.which if which is None else which, allow_override=False
    )


def setup_kubeconfig(
    ctx: AppContext,
    *,
    which: Optional[Callable[[str], Optional[str]]] = None,
    guard: bool = True,
    for_write: bool = False,
) -> Path:
    """Ports ``setup_kubeconfig``. Returns the path in use.

    ``guard=False`` is for the commands that never talk to the Kubernetes API.
    ``for_write=True`` lets create and kubeconfig populate a new destination
    without probing the API or refreshing the managed file during preflight.
    ``which`` is resolved on each call. A default argument would capture
    ``shutil.which`` at import, so a test patch — and a kubectl installed
    later on PATH — would never be seen.
    """
    finder = shutil.which if which is None else which
    if not has_kubectl(which, env={**os.environ, **ctx.env}):
        raise PrerequisiteError(
            "kubectl not found and no OpenShift CLI (oc) is available",
            hint=kubectl_install_hint(),
        )
    if for_write:
        _export(ctx)
        return ctx.kubeconfig

    override = ctx.kubeconfig_override
    if override is not None:
        # Bash exits 1 rather than falling back when an explicit
        # --kubeconfig does not exist.
        if not override.is_file():
            raise AapDemoError(f"Kubeconfig file not found: {override}")
        _export(ctx)
        _apply_context(ctx)
        if guard:
            _reject_remote(ctx, override, finder)
        return override

    path = ctx.kubeconfig
    path.parent.mkdir(parents=True, exist_ok=True)
    _export(ctx)
    _apply_context(ctx)
    if guard:
        _reject_remote(ctx, path, finder)
    if override is not None or for_write:
        return path
    # Refresh only after the context is known to be local, so a reachable remote
    # context can't skip the refresh and stay the target.
    try:
        reachable = ctx.runner.run(["kubectl", "cluster-info"], timeout=10).ok
    except AapDemoError:
        reachable = False
    # Only our managed file may be replaced. Ambient kubeconfigs can contain
    # credentials and contexts for other clusters, even when their current
    # context points at CRC.
    owned = ctx.kubeconfig_files == (ctx.paths.kubeconfig,) and not path.is_symlink()
    if not reachable and owned and _refresh_from_vm(ctx, path):
        _export(ctx)
        _apply_context(ctx)
        if guard:
            _reject_remote(ctx, path, finder)
    return path


def warn_cluster_state(ctx: AppContext, runner: Any = None) -> None:
    """Ports ``verify_cluster_type``.

    Bash prints these with plain ``echo`` — stdout — before the command's own
    output, and never fails on them. Suppressed for structured JSON/YAML output.
    """
    if ctx.output in ("json", "yaml"):
        return
    data = infra_crc.status_json(runner if runner is not None else ctx.runner)
    state = infra_crc.state_from_status(data)
    home = user_home(ctx.env)
    if state == infra_crc.STATE_NOT_CREATED and infra_crc.machine_exists(home):
        # A VM is on disk but `crc status` did not answer: a hung `crc start`
        # or a dead CRC daemon, not a missing cluster.
        ctx.console.out("WARNING: CRC is not responding, but a cluster exists")
        ctx.console.out(
            "  A 'crc start' may still be running. Run 'aap-demo diagnose' for host checks"
        )
        ctx.console.out("")
    elif state == infra_crc.STATE_NOT_CREATED:
        ctx.console.out("WARNING: No cluster exists")
        ctx.console.out("  Run 'aap-demo create' first")
        ctx.console.out("")
    elif state == infra_crc.STATE_STOPPED:
        ctx.console.out("WARNING: Cluster exists but is stopped")
        ctx.console.out("  Run 'crc start' to start it")
        ctx.console.out("")


__all__ = ["setup_kubeconfig", "warn_cluster_state"]
