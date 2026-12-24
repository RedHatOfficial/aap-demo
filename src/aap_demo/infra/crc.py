"""OpenShift Local (CRC) backend queries via the ``CommandRunner`` seam.

Ports the parts of ``includes/infra-crc.sh`` and ``includes/infra-api.sh``
needed by the read-only commands.
"""

from __future__ import annotations

import json
import ntpath
import os
import platform
import re
import shutil
import tempfile
from importlib.resources import files
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError
from aap_demo.core.paths import kubeconfig_env_value, user_home
from aap_demo.exec.runner import CompletedCommand

STATE_RUNNING = "running"
STATE_STOPPED = "stopped"
STATE_NOT_CREATED = "not_created"
STATE_UNKNOWN = "unknown"

#: Bash defaults (aap-demo.sh). ``CRC_VERSION`` may be lowered; the warning
#: still uses ``CRC_RECOMMENDED_VERSION``. Create and deploy both use this
#: floor, so a new cluster is the release deploy will accept.
RECOMMENDED_VERSION = "4.22"
MINIMUM_VERSION = "4.22"
#: Page the manual install hint points at. ``create`` installs the release in
#: ``data/crc-release`` itself; ``.github/workflows/crc-release.yaml`` opens a
#: pull request when crc-org/crc publishes a newer one.
CRC_DOWNLOAD_URL = "https://console.redhat.com/openshift/create/local"
_RELEASE_RE = re.compile(r"\d+(?:\.\d+){1,2}")
STABILITY_SAMPLES = 3
STABILITY_ATTEMPTS = 30
STABILITY_SLEEP_SECONDS = 5.0

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)")


def start_vm(ctx: AppContext, *args: str, timeout: Optional[float] = None) -> CompletedCommand:
    """Keep CRC's automatic kubeconfig merge out of the caller's file list."""
    with tempfile.TemporaryDirectory(prefix="aap-demo-crc-start-") as directory:
        kubeconfig = Path(directory) / "kubeconfig"
        return ctx.runner.run(
            ["crc", "start", *args],
            env={"KUBECONFIG": kubeconfig_env_value(kubeconfig)},
            sink=ctx.console.log_sink(verbose=ctx.verbose),
            timeout=timeout,
            # Keep vfkit alive when a noninteractive macOS launcher exits.
            detach=platform.system() == "Darwin" and not os.isatty(0),
        )


def managed_crc_release() -> str:
    """CRC release ``create`` installs. Bumped by the CRC release workflow."""
    return files("aap_demo.data").joinpath("crc-release").read_text(encoding="utf-8").strip()


def normalize_release(tag: str) -> str:
    """``v2.64.0`` and ``2.58.0+sha`` both become ``2.64.0`` / ``2.58.0``."""
    text = tag.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    text = text.split("+", 1)[0]
    if "-" in text:
        raise ValueError(f"pre-release CRC tag: {tag}")
    if _RELEASE_RE.fullmatch(text) is None:
        raise ValueError(f"unrecognized CRC release: {tag}")
    return text


def parse_release(tag: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in normalize_release(tag).split("."))


def release_is_newer(latest: str, current: str) -> bool:
    """True when ``latest`` is a newer CRC release than ``current``."""
    return parse_release(latest) > parse_release(current)


def crc_client_version(text: str) -> Optional[str]:
    """The ``CRC version:`` line from ``crc version``."""
    for line in text.splitlines():
        label, sep, value = line.partition(":")
        if sep == ":" and label == "CRC version":
            return value.strip()
    return None


#: ``_crc_status_json`` polls 20 times at 0.1s (includes/infra-crc.sh). The CRC
#: daemon can stop answering while the VM is stopped or unhealthy; without this
#: bound, ``status`` and every other read-only caller hang with it.
STATUS_TIMEOUT_SECONDS = 2.0


