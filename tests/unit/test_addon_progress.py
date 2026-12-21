"""Timed enable steps belong to the top-level CLI, including aliases and dependencies."""

import argparse
from unittest.mock import Mock

import pytest

from aap_demo.addons import get, product_demos, registry
from aap_demo.addons.product_demos_fleet import NoFleetHostError
from aap_demo.cli import addons
from aap_demo.core.errors import AddonError


@pytest.mark.parametrize("name", [*registry(), "prometheus", "portal-operator", "ao-eap"])
def test_dispatch_preserves_nested_progress(app_ctx, monkeypatch, name):
    console = app_ctx.console

    def install(self, ctx, args):
        ctx.console.addon_step("Apply resources")
        ctx.console.success("An intermediate operation completed")
        ctx.console.addon_step("Wait for the deployment")
        assert ctx.console.task_states() == [
            ("Apply resources", "done"),
            ("Wait for the deployment", "active"),
        ]
        assert all(task.timed for task in ctx.console._tasks)
        return 0

    monkeypatch.setattr(type(get(name)), "enable", install)
    assert addons.enable(app_ctx, argparse.Namespace(addon=name)) == 0
    assert not console.task_states()
    assert "Wait for the deployment" in console.stdout


@pytest.mark.parametrize("mode", ["quiet", "json", "yaml"])
def test_machine_output_has_no_stage_messages(app_ctx, monkeypatch, mode):
    app_ctx.console.quiet = mode == "quiet"
    app_ctx.output = "basic" if mode == "quiet" else mode

    def install(self, ctx, args):
        ctx.console.addon_step("Do not print this")
        assert not ctx.console.task_states()
        return 0

    monkeypatch.setattr(type(get("fleet")), "enable", install)
    assert addons.enable(app_ctx, argparse.Namespace(addon="fleet")) == 0
    assert not app_ctx.console.stdout


@pytest.mark.parametrize("exception", [False, True])
def test_error_marks_the_active_stage_failed(app_ctx, monkeypatch, exception):
    console = app_ctx.console
    finish = console.finish_checklist
    states = []

    def capture():
        states.extend(console.task_states())
        finish()

    def install(self, ctx, args):
        ctx.console.addon_step("Import images")
        if exception:
            raise AddonError("failed")
        return 1

    monkeypatch.setattr(console, "finish_checklist", capture)
    monkeypatch.setattr(type(get("local-cache")), "enable", install)
    args = argparse.Namespace(addon="local-cache")
    if exception:
        with pytest.raises(AddonError):
            addons.enable(app_ctx, args)
    else:
        assert addons.enable(app_ctx, args) == 1
    assert states == [("Import images", "failed")]
    assert not console.task_states()


def test_no_checklist_when_user_declines_product_demos(app_ctx, monkeypatch):
    monkeypatch.setattr(
        product_demos, "discover_fleet_host", Mock(side_effect=NoFleetHostError("missing"))
    )
    monkeypatch.setattr(product_demos.prompts, "can_ask", lambda _: True)
    monkeypatch.setattr(product_demos.prompts, "confirm", lambda _: False)
    app_ctx.assume_yes = False
    assert addons.enable(app_ctx, argparse.Namespace(addon="product-demos")) == 0
    assert "cancelled" in app_ctx.console.stdout
    assert not app_ctx.console.task_states()


def test_fleet_tracks_only_requested_work(app_ctx, monkeypatch):
    from aap_demo.addons import fleet

    monkeypatch.setattr(fleet, "discover_image", Mock())
    monkeypatch.setattr(fleet.sshkey, "load_or_create", lambda _: ("private", "public"))
    monkeypatch.setattr(fleet.runner, "provision", Mock())
    monkeypatch.setattr(fleet.runner, "import_nodes", Mock())
    monkeypatch.setattr(fleet, "_commit_fleet", Mock())
    monkeypatch.setattr(fleet, "set_enabled", Mock())
    assert addons.enable(app_ctx, argparse.Namespace(addon="fleet", no_import=True)) == 0
    assert "Provision Fleet nodes" in app_ctx.console.stdout
    assert "Import Fleet nodes" not in app_ctx.console.stdout
