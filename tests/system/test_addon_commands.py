"""Exercise the installed CLI and a real bundled-script process on each supported OS."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest

from aap_demo.addons import shell
from aap_demo.core.errors import AddonError
from aap_demo.exec.runner import SubprocessRunner

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def cli_env(clean_env, tmp_path):
    return {
        **{
            key: clean_env[key]
            for key in (
                "PATH",
                "PATHEXT",
                "PROGRAMFILES",
                "LOCALAPPDATA",
                "SYSTEMROOT",
                "COMSPEC",
                "TEMP",
                "TMP",
                "TMPDIR",
                "PYTHONPATH",
                "LANG",
            )
            if key in clean_env
        },
        "PYTHONIOENCODING": "utf-8",
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "AAP_DEMO_DIR": str(tmp_path / "isolated state"),
        "AAP_DEMO_SKIP_MIGRATION": "1",
        "QUIET": "true",
    }


def cli(env, *args):
    return subprocess.run(
        [sys.executable, "-m", "aap_demo", *args],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def test_catalog_matches_checkout_installers(cli_env):
    result = cli(cli_env, "addon", "list", "--output", "json")
    assert result.returncode == 0, result.stderr
    rows = {row["name"]: row for row in json.loads(result.stdout)}
    scripts = {p.parent.name for p in (ROOT / "addons").glob("*/deploy.sh")}
    aliases = {
        alias for row in rows.values() for alias in row.get("aliases", "").split(", ") if alias
    }
    assert scripts <= rows.keys() | aliases
    assert rows["ao"]["installer"] == "Python"
    assert rows["eda-playground"]["installer"] == "Bundled Bash"
    assert rows["portal"]["installer"] == "Legacy CLI"
    assert rows["registry"]["disable"] == "bash ./addons/registry/deploy.sh --delete"
    assert rows["apme-eap"]["status"] == "aap-demo status apme-eap"
    assert "WSL2" in rows["apme-eap"]["note"]
    for alias, canonical in (("ao-eap", "ao"), ("prometheus", "monitoring")):
        result = cli(cli_env, "addon", "info", alias, "--output", "json")
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == rows[canonical]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["enable", "portal"], "aap-demo-v1 enable portal"),
        (["disable", "portal"], "aap-demo-v1 disable portal"),
        (["status", "portal"], "aap-demo-v1 status"),
        (["status", "ao"], "Run aap-demo status."),
        (["disable", "setup-pah"], "Automation Hub"),
        (["enable", "olm"], "aap-demo deploy"),
        (["enable", "subscription-attach"], "aap-demo deploy --auto-attach-subscription"),
        (["enable", "poratl"], "aap-demo addon list"),
        (["wire"], "aap-demo-v1 wire"),
        (["keycloak", "configure", "--target", "all"], "aap-demo-v1 keycloak configure"),
        (["disable", "fleet", "--purge-data"], "aap-demo disable ao"),
    ],
)
def test_wrong_command_reports_action_before_cluster_setup(cli_env, args, expected):
    result = cli(cli_env, *args)
    assert result.returncode != 0
    assert expected in result.stderr
    if "poratl" in args:
        assert "aap-demo-v1" not in result.stderr


def test_legacy_cli_points_to_python(cli_env):
    bash = shell._installer_bash(cli_env)
    for args, expected, code in (
        (["--help"], "aap-demo addon list", 0),
        (["disable", "prometheus"], "aap-demo disable monitoring", 1),
        (["disable", "registry"], "bash ./addons/registry/deploy.sh --delete", 1),
        (["disable", "setup-pah"], "Automation Hub", 2),
    ):
        result = subprocess.run(
            [bash, "./aap-demo.sh", *args],
            cwd=ROOT,
            env=cli_env,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        assert result.returncode == code, result.stderr
        assert expected in result.stdout + result.stderr


def test_bundled_installer_arguments_state_and_failure(app_ctx, cli_env, tmp_path, monkeypatch):
    root = tmp_path / "checkout with spaces" / "addons"
    deploy = root / "eda-playground" / "deploy.sh"
    deploy.parent.mkdir(parents=True)
    deploy.write_bytes(
        b"set -eu\n"
        b'case "$1" in\n'
        b'  "a single argument") test -f "$AAP_DEMO_RESULT_FILE" ;;\n'
        b'  --delete) test -z "${AAP_DEMO_RESULT_FILE:-}" ;;\n'
        b"  *) exit 19 ;;\n"
        b"esac\n"
        b'printf "%s" "$1" > "$TRACE_FILE"\n'
    )
    trace = tmp_path / "installer output.txt"
    app_ctx.env = {**cli_env, "TRACE_FILE": trace.as_posix()}
    app_ctx.runner = SubprocessRunner()
    monkeypatch.setattr(shell, "scripts_root", lambda: root)
    addon = shell.ShellAddon(
        "eda-playground",
        required_tools=("bash",),
        delete_tools=("bash",),
        dependencies=(),
        wire_after_enable=False,
    )
    with pytest.raises(AddonError, match="enable eda-playground failed"):
        addon.enable(app_ctx, argparse.Namespace(addon_args=["unexpected argument"]))
    assert not app_ctx.config.get("addons.enabled")
    assert addon.enable(app_ctx, argparse.Namespace(addon_args=["a single argument"])) == 0
    assert trace.read_text() == "a single argument"
    assert app_ctx.config.get("addons.enabled") == ["eda-playground"]
    assert addon.disable(app_ctx, argparse.Namespace()) == 0
    assert trace.read_text() == "--delete"
    assert not app_ctx.config.get("addons.enabled")
