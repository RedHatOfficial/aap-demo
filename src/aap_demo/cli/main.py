"""Root command group, global options, and dispatch.

``--help`` is framework-generated. It keeps the bash command set and the
ENVIRONMENT / EXAMPLES / REQUIREMENTS trailer. Bash ``show_help`` groups
that command set by task.
"""

from __future__ import annotations

import argparse
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Dict, List, Mapping, NoReturn, Optional, Sequence, Tuple

from aap_demo.cli import addons as addons_cli
from aap_demo.cli import completion as completion_cli
from aap_demo.cli import day2, lifecycle, observe, ops
from aap_demo.cli import gui as gui_cli
from aap_demo.cli import plugins as plugins_mod
from aap_demo.cli._schema_args import add_schema_arguments, collect_overrides
from aap_demo.cli.addon_writer import addon_writer
from aap_demo.cluster import preflight
from aap_demo.cluster import pull_secret as pull_secret_mod
from aap_demo.core import bash_v1, migration, schema
from aap_demo.core import config as config_mod
from aap_demo.core import operations as operations_mod
from aap_demo.core import output as output_mod
from aap_demo.core import version as version_mod
from aap_demo.core.console import Console
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, ConfigError, UsageError
from aap_demo.core.events import ConsoleSink, EventEmitter
from aap_demo.core.paths import Paths, previous_windows_config, resolve_paths, user_home
from aap_demo.core.secrets import SecretStore
from aap_demo.exec.runner import SubprocessRunner

PROG = "aap-demo"

DESCRIPTION = "aap-demo - Deploy AAP 2.7 to OpenShift Local"

EPILOG = """\
ENVIRONMENT:
    AAP_DEMO_DIR            Collapse config/state/cache back under one directory
    AAP_DEMO_CONFIG         Explicit config file (same as --config)
    AAP_DEMO_KUBECONFIG     Kubeconfig path override
    AAP_DEMO_SKIP_MIGRATION Skip the one-time legacy-config migration
    NAMESPACE, QUIET        Legacy equivalents of --namespace and --quiet

EXAMPLES:
    aap-demo create                  # Create OpenShift Local cluster
    aap-demo deploy                  # Deploy AAP 2.7
    aap-demo status                  # Show cluster and AAP status
    aap-demo addon list              # Find the installer and command for every add-on
    aap-demo enable ao               # Install Automation Orchestrator with Python
    aap-demo enable product-demos    # Install five Product Demos domains with Python
    aap-demo enable product-demo-satellite  # Opt in to Satellite demos
    aap-demo stop                    # Stop cluster
    aap-demo start                   # Start stopped cluster
    aap-demo ssh                     # SSH into cluster node
    aap-demo oc cluster-info         # oc against the aap-demo kubeconfig

REQUIREMENTS:
    - OpenShift Local - https://console.redhat.com/openshift/create/local
    - On Linux: libvirt-daemon, libvirt-daemon-driver-storage, qemu-kvm

    For all deployments:
    - kubectl or the OpenShift CLI (oc)
    - Pull secret from https://console.redhat.com/openshift/install/pull-secret
      Save it as ~/.config/aap-demo/pull-secret.txt and it is used automatically.
      pull-secret.json there, or either name in ~/.local/state/aap-demo, also works.
      Or pass --pull-secret PATH, or: aap-demo config set pull-secret PATH
      One command can override that with AAP_DEMO_PULL_SECRET.
      XDG_CONFIG_HOME, XDG_STATE_HOME, or AAP_DEMO_DIR moves those directories.
"""

WELCOME = """\
aap-demo - Deploy AAP 2.7 to OpenShift Local

Run 'aap-demo help' for the full command reference, or start with:
    aap-demo create      Create the OpenShift Local cluster
    aap-demo deploy      Deploy AAP 2.7
    aap-demo status      Show cluster and AAP status
"""

DISCLAIMER = (
    "aap-demo is a community demo tool. It is not supported by Red Hat and is "
    "not intended for production use."
)


class _VersionAction(argparse.Action):
    """``-V``: the same version line as ``aap-demo version``.

    Built only when ``-V`` is given, so a checkout's ``git`` call does not run
    on every command.
    """

    def __init__(self, option_strings: Sequence[str], dest: str, **kwargs: Any) -> None:
        kwargs.setdefault("nargs", 0)
        kwargs.setdefault("default", argparse.SUPPRESS)
        super().__init__(option_strings, dest, **kwargs)

    def __call__(self, parser: argparse.ArgumentParser, *_args: Any, **_kwargs: Any) -> None:
        # stdout, like argparse's own version action.
        sys.stdout.write(f"aap-demo {version_mod.version_info().label}\n")
        sys.stdout.flush()
        parser.exit()


#: Commands that change the cluster and run for minutes. Their output is what
#: people paste when something fails, so it starts with the version.
ANNOUNCE_VERSION = frozenset(
    {
        "create",
        "deploy",
        "deploy-all",
        "start",
        "redeploy",
        "redeploy-all",
        "destroy",
        "enable",
        "disable",
    }
)


