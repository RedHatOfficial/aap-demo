"""Native V2 lifecycle contract for the AMCE (formerly APME EAP) addon."""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
import re
import sys
import tempfile
import warnings
from pathlib import Path

import pytest
import yaml
from keyring.errors import KeyringError

from aap_demo.addons import apme_eap, get, names, needs_cluster
from aap_demo.core.errors import AddonError, PrerequisiteError
from aap_demo.exec.runner import CompletedCommand

SENTINEL = "private-galaxy-test-value"


def _env(app_ctx) -> None:
    app_ctx.env = {
        "APME_EAP_OPENSHIFT_API_URL": "https://api.example.test:6443",
        "APME_EAP_CLUSTER_DOMAIN": "apps.example.test",
        "APME_EAP_AAP_HOST": "https://aap.apps.example.test",
        "APME_EAP_AAP_PASSWORD": "redacted-password",  # pragma: allowlist secret
        "APME_QUAY_USERNAME": "test-robot+reader",
        "APME_QUAY_PULL_TOKEN": "test-quay-token",  # pragma: allowlist secret
    }


def _cached_venv(app_ctx) -> None:
    root = Path(__file__).resolve().parents[2] / "addons" / "apme-eap"
    venv = app_ctx.paths.addon_dir("apme-eap") / "venv"
    bin_dir = venv / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "python").write_text("", encoding="utf-8")
    (venv / ".requirements.sha256").write_text(
        hashlib.sha256((root / "requirements.txt").read_bytes()).hexdigest() + "\n",
        encoding="utf-8",
    )
    (venv / ".collections.sha256").write_text(
        hashlib.sha256((root / "requirements.yml").read_bytes()).hexdigest() + "\n",
        encoding="utf-8",
    )


def _namespace_missing(app_ctx) -> None:
    app_ctx.runner.fail(["kubectl", "get", "namespace", "apme"], stderr="NotFound")
    app_ctx.runner.ok(["kubectl", "create", "-f", "-"], stdout="apme-uid")


def _registry_pull_secret_ready(app_ctx) -> None:
    app_ctx.runner.ok(["kubectl", "apply", "-f", "-"])
    app_ctx.runner.ok(["kubectl", "delete", "secret", "redhat-operators-pull-secret", "-n", "apme"])
    app_ctx.runner.ok(["kubectl", "create", "secret", "generic"])
    app_ctx.runner.ok(["kubectl", "get", "serviceaccount", "default", "-n", "apme"], stdout="")
    app_ctx.runner.ok(["kubectl", "patch", "serviceaccount", "default", "-n", "apme"])


def _registry_ready(app_ctx) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "namespace", "aap-demo-registry"],
        stdout=json.dumps({"metadata": {"labels": {"app": "aap-demo-registry"}}}),
    )
    app_ctx.runner.ok(["kubectl", "get", "deployment", "registry"])
    app_ctx.runner.ok(["kubectl", "wait", "--for=condition=available", "deployment/registry"])
    app_ctx.runner.ok(
        ["kubectl", "get", "route", "registry", "-n", "aap-demo-registry"],
        stdout="registry-aap-demo-registry.apps.example.test",
    )


def _playbook_call(app_ctx):
    def normalized(path: str) -> str:
        return path.replace("\\", "/").removesuffix(".exe")

    return next(
        call
        for call in app_ctx.runner.calls
        if normalized(call.argv[0]).endswith("/ansible-playbook")
    )


def _extra_vars(call) -> dict:
    merged = {}
    for index, arg in enumerate(call.argv):
        if arg == "-e" and index + 1 < len(call.argv):
            value = call.argv[index + 1]
            if value.startswith("{"):
                merged.update(json.loads(value))
    return merged


def test_effective_preloaded_image_ref_precedence(app_ctx) -> None:
    root = apme_eap._addon_root()

    app_ctx.env = {}
    assert (
        apme_eap.effective_preloaded_image_ref(app_ctx, root, {})
        == "quay.io/ansible-automation-platform-dev-preview/automation-portal:latest"
    )
    assert (
        apme_eap.effective_preloaded_image_ref(app_ctx, root, {"apme_preloaded_image_ref": "x/y:1"})
        == "x/y:1"
    )

    app_ctx.env = {"APME_PRELOADED_IMAGE_REF": "quay.io/org/repo@sha256:" + "a" * 64}
    assert (
        apme_eap.effective_preloaded_image_ref(app_ctx, root, {"apme_preloaded_image_ref": "x/y:1"})
        == "quay.io/org/repo@sha256:" + "a" * 64
    )

    # An explicit empty value selects the local build, beating user vars.
    app_ctx.env = {"APME_PRELOADED_IMAGE_REF": ""}
    assert (
        apme_eap.effective_preloaded_image_ref(app_ctx, root, {"apme_preloaded_image_ref": "x/y:1"})
        == ""
    )
    # AMCE_* wins over the legacy APME_* name.
    app_ctx.env = {"AMCE_PRELOADED_IMAGE_REF": "amce/y:2", "APME_PRELOADED_IMAGE_REF": "apme/z:3"}
    assert apme_eap.effective_preloaded_image_ref(app_ctx, root, {}) == "amce/y:2"


def test_preloaded_image_auth_vars_local_build_and_mirror(app_ctx) -> None:
    app_ctx.env = {}
    assert apme_eap._preloaded_image_auth_vars(app_ctx, "", {}) == {}

    # A mirror registry takes credentials from the caller, never from Quay env.
    app_ctx.env = {"APME_QUAY_PULL_TOKEN": "unused"}  # pragma: allowlist secret
    assert apme_eap._preloaded_image_auth_vars(app_ctx, "mirror.example.test/org/repo:1", {}) == {}


