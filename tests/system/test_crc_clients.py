"""Use native oc, kubectl, and ssh with disposable homes and no cluster or credentials."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from aap_demo.cluster import kubeconfig, preflight
from aap_demo.core.errors import AapDemoError
from aap_demo.core.paths import resolve_paths
from aap_demo.exec import ssh
from aap_demo.exec.runner import SubprocessRunner

pytestmark = pytest.mark.skipif(
    os.environ.get("AAP_DEMO_TEST_NATIVE_CLIENTS") != "1",
    reason="requires native OpenShift clients and OpenSSH",
)


def test_native_config_guard_sync_and_oc_handoff(app_ctx, clean_env, monkeypatch, tmp_path):
    # Put current-context and its cluster in a later file, leaving the first empty.
    home = tmp_path / "demo profile"
    home.mkdir()
    first = home / ("first;config" if os.name == "nt" else "first config")
    first_entry = f'"{first}"' if os.name == "nt" else str(first)
    # A quoted semicolon is part of a Windows filename in Go's filepath.SplitList.
    shared = home / ("shared;config" if os.name == "nt" else "shared config")
    shared_entry = f'"{shared}"' if os.name == "nt" else str(shared)
    shared.write_text(
        "apiVersion: v1\nkind: Config\ncurrent-context: other\n"
        "clusters: [{name: other, cluster: {server: 'https://api.example.invalid'}}]\n"
        "contexts: [{name: other, context: {cluster: other}}]\n",
        encoding="utf-8",
    )
    before = shared.read_bytes()
    env = {
        **clean_env,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "HOMEDRIVE": home.drive,
        "HOMEPATH": str(home)[len(home.drive) :],
        "AAP_DEMO_DIR": str(home / "state"),
        "KUBECONFIG": os.pathsep.join((first_entry, shared_entry)),
        "QUIET": "true",
    }
    app_ctx.env = env
    app_ctx.runner = SubprocessRunner(base_env=env)
    with pytest.raises(AapDemoError, match="remote cluster"):
        preflight.require_local_kubeconfig(app_ctx, which=lambda _: None)
    assert not first.exists()

    # Windows PowerShell 5 redirection writes UTF-16LE with a byte order mark.
    first.write_text(
        "apiVersion: v1\nkind: Config\ncontexts: [{name: saved, context: {cluster: vm}}]\n",
        encoding="utf-16",
    )
    guest = (
        "apiVersion: v1\nkind: Config\ncurrent-context: vm\n"
        "clusters: [{name: vm, cluster: {server: 'https://127.0.0.1:6443', "
        "certificate-authority-data: QQ==}}]\n"
        "contexts: [{name: vm, context: {cluster: vm, user: vm}}]\n"
        "users: [{name: vm, user: {}}]\n"
    )
    monkeypatch.setattr(kubeconfig, "extract_raw", lambda *_: guest)
    # Match the command-line child's AAP_DEMO_DIR.
    app_ctx.paths = resolve_paths(env)
    managed = kubeconfig.sync_local_context(app_ctx, home / "unused-key")
    assert managed == app_ctx.paths.kubeconfig
    assert kubeconfig.default_kubeconfig_file(env).is_file()
    view = app_ctx.runner.run(["kubectl", "config", "view", "-o", "json"], check=True)
    merged = yaml.safe_load(view.stdout)
    assert merged["current-context"] == "aap-demo"
    assert {ctx["name"] for ctx in merged["contexts"]} == {"aap-demo", "other", "saved"}
    assert shared.read_bytes() == before
    preflight.require_local_kubeconfig(app_ctx, which=lambda _: None)

    # Start a new CLI process with only CRC's bundled oc available. Windows must
    # find the .exe in a profile with spaces and propagate the native exit code.
    client = shutil.which("oc")
    assert client, "oc must be installed for this test"
    bundled = home / ".crc" / "bin" / "oc" / Path(client).name
    bundled.parent.mkdir(parents=True)
    shutil.copy2(client, bundled)
    env["PATH"] = str(tmp_path / "empty search path")
    env["KUBECONFIG"] = shared_entry
    args = [sys.executable, "-m", "aap_demo", "oc", "-n", "demo"]
    result = subprocess.run(
        [*args, "config", "current-context"], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "aap-demo"
    bad = ["config", "use-context", "missing"]
    direct = subprocess.run([str(bundled), *bad], env=env, capture_output=True, timeout=30)
    wrapped = subprocess.run([*args, *bad], env=env, capture_output=True, timeout=30)
    assert wrapped.returncode == direct.returncode != 0
    assert wrapped.stderr == direct.stderr

    empty_env = {**env, "AAP_DEMO_DIR": str(home / "empty state")}
    result = subprocess.run(
        [*args, "--kubeconfig", str(first), "config", "current-context"],
        env=empty_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "aap-demo"

    result = subprocess.run(
        [*args, "config", "current-context"],
        env={**empty_env, "AAP_DEMO_KUBECONFIG": str(first)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "aap-demo"


def test_native_materialized_context_keeps_authentication(app_ctx, clean_env, tmp_path):
    first, second = (tmp_path / name for name in ("first", "second"))
    first.write_text(
        "current-context: ignored\ncontexts: [{name: ignored, context: {cluster: local}}]\n",
        encoding="utf-8",
    )
    second.write_text(
        "clusters: [{name: local, cluster: {server: 'https://127.0.0.1:6443'}}]\n"
        "contexts: [{name: selected, context: {cluster: local, user: selected}}]\n"
        "users: [{name: selected, user: {token: test-token, client-key-data: YQ==}}]\n",
        encoding="utf-8",
    )
    app_ctx.env = {**clean_env, "KUBECONFIG": os.pathsep.join(map(str, (first, second)))}
    app_ctx.kube_context = "selected"
    app_ctx.runner = SubprocessRunner(base_env=app_ctx.env)

    path = kubeconfig.materialize_current_context(app_ctx, tmp_path / "flattened")
    result = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert result["current-context"] == "selected"
    assert result["users"] == [
        {"name": "selected", "user": {"token": "test-token", "client-key-data": "YQ=="}}
    ]


@pytest.mark.skipif(os.name != "nt", reason="Windows client-go has multiple home locations")
def test_windows_default_config_matches_native_client_home(clean_env, tmp_path):
    shell_home = tmp_path / "shell home"
    shell_home.mkdir()
    profile = tmp_path / "Windows profile"
    default = profile / ".kube" / "config"
    default.parent.mkdir(parents=True)
    default.write_text("apiVersion: v1\nkind: Config\ncurrent-context: profile-context\n")
    env = {
        **clean_env,
        "HOME": str(shell_home),
        "USERPROFILE": str(profile),
        "HOMEDRIVE": shell_home.drive,
        "HOMEPATH": str(shell_home)[len(shell_home.drive) :],
    }
    assert kubeconfig.default_kubeconfig_file(env) == default
    result = SubprocessRunner(base_env=env).run(["oc", "config", "current-context"], check=True)
    assert result.stdout.strip() == "profile-context"


@pytest.mark.skipif(os.name != "nt", reason="Windows kubeconfig access control")
def test_windows_new_kubeconfig_is_private_and_refresh_retains_its_acl(tmp_path):
    destination = tmp_path / "demo credentials"

    def read_acl():
        return subprocess.check_output(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "$acl = Get-Acl -LiteralPath $env:AAP_TEST_CONFIG; "
                "$acl.AreAccessRulesProtected; $acl.Sddl",
            ],
            env={**os.environ, "AAP_TEST_CONFIG": str(destination)},
            text=True,
            timeout=20,
        ).splitlines()

    kubeconfig.write_private(destination, "original")
    protection, descriptor = read_acl()
    assert protection == "True"
    assert ";;;OW)" in descriptor

    kubeconfig.write_private(destination, "refreshed")
    assert read_acl() == [protection, descriptor]
    assert destination.read_text(encoding="utf-8") == "refreshed"


def test_native_ssh_accepts_guest_restart_options(tmp_path):
    config = tmp_path / "empty ssh config"
    config.touch()
    command = ssh.remote_argv(tmp_path / "key with spaces", "systemctl", "restart", "microshift")
    # -G only prints the client's effective configuration. It never connects.
    result = subprocess.run(
        [command[0], "-G", "-F", str(config), *command[1:]],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    settings = result.stdout.lower().splitlines()
    assert "hostname 127.0.0.1" in settings
    assert "port 2222" in settings
    assert f"userknownhostsfile {os.devnull.lower()}" in settings
    assert command[-1] == "sudo systemctl restart microshift"


@pytest.mark.skipif(os.name != "nt", reason="Windows client-go home precedence")
def test_native_clients_with_competing_home_directories(clean_env, tmp_path):
    home, profile, drive = (tmp_path / name for name in ("shell", "profile", "drive"))
    for folder in (home, profile, drive):
        folder.mkdir()
    env = dict(
        clean_env,
        HOME=str(home),
        USERPROFILE=str(profile),
        HOMEDRIVE=drive.drive,
        HOMEPATH=str(drive)[len(drive.drive) :],
    )
    assert kubeconfig.default_kubeconfig_file(env) == home / ".kube" / "config"
    runner = SubprocessRunner(base_env=env)
    for folder in (profile, drive, home):
        target = folder / ".kube" / "config"
        target.parent.mkdir()
        target.write_text(f"apiVersion: v1\nkind: Config\ncurrent-context: {folder.name}\n")
        assert kubeconfig.default_kubeconfig_file(env) == target
        for client in ("oc", "kubectl"):
            result = runner.run([client, "config", "current-context"], check=True)
            assert result.stdout.strip() == folder.name
