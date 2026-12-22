"""Aggregate Product Demos setup, partial results, and Fleet integration."""

from __future__ import annotations

import argparse
import json
import traceback
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
import yaml

from aap_demo.addons import ao, mcp_server, product_demos
from aap_demo.addons.ao import AoAddon, llm
from aap_demo.addons.ao.api import Response
from aap_demo.addons.base import Addon
from aap_demo.addons.product_demos import ProductDemosAddon
from aap_demo.addons.product_demos_fleet import NoFleetHostError
from aap_demo.core.errors import AddonError, UsageError

AGGREGATE = "product-demos"
BASE = "product-demos-base"
DEFAULT_DOMAINS = ["linux", "windows", "network", "cloud", "openshift"]


@pytest.fixture
def lifecycle(monkeypatch, app_ctx):
    calls = Mock()
    calls.discover_fleet_host.side_effect = NoFleetHostError("no Fleet host")
    calls.ensure_base.return_value = SimpleNamespace(route="aap.example.test")
    for name in ("discover_fleet_host", "ensure_base", "install_domain", "wire_credentials"):
        monkeypatch.setattr(product_demos, name, getattr(calls, name))
    monkeypatch.setattr(AoAddon, "enable", calls.enable_ao)
    monkeypatch.setattr(product_demos.prompts, "can_ask", lambda env: False)
    monkeypatch.setattr(product_demos.prompts, "confirm", calls.confirm)
    return calls


@pytest.mark.parametrize(
    ("selection", "expected"),
    [
        (None, DEFAULT_DOMAINS),
        ("", DEFAULT_DOMAINS),
        (" \n\t ", DEFAULT_DOMAINS),
        (" satellite\tcloud\nlinux ", ["satellite", "cloud", "linux"]),
    ],
)
def test_enable_installs_selected_domains_in_order(app_ctx, lifecycle, selection, expected):
    if selection is not None:
        app_ctx.env["PRODUCT_DEMOS_DOMAINS"] = selection
    addon = ProductDemosAddon()

    assert isinstance(addon, Addon)
    assert (addon.name, addon.kind, addon.public, addon.needs_cluster) == (
        AGGREGATE,
        "native",
        True,
        True,
    )
    assert addon.enable(app_ctx, argparse.Namespace()) == 0
    client = lifecycle.ensure_base.return_value
    assert lifecycle.mock_calls == [
        call.discover_fleet_host(app_ctx),
        call.ensure_base(app_ctx),
        *[call.install_domain(app_ctx, client, product_demos.DOMAINS[name]) for name in expected],
        call.wire_credentials(app_ctx, client),
    ]
    assert app_ctx.config.get("addons.enabled") == [AGGREGATE, BASE]


def test_unknown_domain_fails_before_touching_cluster(app_ctx, lifecycle):
    app_ctx.env["PRODUCT_DEMOS_DOMAINS"] = "linux unexpected-value"

    with pytest.raises(AddonError, match="PRODUCT_DEMOS_DOMAINS") as error:
        ProductDemosAddon().enable(app_ctx, argparse.Namespace())

    assert "unexpected-value" not in str(error.value)
    assert "satellite" in error.value.hint
    assert lifecycle.mock_calls == []
    assert not app_ctx.config.get("addons.enabled")


def test_base_failure_does_not_record_state_or_wire(app_ctx, lifecycle):
    lifecycle.ensure_base.side_effect = AddonError("base install failed")

    with pytest.raises(AddonError, match="base install failed"):
        ProductDemosAddon().enable(app_ctx, argparse.Namespace())

    lifecycle.install_domain.assert_not_called()
    lifecycle.wire_credentials.assert_not_called()
    assert not app_ctx.config.get("addons.enabled")


def test_partial_install_records_state_wires_and_reports_failed_domains(app_ctx, lifecycle):
    lifecycle.discover_fleet_host.side_effect = None
    lifecycle.discover_fleet_host.return_value = "fleet-ubi9"

    def install(ctx, client, domain):
        if domain.category in {"windows", "cloud"}:
            raise AddonError("sensitive error detail")

    def wire(ctx, client):
        assert ctx.config.get("addons.enabled") == [AGGREGATE, BASE]

    lifecycle.install_domain.side_effect = install
    lifecycle.wire_credentials.side_effect = wire

    with pytest.raises(AddonError, match="windows, cloud") as error:
        ProductDemosAddon().enable(app_ctx, argparse.Namespace())

    assert [
        args[2].category for args, _ in lifecycle.install_domain.call_args_list
    ] == DEFAULT_DOMAINS
    lifecycle.ensure_base.assert_called_once_with(app_ctx)
    lifecycle.wire_credentials.assert_called_once_with(app_ctx, lifecycle.ensure_base.return_value)
    lifecycle.enable_ao.assert_not_called()
    assert app_ctx.config.get("addons.enabled") == [AGGREGATE, BASE]
    assert "sensitive error detail" not in str(error.value)
    assert "aap-demo enable product-demos" in error.value.hint


