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
    assert "aap-demo oc cluster-info" in app_ctx.console.stdout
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


def test_sync_uses_first_file_in_kubeconfig_list(app_ctx, fake_runner, tmp_path, monkeypatch):
    first = tmp_path / "first config"
    second = tmp_path / "second config"
    second.write_text(SAMPLE_KUBECONFIG, encoding="utf-8")
    original = second.read_bytes()
    chain = os.pathsep.join((str(first), str(second)))
    app_ctx.env = {"HOME": str(tmp_path), "KUBECONFIG": chain}
    monkeypatch.setattr(ops.ssh_mod, "detect_ssh_key", lambda _: tmp_path / "key")
    fake_runner.ok("crc status -o json", stdout='{"crcStatus": "Running"}')
    fake_runner.ok("ssh", stdout=SAMPLE_KUBECONFIG)
    fake_runner.ok("kubectl config view")

    ops.kubeconfig(app_ctx, argparse_namespace())

    assert yaml.safe_load(first.read_text())["current-context"] == "aap-demo"
    assert second.read_bytes() == original
    assert app_ctx.kube_env()["KUBECONFIG"] == chain


def test_sync_keeps_user_kubeconfig_symlink(app_ctx, fake_runner, tmp_path, monkeypatch, symlinks):
    shared = tmp_path / "shared.yaml"
    shared.write_text(SAMPLE_KUBECONFIG)
    link = tmp_path / "link.yaml"
    link.symlink_to(shared)
    app_ctx.env = {"HOME": str(tmp_path), "KUBECONFIG": str(link)}
    monkeypatch.setattr(ops.ssh_mod, "detect_ssh_key", lambda _: tmp_path / "key")
    fake_runner.ok("crc status -o json", stdout='{"crcStatus": "Running"}')
    fake_runner.ok("ssh", stdout=SAMPLE_KUBECONFIG)
    fake_runner.ok("kubectl config view")

    ops.kubeconfig(app_ctx, argparse_namespace())

    assert link.is_symlink()
    assert yaml.safe_load(shared.read_text())["current-context"] == "aap-demo"


def test_sync_preserves_existing_contexts_through_a_managed_symlink(
    app_ctx, fake_runner, tmp_path, monkeypatch, symlinks
):
    managed = app_ctx.paths.kubeconfig
    shared = tmp_path / "shared.yaml"
    shared.write_text(SAMPLE_KUBECONFIG)
    managed.parent.mkdir(parents=True, exist_ok=True)
    managed.symlink_to(shared)
    app_ctx.env = {"HOME": str(tmp_path), "KUBECONFIG": str(tmp_path / "selected.yaml")}
    monkeypatch.setattr(ops.ssh_mod, "detect_ssh_key", lambda _: tmp_path / "key")
    fake_runner.ok("crc status -o json", stdout='{"crcStatus": "Running"}')
    fake_runner.ok("ssh", stdout=SAMPLE_KUBECONFIG)
    fake_runner.ok("kubectl config view")

    ops.kubeconfig(app_ctx, argparse_namespace())

    assert managed.is_symlink()
    merged = yaml.safe_load(shared.read_bytes())
    assert merged["current-context"] == "aap-demo"
    assert [entry["name"] for entry in merged["contexts"]] == ["microshift", "aap-demo"]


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


def test_oc_exec_sets_kubeconfig_and_hides_the_home_directory(tmp_path: Path, monkeypatch) -> None:
    from aap_demo.exec import oc as oc_mod

    secret = tmp_path / "home" / ".local" / "state" / "aap-demo" / "kubeconfig.microshift"
    secret.parent.mkdir(parents=True)
    secret.write_text("apiVersion: v1\n")
    seen: dict = {}
    executable = str(tmp_path / "trusted" / "oc")
    monkeypatch.setattr(oc_mod, "resolve_oc", lambda _env: executable)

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
    assert seen["argv"] == [executable, "cluster-info"]
    assert seen["kubeconfig"] == str(secret)

    missing = tmp_path / "missing"
    with pytest.raises(AapDemoError, match="~/missing"):
        oc_mod.exec_oc(missing, ["cluster-info"], env={"HOME": str(tmp_path)}, exec_func=exec_func)


def test_oc_windows_does_not_execute_a_cwd_batch_file(tmp_path: Path, monkeypatch) -> None:
    from aap_demo.exec import oc as oc_mod

    (tmp_path / "oc.cmd").write_text("echo unsafe")
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    trusted_oc = trusted / "oc.exe"
    trusted_oc.write_text("binary")
    trusted_oc.chmod(0o755)
    monkeypatch.setattr(oc_mod.os, "name", "nt")
    monkeypatch.setattr(oc_mod.os, "pathsep", ";")
    monkeypatch.setattr(oc_mod, "bundled_oc", lambda _env: None)

    assert oc_mod.resolve_oc({"PATH": ";".join(("", str(trusted)))}) == str(trusted_oc)