def status_json(runner: Any) -> Dict[str, Any]:
    """``crc status -o json``, tolerating a missing, hung, or broken ``crc``.

    Mirrors the bash pattern of piping through a throwaway ``python3 -c``
    parser and falling back to "unknown" on any failure — here that fallback is just an empty
    dict. A hang is the same outcome as a failure: callers must not block on the daemon.
    """
    try:
        result = runner.run(
            ["crc", "status", "-o", "json"],
            timeout=STATUS_TIMEOUT_SECONDS,
        )
    except Exception:  # noqa: BLE001 - crc absent, hung, or failing must never crash callers
        return {}
    if not result.ok or not result.stdout.strip():
        return {}
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def openshift_version(runner: Any) -> str:
    """``4.22.13`` from ``crc status``. Empty when CRC is absent or doesn't say."""
    reported = str(status_json(runner).get("openshiftVersion", "") or "")
    match = re.match(r"\d+\.\d+(?:\.\d+)?", reported.strip())
    return match.group(0) if match else ""


def state_from_status(data: Dict[str, Any]) -> str:
    """The state for a ``crc status -o json`` answer (``{}`` when CRC did not answer)."""
    crc_status = data.get("crcStatus", "Unknown")
    if crc_status == "Running":
        return STATE_RUNNING
    if crc_status == "Stopped":
        return STATE_STOPPED
    return STATE_NOT_CREATED


def get_state(runner: Any) -> str:
    """Ports ``_infra_crc_get_state`` (includes/infra-crc.sh:92)."""
    return state_from_status(status_json(runner))


def machine_exists(home: Path) -> bool:
    """True when CRC's machine directory holds a VM, whether or not CRC answers."""
    return (home / ".crc" / "machines" / "crc" / "config.json").is_file()


#: CRC exposes the VM's podman socket at this host path. A ``crc start`` that
#: failed or was interrupted can leave the socket file behind, and the next
#: start then dies with ``bind: address already in use`` before the VM boots
#: (issue #398). The VM and its data are intact; only the socket is stale.
DOCKER_SOCKET = ".crc/machines/crc/docker.sock"

#: Bound on the ``lsof`` and ``ps`` probes so a stuck host cannot hang the
#: start preflight or ``diagnose``.
SOCKET_PROBE_TIMEOUT = 6.0


def machine_docker_socket(home: Path) -> Path:
    """The host path CRC binds the VM's podman socket to."""
    return home / DOCKER_SOCKET


def _program_and_args(line: str) -> Tuple[str, List[str]]:
    """A process command line as (program, arguments). Mirrors crc_host's split."""
    line = line.strip()
    if line.startswith('"'):
        program, _, rest = line[1:].partition('"')
        return program, rest.split()
    parts = line.split()
    return (parts[0], parts[1:]) if parts else ("", [])


def socket_owner_lines(listing: str) -> List[str]:
    """Process command lines that could own or use the machine socket.

    The issue #398 pattern ``(^|/)(crc|vfkit)( |$)`` narrowed to what can
    actually hold ``docker.sock``: a ``crc start``/``crc stop`` in flight or a
    running ``vfkit`` VM process. A plain ``crc daemon`` or ``crc status``
    cannot hold it, so they never mask a genuinely stale socket.
    """
    owners = []
    for line in listing.splitlines():
        program, args = _program_and_args(line)
        # ntpath.basename splits on both / and \, so one rule serves every OS.
        name = ntpath.basename(program).lower()
        if name == "vfkit":
            owners.append(line.strip())
        elif name in {"crc", "crc.exe"} and args and args[0] in {"start", "stop"}:
            owners.append(line.strip())
    return owners


def _socket_openers(runner: Any, socket_path: Path) -> Optional[List[str]]:
    """``lsof`` lines for the socket; None when lsof is absent or errors, [] when free.

    macOS ``lsof`` ignores a path argument alongside ``-U`` and lists every
    unix socket on the host instead, which once made a stale socket look
    owned. The path is therefore matched against the output client-side, the
    same on every platform.
    """
    if shutil.which("lsof") is None:
        return None
    try:
        result = runner.run(["lsof", "-nP", "-U"], timeout=SOCKET_PROBE_TIMEOUT)
    except Exception:  # noqa: BLE001 - a stuck lsof must not hang the caller
        return None
    if result.returncode not in (0, 1):
        return None  # lsof exits 1 when nothing matched
    return [line for line in result.stdout.splitlines() if str(socket_path) in line]