def version_label() -> str:
    """:attr:`VersionInfo.label`, falling back to the package version.

    Used in error output, which a failed version lookup must never hide.
    ``-V`` and ``aap-demo version`` read the label directly.
    """
    try:
        return version_mod.version_info().label
    except Exception:  # noqa: BLE001 - a version lookup must never hide the real output
        return version_mod.display_version()


def _announce_version(ctx: AppContext, command: str) -> None:
    """One dim line on stderr, so --output json and yaml stay clean on stdout."""
    if command not in ANNOUNCE_VERSION or ctx.quiet or output_mod.is_structured(ctx.output):
        return
    ctx.console.err(f"aap-demo {version_label()}", color="dim")


class _Parser(argparse.ArgumentParser):
    """Usage errors end with the version too. Subcommand parsers inherit this class."""

    #: Set from the command line before parsing; quiet and json/yaml skip it.
    version_footer = True

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        footer = f"  aap-demo {version_label()}\n" if _Parser.version_footer else ""
        self.exit(2, f"{self.prog}: error: {message}\n{footer}")


def _footer_wanted(argv: Sequence[str], resolved: Mapping[str, Any]) -> bool:
    """False for --quiet and --output json|yaml, read before the parser runs."""
    if "-q" in argv or "--quiet" in argv or bool(resolved.get("core", {}).get("quiet")):
        return False
    presented = output_mod.normalize(_peek_global(argv, "--output") or "rich")
    return not output_mod.is_structured(presented)


class _Formatter(argparse.RawDescriptionHelpFormatter):
    def __init__(self, prog: str) -> None:
        super().__init__(prog, max_help_position=28, width=100)


def _add_global_options(
    parser: argparse.ArgumentParser, resolved: Mapping[str, Any], suppress: bool
) -> None:
    """Global options: the schema-derived ones plus the CLI-only allowlist."""
    add_schema_arguments(parser, "core", resolved=resolved.get("core", {}), suppress=suppress)
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument(
        "--kubeconfig", metavar="PATH", default=default, help="Path to a kubeconfig file"
    )
    parser.add_argument("--context", metavar="NAME", default=default, help="kubectl context to use")
    parser.add_argument("--config", metavar="PATH", default=default, help="Explicit config file")
    parser.add_argument(
        "--output",
        choices=("rich", "basic", "json", "yaml"),
        default=argparse.SUPPRESS if suppress else resolved.get("core", {}).get("output", "rich"),
        help="Presentation: rich (live, default), basic (plain log), json, or yaml",
    )
    parser.add_argument(
        "-q", "--quiet", action="store_true", default=default, help="Silence all output"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        default=default,
        help="Force the action even if it already exists",
    )
    parser.add_argument(
        "-y", "--yes", action="store_true", default=default, help="Assume yes for confirmations"
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", default=default, help="Show command output"
    )
    parser.add_argument(
        "--set",
        metavar="KEY=VALUE",
        action="append",
        default=argparse.SUPPRESS if suppress else [],
        help="Set an environment variable for this run (repeatable)",
    )


