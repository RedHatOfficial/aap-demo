"""Run a bundled bash addon installer from the new command.

Legacy addons still live in ``addons/*/deploy.sh``.
This module runs those scripts with the new command's kubeconfig and records
the result in ``addons.enabled``. A wheel carries them under
``aap_demo/bundled/`` in the repository's layout (ADR-040).
"""

from __future__ import annotations

import platform
import shutil
from pathlib import Path
from typing import Callable, Dict, Optional, Sequence

import aap_demo
from aap_demo.addons.base import AddonKind
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError, PrerequisiteError
from aap_demo.core.output import is_structured, render

#: Shell registration only. pyproject.toml lists the installers shipped in the wheel.
#: ``ao`` and ``mcp-server`` left this list per ADR-060: native Python
#: implementations own them, so only ``eda-playground`` still bridges to a
#: bundled ``deploy.sh``. Their wheel payloads stay bundled as addon data.
BUNDLED_ADDON_DIRS: tuple = ("eda-playground",)

#: Names ``aap-demo enable`` prints when no addon is given.
PUBLIC_SHELL_ADDONS: tuple = (
    "eda-playground",
    "ao",
    "mcp-server",
)

Prepare = Callable[[AppContext], Dict[str, str]]

_INSTALLER_TOOLS = ("bash", "curl", "jq")
_DELETE_TOOLS = ("bash",)


def scripts_root() -> Path:
    """Directory that contains bundled addon files.

    A checkout wins so ``pip install -e`` uses the tree you are editing.
    A wheel falls back to the copy under ``aap_demo/bundled/addons``. The
    marker is the AO manifest directory the native installer reads. Product
    demos are native too, so removing ``product-demos/deploy.sh`` must not
    hide these files. The v1 bash installers can keep their scripts.
    """
    package = Path(aap_demo.__file__).resolve().parent
    checkout = package.parents[1]
    checkout_addons = checkout / "addons"
    if (checkout / "pyproject.toml").is_file() and (checkout_addons / "ao" / "manifests").is_dir():
        return checkout_addons
    packaged = package / "bundled" / "addons"
    if (packaged / "ao" / "manifests").is_dir():
        return packaged
    raise AddonError(
        "addon installers are not included in this aap-demo install",
        hint="Reinstall aap-demo, or run the command from a git checkout.",
    )


def require_tools(
    *,
    delete: bool = False,
    tools: Optional[Sequence[str]] = None,
    name: str = "",
    system: Optional[str] = None,
) -> None:
    tools = tuple(tools or (_DELETE_TOOLS if delete else _INSTALLER_TOOLS))
    label = name or "the addon"
    if "bash" in tools and (system or platform.system()) == "Windows":
        raise PrerequisiteError(
            f"{label} is not available on Windows yet",
            hint="Its installer is still a bash script and is being ported to Python. "
            "Run it from macOS or Linux for now.",
        )
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if not missing:
        return
    hint = "Install " + ", ".join(missing) + " and run the command again."
    if "jq" in missing:
        hint += " On macOS: brew install jq"
    raise PrerequisiteError(
        label + " need " + " and ".join(missing),
        hint=hint,
    )


class ShellAddon:
    """A bash installer under ``addons/<name>/deploy.sh``, run by the new command."""

    kind: AddonKind = "legacy"
    needs_cluster = True

    def __init__(
        self,
        name: str,
        *,
        required_tools: Sequence[str] = _INSTALLER_TOOLS,
        delete_tools: Sequence[str] = _DELETE_TOOLS,
        state_dir_env: Optional[str] = None,
        prepare: Optional[Prepare] = None,
    ) -> None:
        self.name = name
        self.public = name in PUBLIC_SHELL_ADDONS
        self.required_tools = tuple(required_tools)
        self.delete_tools = tuple(delete_tools)
        self.state_dir_env = state_dir_env
        self.prepare = prepare

    def enable(self, ctx: AppContext, args: object) -> int:
        ctx.console.addon_step(f"Check prerequisites for {self.name}")
        extra = getattr(args, "addon_args", None) or []
        return _run(ctx, self, delete=False, extra=list(extra))

    def disable(self, ctx: AppContext, args: object) -> int:
        del args
        return _run(ctx, self, delete=True, extra=[])


def _run(ctx: AppContext, addon: ShellAddon, *, delete: bool, extra: Sequence[str]) -> int:
    name = addon.name
    require_tools(
        delete=delete,
        tools=addon.delete_tools if delete else addon.required_tools,
        name=name,
    )
    deploy = scripts_root() / addon.name / "deploy.sh"
    if not deploy.is_file():
        raise AddonError(f"addon {name!r} has no deploy.sh")

    extra_env = addon.prepare(ctx) if addon.prepare is not None and not delete else {}
    env = ctx.kube_env()
    env.update(extra_env)
    env["NAMESPACE"] = ctx.namespace
    # The global --force reaches installers the way the bash command passed it.
    if ctx.force:
        env["FORCE"] = "1"
    if addon.state_dir_env:
        env[addon.state_dir_env] = str(ctx.paths.state_dir / name)

    argv = ["bash", str(deploy)]
    if delete:
        argv.append("--delete")
    argv.extend(extra)

    if not delete:
        ctx.console.addon_step(f"Run the {name} installer")
    result = ctx.runner.run(argv, env=env, sink=ctx.console.log_sink())
    if not result.ok:
        action = "disable" if delete else "enable"
        raise AddonError(
            f"aap-demo {action} {name} failed",
            hint="The installer log is above. Fix the reported error and run the command again.",
        )

    current = enabled_names(ctx)
    if delete:
        set_enabled_names(ctx, [item for item in current if item != name], save=True)
        _say(ctx, f"{name} disabled", addon=name, enabled=False)
        return 0

    if name not in current:
        current.append(name)
    set_enabled_names(ctx, current, save=True)
    _say(ctx, f"{name} enabled", addon=name, enabled=True)
    return 0


def _say(ctx: AppContext, message: str, **fields: object) -> None:
    if is_structured(ctx.output):
        render(ctx.console, {"message": message, **fields}, output=ctx.output)
        return
    ctx.console.out(message)
