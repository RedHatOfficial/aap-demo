"""Native aggregate installer for Ansible Product Demos."""

from __future__ import annotations

import argparse
from dataclasses import replace

from aap_demo.addons.ao import llm
from aap_demo.addons.base import AddonKind
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.addons.product_demos_base import BASE_NAME, completion, ensure_base
from aap_demo.addons.product_demos_domains import APD_ORGANIZATION, DOMAINS, install_domain
from aap_demo.addons.product_demos_fleet import NoFleetHostError, discover_fleet_host
from aap_demo.addons.product_demos_wiring import wire_credentials
from aap_demo.core import prompts
from aap_demo.core.console import Console
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError, UsageError
from aap_demo.core.output import is_structured

DEFAULT_DOMAINS = ("linux", "windows", "network", "cloud", "openshift")


def _enable_ao(ctx: AppContext, fleet_host: str) -> None:
    from aap_demo.addons import get

    # Standalone AO shows the admin password and MCP renders its own completion.
    env = dict(ctx.env)
    args = argparse.Namespace(
        addon="ao", addon_args=[], fleet_host=fleet_host, configure_claude=False
    )
    provider = ""
    try:
        provider = llm.configured_provider(ctx)
        if not provider:
            env["AO_LLM_PROVIDER"] = "none"
        child = replace(ctx, console=Console(quiet=True), output="basic", env=env, force=False)
        get("ao").enable(child, args)
        return
    except Exception as exc:
        # AO credential errors can contain the API response in their message or hint.
        error = UsageError if isinstance(exc, UsageError) else AddonError
    hint = (
        "Check the AO configuration and LLM provider settings."
        if error is UsageError
        else "Check AO with kubectl get automationorchestrator,pods -n automation-orchestrator."
    )
    hint += " Run aap-demo enable ao for details, then retry aap-demo enable product-demos."
    if provider == "ollama":
        hint += " If Ollama has several models, set OLLAMA_MODEL=<model> before retrying."
    raise error(
        "Automation Orchestrator setup failed after installing Product Demos.",
        hint=hint,
    )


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
            if (
                not is_structured(ctx.output)
                and not ctx.assume_yes
                and not ctx.quiet
                and prompts.can_ask(ctx.env)
            ):
                if not prompts.confirm("Continue installing Product Demos without Fleet? [y/N] "):
                    ctx.console.out("Product Demos installation cancelled.")
                    return 0

        client = ensure_base(ctx)
        failed = []
        for category in selected:
            try:
                install_domain(ctx, client, DOMAINS[category])
            except AddonError:
                if ctx.console.task_states():
                    ctx.console.fail_step(f"Installation failed for {category} demos")
                failed.append(category)

        enabled = enabled_names(ctx)
        was_enabled = self.name in enabled
        for name in (self.name, BASE_NAME):
            if name not in enabled:
                enabled.append(name)
        set_enabled_names(ctx, enabled, save=True)
        ctx.console.addon_step("Connect Product Demos credentials")
        wire_credentials(ctx, client)
        if failed:
            if ctx.console.task_states():
                ctx.console.checkpoint("Product Demos credentials connected")
            raise AddonError(
                f"{self.name} installed with failed demo domains ({', '.join(failed)})",
                hint=f"Run aap-demo enable {self.name} again to retry them.",
            )

        if fleet_host:
            try:
                ctx.console.addon_step("Configure Automation Orchestrator")
                _enable_ao(ctx, fleet_host)
            except (AddonError, UsageError):
                if not was_enabled:
                    set_enabled_names(
                        ctx, [name for name in enabled_names(ctx) if name != self.name], save=True
                    )
                raise
        if not is_structured(ctx.output):
            ctx.console.note(
                f"Log into AAP at https://{client.route} and open '{APD_ORGANIZATION}'."
            )
        completion(ctx, self.name, "Product demos installed", enabled=True)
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
        completion(ctx, self.name, f"{self.name} disabled", enabled=False)
        return 0