def build_parser(
    resolved: Optional[Mapping[str, Any]] = None, *, suppress: bool = False
) -> argparse.ArgumentParser:
    values: Mapping[str, Any] = resolved or schema.defaults()

    globals_parser = _Parser(add_help=False)
    _add_global_options(globals_parser, values, suppress)

    parser = _Parser(
        prog=PROG,
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=_Formatter,
        parents=[globals_parser],
    )
    parser.add_argument(
        "-V",
        "--version",
        action=_VersionAction,
        help="Show aap-demo version and exit",
    )

    sub = parser.add_subparsers(dest="command", metavar="<COMMAND>")

    def add(name: str, help_text: str, **kwargs: Any) -> argparse.ArgumentParser:
        return sub.add_parser(
            name,
            help=help_text,
            description=help_text,
            parents=[globals_parser],
            formatter_class=_Formatter,
            **kwargs,
        )

    # -- cluster lifecycle --------------------------------------------------
    p = add("create", "Create OpenShift Local cluster")
    add_schema_arguments(p, "crc", resolved=values.get("crc", {}), suppress=suppress)
    add_schema_arguments(p, "deploy", resolved=values.get("deploy", {}), suppress=suppress)
    add_schema_arguments(p, "trust", resolved=values.get("trust", {}), suppress=suppress)
    p.set_defaults(func=lifecycle.create)

    p = add("destroy", "Delete local cluster (--reset also clears config)")
    p.add_argument("--reset", action="store_true", help="Also clear aap-demo configuration")
    p.set_defaults(func=lifecycle.destroy)

    add("stop", "Stop local cluster gracefully").set_defaults(func=lifecycle.stop)
    add("start", "Start stopped cluster (re-applies CoreDNS config)").set_defaults(
        func=lifecycle.start
    )
    add("repair", "Repair cluster after crash").set_defaults(func=lifecycle.repair)
    add("setup", "Run setup only (storage, coredns)").set_defaults(func=lifecycle.setup)
    add("trust-ca", "Trust the current cluster ingress CA").set_defaults(func=lifecycle.trust_ca)
    add("redeploy-all", "Destroy cluster and redeploy fresh").set_defaults(
        func=lifecycle.redeploy_all
    )

    # -- AAP lifecycle ------------------------------------------------------
    p = add("deploy", "Deploy AAP 2.7 (operator + CR)", aliases=["deploy-all"])
    add_schema_arguments(p, "deploy", resolved=values.get("deploy", {}), suppress=suppress)
    p.add_argument(
        "--auto-attach-subscription",
        action="store_true",
        help="Use your OS keyring and AAP online lookup to attach an individual developer license",
    )
    p.set_defaults(func=lifecycle.deploy)

    add("clean", "Remove AAP deployment").set_defaults(func=lifecycle.clean)
    add("redeploy", "Clean AAP and redeploy").set_defaults(func=lifecycle.redeploy)

    # -- observation --------------------------------------------------------
    p = add("status", "Show cluster and AAP status")
    p.set_defaults(func=observe.status)
    p.add_argument("addon", nargs="?", help="Show status for one native addon")
    add("watch", "Watch AAP deployment status").set_defaults(func=observe.watch)

    p = add("diagnose", "Check environment health and identify common issues")
    p.add_argument(
        "--ai",
        action="store_true",
        help=(
            "Analyze issues with AI (Cursor Agent, Cursor CLI, or Claude CLI). "
            "Override with AAP_DIAGNOSE_AI_BACKEND=embedded|cursor|claude|auto"
        ),
    )
    p.set_defaults(func=observe.diagnose)

    p = add("must-gather", "Collect AAP and cluster diagnostics")
    p.add_argument("dest", nargs="?", metavar="DIR", help="Output directory")
    p.set_defaults(func=observe.must_gather)

    # -- operations ---------------------------------------------------------
    p = add("idle", "Scale down/up AAP to save resources")
    p.add_argument(
        "state", nargs="?", choices=("true", "false"), help="No arg shows the current state"
    )
    p.set_defaults(func=ops.idle)

    add("cancel", "Cancel running aap-demo operations").set_defaults(func=ops.cancel)
    add("ssh", "SSH into cluster node").set_defaults(func=ops.ssh)
    add("kubeconfig", "Extract and merge kubeconfig").set_defaults(func=ops.kubeconfig)
    # No shared global options: every argument after ``oc``, including ones
    # that look like aap-demo flags, is passed through to the OpenShift CLI.
    oc_parser = sub.add_parser(
        "oc",
        help="Run oc with the aap-demo kubeconfig",
        description=(
            "Run oc with KUBECONFIG set to the aap-demo kubeconfig "
            "(~/.local/state/aap-demo/kubeconfig.microshift by default)."
        ),
        add_help=False,
        # No argv token can contain NUL. Treat leading oc flags as positional too.
        prefix_chars="\0",
        formatter_class=_Formatter,
    )
    oc_parser.add_argument("oc_args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    oc_parser.set_defaults(func=ops.oc)
    add("update", "Update aap-demo to the latest release").set_defaults(func=ops.update)
    add("version", "Show aap-demo version and build metadata").set_defaults(func=ops.version)
    p = add("doctor", "Check host prerequisites for create")
    p.add_argument(
        "--install-tools",
        action="store_true",
        help="Install missing prerequisites (opt-in; never runs implicitly)",
    )
    p.set_defaults(func=ops.doctor)
    p = add("ocp-version-list", "List the OpenShift versions --ocp-version can build here")
    p.add_argument("--all", action="store_true", help="Also list versions aap-demo doesn't support")
    p.set_defaults(func=ops.ocp_version_list)
    add("redhat-status", "Check Red Hat registry status", aliases=["rh-status"]).set_defaults(
        func=ops.redhat_status
    )

    _add_config_command(add, sub)

    # -- addons -------------------------------------------------------------
    p = add(
        "enable",
        "Enable an add-on, e.g. aap-demo enable ao. See aap-demo addon list.",
    )
    p.add_argument("addon", nargs="?", help="Addon name; omit to list available addons")
    p.add_argument("addon_args", nargs="*", metavar="ARGS", help="Addon-specific arguments")
    p.add_argument(
        "--refresh-catalog", action="store_true", help="Refresh the operator catalog first"
    )
    p.add_argument("--no-import", action="store_true", help="Skip registering fleet nodes in AAP")
    oidc = p.add_argument_group("Keycloak OIDC")
    oidc.add_argument(
        "--oidc",
        choices=("aap", "ao", "all"),
        help="Preview OIDC settings for an installed Keycloak lab",
    )
    oidc.add_argument("--apply", action="store_true", help="Apply the selected OIDC settings")
    oidc.add_argument(
        "--map-groups",
        action="store_true",
        help="Map lab groups, including AAP superuser access for aap-admins",
    )
    p.set_defaults(func=addons_cli.enable)

    p = add("disable", "Disable an add-on. Use aap-demo addon info NAME for its removal command.")
    p.add_argument("addon", nargs="?", help="Addon name")
    p.add_argument(
        "--purge-creds", action="store_true", help="Also remove stored addon credentials"
    )
    p.set_defaults(func=addons_cli.disable)

    p = add("fleet", "Manage mock Linux nodes registered in AAP")
    p.add_argument(
        "--backend",
        choices=("kube-native",),
        default="kube-native",
        help="Fleet backend (Python v2 supports kube-native)",
    )
    fleet_sub = p.add_subparsers(dest="fleet_action", metavar="<ACTION>")
    fleet_list = fleet_sub.add_parser("list", help="List fleet nodes", parents=[globals_parser])
    fleet_list.add_argument(
        "--backend", choices=("kube-native",), default=argparse.SUPPRESS, help=argparse.SUPPRESS
    )
    fleet_list.set_defaults(func=_fleet_list)
    fleet_add = fleet_sub.add_parser("add", help="Add one fleet node", parents=[globals_parser])
    fleet_add.add_argument(
        "--backend", choices=("kube-native",), default=argparse.SUPPRESS, help=argparse.SUPPRESS
    )
    fleet_add.add_argument("--os", required=True, help="ubi9 or ubi10")
    fleet_add.add_argument("--name", help="Node name (default fleet-<os>)")
    fleet_add.set_defaults(func=_fleet_add)
    fleet_remove = fleet_sub.add_parser(
        "remove", help="Remove one fleet node", parents=[globals_parser]
    )
    fleet_remove.add_argument(
        "--backend", choices=("kube-native",), default=argparse.SUPPRESS, help=argparse.SUPPRESS
    )
    fleet_remove.add_argument("name")
    fleet_remove.set_defaults(func=_fleet_remove)
    fleet_destroy = fleet_sub.add_parser(
        "destroy",
        help="Delete the fleet namespace and its AAP inventory",
        parents=[globals_parser],
    )
    fleet_destroy.add_argument(
        "--backend", choices=("kube-native",), default=argparse.SUPPRESS, help=argparse.SUPPRESS
    )
    fleet_destroy.set_defaults(func=_fleet_destroy)
    p.set_defaults(func=_fleet_list)

    p = add("addon", "Find add-on installers and commands (no cluster required)")
    addon_sub = p.add_subparsers(dest="addon_action", metavar="<ACTION>")
    addon_sub.add_parser(
        "list", help="List add-ons and the command for each installer", parents=[globals_parser]
    )
    info = addon_sub.add_parser(
        "info", help="Show enable, removal, and status instructions", parents=[globals_parser]
    )
    info.add_argument("name")
    create_addon = addon_sub.add_parser(
        "create", help="Reserved: add-on scaffolding is not implemented", parents=[globals_parser]
    )
    create_addon.add_argument("name")
    p.set_defaults(func=addons_cli.addon)

    # These operations exist only in the older CLI. Give a runnable entry point
    # without invoking Bash or consuming cluster credentials.
    for command, example in (
        ("wire", "wire"),
        ("storage", "storage"),
        ("keycloak", "keycloak configure"),
    ):
        legacy = add(command, f"Use the legacy CLI: aap-demo-v1 {example}")
        legacy.add_argument("legacy_args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
        legacy.set_defaults(func=addons_cli.legacy_command, legacy_example=example)

    # -- day-2 playbooks ----------------------------------------------------
    p = add(
        "playbooks",
        "Not yet implemented: run day-2 playbooks",
    )
    pb_sub = p.add_subparsers(dest="playbooks_action", metavar="<ACTION>")
    pb_sub.add_parser("list", help="List available playbooks", parents=[globals_parser])
    pb_info = pb_sub.add_parser("info", help="Show a playbook's manifest", parents=[globals_parser])
    pb_info.add_argument("name")
    pb_run = pb_sub.add_parser("run", help="Run a playbook", parents=[globals_parser])
    pb_run.add_argument("name")
    pb_run.add_argument("-e", "--extra-vars", action="append", metavar="KEY=VALUE", default=[])
    pb_run.add_argument("--check", action="store_true", help="Run in check mode")
    pb_create = pb_sub.add_parser(
        "create", help="Scaffold a new playbook", parents=[globals_parser]
    )
    pb_create.add_argument("name")
    pb_update = pb_sub.add_parser(
        "update", help="Fetch and pin the playbooks repo", parents=[globals_parser]
    )
    add_schema_arguments(
        pb_update, "playbooks", resolved=values.get("playbooks", {}), suppress=suppress
    )
    p.set_defaults(func=day2.playbooks)

    # -- gui ----------------------------------------------------------------
    p = add("gui", "Not yet implemented: start the web GUI")
    add_schema_arguments(p, "gui", resolved=values.get("gui", {}), suppress=suppress)
    p.set_defaults(func=gui_cli.gui)

    # -- completion / help --------------------------------------------------
    p = add("completion", "Print or install shell completion (bash, zsh, fish, powershell)")
    p.add_argument(
        "shell",
        nargs="?",
        choices=("bash", "zsh", "fish", "powershell"),
        help="Shell to complete in. Default: powershell on Windows, else $SHELL.",
    )
    which = p.add_mutually_exclusive_group()
    which.add_argument(
        "--install",
        action="store_true",
        help="Save the script and load it from the shell's startup file",
    )
    which.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove what --install added",
    )
    p.set_defaults(func=completion_cli.completion)

    add("help", "Show this help").set_defaults(func=None, command="help")

    # -- plugins (ADR-051) ---------------------------------------------------
    plugins_mod.register_plugins(add, sub, list(sub.choices))

    return parser


def _add_config_command(add: Any, sub: Any) -> None:
    p = add("config", "Configure aap-demo settings")
    p.add_argument(
        "--clear-credentials",
        action="store_true",
        help="Remove the local Red Hat subscription login",
    )
    config_sub = p.add_subparsers(dest="config_action", metavar="<ACTION>")

    config_sub.add_parser("list", help="Print the resolved configuration")
    config_sub.add_parser("path", help="Print the config file path")

    get = config_sub.add_parser("get", help="Read one config key")
    get.add_argument("key", metavar="KEY")

    set_cmd = config_sub.add_parser("set", help="Write one config key")
    set_cmd.add_argument("key", metavar="KEY")
    set_cmd.add_argument("value", metavar="VALUE")

    config_sub.add_parser("edit", help="Open the config file in $EDITOR")

    migrate = config_sub.add_parser("migrate", help="Migrate the legacy ~/.aap-demo layout")
    migrate.add_argument(
        "--dry-run", action="store_true", help="Print the plan without touching anything"
    )
    migrate.add_argument(
        "--force", action="store_true", default=argparse.SUPPRESS, help="Re-run the migration"
    )

    secrets = config_sub.add_parser("secrets", help="Inspect the OS credential store")
    secrets_sub = secrets.add_subparsers(dest="secrets_action", metavar="<ACTION>")
    secrets_sub.add_parser("list", help="List credential names and the backend (never values)")
    secrets_set = secrets_sub.add_parser(
        "set", help="Store a credential (reads from a prompt or stdin)"
    )
    secrets_set.add_argument("name")
    secrets_delete = secrets_sub.add_parser("delete", help="Delete a credential")
    secrets_delete.add_argument("name")
    secrets_sub.add_parser("migrate", help="Import legacy credential files into the keyring")

    p.set_defaults(func=ops.config)


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def _config_path(args_config: Optional[str], env: Mapping[str, str], paths: Paths) -> Path:
    explicit = args_config or env.get("AAP_DEMO_CONFIG")
    return Path(explicit).expanduser() if explicit else paths.config_file


def _config_error_hint(path: Path, *, unknown_setting: bool = False) -> str:
    if unknown_setting:
        # A newer release likely wrote it; ``update`` runs past a bad config (#394).
        return (
            f"{path} has a setting this release does not know. If a newer aap-demo "
            "saved it, run 'aap-demo update'. Otherwise remove or correct it with "
            "'aap-demo config edit'."
        )
    return (
        f"Fix {path} with 'aap-demo config edit'. "
        "Environment variables can also set configuration values."
    )


def _runs_without_config(args: argparse.Namespace) -> bool:
    """Commands that must keep working so a user can repair a bad configuration.

    ``update`` reads no configuration, and a newer release may be what reads the
    file (#394).
    """
    command = getattr(args, "command", None)
    # ``cancel`` is the repair path of last resort: it must run even when the
    # configuration itself is what broke (#511).
    if command in (None, "help", "version", "update", "cancel"):
        return True
    return command == "config" and getattr(args, "config_action", None) in ("path", "edit")


def _aap_arguments(argv: List[str]) -> List[str]:
    """Exclude oc's payload from early option reads, respecting global option values."""
    if "oc" in argv:
        root = argparse.ArgumentParser(add_help=False, exit_on_error=False)
        _add_global_options(root, {}, suppress=True)
        root.add_argument("tail", nargs=argparse.REMAINDER)
        try:
            options, _ = root.parse_known_args(argv)
        except argparse.ArgumentError:
            return argv
        if options.tail[:1] == ["oc"]:
            return argv[: len(argv) - len(options.tail) + 1]
    return argv


def _peek_global(argv: Sequence[str], name: str) -> Optional[str]:
    """Read a global option before the real parser exists (config path, quiet)."""
    for i, token in enumerate(argv):
        if token == name and i + 1 < len(argv):
            return argv[i + 1]
        if token.startswith(name + "="):
            return token.split("=", 1)[1]
    return None


def _apply_set_overrides(pairs: Sequence[str], env: Dict[str, str]) -> None:
    """``--set KEY=VALUE`` replaces bash's blanket ``export "$arg"``."""
    for pair in pairs:
        if "=" not in pair:
            raise UsageError(f"--set expects KEY=VALUE, got: {pair}")
        key, _, value = pair.partition("=")
        env[key] = value


def build_context(
    args: argparse.Namespace,
    *,
    env: Mapping[str, str],
    paths: Paths,
    config: config_mod.Config,
    console: Console,
    runner: Any,
    secrets: SecretStore,
) -> AppContext:
    ctx = AppContext(
        config=config,
        paths=paths,
        console=console,
        runner=runner,
        secrets=secrets,
        env=dict(env),
        output=output_mod.normalize(getattr(args, "output", "rich") or "rich"),
        force=bool(getattr(args, "force", False)),
        assume_yes=bool(getattr(args, "yes", False)),
        verbose=bool(getattr(args, "verbose", False)),
        kubeconfig_override=(
            Path(args.kubeconfig).expanduser() if getattr(args, "kubeconfig", None) else None
        ),
        kube_context=getattr(args, "context", None),
        namespace_explicit=bool(getattr(args, "_namespace_explicit", False)),
        vm_size_explicit=bool(getattr(args, "_vm_size_explicit", False)),
    )
    ctx.events = EventEmitter(sink=ConsoleSink(console, verbose=ctx.verbose))
    return ctx


def _parse(
    argv: Sequence[str],
    resolved: Mapping[str, Any],
    *,
    bootstrap_argv: Optional[Sequence[str]] = None,
) -> Tuple[argparse.Namespace, argparse.Namespace, argparse.ArgumentParser]:
    parser = build_parser(resolved)
    args = parser.parse_args(list(argv))
    supplied = build_parser(resolved, suppress=True).parse_args(list(argv))
    if args.command == "enable" and (args.oidc or args.apply or args.map_groups):
        if args.apply and "--apply" not in argv:
            raise UsageError("Spell out --apply to change OIDC settings.")
        if args.map_groups and "--map-groups" not in argv:
            raise UsageError("Spell out --map-groups to include privileged group mappings.")
        if (
            args.addon != "keycloak"
            or not args.oidc
            or args.addon_args
            or args.refresh_catalog
            or args.no_import
        ):
            raise UsageError(
                "Use aap-demo enable keycloak --oidc {aap,ao,all} [--apply] [--map-groups]."
            )
    # These names mirror the deploy schema destinations in _schema_args.py.
    if getattr(args, "auto_attach_subscription", False) and (
        hasattr(supplied, "deploy__manifest_path") or hasattr(supplied, "deploy__auto_license")
    ):
        raise UsageError("Choose either --auto-attach-subscription or a manifest option.")
    # Global options live on both the root parser and (via `parents=`) every
    # subparser, so a value typed *before* the subcommand is otherwise clobbered
    # by the subparser's default. The SUPPRESS-default parse holds only what the
    # user actually typed, so overlaying it restores "explicit beats default"
    # regardless of where on the command line the option appeared.
    for key, value in vars(supplied).items():
        setattr(args, key, value)
    return args, supplied, parser


#: Commands that get bash's ``setup_kubeconfig`` + ``verify_cluster_type``
#: preflight (the ``*`` branch of the dispatch case).
#: Only *ported* commands are listed: an unported command raises
#: ``NotImplementedYetError`` before touching a cluster, so running the
#: preflight for it would turn a clear "not yet implemented" into a spurious
#: kubectl/kubeconfig failure.
#: The create and deploy commands handle their own CRC state messages.
CLUSTER_COMMANDS = frozenset(
    {
        "status",
        "diagnose",
        "ssh",
        "redhat-status",
        "rh-status",
        "clean",
        "setup",
        "start",
        "stop",
        "idle",
        "repair",
        "watch",
        "must-gather",
        "trust-ca",
    }
)

#: Bash's *other* preflight branch: these get
#: ``setup_kubeconfig`` but not ``verify_cluster_type``, because they handle
#: cluster state themselves — ``deploy`` starts or creates the cluster rather
#: than warning about it, and printing "No cluster exists" immediately before
#: creating one would contradict the action being taken.
#: ``destroy`` stays out of both sets
#: because bash runs it with no kubeconfig preflight.
SELF_MANAGED_COMMANDS = frozenset({"deploy", "deploy-all", "redeploy", "redeploy-all"})

#: These never talk to the Kubernetes API, so the remote cluster check skips them.
NO_REMOTE_CHECK_COMMANDS = frozenset({"ssh", "stop", "redhat-status", "rh-status"})


def _fleet_list(ctx: AppContext, args: argparse.Namespace) -> int:
    from aap_demo.addons import get

    return int(get("fleet").list(ctx, args) or 0)


def _fleet_add(ctx: AppContext, args: argparse.Namespace) -> int:
    from aap_demo.addons import get

    return int(get("fleet").add(ctx, args) or 0)


def _fleet_remove(ctx: AppContext, args: argparse.Namespace) -> int:
    from aap_demo.addons import get

    return int(get("fleet").remove(ctx, args) or 0)


def _fleet_destroy(ctx: AppContext, args: argparse.Namespace) -> int:
    from aap_demo.addons import get

    return int(get("fleet").destroy(ctx, args) or 0)


def _preflight(ctx: AppContext, command: str, args: argparse.Namespace) -> None:
    """Bash's pre-dispatch ``setup_kubeconfig`` + ``verify_cluster_type``."""
    if command == "status" and getattr(args, "addon", None):
        from aap_demo.addons import get

        get(args.addon, action="status")
    if _addon_needs_cluster(command, args):
        preflight.setup_kubeconfig(ctx)
        preflight.warn_cluster_state(ctx)
        return
    if command in ("create", "kubeconfig"):
        preflight.setup_kubeconfig(ctx, guard=command == "create", for_write=True)
        if command == "kubeconfig":
            preflight.warn_cluster_state(ctx)
        return
    if command in SELF_MANAGED_COMMANDS:
        preflight.setup_kubeconfig(ctx)
        return
    if command not in CLUSTER_COMMANDS:
        return
    preflight.setup_kubeconfig(ctx, guard=command not in NO_REMOTE_CHECK_COMMANDS)
    preflight.warn_cluster_state(ctx)


def _addon_needs_cluster(command: str, args: argparse.Namespace) -> bool:
    """Kubeconfig preflight for addons this command can install.

    ``enable ollama`` stays a host-side action and does not touch the cluster.
    """
    from aap_demo.addons import apme_eap, canonical_name, needs_cluster

    if command == "fleet":
        return True
    if command in {"enable", "disable"}:
        if (
            command == "enable"
            and canonical_name(getattr(args, "addon", None)) == apme_eap.NAME
            and sys.platform == "win32"
        ):
            # The addon explains its platform requirement before kubeconfig setup.
            return False
        if getattr(args, "addon", None) == "local-cache":
            if command == "disable":
                return False
            action = str((getattr(args, "addon_args", None) or ["save"])[0])
            return action not in {"clear", "delete", "validate"}
        if getattr(args, "addon", None) == "ollama" and command == "enable":
            return False
        return needs_cluster(getattr(args, "addon", None))
    return False


def _bootstrap_argv(argv: Sequence[str]) -> Sequence[str]:
    """Keep the oc payload out of option checks that run before the main parser."""
    if "oc" not in argv:
        return argv
    parser = argparse.ArgumentParser(add_help=False, exit_on_error=False)
    _add_global_options(parser, {}, suppress=True)
    parser.add_argument("tail", nargs=argparse.REMAINDER)
    try:
        parsed, _ = parser.parse_known_args(argv)
    except argparse.ArgumentError:
        return argv
    if parsed.tail and parsed.tail[0] == "oc":
        return argv[: len(argv) - len(parsed.tail) + 1]
    return argv


def run(
    argv: Optional[Sequence[str]] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[Any] = None,
) -> int:
    raw_argv: List[str] = list(sys.argv[1:] if argv is None else argv)
    environ: Dict[str, str] = dict(os.environ if env is None else env)
    if "_ARGCOMPLETE" in environ:
        # A shell asking for completions; see cli/completion.py. The shell runs
        # aap-demo with no arguments and the line in the environment, so this
        # comes before the welcome text and the migration. argcomplete exits.
        import argcomplete

        argcomplete.autocomplete(build_parser())
    aap_argv = _aap_arguments(raw_argv)
    # QUIET counts even when a broken config leaves it out of the resolved values.
    _Parser.version_footer = not config_mod.is_true(environ.get("QUIET"))

    paths = resolve_paths(environ)
    console = Console(quiet=config_mod.is_true(environ.get("QUIET")), env=environ)
    if not _peek_global(aap_argv, "--config") and not any(
        option in aap_argv for option in ("--help", "-h", "--quiet", "-q")
    ):
        previous = previous_windows_config(environ, paths)
        if previous is not None:
            console.warn(
                f"Found your previous configuration at {previous}. Windows now uses "
                f"{paths.config_file}. Review and copy your settings there, or set "
                "AAP_DEMO_CONFIG to the previous file to keep using it."
            )
    secrets = SecretStore()

    # The one-time legacy migration runs before config is read, and is cheap on
    # every subsequent invocation because it checks for config.yaml first.
    # An explicit migration owns its plan, including the first ever dry run.
    # Parse only potential migrations so option values and oc payloads stay opaque.
    help_requested = any(token in aap_argv for token in ("-h", "--help"))
    explicit_migration = False
    if not help_requested and "config" in aap_argv and "migrate" in aap_argv:
        early = build_parser().parse_args(aap_argv)
        explicit_migration = early.command == "config" and early.config_action == "migrate"
    preview = explicit_migration and early.dry_run
    if not help_requested and not explicit_migration:
        try:
            plan, log = migration.migrate_if_needed(paths, env=environ, secret_store=secrets)
            if plan.reason == "migrate":
                console.info(f"Migrated configuration to {paths.config_file}")
                for line in log:
                    console.detail(line)
                for warning in plan.warnings:
                    console.warn(warning)
        except AapDemoError as exc:
            console.warn(f"configuration migration skipped: {exc.message}")
        except OSError as exc:
            console.warn(f"configuration migration skipped: {exc}")

    config_path = _config_path(_peek_global(aap_argv, "--config"), environ, paths)
    config_error: Optional[ConfigError] = None
    try:
        file_data = config_mod.read_yaml(config_path)
        resolved = config_mod.resolve(file_data=file_data, env=environ, path=config_path)
    except ConfigError as exc:
        # Parsing still needs values for its defaults, so use the schema's. The
        # command is refused below unless it can run without the configuration.
        file_data = {}
        resolved = config_mod.resolve(env={}, path=config_path)
        config_error = ConfigError(
            exc.message,
            hint=_config_error_hint(config_path, unknown_setting=exc.unknown_setting),
        )

    if not raw_argv:
        if config_error is not None:
            console.error(config_error.message, hint=config_error.hint)
        console.notice(DISCLAIMER)
        console.out(WELCOME)
        home = user_home(environ)
        configured = str(resolved.get("deploy.pull_secret_path", "") or "")
        note = pull_secret_mod.welcome_note(paths, configured, home)
        if note:
            console.out(note)
        return 0

    _Parser.version_footer = _Parser.version_footer and _footer_wanted(aap_argv, resolved.as_dict())
    args, supplied, parser = _parse(raw_argv, resolved.as_dict())

    if config_error is not None and not _runs_without_config(args):
        raise config_error

    if getattr(args, "command", None) in (None, "help"):
        parser.print_help()
        return 0

    _apply_set_overrides(getattr(args, "set", None) or [], environ)

    overrides = collect_overrides(supplied)
    if config_error is not None:
        console.error(config_error.message, hint=config_error.hint)
        config = resolved
    else:
        config = config_mod.resolve(
            file_data=file_data, env=environ, overrides=overrides, path=config_path
        )

    quiet = bool(getattr(args, "quiet", False)) or bool(config.get("core.quiet"))
    if not quiet and not preview:
        bash_v1.maybe_offer(environ)
    presented = output_mod.normalize(getattr(args, "output", "rich") or "rich")
    style = "basic" if output_mod.is_structured(presented) else presented
    console = Console(
        quiet=quiet,
        style=style,
        env=environ,
        structured=output_mod.is_structured(presented),
    )
    secrets = SecretStore(backend=str(config.get("secrets.backend", "auto")))
    args._namespace_explicit = "core" in overrides and "namespace" in overrides["core"]
    args._vm_size_explicit = bool(
        {"cpus", "memory_mb"} & set(overrides.get("crc", {}))
        or {"CRC_CPUS", "CRC_MEMORY"} & set(environ)
    )

    ctx = build_context(
        args,
        env=environ,
        paths=paths,
        config=config,
        console=console,
        runner=runner if runner is not None else SubprocessRunner(),
        secrets=secrets,
    )

    if not output_mod.is_structured(ctx.output):
        for line in plugins_mod.warning_lines():
            ctx.console.warn(line)

    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 0

    # KUBECONFIG/context preflight, before the command runs a single
    # subprocess — bash does the same from its dispatch block.
    try:
        command = str(getattr(args, "command", "") or "")
        _announce_version(ctx, command)
        tracking = nullcontext() if preview else operations_mod.tracked(ctx, command)
        with addon_writer(command, config_path, file_data), tracking:
            _preflight(ctx, command, args)
            return int(func(ctx, args) or 0)
    except AapDemoError as exc:
        exc.version_footer = not (ctx.quiet or output_mod.is_structured(ctx.output))
        raise
    finally:
        ctx.console.finish()


def main(argv: Optional[Sequence[str]] = None, *, runner: Optional[Any] = None) -> int:
    console = Console()
    try:
        return run(argv, runner=runner)
    except AapDemoError as exc:
        console.error(exc.message, hint=exc.hint)
        # Pasted errors then say which release hit them.
        # _Parser.version_footer covers errors raised before the command runs.
        if exc.version_footer and _Parser.version_footer:
            console.err(f"  aap-demo {version_label()}", color="dim")
        return exc.exit_code
    except KeyboardInterrupt:  # pragma: no cover - interactive only
        console.err("Interrupted.")
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