# -- config edit / secrets migrate: no direct subprocess, no private imports --


def test_config_edit_goes_through_the_runner(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    """Only ``exec/runner.py`` may call subprocess."""
    app_ctx.env = {"EDITOR": "vi"}
    fake_runner.ok(["vi"])

    rc = ops.config(app_ctx, argparse_namespace(config_action="edit"))

    assert rc == 0
    assert fake_runner.calls[-1].argv == ("vi", str(app_ctx.paths.config_file))


def test_config_edit_splits_editor_arguments(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    app_ctx.env = {"EDITOR": "code --wait"}
    fake_runner.ok(["code"])

    rc = ops.config(app_ctx, argparse_namespace(config_action="edit"))

    assert rc == 0
    assert fake_runner.calls[-1].argv == ("code", "--wait", str(app_ctx.paths.config_file))


def test_config_edit_keeps_a_quoted_editor_path(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    app_ctx.env = {"VISUAL": r'"C:\Program Files\Vim\vim.exe" -f'}
    fake_runner.ok([r"C:\Program Files\Vim\vim.exe"])

    rc = ops.config(app_ctx, argparse_namespace(config_action="edit"))

    assert rc == 0
    assert fake_runner.calls[-1].argv == (
        r"C:\Program Files\Vim\vim.exe",
        "-f",
        str(app_ctx.paths.config_file),
    )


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


def test_config_migrate_force_dry_run_keeps_the_current_file(app_ctx: AppContext) -> None:
    app_ctx.paths.legacy_dir.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.legacy_config_file.write_text("NAMESPACE=legacy-ns\n", encoding="utf-8")
    app_ctx.paths.config_file.parent.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.config_file.write_text("kept: true\n", encoding="utf-8")

    rc = ops.config(
        app_ctx,
        argparse_namespace(config_action="migrate", force=True, dry_run=True),
    )

    assert rc == 0
    assert app_ctx.paths.config_file.read_text(encoding="utf-8") == "kept: true\n"


def test_config_migrate_force_refuses_when_the_legacy_file_is_gone(app_ctx: AppContext) -> None:
    app_ctx.paths.config_file.parent.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.config_file.write_text("kept: true\n", encoding="utf-8")

    with pytest.raises(UsageError, match="replace config.yaml with defaults"):
        ops.config(
            app_ctx,
            argparse_namespace(config_action="migrate", force=True, dry_run=False),
        )

    assert app_ctx.paths.config_file.read_text(encoding="utf-8") == "kept: true\n"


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


def test_config_set_warns_when_the_channel_does_not_fit_the_target(
    app_ctx: AppContext,
) -> None:
    config_file = app_ctx.paths.config_file
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text('crc:\n  ocp_version: "5"\n', encoding="utf-8")
    rc = ops.config(
        app_ctx,
        argparse_namespace(config_action="set", key="deploy.channel", value="stable-2.6"),
    )
    assert rc == 0
    out = app_ctx.console.stdout + app_ctx.console.stderr
    assert "stable-2.6 is not available on OpenShift 5" in out
    assert "stable-2.7" in out


def test_config_set_is_quiet_when_the_channel_fits_the_target(app_ctx: AppContext) -> None:
    config_file = app_ctx.paths.config_file
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text('crc:\n  ocp_version: "5"\n', encoding="utf-8")
    rc = ops.config(
        app_ctx,
        argparse_namespace(config_action="set", key="deploy.channel", value="stable-2.7"),
    )
    assert rc == 0
    assert "not available on OpenShift" not in (app_ctx.console.stdout + app_ctx.console.stderr)


@pytest.mark.parametrize(
    ("editor", "expected"),
    [
        (r"C:\Tools\vim.exe -f", [r"C:\Tools\vim.exe", "-f"]),
        (r"\\server\share\vim.exe", [r"\\server\share\vim.exe"]),
        (
            r""""C:\Users\O'Brien\My Tools\edit.exe" --wait""",
            [r"C:\Users\O'Brien\My Tools\edit.exe", "--wait"],
        ),
    ],
)
def test_windows_editor_paths(editor, expected):
    assert ops._editor_command(editor, windows=True) == expected


@pytest.mark.parametrize("editor", ["  ", '"" --wait', '"broken'])
@pytest.mark.parametrize("windows", [True, False])
def test_invalid_editor_raises_usage_error(editor, windows):
    with pytest.raises(ops.UsageError, match="EDITOR"):
        ops._editor_command(editor, windows=windows)


def test_posix_editor_keeps_escaped_spaces():
    assert ops._editor_command(r"/my\ tools/vim -f", windows=False) == ["/my tools/vim", "-f"]
