"""Exercise discovery and error guidance through the CLI without a cluster."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from aap_demo.addons import registry
from aap_demo.cli.main import main

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def catalog_cli(clean_env, tmp_path, capsys, monkeypatch, fake_runner):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("AAP_DEMO_DIR", str(tmp_path / "isolated state"))
    monkeypatch.setenv("AAP_DEMO_SKIP_MIGRATION", "1")

    def invoke(*args):
        rc = main(list(args), runner=fake_runner)
        assert fake_runner.calls == []
        return rc, capsys.readouterr()

    return invoke


def test_catalog_matches_registry_and_checkout_installers(catalog_cli):
    rc, result = catalog_cli("addon", "list", "--output", "json")
    assert rc == 0, result.err
    entries = json.loads(result.out)
    rows = {row["name"]: row for row in entries}
    assert len(rows) == len(entries)
    aliases = {
        alias for row in rows.values() for alias in row.get("aliases", "").split(", ") if alias
    }
    scripts = {p.parent.name for p in (ROOT / "addons").glob("*/deploy.sh")}
    assert scripts <= rows.keys() | aliases
    for name, addon in registry().items():
        installer = "Python" if addon.kind == "native" else "Bundled Bash"
        assert rows[name]["installer"] == ("Host Ollama" if name == "ollama" else installer)
        assert rows[name]["disable"] == f"aap-demo disable {name}"

    assert rows["portal"]["installer"] == "Python"
    product_demos = [row for name, row in rows.items() if name.startswith("product-demo")]
    assert len(product_demos) == 8
    for row in product_demos:
        assert row["installer"] == "Python"
        assert "note" not in row
    # ADR-060: eda-playground is native Python; the Bundled Bash caveat is gone.
    assert rows["eda-playground"]["installer"] == "Python"
    assert "note" not in rows["eda-playground"]
    assert rows["portal"]["disable"] == "aap-demo disable portal"
    assert rows["registry"]["disable"] == "bash ./addons/registry/deploy.sh --delete"
    assert rows["amce"]["status"] == "aap-demo status amce"
    assert rows["amce"]["note"] == "Requires macOS or Linux."
    for alias, canonical in (("ao-eap", "ao"), ("prometheus", "monitoring"), ("apme-eap", "amce")):
        rc, result = catalog_cli("addon", "info", alias, "--output", "yaml")
        assert rc == 0, result.err
        assert yaml.safe_load(result.out) == rows[canonical]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["addon"], "aap-demo enable ao"),
        (["addon", "list"], "eda-playground"),
        (["addon", "info", "portal"], "aap-demo disable portal"),
    ],
)
def test_catalog_text(catalog_cli, args, expected):
    rc, result = catalog_cli(*args, "--output", "basic")
    assert rc == 0, result.err
    assert expected in result.out


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["status", "ao"], "Run aap-demo status."),
        (["disable", "setup-pah"], "Automation Hub"),
        (["enable", "olm"], "aap-demo deploy"),
        (["enable", "subscription-attach"], "aap-demo deploy --auto-attach-subscription"),
        (["enable", "poratl"], "aap-demo addon list"),
        (["addon", "info", "poratl"], "aap-demo addon list"),
        (["wire"], "aap-demo-v1 wire"),
        (["storage", "160", "100"], "aap-demo-v1 storage"),
        (["keycloak", "configure", "--target", "all"], "aap-demo-v1 keycloak configure"),
    ],
)
def test_wrong_command_reports_action_before_cluster_setup(catalog_cli, args, expected):
    rc, result = catalog_cli(*args)
    assert rc != 0
    assert expected in result.err
    if "poratl" in args:
        assert "aap-demo-v1" not in result.err