def _process_listing(runner: Any) -> Optional[str]:
    """Every process command line on the host, or None when it cannot be listed."""
    if shutil.which("ps") is None:
        return None
    try:
        result = runner.run(["ps", "-axo", "command="], timeout=SOCKET_PROBE_TIMEOUT)
    except Exception:  # noqa: BLE001 - a stuck or missing ps must not hang the caller
        return None
    return result.stdout if result.ok else None


def stale_docker_socket(runner: Any, home: Path) -> Optional[Dict[str, str]]:
    """Evidence that the machine's ``docker.sock`` is stale, else None (issue #398).

    Stale means all of these hold, so a live VM or a competing start is never
    flagged:

    * the path exists and is a Unix socket;
    * ``crc status`` explicitly reports a stopped VM;
    * nothing owns or uses it: ``lsof`` shows no opener when it can run, and
      no ``crc start``/``crc stop``/``vfkit`` process appears in the process listing. When
      the host cannot be probed at all, the answer is None — never a guess.
    """
    socket_path = machine_docker_socket(home)
    if socket_path.is_symlink() or not socket_path.is_socket():
        return None
    state = state_from_status(status_json(runner))
    if state != STATE_STOPPED:
        return None
    openers = _socket_openers(runner, socket_path)
    if openers:
        return None
    listing = _process_listing(runner)
    if listing and socket_owner_lines(listing):
        return None
    if openers is None:
        if listing is None:
            return None  # could not tell who owns it; never suggest a removal
        detail = "no crc start/stop or vfkit process is running"
    else:
        detail = "lsof lists no process using the socket"
    return {"path": str(socket_path), "state": state, "detail": detail}


_BUNDLE_VERSION_RE = re.compile(r"_(\d+\.\d+\.\d+)_")


def machine_bundle_version(home: Path) -> Optional[str]:
    """MicroShift version of the existing VM, from its bundle name. Works while stopped."""
    config = home / ".crc" / "machines" / "crc" / "config.json"
    try:
        document = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    driver = document.get("Driver") if isinstance(document, dict) else None
    name = str(driver.get("BundleName", "") or "") if isinstance(driver, dict) else ""
    match = _BUNDLE_VERSION_RE.search(name)
    return match.group(1) if match else None


def start_bundle(ctx: Any, *, home: Optional[Path] = None) -> Optional[Path]:
    """The bundle to give ``crc start -b`` so an existing VM keeps its version.

    CRC 2.65+ defaults to a newer MicroShift bundle and refuses to start an
    older VM without ``-b``, telling the user to delete the cluster (#534).
    The VM's own bundle name records its MicroShift version, so when the
    installed CRC does not bundle that version, fetch the matching bundle
    from the mirror (verified against Red Hat's signed checksums) and return
    its path for the caller to pass to ``crc start``.

    ``None`` means "let CRC's default apply": the machine directory holds no
    readable VM, or the installed CRC already bundles the VM's minor version.
    Raises :class:`AapDemoError` with non-destructive guidance when the VM's
    version is known but no matching bundle can be fetched. This never
    deletes a cluster; moving the VM to another version stays the user's
    explicit ``destroy`` + ``create`` choice.
    """
    base = home if home is not None else user_home(ctx.env)
    version = machine_bundle_version(base)
    if version is None:
        return None
    result = ctx.runner.run(["crc", "version"], timeout=STATUS_TIMEOUT_SECONDS)
    if not result.ok:
        return None
    bundled = bundled_microshift_version(result.stdout)
    vm = parse_version(version)
    installed = parse_version(bundled or "")
    if vm is not None and installed is not None and vm[:2] == installed[:2]:
        return None
    client = crc_client_version(result.stdout)
    from aap_demo.infra import bundle_fetch  # local import keeps crc.py import-light

    try:
        return bundle_fetch.ensure_bundle(ctx, version)
    except AapDemoError as exc:
        where = f" (CRC {client})" if client else ""
        raise AapDemoError(
            f"The existing cluster runs MicroShift {version}, but the installed CRC"
            f"{where} bundles MicroShift {bundled or 'an unreadable version'}",
            hint=(
                "No matching bundle could be fetched; nothing was deleted. Options:\n"
                "  1. List the MicroShift versions that have a bundle for this host:"
                " aap-demo ocp-version-list\n"
                f"  2. Install a CRC release that bundles MicroShift {version}:"
                f" {CRC_DOWNLOAD_URL}\n"
                "  3. Move the cluster on purpose: aap-demo destroy, then aap-demo"
                f" create --ocp-version {version.split('.')[0]}"
            ),
        ) from exc


