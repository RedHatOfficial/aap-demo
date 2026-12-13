"""``cli/ops.py``: ``ssh`` and ``kubeconfig`` command bodies.

``ssh`` replaces the process on success, so these tests only
exercise it through ``exec/ssh.py::interactive_shell``'s injectable seams —
never the real ``os.execvp`` default — to avoid actually spawning ssh.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, List

import pytest
import yaml

from aap_demo.cli import ops
from aap_demo.cli.main import run
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, ClusterUnreachableError, UsageError
from aap_demo.exec.runner import FakeRunner

SAMPLE_KUBECONFIG = """\
apiVersion: v1
kind: Config
clusters:
- cluster:
    certificate-authority-data: QQ==
    server: https://127.0.0.1:6443
  name: microshift
contexts:
- context: {cluster: microshift, namespace: default, user: user}
  name: microshift
current-context: microshift
users:
- name: user
  user: {client-certificate-data: QQ==, client-key-data: QQ==}
"""


# -- ssh ----------------------------------------------------------------


def test_ssh_raises_when_no_key_found(app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ops.ssh_mod, "detect_ssh_key", lambda _dir: None)
    with pytest.raises(ClusterUnreachableError, match="No CRC SSH key found"):
        ops.ssh(app_ctx, argparse_namespace())


def test_ssh_hands_off_to_interactive_shell(
    app_ctx: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("fake")
    monkeypatch.setattr(ops.ssh_mod, "detect_ssh_key", lambda _dir: key)

    calls: List[Path] = []
    monkeypatch.setattr(ops.ssh_mod, "interactive_shell", lambda k, **kw: calls.append(k))

    rc = ops.ssh(app_ctx, argparse_namespace())

    assert rc == 0
    assert calls == [key]


# -- kubeconfig -----------------------------------------------------------


def argparse_namespace(**kwargs: Any) -> Any:
    import argparse

    return argparse.Namespace(**kwargs)


def test_kubeconfig_raises_when_cluster_not_running(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    fake_runner.fail("crc status -o json")
    with pytest.raises(ClusterUnreachableError, match="Cluster not running"):
        ops.kubeconfig(app_ctx, argparse_namespace())
    # Must fail before ever reaching for an SSH key or touching the network.
    assert not fake_runner.called("ssh")


def test_kubeconfig_raises_when_no_ssh_key(
    app_ctx: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_runner.ok("crc status -o json", stdout='{"crcStatus": "Running"}')
    monkeypatch.setattr(ops.ssh_mod, "detect_ssh_key", lambda _dir: None)
    with pytest.raises(ClusterUnreachableError, match="No CRC SSH key found"):
        ops.kubeconfig(app_ctx, argparse_namespace())


def test_kubeconfig_happy_path_writes_and_reports_the_destination(
    app_ctx: AppContext,
    fake_runner: FakeRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("fake")
    monkeypatch.setattr(ops.ssh_mod, "detect_ssh_key", lambda _dir: key)

    fake_runner.ok("crc status -o json", stdout='{"crcStatus": "Running"}')
    fake_runner.ok("ssh -p 2222", stdout=SAMPLE_KUBECONFIG)
    fake_runner.ok("kubectl config view", stdout=SAMPLE_KUBECONFIG)

    app_ctx.env = {"HOME": str(tmp_path)}
    rc = ops.kubeconfig(app_ctx, argparse_namespace())

    assert rc == 0
    destination = app_ctx.kubeconfig
    assert destination.is_file()
    activated = tmp_path / ".kube" / "config"
    assert activated.is_file()
    loaded = __import__("yaml").safe_load(activated.read_text())
    assert loaded["current-context"] == "aap-demo"
    assert "Current context is aap-demo" in app_ctx.console.stdout
    assert "KUBECONFIG=~/state/kubeconfig.microshift oc cluster-info" in app_ctx.console.stdout
    assert "Saved to ~/state/kubeconfig.microshift" in app_ctx.console.stdout


@pytest.mark.parametrize("use_default", [False, True])
def test_sync_updates_oc_login_and_preserves_other_contexts(
    app_ctx, fake_runner, tmp_path, monkeypatch, use_default
) -> None:
    default = tmp_path / ".kube" / "config"
    selected = default if use_default else tmp_path / "legacy.yaml"
    selected.parent.mkdir(exist_ok=True)
    selected.write_text(SAMPLE_KUBECONFIG)
    app_ctx.env = {"HOME": str(tmp_path), "KUBECONFIG": str(selected)}
    monkeypatch.setattr(ops.ssh_mod, "detect_ssh_key", lambda _: tmp_path / "key")
    fake_runner.ok("crc status -o json", stdout='{"crcStatus": "Running"}')
    fake_runner.ok("ssh", stdout=SAMPLE_KUBECONFIG)
    fake_runner.ok("kubectl config view")

    ops.kubeconfig(app_ctx, argparse_namespace())

    managed = yaml.safe_load(ops._oc_kubeconfig(app_ctx).read_text())
    assert [entry["name"] for entry in managed["contexts"]] == ["aap-demo"]
    shared = yaml.safe_load(selected.read_text())
    assert shared["current-context"] == "aap-demo"
    for field in ("clusters", "contexts", "users"):
        assert shared[field] == yaml.safe_load(SAMPLE_KUBECONFIG)[field] + managed[field]
    if not use_default:
        assert yaml.safe_load(default.read_text()) == managed


def test_kubeconfig_can_write_a_new_explicit_destination(tmp_path, monkeypatch) -> None:
    selected = tmp_path / "nested" / "explicit.yaml"
    first, second = (tmp_path / name for name in ("first.yaml", "second.yaml"))
    runner = FakeRunner().ok("crc status -o json", stdout='{"crcStatus": "Running"}')
    runner.ok("ssh", stdout=SAMPLE_KUBECONFIG)
    runner.ok("kubectl config view")
    monkeypatch.setattr(ops.ssh_mod, "detect_ssh_key", lambda _: tmp_path / "key")
    env = {
        "HOME": str(tmp_path),
        "AAP_DEMO_DIR": str(tmp_path / "app"),
        "KUBECONFIG": os.pathsep.join((str(first), str(second))),
        "QUIET": "1",
    }

    assert run(["kubeconfig", "--kubeconfig", str(selected)], env=env, runner=runner) == 0
    assert yaml.safe_load(selected.read_text())["current-context"] == "aap-demo"
    assert not first.exists() and not second.exists()
    assert not runner.called("kubectl cluster-info")


@pytest.mark.parametrize("command", ["create", "kubeconfig"])
def test_lifecycle_writer_rejects_a_kubeconfig_list_without_writing(tmp_path, command) -> None:
    runner = FakeRunner()
    files = os.pathsep.join((str(tmp_path / "first.yaml"), str(tmp_path / "second.yaml")))
    env = {"HOME": str(tmp_path), "KUBECONFIG": files, "AAP_DEMO_SKIP_MIGRATION": "1"}

    with pytest.raises(UsageError, match="KUBECONFIG selects multiple files"):
        run([command], env=env, runner=runner)

    assert not runner.calls
    assert list(tmp_path.iterdir()) == []


def test_oc_uses_the_state_file_even_when_kubeconfig_is_set(
    app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_ctx.paths.state_dir.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.kubeconfig.write_text("apiVersion: v1\nkind: Config\n")
    app_ctx.env = {"PATH": "/usr/bin", "HOME": "/tmp", "KUBECONFIG": "/elsewhere/config"}
    seen: dict = {}

    def exec_func(kubeconfig: Path, args: list, *, env: dict, **_kwargs: object) -> None:
        seen["kubeconfig"] = kubeconfig
        seen["args"] = list(args)
        seen["env"] = env["KUBECONFIG"]

    monkeypatch.setattr(ops.oc_mod, "exec_oc", exec_func)
    assert ops.oc(app_ctx, argparse_namespace(oc_args=["get", "pods", "-n", "aap"])) == 0
    assert seen["kubeconfig"] == app_ctx.paths.kubeconfig
    assert seen["args"] == ["get", "pods", "-n", "aap"]


def test_oc_exec_sets_kubeconfig_and_hides_the_home_directory(tmp_path: Path) -> None:
    from aap_demo.exec import oc as oc_mod

    secret = tmp_path / "home" / ".local" / "state" / "aap-demo" / "kubeconfig.microshift"
    secret.parent.mkdir(parents=True)
    secret.write_text("apiVersion: v1\n")
    seen: dict = {}

    def exec_func(file: str, argv: list, env: dict) -> None:
        seen["argv"] = list(argv)
        seen["kubeconfig"] = env["KUBECONFIG"]

    oc_mod.exec_oc(
        secret,
        ["cluster-info"],
        env={"HOME": str(tmp_path / "home"), "PATH": "/usr/bin"},
        exec_func=exec_func,
        is_windows=False,
    )
    assert seen["argv"] == ["oc", "cluster-info"]
    assert seen["kubeconfig"] == str(secret)

    missing = tmp_path / "missing"
    with pytest.raises(AapDemoError, match="~/missing"):
        oc_mod.exec_oc(missing, ["cluster-info"], env={"HOME": str(tmp_path)}, exec_func=exec_func)


@pytest.mark.parametrize(
    "args",
    [
        ["--help"],
        ["get", "pods", "-h"],
        ["help", "get"],
        ["--kubeconfig", "custom.yaml", "get", "nodes"],
        ["--kubeconfig=custom.yaml", "get", "nodes"],
    ],
)
def test_oc_exec_forwards_help_and_native_overrides_without_a_managed_file(tmp_path, args) -> None:
    from aap_demo.exec import oc as oc_mod

    forwarded = []
    oc_mod.exec_oc(
        tmp_path / "missing",
        args,
        exec_func=lambda _, argv, env: forwarded.extend(argv),
        is_windows=False,
    )
    assert forwarded == ["oc", *args]


def test_oc_exec_does_not_treat_remote_arguments_as_native_flags(tmp_path: Path) -> None:
    from aap_demo.exec import oc as oc_mod

    with pytest.raises(AapDemoError, match="Kubeconfig not found"):
        oc_mod.exec_oc(tmp_path / "missing", ["exec", "pod", "--", "tool", "--help"])


# -- config edit / secrets migrate: no direct subprocess, no private imports --


def test_config_edit_goes_through_the_runner(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    """Only ``exec/runner.py`` may call subprocess."""
    app_ctx.env = {"EDITOR": "vi"}
    fake_runner.ok(["vi"])

    rc = ops.config(app_ctx, argparse_namespace(config_action="edit"))

    assert rc == 0
    assert fake_runner.calls[-1].argv == ("vi", str(app_ctx.paths.config_file))


def test_config_secrets_migrate_uses_the_public_migration_api(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    from aap_demo.core import migration

    assert not hasattr(migration, "_import_secret")
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.legacy_config_file.write_text("NAMESPACE=aap-operator\n")
    credential = app_ctx.paths.legacy_dir / "galaxy-token"
    credential.write_text("s3cret")
    monkeypatch.setattr(ops, "_preserve_legacy_migration_sources", lambda: True)

    rc = ops.config(app_ctx, argparse_namespace(config_action="secrets", secrets_action="migrate"))

    assert rc == 0
    assert app_ctx.secrets.get("galaxy-token") == "s3cret"
    assert credential.read_text() == "s3cret"


def test_config_migrate_preserves_legacy_sources_when_requested(
    app_ctx: AppContext, monkeypatch
) -> None:
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.legacy_config_file.write_text("NAMESPACE=aap-operator\n")
    monkeypatch.setattr(ops, "_preserve_legacy_migration_sources", lambda: True)

    rc = ops.config(
        app_ctx,
        argparse_namespace(config_action="migrate", force=False, dry_run=False),
    )

    assert rc == 0
    assert app_ctx.paths.legacy_config_file.read_text() == "NAMESPACE=aap-operator\n"


def test_config_set_pull_secret_stores_the_path_the_user_gave(app_ctx: AppContext) -> None:
    rc = ops.config(
        app_ctx,
        argparse_namespace(
            config_action="set",
            key="pull-secret",
            value="~/secrets/pull-secret.txt",
        ),
    )
    assert rc == 0
    text = app_ctx.paths.config_file.read_text(encoding="utf-8")
    assert "pull-secret.txt" in text
    assert "pull-secret =" in app_ctx.console.stdout