def test_preloaded_image_auth_vars_quay_credentials(app_ctx) -> None:
    _env(app_ctx)
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)

    overrides = apme_eap._preloaded_image_auth_vars(app_ctx, "quay.io/org/repo:latest", {})
    auth_path = app_ctx.paths.legacy_dir / "apme-eap-quay-auth.json"
    assert overrides["apme_preloaded_image_auth_file"] == str(auth_path)
    expected_pull_secret = "automation-portal-pull-secret"  # pragma: allowlist secret
    assert overrides["apme_preloaded_image_pull_secret"] == expected_pull_secret
    if sys.platform != "win32":
        assert auth_path.stat().st_mode & 0o777 == 0o600
    payload = json.loads(auth_path.read_text(encoding="utf-8"))
    entry = payload["auths"]["quay.io"]
    assert entry["username"] == "test-robot+reader"
    assert entry["auth"] == base64.b64encode(b"test-robot+reader:test-quay-token").decode()

    # A custom pull-secret name and robot username flow through.
    app_ctx.env = {
        **app_ctx.env,
        "AMCE_QUAY_USERNAME": "robot+custom",
        "AMCE_PRELOADED_IMAGE_PULL_SECRET": "custom-pull-secret",  # pragma: allowlist secret
    }
    overrides = apme_eap._preloaded_image_auth_vars(app_ctx, "quay.io/org/repo:latest", {})
    custom_pull_secret = "custom-pull-secret"  # pragma: allowlist secret
    assert overrides["apme_preloaded_image_pull_secret"] == custom_pull_secret


def test_preloaded_image_auth_vars_default_readonly_username(app_ctx) -> None:
    # v1 parity: without an explicit robot username, the shared read-only Quay
    # robot is the default (v1 deploy.sh: QUAY_USERNAME:-...+devtools-read).
    _env(app_ctx)
    app_ctx.env.pop("APME_QUAY_USERNAME")
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)

    apme_eap._preloaded_image_auth_vars(app_ctx, "quay.io/org/repo:latest", {})
    payload = json.loads(
        (app_ctx.paths.legacy_dir / "apme-eap-quay-auth.json").read_text(encoding="utf-8")
    )
    entry = payload["auths"]["quay.io"]
    assert entry["username"] == "ansible-automation-platform-dev-preview+devtools-read"


def test_getpass_secret_never_falls_back_to_visible_input(monkeypatch) -> None:
    # v1 parity: the token prompt is hidden (read -s). getpass can otherwise
    # fall back to reading with echo enabled; the warning-as-error guard must
    # surface that instead of capturing a visible secret.
    def warn_then_echo(prompt: str) -> str:
        warnings.warn("Cannot control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        return "visible-secret"

    monkeypatch.setattr(apme_eap.getpass, "getpass", warn_then_echo)
    with pytest.raises(getpass.GetPassWarning):
        apme_eap._getpass_secret("Quay read-only token (hidden): ")

    monkeypatch.setattr(apme_eap.getpass, "getpass", lambda prompt: "typed-token")
    assert apme_eap._getpass_secret("Quay read-only token (hidden): ") == "typed-token"


def test_load_user_vars_keeps_quoted_paths_with_spaces(app_ctx) -> None:
    # V2 reads the vars file through the YAML parser, so quoted scalars with
    # spaces survive verbatim (v1's text extraction needed special quoting).
    path = apme_eap._user_vars_path(app_ctx)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        'apme_preloaded_image_auth_file: "/path with spaces/auth.json"\n', encoding="utf-8"
    )
    assert apme_eap._load_user_vars(app_ctx) == {
        "apme_preloaded_image_auth_file": "/path with spaces/auth.json"
    }


def test_preloaded_image_auth_vars_missing_auth_file(app_ctx) -> None:
    app_ctx.env = {"AMCE_PRELOADED_IMAGE_AUTH_FILE": "/nonexistent/auth.json"}
    with pytest.raises(AddonError, match="does not exist"):
        apme_eap._preloaded_image_auth_vars(app_ctx, "quay.io/org/repo:latest", {})


def test_preloaded_image_auth_vars_saved_file_is_reused(app_ctx) -> None:
    _env(app_ctx)
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)
    saved = app_ctx.paths.legacy_dir / "saved-auth.json"
    saved.write_text("{}", encoding="utf-8")

    overrides = apme_eap._preloaded_image_auth_vars(
        app_ctx,
        "quay.io/org/repo:latest",
        {"apme_preloaded_image_auth_file": str(saved)},
    )
    assert overrides["apme_preloaded_image_auth_file"] == str(saved)
    # The saved file is reused; no new credential file is written.
    assert not (app_ctx.paths.legacy_dir / "apme-eap-quay-auth.json").exists()


def test_preloaded_image_auth_vars_stored_readonly_file_is_reused(app_ctx, monkeypatch) -> None:
    # v1 persisted the credential path across runs; V2 reuses the stored 0600
    # read-only robot file instead of prompting again (local-test finding).
    _env(app_ctx)
    app_ctx.env.pop("APME_QUAY_PULL_TOKEN")
    monkeypatch.setattr(apme_eap.prompts, "can_ask", lambda env: True)
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)
    auth_path = app_ctx.paths.legacy_dir / "apme-eap-quay-auth.json"
    stored = '{"auths": {"quay.io": {"auth": "c3RvcmVkLXJvYm90OnRva2Vu"}}}'
    auth_path.write_text(stored, encoding="utf-8")
    auth_path.chmod(0o600)

    def no_prompt(prompt: str) -> str:  # pragma: no cover - must not run
        raise AssertionError("must not prompt when a stored auth file exists")

    overrides = apme_eap._preloaded_image_auth_vars(
        app_ctx, "quay.io/org/repo:latest", {}, secret_read=no_prompt
    )
    assert overrides["apme_preloaded_image_auth_file"] == str(auth_path)
    # The stored read-only token is reused verbatim, not rewritten.
    assert auth_path.read_text(encoding="utf-8") == stored


