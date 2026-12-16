"""Native aggregate installer for Ansible Product Demos."""

from __future__ import annotations

import argparse
from dataclasses import replace

from aap_demo.addons.ao import llm
from aap_demo.addons.base import AddonKind
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.addons.product_demos_base import BASE_NAME, ensure_base
from aap_demo.addons.product_demos_domains import APD_ORGANIZATION, DOMAINS, install_domain
from aap_demo.addons.product_demos_fleet import NoFleetHostError, discover_fleet_host
from aap_demo.addons.product_demos_wiring import wire_credentials
from aap_demo.core import prompts
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError
from aap_demo.core.output import is_structured, render

DEFAULT_DOMAINS = ("linux", "windows", "network", "cloud", "openshift")


def _enable_ao(ctx: AppContext, fleet_host: str) -> None:
    from aap_demo.addons import get

    if not llm.configured_provider(ctx):
        ctx = replace(ctx, env={**ctx.env, "AO_LLM_PROVIDER": "none"})
    get("ao").enable(ctx, argparse.Namespace(addon="ao", addon_args=[], fleet_host=fleet_host))


class ProductDemosAddon:
    name = "product-demos"
    kind: AddonKind = "native"
    public = True
    needs_cluster = True

    def enable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        selected = ctx.env.get("PRODUCT_DEMOS_DOMAINS", "").split() or DEFAULT_DOMAINS
        if any(category not in DOMAINS for category in selected):
            raise AddonError(
                "Unknown domain in PRODUCT_DEMOS_DOMAINS",
                hint="Choose from " + ", ".join(DOMAINS) + ".",
            )

        try:
            fleet_host = discover_fleet_host(ctx)
        except NoFleetHostError:
            fleet_host = ""
            ctx.console.warn(
                "No ready Fleet host found. To run end-to-end workflows using Fleet, "
                "first run aap-demo enable fleet, then enable product-demos again."
            )
            if not ctx.assume_yes and not ctx.quiet and prompts.can_ask(ctx.env):
                if not prompts.confirm("Continue installing Product Demos without Fleet? [y/N] "):
                    ctx.console.out("Product Demos installation cancelled.")
                    return 0

        client = ensure_base(ctx)
        failed = []
        for category in selected:
            try:
                install_domain(ctx, client, DOMAINS[category])
            except AddonError:
                failed.append(category)

        enabled = enabled_names(ctx)
        was_enabled = self.name in enabled
        for name in (self.name, BASE_NAME):
            if name not in enabled:
                enabled.append(name)
        set_enabled_names(ctx, enabled, save=True)
        wire_credentials(ctx, client)
        if failed:
            raise AddonError(
                f"{self.name} installed with failed demo domains ({', '.join(failed)})",
                hint=f"Run aap-demo enable {self.name} again to retry them.",
            )

        if fleet_host:
            try:
                _enable_ao(ctx, fleet_host)
            except Exception:
                if not was_enabled:
                    set_enabled_names(
                        ctx, [name for name in enabled_names(ctx) if name != self.name], save=True
                    )
                raise
        if not is_structured(ctx.output):
            ctx.console.note(
                f"Log into AAP at https://{client.route} and open '{APD_ORGANIZATION}'."
            )
        self._say(ctx, "Product demos installed", enabled=True)
        return 0

    def disable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        set_enabled_names(
            ctx, [name for name in enabled_names(ctx) if name != self.name], save=True
        )
        if not is_structured(ctx.output):
            templates = [domain.template_name for domain in DOMAINS.values()]
            ctx.console.note(
                "To remove the installers, open Templates in AAP's Default organization and "
                f"delete {', '.join(templates)}. Also delete the legacy APD | Install Domain Demo "
                "template if present."
            )
            prefixes = ", ".join(f"{domain.template_prefix} |" for domain in DOMAINS.values())
            ctx.console.note(
                f"Open '{APD_ORGANIZATION}' to delete demo content templates starting with "
                f"{prefixes}."
            )
        self._say(ctx, f"{self.name} disabled", enabled=False)
        return 0

    def _say(self, ctx: AppContext, message: str, *, enabled: bool) -> None:
        if is_structured(ctx.output):
            render(
                ctx.console,
                {"message": message, "addon": self.name, "enabled": enabled},
                output=ctx.output,
            )
            return
        ctx.console.out(message)