@pytest.mark.parametrize(
    ("interactive", "confirmed"), [(False, False), (True, True), (True, False)]
)
def test_missing_fleet_warns_and_prompts_only_when_interactive(
    app_ctx, lifecycle, monkeypatch, interactive, confirmed
):
    app_ctx.env["AAP_DEMO_FLEET_HOST"] = "stale"
    monkeypatch.setattr(product_demos.prompts, "can_ask", lambda env: interactive)
    lifecycle.confirm.return_value = confirmed

    assert ProductDemosAddon().enable(app_ctx, argparse.Namespace()) == 0

    assert "aap-demo enable fleet" in app_ctx.console.stderr
    if interactive:
        lifecycle.confirm.assert_called_once()
    else:
        lifecycle.confirm.assert_not_called()
    if interactive and not confirmed:
        lifecycle.ensure_base.assert_not_called()
        assert not app_ctx.config.get("addons.enabled")
        assert "cancelled" in app_ctx.console.stdout
    else:
        lifecycle.ensure_base.assert_called_once()
    lifecycle.enable_ao.assert_not_called()
    assert app_ctx.env == {"AAP_DEMO_FLEET_HOST": "stale"}


@pytest.mark.parametrize("provider", ["", "external"])
@pytest.mark.parametrize("force", [False, True])
def test_fleet_host_enables_ao_without_changing_caller_environment(
    app_ctx, lifecycle, provider, force
):
    app_ctx.force = force
    lifecycle.discover_fleet_host.side_effect = None
    lifecycle.discover_fleet_host.return_value = "fleet-ubi9"
    if provider:
        app_ctx.config.set("addons.options", {"ao": {"llm_provider": provider}})

    assert ProductDemosAddon().enable(app_ctx, argparse.Namespace()) == 0

    lifecycle.enable_ao.assert_called_once()
    ao_ctx, args = lifecycle.enable_ao.call_args.args
    assert args.fleet_host == "fleet-ubi9"
    assert not ao_ctx.force
    assert app_ctx.force is force
    assert llm.configured_provider(ao_ctx) == (provider or "none")
    assert app_ctx.env == {}
    assert app_ctx.config.get("addons.enabled") == [AGGREGATE, BASE]


@pytest.mark.parametrize("already_enabled", [True, False])
@pytest.mark.parametrize("error_class", [AddonError, UsageError])
def test_ao_failure_only_removes_new_aggregate_state(
    app_ctx, lifecycle, already_enabled, error_class
):
    app_ctx.config.set("addons.options", {"ao": {"llm_provider": "ollama"}})
    initial = ["fleet", AGGREGATE] if already_enabled else ["fleet"]
    app_ctx.config.set("addons.enabled", initial)
    lifecycle.discover_fleet_host.side_effect = None
    lifecycle.discover_fleet_host.return_value = "fleet-ubi9"
    failure = error_class("private message", hint="private hint")

    def fail(ctx, args):
        recorded = ctx.config.get("addons.enabled")
        assert AGGREGATE in recorded
        ctx.config.set("addons.enabled", [*recorded, "mcp-server"])
        raise failure

    lifecycle.enable_ao.side_effect = fail

    with pytest.raises(error_class) as error:
        ProductDemosAddon().enable(app_ctx, argparse.Namespace())

    assert "private" not in str(error.value) + (error.value.hint or "")
    hint = error.value.hint or ""
    assert "OLLAMA_MODEL" in hint
    assert "aap-demo enable ao" in hint
    assert "aap-demo enable product-demos" in hint
    assert ("LLM provider settings" in hint) == (error_class is UsageError)
    assert ("kubectl get" in hint) == (error_class is AddonError)
    assert error.value.__context__ is None
    assert app_ctx.config.get("addons.enabled") == [*initial, BASE, "mcp-server"]


def test_disable_removes_only_local_aggregate_state(app_ctx):
    app_ctx.config.set("addons.enabled", [AGGREGATE, BASE, "ao", "product-demo-satellite"])

    assert ProductDemosAddon().disable(app_ctx, argparse.Namespace()) == 0

    assert app_ctx.config.get("addons.enabled") == [BASE, "ao", "product-demo-satellite"]
    assert not app_ctx.runner.calls
    assert "APD | Install Satellite Demos" in app_ctx.console.stdout
    assert "APD | Install Domain Demo" in app_ctx.console.stdout
    assert "SATELLITE |" in app_ctx.console.stdout
    assert "product-demos disabled" in app_ctx.console.stdout