def has_instance(runner: Any, *, home: Optional[Path] = None) -> bool:
    """True when a CRC VM exists to delete.

    ``crc status`` reports ``Stopped`` both for a stopped VM and for a host
    that was never created. A real VM includes ``openshiftVersion``. A status
    call that does not answer falls back to CRC's machine directory.
    """
    return instance_from_status(status_json(runner), home if home is not None else Path.home())


def instance_from_status(data: Dict[str, Any], home: Path) -> bool:
    """``has_instance`` for a ``crc status -o json`` answer already read."""
    status = str(data.get("crcStatus") or "")
    if status == "Running":
        return True
    if status == "Stopped" and str(data.get("openshiftVersion") or "").strip():
        return True
    return machine_exists(home)


def get_name(preset: str) -> str:
    """Ports ``_infra_crc_get_name`` (includes/infra-crc.sh:144).

    Bash's ``_detect_crc_preset`` (includes/infra-crc.sh:118) checks
    ``CRC_PRESET``, then the legacy ``~/.aap-demo/config`` value, then falls
    back to querying ``crc config get preset`` live, defaulting to
    "microshift" only when crc reports it unset. The Python config layer
    already resolves env (``CRC_PRESET``) over the saved file over a
    "microshift" schema default, which covers the same cases except
    one: a preset set directly via ``crc config set preset`` without ever
    going through aap-demo. That live-crc fallback is not reproduced here —
    a live cluster is needed to judge how much it matters in practice.
    """
    return f"crc-{preset}"


def disk_usage_percent(data: Dict[str, Any]) -> int:
    """CRC reports bytes under diskUsage; older status output uses diskUse."""
    used = data.get("diskUsage")
    if used is None:
        used = data.get("diskUse", 0)
    total = data.get("diskSize", 0)
    if not isinstance(used, int) or used < 0 or not isinstance(total, int) or total <= 0:
        return 0
    return used * 100 // total


def prune_images(ctx: Any) -> int:
    """Ports ``_prune_unused_images``.

    Counts the ``Deleted`` lines ``crictl rmi --prune`` prints, the way bash's
    ``grep -ci deleted`` does, and never fails the caller: reclaiming disk is
    an optimization, and a VM that is unreachable for SSH has already produced
    a louder error somewhere else.
    """
    from aap_demo.exec import ssh as ssh_mod

    ctx.console.progress("Pruning unused container images")
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        return 0
    result = ssh_mod.exec_remote(
        ctx.runner, key, "bash", "-c", "sudo crictl rmi --prune 2>&1", sudo=False
    )
    pruned = sum(1 for line in (result.stdout or "").splitlines() if "deleted" in line.lower())
    return pruned


