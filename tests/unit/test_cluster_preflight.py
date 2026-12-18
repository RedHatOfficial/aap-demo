"""``cluster/preflight.py`` and its wiring into ``cli/main.py::run`` — the port
of bash's ``setup_kubeconfig``/``verify_cluster_type``.

The bug these cover: the preflight existed nowhere, so ``--kubeconfig`` and
``--context`` were parsed and then silently ignored, and every ``kubectl``
call inherited whatever ``KUBECONFIG`` happened to be in the ambient
environment.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from aap_demo.cli import main as main_mod
from aap_demo.cluster import preflight
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, PrerequisiteError
from aap_demo.exec.runner import FakeRunner
from aap_demo.infra import ocp_version


@pytest.fixture
def have_kubectl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight.shutil, "which", lambda name: f"/usr/bin/{name}")


# -- setup_kubeconfig -------------------------------------------------------


def test_missing_kubectl_is_a_prerequisite_error(app_ctx: AppContext) -> None:
    with pytest.raises(PrerequisiteError, match="kubectl not found"):
        preflight.setup_kubeconfig(app_ctx, which=lambda name: None)


def test_accepts_the_openshift_cli_as_kubectl() -> None:
    def which(name: str) -> str | None:
        return "C:/OpenShift/oc.exe" if name == "oc" else None

    assert preflight.has_kubectl(which)


def test_preflight_accepts_crc_bundled_oc_off_path(app_ctx, tmp_path, monkeypatch):
    home = tmp_path / "crc home"
    client = home / ".crc" / "bin" / "oc" / ("oc.exe" if os.name == "nt" else "oc")
    client.parent.mkdir(parents=True)
    client.touch(mode=0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    app_ctx.env.update(HOME=str(home), USERPROFILE=str(home), PATH=str(tmp_path))
    assert preflight.setup_kubeconfig(app_ctx, for_write=True) == app_ctx.kubeconfig


def test_reports_missing_when_neither_kubectl_nor_oc_exists() -> None:
    assert not preflight.has_kubectl(lambda name: None)


@pytest.mark.parametrize(
    ("system", "expected"),
    [
        ("Darwin", "brew install kubernetes-cli@1.35"),
        ("Linux", "install -Dm755"),
        ("Windows", "winget install --id Kubernetes.kubectl --exact"),
    ],
)
def test_missing_kubectl_hint_has_platform_install_instructions(
    app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch, system: str, expected: str
) -> None:
    monkeypatch.setattr(preflight.platform, "system", lambda: system)

    with pytest.raises(PrerequisiteError, match="kubectl not found") as error:
        preflight.setup_kubeconfig(app_ctx, which=lambda name: None)

    hint = error.value.hint
    assert hint is not None
    assert expected in hint
    assert "kubectl version --client" in hint
    assert "oc version --client" in hint
    assert "Once kubectl is available" not in hint
    assert "one minor version" in hint


def test_linux_kubectl_hint_matches_install_guide() -> None:
    guide = Path(__file__).resolve().parents[2] / "docs/guides/install.md"
    linux_section = guide.read_text(encoding="utf-8").split("On Linux, run the following", 1)[1]
    documented_commands = linux_section.split("```bash\n", 1)[1].split("\n```", 1)[0]

    assert preflight.kubectl_install_hint("Linux").split("\n\n")[1] == documented_commands


def test_kubectl_hint_pins_track_the_ocp_version_profiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    profiles = ocp_version.load_profiles()
    profiles[4] = replace(profiles[4], stable="4.30.1", kubernetes="9.8.7")
    monkeypatch.setattr(preflight.ocp_version, "load_profiles", lambda: profiles)

    darwin = preflight.kubectl_install_hint("Darwin")
    assert '$minor = "9.8"' in preflight.kubectl_install_hint("Windows")
    assert "MicroShift 4.30" in darwin
    assert "kubernetes-cli@9.8" in darwin
    assert "v9.8.7" in preflight.kubectl_install_hint("Linux")


def test_kubectl_hint_falls_back_to_docs_without_a_profile_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preflight.ocp_version, "load_profiles", lambda: {})

    hint = preflight.kubectl_install_hint("Darwin")

    assert "kubernetes-cli" not in hint
    assert "kubernetes.io/docs/tasks/tools" in hint
    assert "one minor version" in hint


@pytest.mark.skipif(os.name == "nt", reason="Exercises the Linux Bash instructions")
@pytest.mark.parametrize("mode", ["no-tempdir", "bad-checksum", "success"])
def test_linux_kubectl_hint_downloads_safely(tmp_path: Path, mode: str) -> None:
    bash = shutil.which("bash")
    assert bash is not None
    commands = preflight.kubectl_install_hint("Linux").split("\n\n")[1]
    checksum = hashlib.sha256(b"test binary").hexdigest()
    script = """