def test_preloaded_image_auth_vars_quay_token_prompted(app_ctx, monkeypatch) -> None:
    # v1 parity: a missing token is asked for at a terminal and stored in the
    # 0600 auth file instead of failing.
    _env(app_ctx)
    app_ctx.env.pop("APME_QUAY_PULL_TOKEN")
    monkeypatch.setattr(apme_eap.prompts, "can_ask", lambda env: True)
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)

    overrides = apme_eap._preloaded_image_auth_vars(
        app_ctx,
        "quay.io/org/repo:latest",
        {},
        secret_read=lambda prompt: "prompted-token",
    )

    auth_path = app_ctx.paths.legacy_dir / "apme-eap-quay-auth.json"
    assert overrides["apme_preloaded_image_auth_file"] == str(auth_path)
    payload = json.loads(auth_path.read_text(encoding="utf-8"))
    entry = payload["auths"]["quay.io"]
    assert entry["username"] == "test-robot+reader"
    assert entry["password"] == "prompted-token"  # pragma: allowlist secret
    auth_b64 = base64.b64encode(
        b"test-robot+reader:prompted-token"
    ).decode()  # pragma: allowlist secret
    assert entry["auth"] == auth_b64  # pragma: allowlist secret


def test_preloaded_image_auth_vars_quay_prompt_unavailable(app_ctx, monkeypatch) -> None:
    # Without a terminal (and no AAP_DEMO_INTERACTIVE=1), keep the v1 error.
    _env(app_ctx)
    app_ctx.env.pop("APME_QUAY_PULL_TOKEN")
    monkeypatch.setattr(apme_eap.prompts, "can_ask", lambda env: False)
    with pytest.raises(AddonError, match="Quay pull token and username are required"):
        apme_eap._preloaded_image_auth_vars(app_ctx, "quay.io/org/repo:latest", {})


def test_preloaded_image_auth_vars_quay_prompt_without_token(app_ctx, monkeypatch) -> None:
    _env(app_ctx)
    app_ctx.env.pop("APME_QUAY_PULL_TOKEN")
    monkeypatch.setattr(apme_eap.prompts, "can_ask", lambda env: True)

    def eof_read(prompt: str) -> str:
        raise EOFError

    for reader in (lambda prompt: "   ", eof_read):
        with pytest.raises(AddonError, match="A Quay pull token is required"):
            apme_eap._preloaded_image_auth_vars(
                app_ctx, "quay.io/org/repo:latest", {}, secret_read=reader
            )