def parse_version(text: str) -> Optional[Tuple[int, int]]:
    """Major.minor from a CRC ``openshiftVersion``, ignoring a patch suffix."""
    match = _VERSION_RE.match(text.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _version_pair(text: str, fallback: str) -> Tuple[int, int]:
    parsed = parse_version(text)
    if parsed is None:
        parsed = parse_version(fallback)
    if parsed is None:
        return (0, 0)
    return parsed


def _below(installed: Tuple[int, int], required: Tuple[int, int]) -> bool:
    return installed[0] < required[0] or (
        installed[0] == required[0] and installed[1] < required[1]
    )


def requested_version(ctx: Any) -> str:
    """MicroShift floor from ``CRC_VERSION`` or saved ``crc.version``.

    Empty means :data:`MINIMUM_VERSION`. A lower value, such as ``4.21``,
    keeps the CRC binary already on PATH instead of installing the pinned
    release. ``crc setup`` for that release needs sudo to grant
    ``CAP_NET_BIND_SERVICE``; this module does not run ``setcap``.
    """
    raw = str(getattr(ctx, "env", {}).get("CRC_VERSION", "") or "").strip()
    if raw:
        return raw
    config = getattr(ctx, "config", None)
    if config is None:
        return ""
    return str(config.get("crc.version", "") or "").strip()


def _ocp_minimum(ctx: Any) -> str:
    """The profile minimum when ``--ocp-version`` is set, so 4.21 clusters pass."""
    from aap_demo.infra import ocp_version

    config = getattr(ctx, "config", None)
    value = str(config.get("crc.ocp_version", "") or "").strip() if config is not None else ""
    if not value:
        return ""
    profile = ocp_version.load_profiles().get(ocp_version.parse(value)[0])
    return profile.minimum if profile is not None else ""


def verify_version(ctx: Any) -> bool:
    """Ports ``_verify_crc_version`` (upstream #167).

    A cluster older than ``CRC_VERSION`` (default 4.22) is rejected. A cluster
    older than ``CRC_RECOMMENDED_VERSION`` warns even when an override lowered
    the hard minimum. Returns False when deploy must stop.
    """
    installed_text = str(status_json(ctx.runner).get("openshiftVersion", "") or "")
    installed = parse_version(installed_text)
    if installed is None:
        ctx.console.err("")
        ctx.console.err("ERROR: Could not detect CRC version")
        ctx.console.err("")
        ctx.console.err("Ensure CRC cluster is created and running:")
        ctx.console.err("  aap-demo create")
        ctx.console.err("")
        ctx.console.err("Or bypass version check with explicit override:")
        ctx.console.err("  CRC_VERSION=4.22 aap-demo deploy")
        ctx.console.err("")
        return False

    recommended = _version_pair(ctx.env.get("CRC_RECOMMENDED_VERSION", ""), RECOMMENDED_VERSION)
    minimum = _version_pair(requested_version(ctx) or _ocp_minimum(ctx), MINIMUM_VERSION)
    shown = _VERSION_RE.match(installed_text.strip())
    shown_text = shown.group(0) if shown else installed_text

    if _below(installed, recommended):
        ctx.console.warn("CRC/MicroShift version is below the recommended version")
        recommended_label = ctx.env.get("CRC_RECOMMENDED_VERSION") or RECOMMENDED_VERSION
        ctx.console.out(f"  Recommended: {recommended_label} or newer")
        ctx.console.out(f"  Installed: {shown_text}")
        ctx.console.out("  You may encounter deployment or VM stability issues on older versions.")
        ctx.console.out("  Download latest CRC: https://console.redhat.com/openshift/create/local")
        ctx.console.out("")

    if _below(installed, minimum):
        required = requested_version(ctx) or MINIMUM_VERSION
        ctx.console.err("")
        ctx.console.err("ERROR: CRC version too old")
        ctx.console.err(f"  Required: {required} or newer")
        ctx.console.err(f"  Installed: {shown_text}")
        ctx.console.err("")
        ctx.console.err(
            "MicroShift 4.22+ is required to avoid signature validation issues "
            "with the operator catalog."
        )
        ctx.console.err("")
        ctx.console.err("To fix, least destructive first:")
        ctx.console.err(f"  1. Override for this command: CRC_VERSION={shown_text} aap-demo deploy")
        ctx.console.err(
            f"  2. Install the latest CRC, which bundles a supported MicroShift: {CRC_DOWNLOAD_URL}"
        )
        ctx.console.err("  3. Or rebuild the cluster: aap-demo destroy, then aap-demo create")
        ctx.console.err("")
        return False
    return True


def bundled_microshift_version(text: str) -> Optional[str]:
    """MicroShift line from ``crc version``, else the OpenShift line.

    ``crc version`` reports the bundle baked into that binary. A MicroShift
    preset cluster is created at that version; there is no separate bundle flag.
    """
    microshift: Optional[str] = None
    openshift: Optional[str] = None
    for line in text.splitlines():
        label, sep, value = line.partition(":")
        if sep != ":":
            continue
        version = value.strip().lstrip("v")
        if label == "MicroShift version":
            microshift = version
        elif label == "OpenShift version":
            openshift = version
    return microshift or openshift


def require_supported_bundle(ctx: Any) -> str:
    """Refuse to create a cluster older than the deploy floor.

    The default floor is :data:`MINIMUM_VERSION`. ``CRC_VERSION`` lowers it
    for one command, the same override ``deploy`` already accepts.
    """
    result = ctx.runner.run(["crc", "version"])
    shown = bundled_microshift_version(result.stdout if result.ok else "")
    installed = parse_version(shown or "")
    minimum = _version_pair(requested_version(ctx), MINIMUM_VERSION)
    if installed is None or shown is None:
        raise AapDemoError(
            "Could not read the MicroShift version from crc version",
            hint=(
                f"create requires MicroShift {MINIMUM_VERSION} or newer. "
                f"Install CRC {managed_crc_release()} from {CRC_DOWNLOAD_URL}"
            ),
        )

    shown_text = shown.strip()
    recommended = _version_pair(ctx.env.get("CRC_RECOMMENDED_VERSION", ""), RECOMMENDED_VERSION)
    if _below(installed, recommended):
        ctx.console.warn("CRC/MicroShift version is below the recommended version")
        ctx.console.out(f"  Recommended: {RECOMMENDED_VERSION} or newer")
        ctx.console.out(f"  Installed: {shown_text}")
        ctx.console.out("")

    if _below(installed, minimum):
        required = requested_version(ctx) or MINIMUM_VERSION
        raise AapDemoError(
            f"Installed CRC bundles MicroShift {shown_text}; create requires {required} or newer",
            hint=(
                f"Install CRC {managed_crc_release()}, which includes "
                f"MicroShift {MINIMUM_VERSION}: {CRC_DOWNLOAD_URL}. "
                f"To create this older release anyway: CRC_VERSION={shown_text} aap-demo create"
            ),
        )
    return shown_text


def _opted_into_older_bundle(ctx: Any, microshift: Optional[str]) -> bool:
    """``CRC_VERSION=4.21`` keeps the installed bundle instead of upgrading."""
    raw = str(requested_version(ctx) or "").strip()
    if not raw or microshift is None:
        return False
    floor = parse_version(MINIMUM_VERSION)
    asked = parse_version(raw)
    installed = parse_version(microshift)
    if floor is None or asked is None or installed is None:
        return False
    return _below(asked, floor) and not _below(installed, asked)


def _needs_managed_crc(client: Optional[str], microshift: Optional[str]) -> bool:
    if client is None or microshift is None:
        return True
    try:
        client_release = parse_release(client)
        managed = parse_release(managed_crc_release())
    except ValueError:
        return True
    installed = parse_version(microshift)
    floor = parse_version(MINIMUM_VERSION)
    if installed is None or floor is None:
        return True
    if _below(installed, floor):
        return True
    return client_release < managed


def ensure_managed_crc(ctx: Any, *, which: Callable[[str], Optional[str]]) -> Tuple[str, bool]:
    """Install the pinned CRC release when the current binary is older.

    Returns ``(microshift_version, upgraded)``. ``CRC_VERSION`` set below the
    deploy floor keeps the installed bundle, the same override ``deploy`` uses.
    """
    from aap_demo.infra import crc_install

    found = which("crc")
    text = ""
    if found:
        result = ctx.runner.run(["crc", "version"])
        text = result.stdout if result.ok else ""
    client = crc_client_version(text)
    microshift = bundled_microshift_version(text)
    if _opted_into_older_bundle(ctx, microshift):
        return require_supported_bundle(ctx), False
    if not _needs_managed_crc(client, microshift):
        assert microshift is not None
        return microshift.strip(), False

    ctx.console.out(
        f"Installing CRC {managed_crc_release()} "
        f"(current CRC is {client or 'not installed'}, "
        f"MicroShift {microshift or 'unknown'})..."
    )

    def ready() -> bool:
        check = ctx.runner.run(["crc", "version"])
        text = check.stdout if check.ok else ""
        return not _needs_managed_crc(crc_client_version(text), bundled_microshift_version(text))

    crc_install.install_managed_release(ctx, current=found, current_version=client, ready=ready)
    if microshift:
        removed = crc_install.remove_old_bundle_cache(user_home(ctx.env), microshift)
        if removed:
            ctx.console.out(f"Removed {removed} old CRC bundle cache file(s).")
    result = ctx.runner.run(["crc", "version"])
    shown = bundled_microshift_version(result.stdout if result.ok else "")
    parsed = parse_version(shown or "")
    floor = parse_version(MINIMUM_VERSION)
    if shown is None or parsed is None or floor is None or _below(parsed, floor):
        raise AapDemoError(
            f"CRC {managed_crc_release()} did not provide MicroShift {MINIMUM_VERSION}",
            hint=f"Install it from {CRC_DOWNLOAD_URL}",
        )
    return shown.strip(), True


def health_failure_hint(env: Mapping[str, str], platform: str) -> str:
    """Help collect CRC diagnostics without assuming a particular failure cause."""
    hint = "Check CRC diagnostics: crc status --log-level debug."
    if platform == "Darwin":
        home = user_home(env)
        hint += f" VM serial log, if present: {home / '.crc/machines/crc/vfkit.log'}."
    return (
        hint
        + " For an apparent CRC or vfkit failure, report it at https://github.com/crc-org/crc/issues."
    )


def _api_healthy(data: Dict[str, Any], runner: Any, kubeconfig: Path) -> bool:
    openshift = str(data.get("openshiftStatus", "") or "")
    if openshift not in ("Running", "Unreachable"):
        return False
    try:
        result = runner.run(
            [
                "kubectl",
                "--kubeconfig",
                str(kubeconfig),
                "get",
                "nodes",
                "-o",
                "json",
                "--request-timeout=5s",
            ],
            timeout=7,
        )
        if not result.ok:
            return False
        nodes = json.loads(result.stdout)["items"]
        return any(
            condition.get("type") == "Ready" and condition.get("status") == "True"
            for node in nodes
            for condition in node.get("status", {}).get("conditions", [])
        )
    except (AapDemoError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def node_blocker(runner: Any, kubeconfig: Path) -> Optional[str]:
    """Why the node cannot take pods yet, or None when it can.

    After create restarts MicroShift for the nip.io domain, the API answers
    minutes before the node is Ready. Until then the node carries the
    ``node.kubernetes.io/not-ready`` taint and nothing schedules. A cordoned
    node is checked directly, since its ``unschedulable`` taint can lag.
    """
    try:
        result = runner.run(
            [
                "kubectl",
                "--kubeconfig",
                str(kubeconfig),
                "get",
                "nodes",
                "-o",
                "json",
                "--request-timeout=5s",
            ],
            timeout=7,
        )
    except (AapDemoError, OSError) as exc:
        return f"the API did not answer ({exc})"
    if not result.ok:
        return "the API did not list the nodes"
    try:
        nodes = json.loads(result.stdout)["items"]
    except (ValueError, KeyError, TypeError):
        return "the API did not list the nodes"
    if not nodes:
        return "no node has registered yet"
    for node in nodes:
        name = str((node.get("metadata") or {}).get("name") or "the node")
        conditions = (node.get("status") or {}).get("conditions") or []
        if not any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions):
            return f"{name} is not Ready"
        if (node.get("spec") or {}).get("unschedulable"):
            return f"{name} is cordoned"
        taints = [
            str(t.get("key"))
            for t in (node.get("spec") or {}).get("taints") or []
            if t.get("effect") in ("NoSchedule", "NoExecute")
        ]
        if taints:
            return f"{name} has the taint {', '.join(taints)}"
    return None


def wait_until_stable(
    runner: Any,
    *,
    kubeconfig: Path,
    samples: int = STABILITY_SAMPLES,
    attempts: Optional[int] = None,
    sleep_seconds: Optional[float] = None,
    sleep: Callable[[float], None] = None,  # type: ignore[assignment]
) -> bool:
    """Ports ``_wait_for_crc_stable`` (upstream #199).

    CRC can report a running VM just before vfkit exits or the guest reboots.
    ``samples`` consecutive healthy reads are required. A miss resets the count.
    """
    import time

    if sleep is None:
        sleep = time.sleep
    if attempts is None:
        attempts = STABILITY_ATTEMPTS
    if sleep_seconds is None:
        sleep_seconds = STABILITY_SLEEP_SECONDS
    healthy = 0
    for attempt in range(1, attempts + 1):
        data = status_json(runner)
        if data.get("crcStatus") == "Running" and _api_healthy(data, runner, kubeconfig):
            healthy += 1
            if healthy >= samples:
                return True
        else:
            healthy = 0
        if attempt < attempts:
            sleep(sleep_seconds)
    return False