set -eu
export HOME="$PWD"
uname() { echo x86_64; }
mktemp() {
  [ "$MODE" != no-tempdir ] || return 1
  mkdir "$PWD/temp directory"
  printf '%s\\n' "$PWD/temp directory"
}
curl() {
  printf '%s\\n' "$4" >> curl.log
  case "$4" in
    */linux/amd64/kubectl) printf '%s' 'test binary' > "$3" ;;
    */linux/amd64/kubectl.sha256) printf '%s' "$CHECKSUM" > "$3" ;;
    *) return 1 ;;
  esac
}
if ! command -v sha256sum >/dev/null; then
  sha256sum() { shasum -a 256; }
fi
install() {
  [ "$1" = -Dm755 ] || return 1
  mkdir -p "$HOME/.local/bin"
  cp "$2" "$3" && chmod +x "$3"
}
"""
    result = subprocess.run(
        [bash, "-c", script + commands + "\ncommand -v kubectl || true\n"],
        cwd=tmp_path,
        env={**os.environ, "MODE": mode, "CHECKSUM": checksum if mode == "success" else "0" * 64},
        capture_output=True,
        text=True,
        check=True,
    )

    installed = tmp_path / ".local/bin/kubectl"
    assert not (tmp_path / "temp directory").exists()
    if mode == "success":
        assert installed.read_bytes() == b"test binary"
        assert Path(result.stdout.strip()).samefile(installed)
        assert result.stderr == ""
    else:
        assert not installed.exists()
        if mode == "no-tempdir":
            assert not (tmp_path / "curl.log").exists()
            assert "Could not create a temporary directory" in result.stderr
        else:
            assert "Could not download, verify, or install kubectl" in result.stderr


def test_unknown_platform_kubectl_hint_does_not_offer_linux_commands() -> None:
    hint = preflight.kubectl_install_hint("Plan9")

    assert "unsupported platform" in hint.lower()
    assert "uname -m" not in hint


def test_explicit_kubeconfig_must_exist(app_ctx: AppContext, tmp_path: Path) -> None:
    app_ctx.kubeconfig_override = tmp_path / "nope.yaml"
    with pytest.raises(AapDemoError, match="Kubeconfig file not found"):
        preflight.setup_kubeconfig(app_ctx, which=lambda name: "/usr/bin/kubectl")


def test_explicit_kubeconfig_is_exported_to_every_later_call(
    app_ctx: AppContext, fake_runner: FakeRunner, tmp_path: Path
) -> None:
    override = tmp_path / "mine.yaml"
    override.write_text("apiVersion: v1\n")
    app_ctx.kubeconfig_override = override
    fake_runner.ok("kubectl --kubeconfig", stdout="https://127.0.0.1:6443")

    preflight.setup_kubeconfig(app_ctx, which=lambda name: "/usr/bin/kubectl")

    # No connectivity probe and no refresh for an explicit --kubeconfig
    # (bash takes the override branch and skips both).
    assert not fake_runner.called("kubectl cluster-info")
    assert not fake_runner.called("ssh")

    fake_runner.ok("kubectl get ns")
    app_ctx.runner.run(["kubectl", "get", "ns"])
    assert fake_runner.calls[-1].env["KUBECONFIG"] == str(override)


def test_default_kubeconfig_is_exported_and_probed(
    app_ctx: AppContext, fake_runner: FakeRunner, have_kubectl: None
) -> None:
    fake_runner.ok("kubectl cluster-info", stdout="ok")

    path = preflight.setup_kubeconfig(app_ctx)

    assert path == app_ctx.paths.kubeconfig
    assert fake_runner.calls[0].argv == ("kubectl", "cluster-info")
    assert fake_runner.calls[0].env["KUBECONFIG"] == str(path)


def test_unreachable_cluster_refreshes_the_kubeconfig_over_ssh(
    app_ctx: AppContext,
    fake_runner: FakeRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    have_kubectl: None,
) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("fake")
    monkeypatch.setattr(preflight.ssh_mod, "detect_ssh_key", lambda _dir: key)

    fake_runner.fail("kubectl cluster-info")
    fake_runner.ok("ssh -p 2222", stdout="apiVersion: v1\nkind: Config\n")
    fake_runner.ok("kubectl --kubeconfig", stdout="https://127.0.0.1:6443")

    path = preflight.setup_kubeconfig(app_ctx)

    assert yaml.safe_load(path.read_text())["current-context"] == "aap-demo"
    ssh_call = next(c for c in fake_runner.calls if c.argv[0] == "ssh")
    # Bash's refresh uses a 2-second connect timeout, not CRC_SSH_OPTS' 10.
    assert "ConnectTimeout=2" in ssh_call.argv


def test_refresh_failure_leaves_the_existing_kubeconfig_alone(
    app_ctx: AppContext,
    fake_runner: FakeRunner,
    monkeypatch: pytest.MonkeyPatch,
    have_kubectl: None,
) -> None:
    monkeypatch.setattr(preflight.ssh_mod, "detect_ssh_key", lambda _dir: None)
    fake_runner.fail("kubectl cluster-info")

    path = preflight.setup_kubeconfig(app_ctx)

    assert not path.exists()


# -- --context --------------------------------------------------------------


def test_context_is_applied(
    app_ctx: AppContext, fake_runner: FakeRunner, have_kubectl: None
) -> None:
    app_ctx.kube_context = "mine"
    fake_runner.ok("kubectl cluster-info", stdout="ok")
    fake_runner.ok("kubectl config use-context mine")

    preflight.setup_kubeconfig(app_ctx)

    assert fake_runner.called("kubectl config use-context mine")


def test_unknown_context_errors_with_the_available_contexts(
    app_ctx: AppContext, fake_runner: FakeRunner, have_kubectl: None
) -> None:
    app_ctx.kube_context = "nope"
    fake_runner.ok("kubectl cluster-info", stdout="ok")
    fake_runner.fail("kubectl config use-context nope")
    fake_runner.ok("kubectl config get-contexts", stdout="aap-demo\nother\n")

    with pytest.raises(AapDemoError) as excinfo:
        preflight.setup_kubeconfig(app_ctx)

    assert "Context 'nope' not found" in excinfo.value.message
    assert excinfo.value.hint == "Available contexts:\n  aap-demo\n  other"


def test_unknown_context_with_no_contexts_at_all(
    app_ctx: AppContext, fake_runner: FakeRunner, have_kubectl: None
) -> None:
    app_ctx.kube_context = "nope"
    fake_runner.ok("kubectl cluster-info", stdout="ok")
    fake_runner.fail("kubectl config use-context nope")
    fake_runner.fail("kubectl config get-contexts")

    with pytest.raises(AapDemoError) as excinfo:
        preflight.setup_kubeconfig(app_ctx)

    assert excinfo.value.hint == "Available contexts:\n  (none)"


# -- verify_cluster_type ----------------------------------------------------


@pytest.mark.parametrize(
    "status_json,expected",
    [
        ("", "WARNING: No cluster exists"),
        ('{"crcStatus": "Stopped"}', "WARNING: Cluster exists but is stopped"),
    ],
)
def test_cluster_state_warning(
    app_ctx: AppContext,
    fake_runner: FakeRunner,
    status_json: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No CRC machine directory, whatever the developer's own ~/.crc holds.
    monkeypatch.setenv("HOME", str(tmp_path))
    app_ctx.env["HOME"] = str(tmp_path)
    fake_runner.ok("crc status -o json", stdout=status_json)
    preflight.warn_cluster_state(app_ctx)
    assert expected in app_ctx.console.stdout


def test_no_warning_when_the_cluster_is_running(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    fake_runner.ok("crc status -o json", stdout='{"crcStatus": "Running"}')
    preflight.warn_cluster_state(app_ctx)
    assert app_ctx.console.stdout == ""


def test_cluster_state_warning_suppressed_for_json_output(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    app_ctx.output = "json"
    fake_runner.ok("crc status -o json", stdout='{"crcStatus": "Stopped"}')
    preflight.warn_cluster_state(app_ctx)
    assert app_ctx.console.stdout == ""


# -- wiring into cli/main.py::run ------------------------------------------


def test_run_exports_the_kubeconfig_override_to_kubectl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(preflight.shutil, "which", lambda name: f"/usr/bin/{name}")
    kubeconfig = tmp_path / "mine.yaml"
    kubeconfig.write_text("apiVersion: v1\n")

    runner = FakeRunner()
    runner.ok("curl -s --connect-timeout 5", stdout="<rss></rss>")
    runner.ok("crc status -o json", stdout='{"crcStatus": "Running"}')

    rc = main_mod.run(
        ["--kubeconfig", str(kubeconfig), "redhat-status"],
        env={"AAP_DEMO_DIR": str(tmp_path / "home"), "QUIET": "1"},
        runner=runner,
    )

    assert rc == 0
    # Every command the run issued — not just kubectl — carries KUBECONFIG.
    assert runner.calls, "the command issued no subprocesses at all"
    for call in runner.calls:
        assert call.env is not None and call.env["KUBECONFIG"] == str(kubeconfig)


def test_run_rejects_an_unknown_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(preflight.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("AAP_DEMO_DIR", str(tmp_path / "home"))
    monkeypatch.delenv("KUBECONFIG", raising=False)

    runner = FakeRunner()
    runner.ok("kubectl cluster-info", stdout="ok")
    runner.fail("kubectl config use-context nope")
    runner.ok("kubectl config get-contexts", stdout="aap-demo\n")

    rc = main_mod.main(
        ["--context", "nope", "--config", str(tmp_path / "c.yaml"), "status"],
        runner=runner,
    )

    assert rc == 1
    err = capsys.readouterr().err
    assert "Context 'nope' not found" in err
    assert "aap-demo" in err
    # The command body never ran.
    assert not runner.called("kubectl get ns")


def test_run_warns_when_no_cluster_exists_for_redhat_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    """bash's ``verify_cluster_type`` covers redhat-status too (the ``*`` branch)."""
    monkeypatch.setattr(preflight.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(preflight.ssh_mod, "detect_ssh_key", lambda _dir: None)

    runner = FakeRunner()
    runner.fail("kubectl cluster-info")
    runner.fail("crc status -o json")
    runner.ok("curl -s --connect-timeout 5", stdout="<rss></rss>")

    rc = main_mod.run(
        ["redhat-status"],
        env={"AAP_DEMO_DIR": str(tmp_path / "home"), "HOME": str(tmp_path)},
        runner=runner,
    )

    assert rc == 0
    out = capsys.readouterr().out
    assert "WARNING: No cluster exists" in out
    assert "Run 'aap-demo create' first" in out


def test_unported_commands_skip_the_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A stub must still say "not yet implemented", not fail on kubectl."""
    monkeypatch.setattr(preflight.shutil, "which", lambda name: None)
    monkeypatch.setenv("AAP_DEMO_DIR", str(tmp_path / "home"))
    rc = main_mod.main(["gui", "--config", str(tmp_path / "c.yaml")], runner=FakeRunner())
    assert rc == 1
    assert "not yet implemented" in capsys.readouterr().err


@pytest.mark.parametrize("status", ["", '{"crcStatus": "Unknown"}'])
def test_a_vm_crc_cannot_answer_for_is_not_called_missing(
    app_ctx: AppContext, fake_runner: FakeRunner, tmp_path: Path, status: str
) -> None:
    machine = tmp_path / ".crc" / "machines" / "crc"
    machine.mkdir(parents=True)
    (machine / "config.json").write_text("{}", encoding="utf-8")
    app_ctx.env["HOME"] = str(tmp_path)
    fake_runner.ok("crc status -o json", stdout=status)

    preflight.warn_cluster_state(app_ctx)

    out = app_ctx.console.stdout
    assert "CRC is not responding, but a cluster exists" in out
    assert "No cluster exists" not in out


def test_cluster_info_timeout_is_bounded_and_treated_as_unreachable(
    app_ctx, fake_runner, have_kubectl, monkeypatch
):
    monkeypatch.setattr(preflight.ssh_mod, "detect_ssh_key", lambda _: None)
    fake_runner.register("kubectl cluster-info", AapDemoError("timed out"))
    preflight.setup_kubeconfig(app_ctx)
    call = next(call for call in fake_runner.calls if call.argv[:2] == ("kubectl", "cluster-info"))
    assert call.timeout is not None


@pytest.mark.parametrize("setting", ["KUBECONFIG", "AAP_DEMO_KUBECONFIG"])
@pytest.mark.parametrize("timeout", [False, True])
def test_shared_kubeconfig_is_not_replaced_after_unreachable_api(
    app_ctx, fake_runner, have_kubectl, tmp_path, monkeypatch, setting, timeout
):
    shared = tmp_path / "shared.yaml"
    original = "apiVersion: v1\ncontexts:\n- name: local\n- name: other\n"
    shared.write_text(original)
    app_ctx.env = {**app_ctx.env, setting: str(shared)}
    fake_runner.ok("kubectl --kubeconfig", stdout="https://127.0.0.1:6443")
    if timeout:
        fake_runner.register("kubectl cluster-info", AapDemoError("timed out"))
    else:
        fake_runner.fail("kubectl cluster-info")
    key = tmp_path / "key"
    key.write_text("key")
    monkeypatch.setattr(preflight.ssh_mod, "detect_ssh_key", lambda _: key)
    fake_runner.ok("ssh", stdout="apiVersion: v1\nkind: Config\n")
    preflight.setup_kubeconfig(app_ctx)
    assert shared.read_text() == original
    assert not fake_runner.called("ssh")


def test_managed_kubeconfig_symlink_is_not_replaced_after_failed_probe(
    app_ctx, fake_runner, have_kubectl, tmp_path, monkeypatch, symlinks
):
    target = tmp_path / "shared.yaml"
    target.write_text("apiVersion: v1\ncontexts: [other]\n")
    managed = app_ctx.paths.kubeconfig
    managed.parent.mkdir(parents=True, exist_ok=True)
    managed.symlink_to(target)
    fake_runner.ok("kubectl --kubeconfig", stdout="https://127.0.0.1:6443")
    fake_runner.fail("kubectl cluster-info")
    monkeypatch.setattr(preflight.ssh_mod, "detect_ssh_key", lambda _: tmp_path / "key")
    preflight.setup_kubeconfig(app_ctx)
    assert managed.is_symlink()
    assert target.read_text() == "apiVersion: v1\ncontexts: [other]\n"
    assert not fake_runner.called("ssh")


def test_windows_kubectl_hint_matches_install_guide():
    guide = Path(__file__).resolve().parents[2] / "docs/guides/install.md"
    commands = (
        guide.read_text(encoding="utf-8")
        .split(
            "```powershell\
",
            1,
        )[1]
        .split(
            "\
```",
            1,
        )[0]
    )
    assert commands in preflight.kubectl_install_hint("Windows")
    assert "--version $match" in commands
    assert "No matching kubectl" in commands
