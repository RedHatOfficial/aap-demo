"""Addon state in ``config.yaml``: ``addons.enabled`` and ``addons.options.<name>``."""

from __future__ import annotations

from typing import Any, Dict, List

from aap_demo.core.context import AppContext


def enabled_names(ctx: AppContext) -> List[str]:
    raw = ctx.config.get("addons.enabled") or []
    if not isinstance(raw, list):
        return []
    return [str(name) for name in raw]


def set_enabled_names(ctx: AppContext, names: List[str], *, save: bool) -> None:
    """Replace ``addons.enabled``. ``save=False`` leaves writing to the caller."""
    ctx.config.set("addons.enabled", names)
    if save:
        ctx.config.save()


def forget_enabled(ctx: AppContext) -> None:
    """Clear ``addons.enabled`` when the cluster it described is gone.

    ``addons.options`` stays, so the next ``enable`` reuses the same choices.
    """
    names = enabled_names(ctx)
    if not names:
        return
    set_enabled_names(ctx, [], save=True)
    ctx.console.note(
        f"Cleared the addons recorded for the old cluster ({', '.join(names)}). "
        "Their settings are kept; enable them again on this cluster."
    )


def options_for(ctx: AppContext, name: str) -> Dict[str, Any]:
    """A copy of ``addons.options.<name>``. Empty when unset or malformed."""
    options = ctx.config.get("addons.options") or {}
    if not isinstance(options, dict):
        return {}
    value = options.get(name)
    return dict(value) if isinstance(value, dict) else {}


def save_options_for(ctx: AppContext, name: str, value: Dict[str, Any]) -> None:
    """Write ``addons.options.<name>`` and save, keeping other addons' options."""
    options = ctx.config.get("addons.options") or {}
    if not isinstance(options, dict):
        options = {}
    merged = dict(options)
    merged[name] = value
    ctx.config.set("addons.options", merged)
    ctx.config.save()
