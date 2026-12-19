"""Add-on handlers, aliases, and command guidance for each supported installer."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional, overload

from aap_demo.addons.ao import AoAddon
from aap_demo.addons.ao_pr_testing import PrTestingAddon
from aap_demo.addons.apme_eap import ApmeEapAddon
from aap_demo.addons.base import Addon
from aap_demo.addons.fleet import FleetAddon
from aap_demo.addons.keycloak import KeycloakAddon
from aap_demo.addons.local_cache import LocalCacheAddon
from aap_demo.addons.mcp_server import McpServerAddon
from aap_demo.addons.monitoring import MonitoringAddon
from aap_demo.addons.ollama import OllamaCleanup
from aap_demo.addons.opa import OpaAddon
from aap_demo.addons.portal import PortalAddon
from aap_demo.addons.product_demos import ProductDemosAddon
from aap_demo.addons.product_demos_base import ProductDemosBaseAddon
from aap_demo.addons.product_demos_domains import DOMAINS, ProductDemoDomainAddon
from aap_demo.addons.shell import BUNDLED_ADDON_DIRS, ShellAddon
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError

# shortcut: no GitHub attestation; upgrade when upstream publishes verifiable provenance.
_DEFAULT_EDA_PLAYGROUND_IMAGE = (
    "ghcr.io/bbgrimmett2/eda-playground@sha256:"
    "7308850254a69088e583b07a1c60234e24aef2360bfe8bac7762c97e3ff873f1"  # pragma: allowlist secret
)


def _eda_playground_environment(ctx: AppContext) -> Dict[str, str]:
    return {
        "EDA_PLAYGROUND_IMAGE": ctx.env.get("EDA_PLAYGROUND_IMAGE") or _DEFAULT_EDA_PLAYGROUND_IMAGE
    }


_APME_EAP = ApmeEapAddon()
_FLEET = FleetAddon()
_MCP_NATIVE = McpServerAddon()
_MONITORING = MonitoringAddon()
_OPA = OpaAddon()
_LOCAL_CACHE = LocalCacheAddon()
_KEYCLOAK = KeycloakAddon()
_PRODUCT_DEMOS = ProductDemosAddon()
_PRODUCT_DEMOS_BASE = ProductDemosBaseAddon()
_PRODUCT_DEMO_DOMAINS = {
    domain.addon_name: ProductDemoDomainAddon(domain) for domain in DOMAINS.values()
}
_PORTAL = PortalAddon()
_EDA_PLAYGROUND = ShellAddon(
    "eda-playground",
    required_tools=("bash", "curl", "jq", "kubectl", "base64"),
    delete_tools=("bash", "curl", "jq", "kubectl", "base64"),
    state_dir_env="EDA_PLAYGROUND_STATE_DIR",
    prepare=_eda_playground_environment,
)

_AO = AoAddon()
_PR_TESTING = PrTestingAddon()
_OLLAMA = OllamaCleanup()
_CUSTOM_SHELL = {a.name: a for a in (_EDA_PLAYGROUND,)}

_REGISTRY: Dict[str, Addon] = {
    _APME_EAP.name: _APME_EAP,
    _FLEET.name: _FLEET,
    _MCP_NATIVE.name: _MCP_NATIVE,
    _MONITORING.name: _MONITORING,
    _OPA.name: _OPA,
    _LOCAL_CACHE.name: _LOCAL_CACHE,
    _KEYCLOAK.name: _KEYCLOAK,
    _PORTAL.name: _PORTAL,
    _OLLAMA.name: _OLLAMA,
    _PRODUCT_DEMOS.name: _PRODUCT_DEMOS,
    _PRODUCT_DEMOS_BASE.name: _PRODUCT_DEMOS_BASE,
    **_PRODUCT_DEMO_DOMAINS,
    **{
        name: _CUSTOM_SHELL.get(name) or ShellAddon(name)
        for name in BUNDLED_ADDON_DIRS
        if name not in {_AO.name, _MCP_NATIVE.name}
    },
    _AO.name: _AO,
    _PR_TESTING.name: _PR_TESTING,
}

_ALIASES = {
    "prometheus": _MONITORING.name,
    "ao-eap": _AO.name,
    "portal-operator": _PORTAL.name,
    "apme-eap": _APME_EAP.name,
}

#: Aliases that keep resolving after the AMCE rebrand but warn users to switch
#: (ADR-059). Removed once no state or script references the old id.
_DEPRECATED_ALIASES = {
    "apme-eap": _APME_EAP.name,
}


def deprecation_notice(name: str | None) -> str | None:
    """Return a warning when ``name`` is a deprecated addon id, else None."""
    canonical = _DEPRECATED_ALIASES.get(name or "")
    if canonical is None:
        return None
    return (
        f"The addon id {name!r} was renamed to {canonical!r} after the AMCE "
        "rebrand; it keeps working for now, but please switch."
    )


def canonical_name(name: str | None) -> str | None:
    """Resolve an addon id or alias to its canonical registry name."""
    return _ALIASES.get(name, name) if name else None


AddonAction = Literal["enable", "disable", "status"]

# These add-ons still require the v1 CLI.
_LEGACY_CLI = ("setup-pah",)
# These directories have deploy.sh, but the v1 CLI does not accept their names.
_OTHER_ROUTES = {
    "registry": (
        "Standalone Bash script",
        "bash ./addons/registry/deploy.sh",
        "bash ./addons/registry/deploy.sh --delete",
    ),
    "olm": (
        "Part of deploy",
        "aap-demo deploy",
        "The Python deployment manages OLM with the cluster.",
    ),
    "subscription-attach": (
        "Part of deploy",
        "aap-demo deploy --auto-attach-subscription",
        "Manage the attached subscription in AAP Settings.",
    ),
}


#: How to run the bash command next to this one, for addons not ported yet.
OLDER_COMMAND_GUIDE = (
    "https://github.com/RedHatOfficial/aap-demo/blob/main/docs/guides/older-command.md"
)


def names() -> list:
    """Addons ``enable`` prints when no name is given."""
    return sorted(name for name, addon in _REGISTRY.items() if addon.public)


def needs_cluster(name: Optional[str]) -> bool:
    """True when enable/disable has to talk to the cluster before it starts."""
    canonical = _ALIASES.get(name, name) if name else None
    addon = _REGISTRY.get(canonical) if canonical else None
    return bool(addon and addon.needs_cluster)


def catalog_names() -> List[str]:
    """Include individually callable domains, cleanup actions and older installers."""
    return sorted((*_REGISTRY, *_LEGACY_CLI, *_OTHER_ROUTES))


def addon_info(name: str) -> Dict[str, str]:
    """Describe the actual installer and the commands a user can run."""
    name = _ALIASES.get(name, name)
    status = "aap-demo status"
    if name in _REGISTRY:
        addon = _REGISTRY[name]
        installer = "Python" if addon.kind == "native" else "Bundled Bash"
        enable = f"aap-demo enable {name}"
        disable = f"aap-demo disable {name}"
        if name == "ollama":
            installer, enable = (
                "Host Ollama",
                "Start Ollama on the host, then run aap-demo enable ao.",
            )
        if hasattr(addon, "status"):
            status += f" {name}"
    elif name in _LEGACY_CLI:
        installer, enable = "Legacy CLI", f"aap-demo-v1 enable {name}"
        disable = (
            "PAH remotes are managed in Automation Hub."
            if name == "setup-pah"
            else f"aap-demo-v1 disable {name}"
        )
        status = "aap-demo-v1 status"
    elif name in _OTHER_ROUTES:
        installer, enable, disable = _OTHER_ROUTES[name]
    else:
        raise AddonError(
            f"Unknown addon {name!r}", hint="Run aap-demo addon list to see the available names."
        )
    info = {
        "name": name,
        "installer": installer,
        "enable": enable,
        "disable": disable,
        "status": status,
    }
    aliases = [alias for alias, target in _ALIASES.items() if target == name]
    if aliases:
        info["aliases"] = ", ".join(aliases)
    if name == _PR_TESTING.name:
        info["note"] = "Developer only. Requires Helm and a running AO installation."
    elif name == _APME_EAP.name:
        info["note"] = "On Windows, run enable inside WSL2 with access to the cluster."
    elif installer == "Bundled Bash":
        info["note"] = (
            "macOS/Linux only until ported (#441). Requires Bash and the installer's tools."
        )
    elif installer == "Legacy CLI":
        info["note"] = f"Set up the legacy launcher: {OLDER_COMMAND_GUIDE}"
    elif name == "registry":
        info["note"] = "Run from the repository root in Bash on macOS or Linux."
    return info


@overload
def get(name: Literal["fleet"], *, action: AddonAction = "enable") -> FleetAddon: ...


@overload
def get(name: str, *, action: AddonAction = "enable") -> Addon: ...


def get(name: str, *, action: AddonAction = "enable") -> Addon:
    name = _ALIASES.get(name, name)
    addon = _REGISTRY.get(name)
    if addon is not None:
        if action == "status" and not hasattr(addon, "status"):
            raise AddonError(
                f"{addon.name} uses the general status report.", hint="Run aap-demo status."
            )
        return addon
    info = addon_info(name)
    hint = info[action]
    if name == "registry" and action != "status":
        hint += "\n" + info["note"]
    if name in _LEGACY_CLI:
        hint += "\n" + info["note"]
    raise AddonError(f"{name} uses a different command for {action}.", hint=hint)


def registry() -> Dict[str, Addon]:
    """Every addon by name, public or not."""
    return dict(_REGISTRY)
