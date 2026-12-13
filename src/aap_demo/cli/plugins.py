"""Command plugins (ADR-051).

An installed Python distribution adds a top-level ``aap-demo`` subcommand by
declaring an entry point in the ``aap_demo.commands`` group. The entry-point
name is the subcommand name, and the object it points to provides:

``AAP_DEMO_PLUGIN_API``
    The interface version it implements. This release supports version 1.
``register(add)``
    Called while the parser is built. ``add(help)`` returns the subcommand's
    ``argparse.ArgumentParser``, which already has the global options and
    formatter. The plugin adds its arguments and calls
    ``set_defaults(func=handler)``, where ``handler(ctx, args) -> int`` has the
    same form as the built-in handlers.

A plugin that cannot be used is skipped with one warning, and every other
command keeps working. ``AAP_DEMO_NO_PLUGINS=1`` turns discovery off.
"""

from __future__ import annotations

import argparse
import os
import re
from dataclasses import dataclass
from importlib import metadata
from typing import Any, Callable, Iterable, List, Mapping, Optional, Tuple

GROUP = "aap_demo.commands"
SUPPORTED_API = (1,)
DISABLE_ENV = "AAP_DEMO_NO_PLUGINS"
HELP_SUFFIX = " (plugin)"

_NAME = re.compile(r"^[a-z][a-z0-9-]*$")

Add = Callable[..., argparse.ArgumentParser]


@dataclass(frozen=True)
class Plugin:
    """A plugin that registered its command."""

    name: str
    distribution: str
    version: str


@dataclass(frozen=True)
class Skipped:
    """A plugin that was not registered, and why."""

    name: str
    distribution: str
    reason: str


#: The result of the last ``register_plugins`` call, for ``run`` and ``version``.
loaded: List[Plugin] = []
skipped: List[Skipped] = []


def _entry_points() -> List[Any]:
    found = metadata.entry_points()
    if hasattr(found, "select"):
        return list(found.select(group=GROUP))
    return list(found.get(GROUP, []))  # Python 3.9


def _distribution(entry_point: Any) -> Tuple[str, str]:
    """The package that provides an entry point. Broken metadata gives "unknown"."""
    try:
        dist = getattr(entry_point, "dist", None)
        if dist is None:
            return "unknown", ""
        name = dist.metadata["Name"] if dist.metadata else "unknown"
        return str(name), str(dist.version or "")
    except Exception:  # noqa: BLE001 - malformed metadata must not break aap-demo
        return "unknown", ""


def disabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (os.environ if env is None else env).get(DISABLE_ENV, "")
    return value.strip().lower() in ("1", "true", "yes", "on")


def _forget(subparsers: Any, name: str) -> None:
    """Undo a half-finished registration, so a failing plugin leaves no command behind."""
    subparsers.choices.pop(name, None)
    subparsers._choices_actions[:] = [
        a for a in subparsers._choices_actions if getattr(a, "dest", None) != name
    ]


def register_plugins(
    add: Add,
    subparsers: Any,
    builtin: Iterable[str],
    *,
    env: Optional[Mapping[str, str]] = None,
    entry_points: Optional[Callable[[], List[Any]]] = None,
) -> Tuple[List[Plugin], List[Skipped]]:
    """Add every usable plugin's command. Never raises because of a plugin."""
    loaded.clear()
    skipped.clear()
    if disabled(env):
        return [], []
    taken = set(builtin)
    try:
        found = (entry_points or _entry_points)()
    except Exception as exc:  # noqa: BLE001 - broken package metadata must not break aap-demo
        skipped.append(Skipped("*", "installed packages", f"could not list plugins: {exc}"))
        return [], list(skipped)
    for entry_point in sorted(found, key=lambda ep: ep.name):
        name = entry_point.name
        dist, version = _distribution(entry_point)

        def skip(reason: str, *, _name: str = name, _dist: str = dist) -> None:
            skipped.append(Skipped(_name, _dist, reason))

        if not _NAME.match(name):
            skip("the command name must be lowercase letters, digits and dashes")
            continue
        if name in taken:
            skip("a command with this name already exists")
            continue
        try:
            plugin = entry_point.load()
        except Exception as exc:  # noqa: BLE001 - any import error disables only this plugin
            skip(f"could not be loaded: {type(exc).__name__}: {exc}")
            continue
        try:
            api = getattr(plugin, "AAP_DEMO_PLUGIN_API", None)
            register = getattr(plugin, "register", None)
            supported_api = api in SUPPORTED_API
        except Exception as exc:  # noqa: BLE001 - a broken plugin object must not break aap-demo
            skip(f"could not be inspected: {type(exc).__name__}: {exc}")
            continue
        if not supported_api:
            supported = ", ".join(str(v) for v in SUPPORTED_API)
            skip(f"uses plugin API {api!r}; this aap-demo supports {supported}")
            continue
        if not callable(register):
            skip("has no register(add) function")
            continue

        def add_command(help_text: str = "", *, _name: str = name, **kwargs: Any) -> Any:
            if _name in subparsers.choices:
                raise ValueError(f"add() was already called for {_name!r}")
            return add(_name, f"{help_text}{HELP_SUFFIX}", **kwargs)

        try:
            register(add_command)
        except Exception as exc:  # noqa: BLE001 - a broken plugin must not break aap-demo
            _forget(subparsers, name)
            skip(f"failed to register: {type(exc).__name__}: {exc}")
            continue
        if name not in subparsers.choices:
            skip("register(add) did not call add()")
            continue
        taken.add(name)
        loaded.append(Plugin(name, dist, version))
    return list(loaded), list(skipped)


def warning_lines() -> List[str]:
    return [
        f"Skipped the aap-demo plugin command {s.name!r} from {s.distribution}: {s.reason}. "
        f"Set {DISABLE_ENV}=1 to turn plugins off."
        for s in skipped
    ]


def as_dicts() -> List[dict]:
    return [{"name": p.name, "distribution": p.distribution, "version": p.version} for p in loaded]
