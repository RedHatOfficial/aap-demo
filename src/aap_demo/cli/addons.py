"""Add-on discovery and lifecycle dispatch."""

from __future__ import annotations

import argparse

from aap_demo.addons import addon_info, catalog_names, deprecation_notice, get, names
from aap_demo.core.context import AppContext
from aap_demo.core.errors import NotImplementedYetError, UsageError
from aap_demo.core.output import is_structured, render


def enable(ctx: AppContext, args: argparse.Namespace) -> int:
    addon_name = getattr(args, "addon", None)
    if not addon_name:
        available = list(names())
        if is_structured(ctx.output):
            render(ctx.console, available, output=ctx.output)
            return 0
        ctx.console.out(
            "Choose an add-on with aap-demo enable NAME. "
            "See every installer with aap-demo addon list."
        )
        for name in available:
            ctx.console.out(name)
        return 0
    notice = deprecation_notice(addon_name)
    if notice:
        ctx.console.note(notice)
    addon = get(addon_name)
    if ctx.quiet or is_structured(ctx.output) or ctx.console.task_states():
        return int(addon.enable(ctx, args) or 0)

    ctx.console.begin_addon()
    ok = False
    try:
        code = int(addon.enable(ctx, args) or 0)
        ok = code == 0
        return code
    finally:
        ctx.console.end_addon(ok=ok)


def disable(ctx: AppContext, args: argparse.Namespace) -> int:
    addon_name = getattr(args, "addon", None)
    if not addon_name:
        raise UsageError(
            "disable needs an addon name",
            hint="Implemented addons: " + ", ".join(names()),
        )
    notice = deprecation_notice(addon_name)
    if notice:
        ctx.console.note(notice)
    return int(get(addon_name, action="disable").disable(ctx, args) or 0)


def addon(ctx: AppContext, args: argparse.Namespace) -> int:
    action = getattr(args, "addon_action", None)
    if action == "create":
        raise NotImplementedYetError("addon create")
    if action == "info":
        info = addon_info(args.name)
        render(
            ctx.console,
            info,
            output=ctx.output,
            text=lambda: "\n".join(f"{key.capitalize()}: {value}" for key, value in info.items()),
        )
        return 0
    rows = [addon_info(name) for name in catalog_names()]

    def catalog_text() -> str:
        lines = ["Add-on                   Installer               Enable or set up"]
        notes = {}
        for row in rows:
            lines.append(f"{row['name']:<24} {row['installer']:<23} {row['enable']}")
            if row["installer"] in ("Bundled Bash", "Standalone Bash script"):
                notes[row["installer"]] = row["note"]
        lines.extend(f"{installer}: {note}" for installer, note in notes.items())
        lines.append("Run aap-demo addon info NAME for removal and status.")
        return "\n".join(lines)

    render(
        ctx.console,
        rows,
        output=ctx.output,
        text=catalog_text,
    )
    return 0


def legacy_command(ctx: AppContext, args: argparse.Namespace) -> int:
    raise UsageError(
        f"{args.command} uses the legacy CLI.",
        hint=f"Run aap-demo-v1 {args.legacy_example}. Use aap-demo-v1 help for options.",
    )
