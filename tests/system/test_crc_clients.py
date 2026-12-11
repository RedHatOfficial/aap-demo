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
    first = home / "first config"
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
        "KUBECONFIG": os.pathsep.join((str(first), shared_entry)),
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
    default = kubeconfig.sync_local_context(app_ctx, home / "unused-key")
    assert default == home / ".kube" / "config"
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
    assert "userknownhostsfile none" in settings
    assert command[-1] == "sudo systemctl restart microshift"