@pytest.fixture
def nested_ao(app_ctx, monkeypatch):
    monkeypatch.setattr(product_demos, "discover_fleet_host", lambda ctx: "fleet-ubi9")
    monkeypatch.setattr(product_demos, "ensure_base", lambda ctx: SimpleNamespace(route="aap.test"))
    monkeypatch.setattr(product_demos, "install_domain", Mock())
    monkeypatch.setattr(product_demos, "wire_credentials", Mock())
    monkeypatch.setattr(ao.deps.mcp, "installed", lambda ctx: False)
    monkeypatch.setattr(ao.deps.pull_secret, "discover", lambda ctx: None)
    monkeypatch.setattr(ao.postgres, "cnpg_cluster", lambda ctx: "")
    monkeypatch.setattr(ao.instance, "ingress_host", lambda ctx, ns: "ao.test")
    monkeypatch.setattr(ao.instance, "already_running", lambda ctx, **kwargs: (1, 1))
    monkeypatch.setattr(AoAddon, "_adopt", Mock())
    monkeypatch.setattr(ao.instance, "configure_local_access", Mock())
    monkeypatch.setattr(ao.instance, "allow_aap_ingress", Mock())
    monkeypatch.setattr(ao.admin, "saved", lambda ctx: "synthetic-ao-password")
    monkeypatch.setattr(ao.wiring, "wire", Mock(return_value=None))
    monkeypatch.setattr(
        mcp_server.shutil, "which", lambda name: "/bin/claude" if name == "claude" else None
    )
    monkeypatch.setattr(mcp_server, "_apply_ingress_ca", Mock())
    runner = app_ctx.runner
    runner.ok("kubectl cluster-info").ok("kubectl get route aap", "aap.apps.example.test")
    runner.ok("kubectl get ingresses.config/cluster").ok("kubectl apply")
    runner.ok("kubectl get deployment aap-mcp-server").ok("kubectl rollout status")
    runner.ok("kubectl get route automation-orchestrator", "ao.example.test")
    runner.ok("kubectl get secret aap-admin-password", "cHc=")
    runner.fail("curl")


@pytest.mark.parametrize("output", ["basic", "json", "yaml"])
def test_nested_ao_mcp_skips_claude_and_emits_only_aggregate(app_ctx, nested_ao, output, capsys):
    app_ctx.output = output
    app_ctx.console.structured = output != "basic"
    assert ProductDemosAddon().enable(app_ctx, argparse.Namespace()) == 0
    assert app_ctx.config.get("addons.enabled") == [AGGREGATE, BASE, "mcp-server", "ao"]
    captured = capsys.readouterr()
    assert not captured.out and not captured.err
    assert "synthetic-ao-password" not in app_ctx.console.stdout + app_ctx.console.stderr
    assert all(call.argv[0] == "kubectl" for call in app_ctx.runner.calls)
    assert not app_ctx.runner.called("kubectl get secret aap-admin-password")
    if output != "basic":
        (document,) = app_ctx.console.stdout_lines
        result = json.loads(document) if output == "json" else yaml.safe_load(document)
        assert result == {"message": "Product demos installed", "addon": AGGREGATE, "enabled": True}


def test_nested_ao_credential_api_failure_is_redacted(app_ctx, nested_ao):
    client = Mock()
    client.default_project.return_value = "1"
    client.get.side_effect = [
        Response(200, {"results": [{"name": "token", "id": 2}]}),
        Response(200, {"results": []}),
    ]
    client.call.return_value = Response(400, {"detail": "synthetic-credential-body"})

    def wire(ctx, namespace, **kwargs):
        if "sleep" in kwargs:
            ao.wiring.ensure_credential(client, "demo", "token", {})

    ao.wiring.wire.side_effect = wire

    with pytest.raises(AddonError, match="Automation Orchestrator") as error:
        ProductDemosAddon().enable(app_ctx, argparse.Namespace())

    client.call.assert_called_once()
    output = app_ctx.console.stdout + app_ctx.console.stderr + (error.value.hint or "")
    output += "".join(
        traceback.format_exception(type(error.value), error.value, error.value.__traceback__)
    )
    assert "synthetic-" not in output
    assert error.value.__context__ is None
    assert app_ctx.config.get("addons.enabled") == [BASE, "mcp-server"]
