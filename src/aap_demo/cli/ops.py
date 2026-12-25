"""Operational commands: version, config, secrets, ssh/kubeconfig, and stubs."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from aap_demo.cluster import developer_subscription, preflight
from aap_demo.cluster import kubeconfig as kubeconfig_mod
from aap_demo.cluster import runtime as runtime_mod
from aap_demo.core import config as config_mod
from aap_demo.core import migration, operations, output, schema
from aap_demo.core import version as version_mod
from aap_demo.core.context import AppContext
from aap_demo.core.errors import (
    AapDemoError,
    ClusterUnreachableError,
    UsageError,
)
from aap_demo.core.output import is_structured
from aap_demo.core.paths import display_path, user_home
from aap_demo.exec import oc as oc_mod
from aap_demo.exec import ssh as ssh_mod
from aap_demo.infra import bundle_mirror, ocp_list, ocp_version, toolchain
from aap_demo.infra import crc as infra_crc

# ---------------------------------------------------------------------------
# Version and configuration
# ---------------------------------------------------------------------------


# Short names for config get/set. The value is stored under the schema path.
CONFIG_KEY_ALIASES = {
    "pull-secret": "deploy.pull_secret_path",
    "pull_secret": "deploy.pull_secret_path",
    "manifest": "deploy.manifest_path",
    "auto-license": "deploy.auto_license",
    "auto_license": "deploy.auto_license",
}


def _config_key(key: str) -> str:
    return CONFIG_KEY_ALIASES.get(key, key)


def _preserve_legacy_migration_sources() -> bool:
    """Keep v1-readable files intact while the Windows compatibility shim exists."""
    return os.name == "nt"


def version(ctx: AppContext, args: argparse.Namespace) -> int:
    from aap_demo.cli import plugins

    info = version_mod.version_info(ctx.runner)
    data = {**info.as_dict(), "plugins": plugins.as_dicts()}

    def text() -> str:
        lines = [version_mod.render_text(info)]
        for plugin in plugins.loaded:
            lines.append(
                f"  plugin:   {plugin.name} ({plugin.distribution} {plugin.version})".rstrip()
            )
        return "\n".join(lines)

    output.render(ctx.console, data, output=ctx.output, text=text)
    return 0


# ---------------------------------------------------------------------------
# doctor: host prerequisites for create, reported in one read-only pass (#513).
# ---------------------------------------------------------------------------


def _tool_version(ctx: AppContext, argv: List[str]) -> str:
    """The first line of a version command's output, or "" when it will not run.

    The caller has already established the tool is present; doctor must not
    fail because a tool's version flag misbehaves.
    """
    try:
        result = ctx.runner.run(argv, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    lines = (result.stdout or "").strip().splitlines()
    return lines[0].strip() if lines else ""


def _prerequisite_checks(
    ctx: AppContext,
    *,
    which: Optional[Callable[[str], Optional[str]]] = None,
) -> List[Dict[str, Any]]:
    """Every tool ``create`` needs, present or missing, without a cluster call.

    Blocking mirrors what ``create`` raises on: the kubeconfig preflight
    requires kubectl (or oc, per ``has_kubectl``) and bootstrap requires crc.
    podman is optional. create registers a remote connection only when the
    binary is already installed. CRC's VM driver is vfkit, Hyper-V, or
    libvirt. The ``crc oc-env`` PATH hand-off is informational.
    """
    finder = which or shutil.which
    checks: List[Dict[str, Any]] = []

    # Match native client selection, including CRC's off-PATH oc and the
    # Windows guard against relative search directories.
    resolved = oc_mod.resolve_oc(ctx.env)
    client = finder("kubectl") or resolved
    checks.append(
        {
            "name": "kubectl or oc",
            "present": client is not None,
            "path": client,
            "version": _tool_version(ctx, [client, "version", "--client"]) if client else "",
            "blocking": True,
            "hint": "" if client else preflight.kubectl_install_hint(),
            "detail": "",
        }
    )
    tools = (
        (
            "crc",
            ["crc", "version"],
            "Download from: https://console.redhat.com/openshift/create/local",
            True,
        ),
        (
            "podman",
            ["podman", "--version"],
            "Optional. Install podman to build images against the VM: "
            "https://podman.io/getting-started/installation",
            False,
        ),
    )
    for name, argv, hint, blocking in tools:
        path = finder(name)
        checks.append(
            {
                "name": name,
                "present": path is not None,
                "path": path,
                "version": _tool_version(ctx, [path, *argv[1:]]) if path else "",
                "blocking": blocking,
                "hint": "" if path else hint,
                "detail": "",
            }
        )

    checks.append(
        {
            "name": "oc PATH hand-off (crc oc-env)",
            "present": resolved is not None,
            "path": resolved,
            "version": "",
            "blocking": False,
            "hint": "",
            "detail": (
                "aap-demo resolves CRC's bundled oc directly; 'eval $(crc oc-env)' is not required."
                if resolved and resolved == oc_mod.bundled_oc(ctx.env)
                else ""
            ),
        }
    )
    return checks


def _install_missing_tools(ctx: AppContext, checks: List[Dict[str, Any]]) -> List[Any]:
    """Run the opt-in installer for each missing blocking prerequisite (#514)."""
    # Each installer accepts a context. The annotation keeps their optional
    # keyword arguments from obscuring that shared signature in mypy.
    installers: Dict[str, Callable[[AppContext], List[toolchain.InstallOutcome]]] = {
        "kubectl or oc": toolchain.install_clients,
        "crc": toolchain.install_crc,
    }
    outcomes: List[Any] = []
    for check in checks:
        if check["present"] or not check["blocking"]:
            continue
        installer = installers.get(check["name"])
        if installer is not None:
            outcomes.extend(installer(ctx))
    return outcomes


def _installed_bin(ctx: AppContext, name: str) -> Optional[str]:
    """An executable --install-tools just placed in ~/.local/bin that PATH does not show yet."""
    candidate = toolchain.install_bin_dir(ctx) / name
    return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None


def doctor(ctx: AppContext, args: argparse.Namespace) -> int:
    """Report the host prerequisites ``create`` needs; safe to run anywhere.

    ``--install-tools`` is the opt-in installer (#514): it provisions the
    missing blocking prerequisites first, then re-checks. Nothing is ever
    installed without the flag.
    """
    checks = _prerequisite_checks(ctx)
    installs: List[Any] = []
    if getattr(args, "install_tools", False):
        installs = _install_missing_tools(ctx, checks)
        # The installers may put binaries in ~/.local/bin, which this shell's PATH
        # need not include; the re-check must see them or it reports "installed"
        # immediately followed by "missing".
        checks = _prerequisite_checks(
            ctx, which=lambda name: shutil.which(name) or _installed_bin(ctx, name)
        )
    ok = all(check["present"] or not check["blocking"] for check in checks)

    if is_structured(ctx.output):
        payload: Dict[str, Any] = {"ok": ok, "checks": checks}
        if installs:
            payload["install"] = [i.as_dict() for i in installs]
        output.render(ctx.console, payload, output=ctx.output)
        return 0 if ok else 1

    for outcome in installs:
        status = {"installed": "ok", "manual": "warn"}.get(outcome.status, "fail")
        line = f"install {outcome.tool}: {outcome.status}"
        if outcome.detail:
            line += f" ({outcome.detail})"
        ctx.console.report(line, status=status)
    for check in checks:
        if check["present"]:
            location = check["version"] or check["path"] or ""
            ctx.console.report(f"{check['name']}: present ({location})", status="ok")
        else:
            ctx.console.report(
                f"{check['name']}: missing",
                status="fail" if check["blocking"] else "warn",
            )
        if check["hint"]:
            for line in check["hint"].splitlines():
                ctx.console.report(line, indent=2)
        elif check["detail"]:
            ctx.console.report(check["detail"], status="info", indent=2)
    if not ok:
        ctx.console.report(
            "Install the missing prerequisites, then run aap-demo create again.",
            status="info",
        )
    elif installs:
        ctx.console.report("Prerequisites installed. Run aap-demo create again.", status="info")
    return 0 if ok else 1


def ocp_version_list(ctx: AppContext, args: argparse.Namespace) -> int:
    """What ``--ocp-version`` can build on this host. Reads the mirror only."""
    table = ocp_list.rows(
        crc_release=infra_crc.managed_crc_release(),
        show_all=bool(getattr(args, "all", False)),
        host_versions=lambda minimum: bundle_mirror.host_versions(minimum=minimum),
    )
    output.render(
        ctx.console,
        table,
        output=ctx.output,
        text=lambda: ocp_list.render_text(table),
    )
    if table and not table[0]["checked"]:
        ctx.console.warn("Could not read the bundle mirror. Showing the pinned versions only.")
    return 0


def _editor_command(editor: str, *, windows: bool) -> List[str]:
    """Parse an executable and arguments without invoking a shell."""
    try:
        if windows:
            # Windows paths use literal backslashes. Only double quotes group
            # words, and a user name can contain a literal apostrophe.
            lexer = shlex.shlex(editor, posix=True)
            lexer.whitespace_split = True
            lexer.commenters = ""
            lexer.escape = ""
            lexer.quotes = '"'
            argv = list(lexer)
        else:
            argv = shlex.split(editor)
    except ValueError as exc:
        raise UsageError(f"Invalid VISUAL or EDITOR: {exc}") from None
    if not argv or not argv[0].strip():
        raise UsageError("Set VISUAL or EDITOR to a non-empty editor command.")
    return argv


def _warn_channel_fit(ctx: AppContext, merged: config_mod.Config) -> None:
    """Warn when the channel just stored cannot deploy on the targeted OpenShift.

    Advisory only (#697): ``create`` and ``deploy`` refuse a mismatch
    themselves. An unset ``crc.ocp_version``, an unparseable one, or a profile
    with no channels listed has nothing to judge here.
    """
    value = str(merged.get("crc.ocp_version") or "").strip()
    if not value:
        return
    try:
        major = ocp_version.parse(value)[0]
    except AapDemoError:
        return
    problem = ocp_version.channel_problem(
        ocp_version.load_profiles().get(major), str(merged.get("deploy.channel") or "")
    )
    if problem is not None:
        ctx.console.warn(f"{problem[0]}  {problem[1]}")


def config(ctx: AppContext, args: argparse.Namespace) -> int:
    action = getattr(args, "config_action", None)
    if getattr(args, "clear_credentials", False):
        if action is not None:
            raise UsageError("Run config --clear-credentials on its own.")
        developer_subscription.clear_login(ctx)
        ctx.console.success("Local Red Hat subscription credentials cleared.")
        return 0
    if action is None:
        raise UsageError(
            "config requires a subcommand: get, set, list, edit, path, migrate, secrets"
        )

    config_file = ctx.config.path or ctx.paths.config_file

    if action == "path":
        ctx.console.out(str(config_file))
        return 0

    if action == "list":
        output.render(
            ctx.console,
            ctx.config.as_dict(),
            output=ctx.output if is_structured(ctx.output) else "yaml",
        )
        return 0

    if action == "get":
        key = _config_key(args.key)
        known = schema.config_paths()
        if key not in known and ctx.config.get(key) is None:
            raise UsageError(f"unknown config key: {args.key}")
        output.render(
            ctx.console,
            ctx.config.get(key),
            output=ctx.output,
            text=lambda: "" if ctx.config.get(key) is None else str(ctx.config.get(key)),
        )
        return 0

    if action == "set":
        key = _config_key(args.key)
        if key not in schema.config_paths():
            raise UsageError(
                f"unknown config key: {args.key}",
            )
        file_config = config_mod.Config(config_mod.read_yaml(config_file), path=config_file)
        merged = config_mod.resolve(file_data=file_config.data, env={})
        merged.set(key, args.value)
        merged.save(config_file)
        shown = args.key if args.key in CONFIG_KEY_ALIASES else key
        ctx.console.success(f"{shown} = {merged.get(key)}")
        if key == "deploy.channel":
            _warn_channel_fit(ctx, merged)
        return 0

    if action == "edit":
        editor = ctx.env.get("VISUAL") or ctx.env.get("EDITOR")
        if not editor:
            raise UsageError(
                "no editor configured",
                hint=f"Set $EDITOR or $VISUAL, or edit {config_file} directly.",
            )
        argv = _editor_command(editor, windows=os.name == "nt")
        if not config_file.is_file():
            config_mod.write(config_file, ctx.config.stored_dict())
        argv.append(str(config_file))
        # Through the runner seam like every other subprocess, with
        # capture off so the editor inherits the terminal.
        return ctx.runner.run(argv, capture=False).returncode

    if action == "migrate":
        return _config_migrate(ctx, args)

    if action == "secrets":
        return _config_secrets(ctx, args)

    raise UsageError(f"unknown config subcommand: {action}")


def _config_migrate(ctx: AppContext, args: argparse.Namespace) -> int:
    dry_run = bool(getattr(args, "dry_run", False))
    force = bool(getattr(args, "force", False))
    plan = migration.plan(
        ctx.paths,
        secrets_available=ctx.secrets.available(),
        preserve_legacy=_preserve_legacy_migration_sources(),
        replace=force,
    )
    if force and plan.reason == "fresh":
        raise UsageError(
            "config migrate --force would replace config.yaml with defaults",
            hint=f"No legacy configuration found at {ctx.paths.legacy_config_file}.",
        )
    if not plan.needed:
        ctx.console.info(f"Already migrated: {ctx.paths.config_file}")
        return 0

    # The writer replaces the YAML atomically after state and credentials succeed.
    log = migration.apply(ctx.paths, plan, secret_store=ctx.secrets, dry_run=dry_run)
    for line in log:
        ctx.console.out(line)
    for warning in plan.warnings:
        ctx.console.warn(warning)
    if not dry_run:
        ctx.console.success(f"Configuration is now at {ctx.paths.config_file}")
    return 0


def _config_secrets(ctx: AppContext, args: argparse.Namespace) -> int:
    action = getattr(args, "secrets_action", None)
    if action == "list":
        refs = [{"name": ref.name, "backend": ref.backend} for ref in ctx.secrets.list()]
        output.render(
            ctx.console,
            refs,
            output=ctx.output,
            text=lambda: (
                "\n".join(f"{r['name']}  ({r['backend']})" for r in refs)
                or "No credentials stored."
            ),
        )
        return 0

    if action == "set":
        # Never an argv value: it would land in shell history.
        if not sys.stdin.isatty():
            value = sys.stdin.read().strip()
        else:
            import getpass

            value = getpass.getpass(f"Value for {args.name}: ")
        if not value:
            raise UsageError("refusing to store an empty credential")
        ctx.secrets.set(args.name, value)
        ctx.console.success(f"Stored {args.name} in {ctx.secrets.backend_name}")
        return 0

    if action == "delete":
        ctx.secrets.delete(args.name)
        ctx.console.success(f"Deleted {args.name}")
        return 0

    if action == "migrate":
        plan = migration.plan(
            ctx.paths,
            secrets_available=ctx.secrets.available(),
            preserve_legacy=_preserve_legacy_migration_sources(),
        )
        actions = [a for a in plan.actions if a.kind in {"import-secret", "import-secret-preserve"}]
        if not actions:
            ctx.console.info("No legacy credential files to import.")
            return 0
        for action_item in actions:
            log: list = []
            migration.import_secret(
                action_item.source,
                ctx.secrets,
                log,
                delete_source=not _preserve_legacy_migration_sources(),
            )
            for line in log:
                ctx.console.out(line)
        return 0

    raise UsageError("config secrets requires: list, set, delete, or migrate")


# ---------------------------------------------------------------------------
# Read-only commands
# ---------------------------------------------------------------------------


def ssh(ctx: AppContext, args: argparse.Namespace) -> int:
    """Ports ``cmd_ssh``.

    See ``exec/ssh.py::interactive_shell`` for why this bypasses the
    ``CommandRunner`` capture path entirely.
    """
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        raise ClusterUnreachableError("No CRC SSH key found. Is OpenShift Local running?")
    ssh_mod.interactive_shell(key)
    return 0  # pragma: no cover - interactive_shell replaces the process or exits first


def kubeconfig(ctx: AppContext, args: argparse.Namespace) -> int:
    """Ports ``cmd_kubeconfig``."""
    ctx.console.out("")
    ctx.console.step("aap-demo kubeconfig - Syncing local aap-demo kubeconfig...")
    ctx.console.out("")

    if infra_crc.get_state(ctx.runner) != infra_crc.STATE_RUNNING:
        raise ClusterUnreachableError("Cluster not running", hint="Run 'aap-demo create' first")

    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        raise ClusterUnreachableError("No CRC SSH key found. Is OpenShift Local running?")

    preset = ctx.config.get("crc.preset", "microshift")
    ctx.console.out(f"  Extracting kubeconfig from {infra_crc.get_name(preset)}...")
    kubeconfig_mod.sync_local_context(ctx, key)
    home = user_home(ctx.env)
    activated = ctx.kubeconfig
    shown = display_path(ctx.kubeconfig, home)
    ctx.console.checkpoint(f"Saved to {shown}")
    ctx.console.checkpoint(f"Current context is {kubeconfig_mod.CONTEXT_NAME}")
    ctx.console.out(f"  {display_path(activated, home)}")
    ctx.console.out("  aap-demo oc cluster-info")
    return 0


def _oc_kubeconfig(ctx: AppContext) -> Path:
    """The kubeconfig ``aap-demo oc`` should use.

    An explicit ``--kubeconfig`` or ``AAP_DEMO_KUBECONFIG`` wins. An ambient
    ``KUBECONFIG`` does not, so the wrapper stays pointed at this cluster.
    """
    if ctx.kubeconfig_override is not None:
        return ctx.kubeconfig_override
    explicit = str(ctx.env.get("AAP_DEMO_KUBECONFIG") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return ctx.paths.kubeconfig


def oc(ctx: AppContext, args: argparse.Namespace) -> int:
    """Run ``oc`` with ``KUBECONFIG`` set to the aap-demo kubeconfig.

    ``exec_oc`` replaces this process, so a successful call does not return.
    """
    oc_mod.exec_oc(
        _oc_kubeconfig(ctx),
        list(getattr(args, "oc_args", None) or []),
        env=ctx.env,
    )
    return 0  # pragma: no cover - exec_oc replaces the process or exits first


# -- redhat-status ------------------------------------------------------

RSS_URL = "https://status.redhat.com/history.rss"

_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.IGNORECASE)
_TITLE_RE = re.compile(r"<title>([^<]*)</title>")
_LINK_RE = re.compile(r"<link>([^<]*)</link>")
_STATUS_WORD_RE = re.compile(r"Investigating|Identified|Monitoring|In progress|Update")
_RESOLVED_RE = re.compile(r"resolved|completed", re.IGNORECASE)
_KEYWORD_RE = re.compile(r"registry|quay|rhsso|login|403|authentication", re.IGNORECASE)


def _unescape_xml_entities(text: str) -> str:
    return text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def _fetch_rss(runner: Any) -> str:
    """Ports the ``curl -s --connect-timeout 5`` fetch.

    Goes through ``CommandRunner`` (curl, as bash already shells out to)
    rather than a Python HTTP client, so it stays inside the single
    "everything is a subprocess call the runner mediates" seam and is
    FakeRunner-testable without adding an HTTP-client dependency.
    """
    try:
        result = runner.run(
            ["curl", "-s", "--connect-timeout", "5", "--max-time", "15", RSS_URL],
            timeout=15.0,
        )
        return result.stdout if result.ok else ""
    except AapDemoError:
        return ""


def _parse_incidents(rss_content: str) -> List[Dict[str, str]]:
    """Ports the active-incident RSS parse."""
    collapsed = rss_content.replace("\n", " ")
    incidents: List[Dict[str, str]] = []
    for match in _ITEM_RE.finditer(collapsed):
        item_text = match.group(0)
        if _RESOLVED_RE.search(item_text):
            continue
        if not _KEYWORD_RE.search(item_text):
            continue
        title_match = _TITLE_RE.search(item_text)
        title = _unescape_xml_entities(title_match.group(1)).strip() if title_match else ""
        if not title:
            continue
        status_match = _STATUS_WORD_RE.search(item_text)
        link_match = _LINK_RE.search(item_text)
        incidents.append(
            {
                "title": title,
                "status": status_match.group(0) if status_match else "",
                "link": _unescape_xml_entities(link_match.group(1)).strip() if link_match else "",
            }
        )
    return incidents


def redhat_status(ctx: AppContext, args: argparse.Namespace) -> int:
    """Ports ``cmd_redhat_status``.

    Bash prints the header *before* fetching, so a failed fetch still shows
    it; the same order is kept here.
    """
    if not is_structured(ctx.output):
        ctx.console.out("")
        ctx.console.step("aap-demo redhat-status - Checking Red Hat service status...")
        ctx.console.out("")

    rss_content = _fetch_rss(ctx.runner)
    if not rss_content.strip():
        raise AapDemoError(f"Unable to fetch status from {RSS_URL}")

    incidents = _parse_incidents(rss_content)

    if is_structured(ctx.output):
        output.render(ctx.console, {"incidents": incidents}, output=ctx.output)
        return 0

    ctx.console.out("Active Incidents:")
    ctx.console.out("=================")
    if not incidents:
        # Report content, not an error condition: bash printed all of this to
        # stdout, glyph included.
        ctx.console.report("No active registry-related incidents", status="ok", indent=2)
    else:
        for incident in incidents:
            ctx.console.out("")
            ctx.console.report(incident["title"], status="warn", indent=2)
            if incident["status"]:
                ctx.console.out(f"    Status: {incident['status']}")
            if incident["link"]:
                ctx.console.out(f"    Details: {incident['link']}")
    ctx.console.out("")
    ctx.console.out("Full status: https://status.redhat.com")
    return 0


# ---------------------------------------------------------------------------
# Day-2 operations
# ---------------------------------------------------------------------------


def idle(ctx: AppContext, args: argparse.Namespace) -> int:
    """Ports ``cmd_idle``."""
    return runtime_mod.idle(ctx, getattr(args, "state", None))


def update(ctx: AppContext, args: argparse.Namespace) -> int:
    """Upgrade the pipx install of aap-demo."""
    del args
    from aap_demo.core import self_update

    return self_update.run(ctx)


# ---------------------------------------------------------------------------
# Cancel running operations (#511)
# ---------------------------------------------------------------------------

#: Seconds between SIGTERM and SIGKILL when cancelling an operation.
CANCEL_GRACE_SECONDS = 5.0


def cancel(ctx: AppContext, args: argparse.Namespace) -> int:
    """Stop every running aap-demo operation; exits 0 when nothing ran (#511).

    Killing a record whose pid is gone or was recycled only removes the record.
    Cancelling mid-operation can leave a partial cluster, so the output points
    at ``status``, ``diagnose`` and ``repair``; no state is repaired here.
    """
    del args
    cancelled: List[Dict[str, Any]] = []
    stale: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []
    for op in operations.read_operations(ctx.paths):
        pid = int(op["pid"])
        if pid == os.getpid():
            continue  # cancel is never recorded, but never kill ourselves
        command = str(op.get("command", "?"))
        record = Path(str(op.pop("_path")))
        state, reason = operations.cancel_tree(op, CANCEL_GRACE_SECONDS)
        entry: Dict[str, Any] = {"pid": pid, "command": command}
        if state == "failed":
            failed.append({**entry, "detail": reason})
            continue
        record.unlink(missing_ok=True)
        if state == "cancelled":
            cancelled.append(entry)
        else:
            stale.append({**entry, "state": state})

    if is_structured(ctx.output):
        output.render(
            ctx.console,
            {"ok": not failed, "cancelled": cancelled, "stale": stale, "failed": failed},
            output=ctx.output,
        )
        return 1 if failed else 0

    for entry in stale:
        ctx.console.report(
            f"{entry['command']} (pid {entry['pid']}): record was {entry['state']}; removed",
            status="info",
        )
    for entry in cancelled:
        ctx.console.report(f"cancelled {entry['command']} (pid {entry['pid']})", status="ok")
    for entry in failed:
        ctx.console.report(
            f"could not cancel {entry['command']} (pid {entry['pid']}): {entry.get('detail', '')}",
            status="fail",
        )
    if not (cancelled or stale or failed):
        ctx.console.report("no running aap-demo operations", status="ok")
    if cancelled:
        ctx.console.report(
            "Cancelling can leave a partial cluster or deployment. Run aap-demo status, "
            "then aap-demo diagnose or aap-demo repair if needed.",
            status="info",
        )
    return 1 if failed else 0