def test_architecture_check_refuses_mismatched_immutable_tag(app_ctx) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "nodes", "-o", "jsonpath={.items[0].status.nodeInfo.architecture}"],
        stdout="amd64",
    )
    mismatched = "quay.io/org/repo:apme-" + "b" * 40 + "-" + "c" * 12 + "-" + "d" * 12 + "-arm64"
    with pytest.raises(AddonError, match="published for arm64"):
        apme_eap._check_image_architecture(app_ctx, mismatched)

    matched = mismatched[: -len("arm64")] + "amd64"
    apme_eap._check_image_architecture(app_ctx, matched)

    # The multi-arch manifest and digest references never query the nodes.
    app_ctx.runner.calls.clear()
    apme_eap._check_image_architecture(
        app_ctx, "quay.io/org/repo:apme-" + "b" * 40 + "-" + "c" * 12 + "-" + "d" * 12
    )
    apme_eap._check_image_architecture(app_ctx, "quay.io/org/repo@sha256:" + "e" * 64)
    assert not app_ctx.runner.calls


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_passes_image_overrides_to_playbook(app_ctx, monkeypatch) -> None:
    _env(app_ctx)
    app_ctx.env["AMCE_PRELOADED_IMAGE_REF"] = "quay.io/org/repo@sha256:" + "a" * 64
    monkeypatch.setattr(
        "aap_demo.addons.apme_eap.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    _cached_venv(app_ctx)
    _registry_ready(app_ctx)
    _namespace_missing(app_ctx)
    _registry_pull_secret_ready(app_ctx)
    app_ctx.runner.ok(
        ["kubectl", "config", "view", "--minify", "--flatten", "--raw"],
        stdout="apiVersion: v1\nkind: Config\n",
    )
    app_ctx.runner.ok(["~ansible-playbook$"], stdout="completed\n")

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    extra = _extra_vars(_playbook_call(app_ctx))
    assert extra["apme_preloaded_image_ref"] == "quay.io/org/repo@sha256:" + "a" * 64
    default_pull_secret = "automation-portal-pull-secret"  # pragma: allowlist secret
    assert extra["apme_preloaded_image_pull_secret"] == default_pull_secret
    auth_path = Path(extra["apme_preloaded_image_auth_file"])  # pragma: allowlist secret
    assert auth_path.is_file()
    payload = json.loads(auth_path.read_text(encoding="utf-8"))
    assert "quay.io" in payload["auths"]


def _ready_for_enable(app_ctx, monkeypatch) -> None:
    """Register the commands a clean ``enable amce`` needs, playbook included."""
    _env(app_ctx)
    monkeypatch.setattr(
        "aap_demo.addons.apme_eap.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    _cached_venv(app_ctx)
    _registry_ready(app_ctx)
    _namespace_missing(app_ctx)
    _registry_pull_secret_ready(app_ctx)
    app_ctx.runner.ok(
        ["kubectl", "config", "view", "--minify", "--flatten", "--raw"],
        stdout="apiVersion: v1\nkind: Config\n",
    )
    app_ctx.runner.ok(["~ansible-playbook$"], stdout="completed\n")


def _galaxy_token_snapshot(app_ctx, monkeypatch) -> dict:
    """Read the inline extra-vars while the playbook runs, temp files still alive."""
    captured: dict = {}
    real_run = app_ctx.runner.run

    def spy(argv, **kwargs):
        for index, arg in enumerate(argv):
            if arg == "-e" and index + 1 < len(argv) and argv[index + 1].startswith("{"):
                token_file = json.loads(argv[index + 1]).get("apme_pah_galaxy_token_file")
                if token_file:
                    path = Path(token_file)
                    captured["path"] = path
                    captured["exists"] = path.is_file()
                    captured["mode"] = path.stat().st_mode & 0o777 if path.exists() else None
                    captured["content"] = path.read_text(encoding="utf-8") if path.exists() else ""
        return real_run(argv, **kwargs)

    monkeypatch.setattr(app_ctx.runner, "run", spy)
    return captured


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_materializes_the_stored_galaxy_token_for_setup_pah(app_ctx, monkeypatch) -> None:
    _ready_for_enable(app_ctx, monkeypatch)
    app_ctx.secrets.set("galaxy-token", f" \n{SENTINEL}\t\n")
    captured = _galaxy_token_snapshot(app_ctx, monkeypatch)

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    extra = _extra_vars(_playbook_call(app_ctx))
    assert extra["apme_pah_galaxy_token_file"] == str(captured["path"])
    assert captured["exists"] and captured["content"] == SENTINEL
    assert captured["mode"] == 0o600
    # The temp directory goes away with the playbook run: nothing persists.
    assert not captured["path"].exists()
    assert SENTINEL not in app_ctx.console.stdout + app_ctx.console.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_legacy_galaxy_token_file_stays_with_the_role(app_ctx, monkeypatch) -> None:
    _ready_for_enable(app_ctx, monkeypatch)
    legacy = app_ctx.paths.legacy_dir / "galaxy-token"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(f"{SENTINEL}\n", encoding="utf-8")
    app_ctx.secrets.set("galaxy-token", "stored-token-elsewhere")
    captured = _galaxy_token_snapshot(app_ctx, monkeypatch)

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    # The role default already stats the legacy file; the store must not shadow it.
    assert "apme_pah_galaxy_token_file" not in _extra_vars(_playbook_call(app_ctx))
    assert not captured


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_galaxy_token_file_env_passes_through_untouched(
    app_ctx, monkeypatch, tmp_path
) -> None:
    _ready_for_enable(app_ctx, monkeypatch)
    token_file = tmp_path / "galaxy-token-file"
    token_file.write_text(SENTINEL, encoding="utf-8")
    app_ctx.env["GALAXY_TOKEN_FILE"] = str(token_file)
    captured = _galaxy_token_snapshot(app_ctx, monkeypatch)

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    extra = _extra_vars(_playbook_call(app_ctx))
    assert extra["apme_pah_galaxy_token_file"] == str(token_file)
    # Passed through as-is: never copied, never consumed.
    assert captured["path"] == token_file and captured["content"] == SENTINEL
    assert token_file.read_text(encoding="utf-8") == SENTINEL


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_galaxy_store_error_warns_and_continues(app_ctx, monkeypatch) -> None:
    _ready_for_enable(app_ctx, monkeypatch)
    real_get = app_ctx.secrets.get

    def flaky_get(name, *args, **kwargs):
        if name == "galaxy-token":
            raise KeyringError(SENTINEL)
        return real_get(name, *args, **kwargs)

    monkeypatch.setattr(app_ctx.secrets, "get", flaky_get)

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    assert "Could not read the Galaxy token" in app_ctx.console.stderr
    assert "apme_pah_galaxy_token_file" not in _extra_vars(_playbook_call(app_ctx))
    assert SENTINEL not in app_ctx.console.stdout + app_ctx.console.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_blank_stored_galaxy_token_keeps_setup_pah_skipped(app_ctx, monkeypatch) -> None:
    _ready_for_enable(app_ctx, monkeypatch)
    app_ctx.secrets.set("galaxy-token", "  \n\t ")

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    assert "apme_pah_galaxy_token_file" not in _extra_vars(_playbook_call(app_ctx))


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_user_vars_galaxy_token_path_is_left_alone(app_ctx, monkeypatch) -> None:
    _ready_for_enable(app_ctx, monkeypatch)
    user_vars = app_ctx.paths.addon_dir("apme-eap") / "vars.yml"
    user_vars.parent.mkdir(parents=True, exist_ok=True)
    user_vars.write_text("apme_pah_galaxy_token_file: /custom/galaxy-token\n", encoding="utf-8")
    app_ctx.secrets.set("galaxy-token", SENTINEL)

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    assert "apme_pah_galaxy_token_file" not in _extra_vars(_playbook_call(app_ctx))


def test_pah_skip_message_points_at_the_credential_store() -> None:
    root = Path(__file__).resolve().parents[2]
    tasks_text = (
        root
        / "addons"
        / "apme-eap"
        / "playbooks"
        / "roles"
        / "apme_pah_integration"
        / "tasks"
        / "main.yml"
    ).read_text(encoding="utf-8")
    assert "aap-demo config secrets set galaxy-token" in tasks_text


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_missing_quay_token_fails_before_cluster_changes(app_ctx, monkeypatch) -> None:
    _env(app_ctx)
    app_ctx.env.pop("APME_QUAY_PULL_TOKEN")
    monkeypatch.setattr(
        "aap_demo.addons.apme_eap.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    _cached_venv(app_ctx)

    with pytest.raises(AddonError, match="Quay pull token"):
        get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap"))

    assert not app_ctx.runner.calls


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_explicit_empty_ref_selects_local_build(app_ctx, monkeypatch) -> None:
    _env(app_ctx)
    app_ctx.env.pop("APME_QUAY_PULL_TOKEN")
    app_ctx.env.pop("APME_QUAY_USERNAME")
    app_ctx.env["APME_PRELOADED_IMAGE_REF"] = ""
    monkeypatch.setattr(
        "aap_demo.addons.apme_eap.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    _cached_venv(app_ctx)
    _registry_ready(app_ctx)
    _namespace_missing(app_ctx)
    _registry_pull_secret_ready(app_ctx)
    app_ctx.runner.ok(
        ["kubectl", "config", "view", "--minify", "--flatten", "--raw"],
        stdout="apiVersion: v1\nkind: Config\n",
    )
    app_ctx.runner.ok(["~ansible-playbook$"], stdout="completed\n")

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    extra = _extra_vars(_playbook_call(app_ctx))
    assert extra["apme_preloaded_image_ref"] == ""
    assert "apme_preloaded_image_pull_secret" not in extra
    assert "apme_preloaded_image_auth_file" not in extra
    assert not (app_ctx.paths.legacy_dir / "apme-eap-quay-auth.json").exists()


def test_apme_eap_is_a_public_native_addon() -> None:
    addon = get("apme-eap")

    # ADR-059: amce is the canonical id; apme-eap keeps resolving as an alias.
    assert get("amce") is addon
    assert addon.name == "amce"
    assert addon.kind == "native"
    assert addon.public is True
    assert addon.needs_cluster is True
    assert "amce" in names()
    assert "apme-eap" not in names()
    assert needs_cluster("apme-eap") is True


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_migrates_the_legacy_enabled_entry(app_ctx, monkeypatch) -> None:
    _env(app_ctx)
    monkeypatch.setattr(
        "aap_demo.addons.apme_eap.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    _cached_venv(app_ctx)
    _registry_ready(app_ctx)
    _namespace_missing(app_ctx)
    _registry_pull_secret_ready(app_ctx)
    app_ctx.runner.ok(
        ["kubectl", "config", "view", "--minify", "--flatten", "--raw"],
        stdout="apiVersion: v1\nkind: Config\n",
    )
    app_ctx.runner.ok(["~ansible-playbook$"], stdout="completed\n")
    app_ctx.config.set("addons.enabled", ["apme-eap", "fleet"])

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    # The pre-rebrand enabled entry is replaced by the canonical id in place.
    assert app_ctx.config.get("addons.enabled") == ["fleet", "amce"]


def test_amce_env_aliases_replace_apme_names(app_ctx) -> None:
    # Every APME_* knob has an AMCE_* alias, and the AMCE_* name wins when both
    # are set (ADR-059). With all values supplied, discovery makes no kubectl calls.
    app_ctx.env = {
        "AMCE_EAP_OPENSHIFT_API_URL": "https://api.alias.test:6443",
        "APME_EAP_OPENSHIFT_API_URL": "https://api.legacy.test:6443",
        "AMCE_EAP_AAP_PASSWORD": "alias-password",  # pragma: allowlist secret
        "AMCE_EAP_AAP_HOST": "aap.apps.alias.test",
        "AMCE_EAP_CLUSTER_DOMAIN": "apps.alias.test",
        "AMCE_EAP_REGISTRY_HOST": "registry.alias.test",
    }

    values = apme_eap._discover_vars(app_ctx)

    assert values["openshift_api_url"] == "https://api.alias.test:6443"
    assert values["aap_password"] == "alias-password"  # pragma: allowlist secret
    assert values["aap_host"] == "https://aap.apps.alias.test"
    assert values["aap_host_url"] == "https://aap.apps.alias.test"
    assert values["oci_registry"] == "registry.alias.test/apme"
    assert app_ctx.runner.calls == []


def test_missing_registry_is_bootstrapped_before_apme(app_ctx) -> None:
    app_ctx.runner.fail(
        ["kubectl", "get", "deployment", "registry"],
        stderr="NotFound",
    )
    app_ctx.runner.fail(["kubectl", "get", "namespace", "aap-demo-registry"], stderr="NotFound")
    app_ctx.runner.ok(["kubectl", "create", "-f", "-"], stdout="registry-uid")
    app_ctx.runner.ok(["kubectl", "apply", "-f", "-"])
    app_ctx.runner.ok(["kubectl", "wait", "--for=condition=available", "deployment/registry"])

    apme_eap._ensure_registry(app_ctx, apme_eap._addon_root())

    apply = next(
        call for call in app_ctx.runner.calls if call.argv[:3] == ("kubectl", "apply", "-f")
    )
    assert "aap-demo-registry" in (apply.input or "")
    assert app_ctx.runner.index_of(["kubectl", "apply"]) < app_ctx.runner.index_of(
        ["kubectl", "wait"]
    )


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_enable_runs_packaged_playbook_and_records_state(app_ctx, monkeypatch) -> None:
    _env(app_ctx)
    monkeypatch.setattr(
        "aap_demo.addons.apme_eap.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    _cached_venv(app_ctx)
    _registry_ready(app_ctx)
    _namespace_missing(app_ctx)
    _registry_pull_secret_ready(app_ctx)
    app_ctx.runner.ok(
        ["kubectl", "config", "view", "--minify", "--flatten", "--raw"],
        stdout="apiVersion: v1\nkind: Config\n",
    )
    app_ctx.runner.ok(["~ansible-playbook$"], stdout="completed\n")

    assert get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    def normalized(path: str) -> str:
        return path.replace("\\", "/").removesuffix(".exe")

    call = next(
        call
        for call in app_ctx.runner.calls
        if normalized(call.argv[0]).endswith("/ansible-playbook")
    )
    assert normalized(call.argv[0]).endswith("/ansible-playbook")
    assert "playbooks/deploy_apme_portal.yml" in normalized(call.argv[1])
    assert call.env["K8S_AUTH_KUBECONFIG"] != str(app_ctx.kubeconfig)
    assert "/aap-demo-apme-eap-ansible-" in call.env["K8S_AUTH_KUBECONFIG"]
    temp_root = tempfile.gettempdir()
    assert call.env["ANSIBLE_LOCAL_TEMP"].startswith(temp_root)
    assert call.env["ANSIBLE_REMOTE_TEMP"].startswith(temp_root)
    assert app_ctx.runner.index_of(["kubectl", "wait"]) < app_ctx.runner.index_of(
        ["~ansible-playbook$"]
    )
    create = next(c for c in app_ctx.runner.calls if c.argv[:3] == ("kubectl", "create", "-f"))
    assert (
        json.loads(create.input)["metadata"]["labels"][apme_eap._OWNER_LABEL]
        == apme_eap._OWNER_VALUE
    )
    assert Path(call.env["PATH"].split(os.pathsep)[0]) == Path(call.argv[0]).parent
    assert normalized(call.cwd).endswith("addons/apme-eap")
    assert app_ctx.config.get("addons.enabled") == ["amce"]
    assert not (app_ctx.paths.addon_dir("apme-eap") / "vars.yml").exists()
    assert "redacted-password" not in app_ctx.console.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_failed_enable_does_not_record_state(app_ctx, monkeypatch) -> None:
    _env(app_ctx)
    monkeypatch.setattr(
        "aap_demo.addons.apme_eap.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    _cached_venv(app_ctx)
    _registry_ready(app_ctx)
    _namespace_missing(app_ctx)
    _registry_pull_secret_ready(app_ctx)
    app_ctx.runner.ok(
        ["kubectl", "config", "view", "--minify", "--flatten", "--raw"],
        stdout="apiVersion: v1\nkind: Config\n",
    )
    app_ctx.runner.fail(["~ansible-playbook$"], stderr="playbook failed")
    app_ctx.runner.ok(["kubectl", "delete", "--raw", "/api/v1/namespaces/apme", "-f", "-"])
    app_ctx.runner.ok(["kubectl", "wait", "--for=delete", "namespace/apme"])

    with pytest.raises(AddonError, match="enable amce failed"):
        get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap"))

    assert app_ctx.config.get("addons.enabled") == []


@pytest.mark.skipif(sys.platform == "win32", reason="AMCE requires a macOS or Linux control node")
def test_failed_first_enable_removes_partial_namespace(app_ctx, monkeypatch) -> None:
    _env(app_ctx)
    monkeypatch.setattr(
        "aap_demo.addons.apme_eap.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    _cached_venv(app_ctx)
    _registry_ready(app_ctx)
    _namespace_missing(app_ctx)
    _registry_pull_secret_ready(app_ctx)
    app_ctx.runner.ok(
        ["kubectl", "config", "view", "--minify", "--flatten", "--raw"],
        stdout="apiVersion: v1\nkind: Config\n",
    )
    app_ctx.runner.fail(["~ansible-playbook$"], stderr="playbook failed")
    app_ctx.runner.ok(["kubectl", "delete", "--raw", "/api/v1/namespaces/apme", "-f", "-"])
    app_ctx.runner.ok(["kubectl", "wait", "--for=delete", "namespace/apme"])

    with pytest.raises(AddonError, match="enable amce failed"):
        get("apme-eap").enable(app_ctx, argparse.Namespace(addon="apme-eap"))

    assert app_ctx.runner.called(
        ["kubectl", "delete", "--raw", "/api/v1/namespaces/apme", "-f", "-"]
    )
    assert app_ctx.config.get("addons.enabled") == []


def test_fresh_enable_bootstraps_the_dedicated_venv(app_ctx, monkeypatch) -> None:
    _env(app_ctx)
    monkeypatch.setattr(
        "aap_demo.addons.apme_eap.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    venv_dir = app_ctx.paths.addon_dir("apme-eap") / "venv"
    bin_dir = venv_dir / "bin"
    python_name = "python"

    def create_venv(args):
        bin_dir.mkdir(parents=True)
        (bin_dir / python_name).write_text("", encoding="utf-8")
        return CompletedCommand(argv=tuple(args), returncode=0)

    app_ctx.runner.register([sys.executable, "-m", "venv"], create_venv)
    app_ctx.runner.ok([str(bin_dir / python_name), "-m", "pip"])
    app_ctx.runner.ok([str(bin_dir / "ansible-galaxy"), "collection"])

    assert apme_eap._ensure_venv(app_ctx, apme_eap._addon_root()) == bin_dir / python_name
    assert (venv_dir / ".requirements.sha256").is_file()
    assert (venv_dir / ".collections.sha256").is_file()


def test_apme_helm_bootstrap_selects_architecture_specific_client() -> None:
    root = Path(__file__).resolve().parents[2]
    defaults = (
        root
        / "addons"
        / "apme-eap"
        / "playbooks"
        / "roles"
        / "apme_helm_bootstrap"
        / "defaults"
        / "main.yml"
    ).read_text(encoding="utf-8")

    assert "{{ apme_helm_os }}-{{ apme_helm_arch }}" in defaults
    assert "helm-v{{ apme_helm_version }}-{{ apme_helm_platform }}.tar.gz" in defaults
    assert "aarch64" in defaults
    assert "linux-amd64.tar.gz" not in defaults


def test_apme_helm_values_render_pull_secrets_as_chart_names() -> None:
    root = Path(__file__).resolve().parents[2]
    tasks = yaml.safe_load(
        (
            root
            / "addons"
            / "apme-eap"
            / "playbooks"
            / "roles"
            / "apme_helm_values"
            / "tasks"
            / "main.yml"
        ).read_text(encoding="utf-8")
    )
    configure_secret = next(
        task for task in tasks if task.get("name") == "Configure the Red Hat registry pull secret"
    )
    rendered = re.sub(
        configure_secret["ansible.builtin.replace"]["regexp"],
        configure_secret["ansible.builtin.replace"]["replace"].replace(
            "{{ apme_image_pull_secret }}", "redhat-operators-pull-secret"
        ),
        "        pullSecrets: []\n",
    )

    values = yaml.safe_load(rendered)
    assert values["pullSecrets"] == ["redhat-operators-pull-secret"]


def test_apme_pah_seed_conditions_are_strict_boolean_expressions() -> None:
    root = Path(__file__).resolve().parents[2]
    task_text = (
        root
        / "addons"
        / "apme-eap"
        / "playbooks"
        / "roles"
        / "apme_pah_integration"
        / "tasks"
        / "seed_apme_galaxy_servers.yml"
    ).read_text(encoding="utf-8")

    seed_lines = [
        line
        for line in task_text.splitlines()
        if "apme_pah_seed_apme_galaxy_servers | bool" in line
    ]
    assert seed_lines
    assert all("is true" in line for line in seed_lines)


def test_crc_portal_url_and_custom_aap_secret_are_discovered(app_ctx, monkeypatch) -> None:
    app_ctx.env = {
        "APME_EAP_OPENSHIFT_API_URL": "https://api.crc.testing:6443",
        "APME_EAP_CLUSTER_DOMAIN": "crc.testing",
        "APME_EAP_AAP_NAMESPACE": "custom-aap",
        "APME_EAP_AAP_CR_NAME": "demo",
    }

    def gateway_route(ctx, *, namespace, platform_name):
        assert platform_name == "demo"
        assert namespace == "custom-aap"
        return "https://aap.apps.crc.testing"

    monkeypatch.setattr(apme_eap.gateway, "gateway_url", gateway_route)
    app_ctx.runner.ok(
        ["kubectl", "get", "secret", "demo-admin-password"],
        stdout=json.dumps({"data": {"password": "c2VjcmV0"}}),
    )
    app_ctx.runner.ok(
        ["kubectl", "get", "route", "registry", "-n", "aap-demo-registry"],
        stdout="registry-aap-demo-registry.crc.testing",
    )

    values = apme_eap._discover_vars(app_ctx)

    assert values["aap_host_url"] == "http://aap.apps.crc.testing"
    assert values["aap_password"] == "secret"  # pragma: allowlist secret
    assert values["openshift_validate_certs"] is True
    assert values["oci_registry"] == "registry-aap-demo-registry.crc.testing/apme"


def test_cluster_domain_falls_back_to_aap_route_on_microshift(app_ctx) -> None:
    app_ctx.env = {
        "APME_EAP_OPENSHIFT_API_URL": "https://api.example.test:6443",
        "APME_EAP_AAP_HOST": "https://aap-aap-operator.apps.example.test",
        "APME_EAP_AAP_PASSWORD": "password",  # pragma: allowlist secret
    }
    app_ctx.runner.fail(
        ["kubectl", "get", "route", "-n", "openshift-console"],
        stderr='namespaces "openshift-console" not found',
    )
    app_ctx.runner.ok(
        ["kubectl", "get", "route", "registry", "-n", "aap-demo-registry"],
        stdout="registry-aap-demo-registry.apps.example.test",
    )

    values = apme_eap._discover_vars(app_ctx)

    assert values["openshift_cluster_domain"] == "apps.example.test"
    assert values["oci_registry"] == "registry-aap-demo-registry.apps.example.test/apme"


def test_user_overrides_survive_and_run_vars_are_ephemeral(app_ctx) -> None:
    _env(app_ctx)
    user_vars = app_ctx.paths.addon_dir("apme-eap") / "vars.yml"
    user_vars.parent.mkdir(parents=True)
    user_vars.write_text("custom_setting: preserved\n", encoding="utf-8")

    path = apme_eap._write_run_vars(app_ctx, {"aap_password": "secret"})
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600
    values = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert values == {
        "aap_password": "secret",  # pragma: allowlist secret
        "custom_setting": "preserved",
    }
    path.unlink()
    assert user_vars.read_text(encoding="utf-8") == "custom_setting: preserved\n"


def test_stale_user_credentials_do_not_override_discovered(app_ctx) -> None:
    _env(app_ctx)
    user_vars = app_ctx.paths.addon_dir("apme-eap") / "vars.yml"
    user_vars.parent.mkdir(parents=True)
    user_vars.write_text(
        "aap_password: stale\naap_username: old\ncustom_setting: preserved\n",
        encoding="utf-8",
    )

    path = apme_eap._write_run_vars(
        app_ctx,
        {"aap_username": "admin", "aap_password": "fresh"},  # pragma: allowlist secret
    )
    values = yaml.safe_load(path.read_text(encoding="utf-8"))
    path.unlink()
    assert values["aap_password"] == "fresh"  # pragma: allowlist secret
    assert values["aap_username"] == "admin"
    assert values["custom_setting"] == "preserved"


def test_disable_removes_owned_namespace_and_state(app_ctx) -> None:
    state_dir = app_ctx.paths.addon_dir("apme-eap")
    state_dir.mkdir(parents=True)
    (state_dir / "vars.yml").write_text("custom: true\n", encoding="utf-8")
    app_ctx.config.set("addons.enabled", ["apme-eap", "fleet"])
    app_ctx.runner.ok(
        ["kubectl", "get", "namespace", "apme"],
        stdout=json.dumps(
            {
                "metadata": {
                    "uid": "apme-uid",
                    "labels": {"app.kubernetes.io/managed-by": "aap-demo-apme-eap"},
                }
            }
        ),
    )
    app_ctx.runner.ok(["kubectl", "delete", "--raw", "/api/v1/namespaces/apme", "-f", "-"])
    app_ctx.runner.ok(["kubectl", "wait", "--for=delete", "namespace/apme"])

    assert get("apme-eap").disable(app_ctx, argparse.Namespace(addon="apme-eap")) == 0

    assert app_ctx.runner.called(
        ["kubectl", "delete", "--raw", "/api/v1/namespaces/apme", "-f", "-"]
    )
    delete = next(c for c in app_ctx.runner.calls if c.argv[:2] == ("kubectl", "delete"))
    assert json.loads(delete.input)["preconditions"] == {"uid": "apme-uid"}
    assert app_ctx.runner.called(["kubectl", "wait", "--for=delete", "namespace/apme"])
    assert app_ctx.config.get("addons.enabled") == ["fleet"]
    assert (state_dir / "vars.yml").is_file()


def test_disable_refuses_unowned_namespace(app_ctx) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "namespace", "apme"],
        stdout=json.dumps({"metadata": {"labels": {"owner": "someone-else"}}}),
    )

    with pytest.raises(AddonError, match="unowned namespace"):
        get("apme-eap").disable(app_ctx, argparse.Namespace(addon="apme-eap"))

    assert not app_ctx.runner.called(
        ["kubectl", "delete", "--raw", "/api/v1/namespaces/apme", "-f", "-"]
    )


def test_status_requires_ready_deployments(app_ctx) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "namespace", "apme"],
        stdout=json.dumps(
            {
                "metadata": {
                    "uid": "apme-uid",
                    "labels": {"app.kubernetes.io/managed-by": "aap-demo-apme-eap"},
                }
            }
        ),
    )
    app_ctx.runner.ok(
        ["kubectl", "get", "deployment", "redhat-rhaap-portal", "-n", "apme"],
        stdout=json.dumps({"status": {"availableReplicas": 0}}),
    )

    assert get("apme-eap").status(app_ctx, argparse.Namespace()) == 1


@pytest.mark.parametrize("gateway_replicas", [0, 1])
def test_status_requires_current_portal_and_gateway(app_ctx, gateway_replicas) -> None:
    app_ctx.runner.ok(
        ["kubectl", "get", "namespace", "apme"],
        stdout=json.dumps(
            {
                "metadata": {
                    "uid": "apme-uid",
                    "labels": {"app.kubernetes.io/managed-by": "aap-demo-apme-eap"},
                }
            }
        ),
    )
    app_ctx.runner.ok(
        ["kubectl", "get", "deployment", "redhat-rhaap-portal", "-n", "apme"],
        stdout=json.dumps(
            {
                "metadata": {"generation": 2},
                "status": {"observedGeneration": 2, "availableReplicas": 1, "updatedReplicas": 1},
            }
        ),
    )

    app_ctx.runner.ok(
        ["kubectl", "get", "deployment", "apme-gateway"],
        stdout=json.dumps(
            {
                "metadata": {"generation": 2},
                "status": {
                    "observedGeneration": 2,
                    "availableReplicas": gateway_replicas,
                    "updatedReplicas": gateway_replicas,
                },
            }
        ),
    )
    assert get("apme-eap").status(app_ctx, argparse.Namespace()) == (0 if gateway_replicas else 1)


def test_windows_enable_fails_with_a_platform_gate_before_using_cluster(app_ctx, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(PrerequisiteError) as error:
        get("apme-eap").enable(app_ctx, argparse.Namespace())
    assert "macOS or Linux" in str(error.value)
    assert "WSL" not in str(error.value) + (error.value.hint or "")
    assert not app_ctx.runner.calls


def test_portal_host_url_uses_http_only_for_crc_routes():
    # CRC exposes AAP on the in-cluster HTTP service port; MicroShift's
    # nip.io routes and external routers keep HTTPS (ported from the v1
    # lib.sh OAuth URL regression tests).
    assert (
        apme_eap._portal_host_url("https://aap-aap-operator.apps.crc.testing", "apps.crc.testing")
        == "http://aap-aap-operator.apps.crc.testing"
    )
    assert (
        apme_eap._portal_host_url(
            "https://aap-aap-operator.apps.127.0.0.1.nip.io", "apps.127.0.0.1.nip.io"
        )
        == "https://aap-aap-operator.apps.127.0.0.1.nip.io"
    )
    assert (
        apme_eap._portal_host_url("https://aap.example.test", "apps.example.test")
        == "https://aap.example.test"
    )
    assert (
        apme_eap._portal_host_url("https://aap-aap-operator.apps.crc.testing/", "apps.crc.testing")
        == "http://aap-aap-operator.apps.crc.testing"
    )


def test_require_tools_gates_playbook_binaries(monkeypatch) -> None:
    # The deleted v1 launcher auto-installed skopeo/helm; V2 must fail before
    # any cluster change and name the missing binaries (found in local testing).
    monkeypatch.setattr(
        apme_eap.shutil,
        "which",
        lambda name: None if name in ("skopeo", "helm", "podman") else f"/usr/bin/{name}",
    )
    with pytest.raises(PrerequisiteError) as error:
        apme_eap._require_tools()
    assert "skopeo" in str(error.value)
    assert "helm" in str(error.value)
    assert "podman" in str(error.value)

    # With both binaries present the gate is silent.
    monkeypatch.setattr(apme_eap.shutil, "which", lambda name: f"/usr/bin/{name}")
    apme_eap._require_tools()


def test_disable_preserves_a_replacement_namespace(app_ctx):
    state = app_ctx.paths.addon_dir("apme-eap")
    state.mkdir(parents=True)
    (state / "namespace-uid").write_text("original", encoding="utf-8")
    app_ctx.runner.ok(
        ["kubectl", "get", "namespace", "apme"],
        stdout=json.dumps(
            {
                "metadata": {
                    "uid": "replacement",
                    "labels": {apme_eap._OWNER_LABEL: apme_eap._OWNER_VALUE},
                }
            }
        ),
    )
    with pytest.raises(AddonError, match="UID"):
        get("apme-eap").disable(app_ctx, argparse.Namespace())
    assert not app_ctx.runner.called(["kubectl", "delete"])


def test_state_directory_vars_take_precedence(app_ctx):
    path = app_ctx.paths.state_dir / "addons" / "apme-eap" / "vars.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("custom: current\n", encoding="utf-8")
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)
    (app_ctx.paths.legacy_dir / "apme-eap-vars.yml").write_text("custom: stale\n")
    assert apme_eap._load_user_vars(app_ctx) == {"custom": "current"}


def test_legacy_vars_file_is_ignored(app_ctx):
    # The ADR-059 upgrade fallback is gone (#568): a stale pre-rebrand vars
    # file is no longer read, so it cannot contribute values to the run.
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)
    (app_ctx.paths.legacy_dir / "apme-eap-vars.yml").write_text(
        "openshift_project_name: someone-else\ncustom: keep\n", encoding="utf-8"
    )
    run_vars = apme_eap._write_run_vars(app_ctx, {"openshift_project_name": "apme"})
    assert yaml.safe_load(run_vars.read_text(encoding="utf-8")) == {
        "openshift_project_name": "apme",
    }


def test_ignore_unowned_registry_before_apply(app_ctx):
    app_ctx.runner.ok(
        ["kubectl", "get", "namespace", "aap-demo-registry"],
        stdout=json.dumps({"metadata": {"labels": {}}}),
    )
    with pytest.raises(AddonError, match="unowned namespace"):
        apme_eap._ensure_registry(app_ctx, apme_eap._addon_root())
    assert not app_ctx.runner.called(["kubectl", "apply"])


def test_disable_absent_namespace_can_purge_saved_credentials(app_ctx):
    legacy = app_ctx.paths.legacy_dir
    legacy.mkdir(parents=True, exist_ok=True)
    files = [legacy / "apme-eap-github-creds.yml", legacy / "apme-github-app.pem"]
    for path in files:
        path.touch()
    _namespace_missing(app_ctx)
    get("apme-eap").disable(app_ctx, argparse.Namespace(purge_creds=True))
    assert all(not path.exists() for path in files)
    assert not app_ctx.runner.called(["kubectl", "delete"])
