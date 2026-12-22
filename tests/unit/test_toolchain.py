"""``aap-demo doctor --install-tools`` — the opt-in installer (#514).

Everything here is offline: downloads are monkeypatched at the module seam and
package managers run through FakeRunner, so no test touches the network.
"""

from __future__ import annotations

import hashlib
import io
import os
import shlex
import stat
import tarfile
from pathlib import Path
from typing import Any, Dict, List

import pytest

from aap_demo.core.errors import AapDemoError
from aap_demo.infra import toolchain
from aap_demo.infra.toolchain import InstallOutcome

PINNED = toolchain.KUBECTL_VERSION


def test_homebrew_install_line_is_one_complete_command() -> None:
    line = toolchain.HOMEBREW_INSTALL
    assert line.endswith('install.sh)"')
    parsed = shlex.split(line)
    assert parsed == [
        "/bin/bash",
        "-c",
        "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)",
    ]


# -- helpers ----------------------------------------------------------------


@pytest.fixture
def executable_modes(monkeypatch):
    """NTFS does not report POSIX execute bits. Check the requested mode everywhere."""
    modes = {}
    original = Path.chmod

    def record(path, mode, **kwargs):
        modes[path] = mode
        return original(path, mode, **kwargs)

    monkeypatch.setattr(Path, "chmod", record)

    def check(path):
        assert modes[path] & stat.S_IXUSR
        if os.name == "posix":
            assert path.stat().st_mode & stat.S_IXUSR

    return check


def _home(ctx: Any, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    ctx.env["HOME"] = str(home)
    return home


def _tarball(members: Dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def _fake_download(files: Dict[str, bytes]):
    """Replace ``toolchain._download`` with one that writes canned payloads."""

    def download(ctx: Any, url: str, dest: Path) -> None:
        if dest.name in files:
            dest.write_bytes(files[dest.name])
            return
        # A mirror that does not publish this file: curl fails, as it would in
        # the real installer.
        raise AapDemoError(f"download failed: {url}")

    return download


def _sha(text: bytes) -> str:
    return hashlib.sha256(text).hexdigest()


def _which(found: Dict[str, str]):
    return lambda name: found.get(name)


# -- macOS clients ----------------------------------------------------------


def test_macos_installs_oc_and_kubectl_from_the_mirror(
    executable_modes, app_ctx, tmp_path, monkeypatch, fake_runner
) -> None:
    fake_runner.ok("xattr")  # quarantine cleared after the checksum passed
    home = _home(app_ctx, tmp_path)
    archive = _tarball({"oc": b"#!/bin/sh oc\n", "kubectl": b"#!/bin/sh kubectl\n"})
    sums = f"{_sha(archive)}  client.tar.gz".encode()
    monkeypatch.setattr(
        toolchain,
        "_download",
        _fake_download({"client.tar.gz": archive, "client.sha256": sums}),
    )

    outcomes = toolchain.install_clients(
        app_ctx, system="Darwin", machine="arm64", which=_which({"xattr": "/usr/bin/xattr"})
    )

    assert [o.status for o in outcomes] == ["installed"]
    installed = home / ".local" / "bin"
    for name in ("oc", "kubectl"):
        target = installed / name
        assert target.read_bytes().startswith(b"#!/bin/sh")
        executable_modes(target)
    assert "PATH" in outcomes[0].detail  # ~/.local/bin may not be on PATH yet


def test_macos_refuses_a_corrupt_archive(app_ctx, tmp_path, monkeypatch) -> None:
    _home(app_ctx, tmp_path)
    archive = _tarball({"oc": b"oc", "kubectl": b"kubectl"})
    monkeypatch.setattr(
        toolchain,
        "_download",
        _fake_download({"client.tar.gz": archive, "client.sha256": _sha(b"tampered").encode()}),
    )

    with pytest.raises(AapDemoError):
        toolchain.install_clients(app_ctx, system="Darwin", machine="x86_64", which=_which({}))


def test_macos_without_kubectl_falls_back_to_homebrew(
    app_ctx, tmp_path, monkeypatch, fake_runner
) -> None:
    _home(app_ctx, tmp_path)
    archive = _tarball({"oc": b"oc"})  # no kubectl in the archive
    monkeypatch.setattr(
        toolchain,
        "_download",
        _fake_download({"client.tar.gz": archive, "client.sha256": _sha(archive).encode()}),
    )
    fake_runner.ok("brew install kubernetes-cli")

    outcomes = toolchain.install_clients(
        app_ctx, system="Darwin", machine="x86_64", which=_which({"brew": "/opt/homebrew/bin/brew"})
    )

    assert [o.status for o in outcomes] == ["installed"]
    assert fake_runner.commands[0].startswith("brew install kubernetes-cli")


def test_macos_unsupported_architecture_installs_nothing(app_ctx, tmp_path, monkeypatch) -> None:
    _home(app_ctx, tmp_path)
    monkeypatch.setattr(
        toolchain, "_download", _fake_download({})
    )  # any download attempt fails the test

    outcomes = toolchain.install_clients(
        app_ctx, system="Darwin", machine="riscv64", which=_which({})
    )

    assert [o.status for o in outcomes] == ["manual"]
    assert "riscv64" in outcomes[0].detail


# -- Linux kubectl ----------------------------------------------------------


def test_linux_installs_pinned_kubectl_with_mandatory_checksum(
    executable_modes, app_ctx, tmp_path, monkeypatch
) -> None:
    home = _home(app_ctx, tmp_path)
    payload = b"#!/bin/sh fake kubectl\n"
    downloaded: List[str] = []

    def download(ctx: Any, url: str, dest: Path) -> None:
        downloaded.append(url)
        body = payload if not url.endswith(".sha256") else f"{_sha(payload)}  kubectl".encode()
        dest.write_bytes(body)

    monkeypatch.setattr(toolchain, "_download", download)

    outcomes = toolchain.install_clients(app_ctx, system="Linux", machine="x86_64")

    assert [o.status for o in outcomes] == ["installed"]
    assert PINNED in outcomes[0].detail
    assert any("dl.k8s.io" in url and url.endswith(".sha256") for url in downloaded)
    target = home / ".local" / "bin" / "kubectl"
    assert target.read_bytes() == payload
    executable_modes(target)


def test_linux_unsupported_architecture_installs_nothing(app_ctx, tmp_path, monkeypatch) -> None:
    _home(app_ctx, tmp_path)
    monkeypatch.setattr(toolchain, "_download", _fake_download({}))

    outcomes = toolchain.install_clients(app_ctx, system="Linux", machine="ppc64le")

    assert [o.status for o in outcomes] == ["manual"]


def test_unsupported_platform_is_manual(app_ctx, tmp_path) -> None:
    _home(app_ctx, tmp_path)

    outcomes = toolchain.install_clients(app_ctx, system="FreeBSD", machine="x86_64")

    assert [o.status for o in outcomes] == ["manual"]
    assert "FreeBSD" in outcomes[0].detail


# -- Windows ----------------------------------------------------------------


def test_windows_installs_through_winget(app_ctx, tmp_path, fake_runner) -> None:
    _home(app_ctx, tmp_path)
    fake_runner.ok("winget.exe install")

    outcomes = toolchain.install_clients(
        app_ctx, system="Windows", machine="AMD64", which=_which({"winget": "winget.exe"})
    )

    assert [o.status for o in outcomes] == ["installed", "installed"]
    ids = [c for c in fake_runner.commands]
    assert any("RedHat.OpenShift-Client" in c for c in ids)
    assert any("Kubernetes.kubectl" in c for c in ids)


def test_windows_without_winget_is_manual(app_ctx, tmp_path) -> None:
    _home(app_ctx, tmp_path)

    outcomes = toolchain.install_clients(
        app_ctx, system="Windows", machine="AMD64", which=_which({})
    )

    assert [o.status for o in outcomes] == ["manual", "manual"]


# -- podman -----------------------------------------------------------------


def test_podman_uses_brew_then_dnf_then_apt_then_manual(app_ctx, tmp_path, fake_runner) -> None:
    _home(app_ctx, tmp_path)
    fake_runner.ok("brew install podman")
    fake_runner.ok("sudo dnf install -y podman")
    fake_runner.ok("sudo apt-get install -y podman")

    brew = toolchain.install_podman(app_ctx, system="Darwin", which=_which({"brew": "/brew"}))
    dnf = toolchain.install_podman(app_ctx, system="Linux", which=_which({"dnf": "/dnf"}))
    apt = toolchain.install_podman(app_ctx, system="Linux", which=_which({"apt-get": "/apt"}))
    none = toolchain.install_podman(app_ctx, system="Linux", which=_which({}))

    assert brew[0].status == "installed"
    assert dnf[0].status == "installed"
    assert apt[0].status == "installed"
    assert none[0].status == "manual"


def test_podman_reports_a_failing_package_manager(app_ctx, tmp_path, fake_runner) -> None:
    _home(app_ctx, tmp_path)
    fake_runner.fail("sudo dnf install -y podman", stderr="Error: nothing provides podman\n")

    outcomes = toolchain.install_podman(app_ctx, system="Linux", which=_which({"dnf": "/dnf"}))

    assert [o.status for o in outcomes] == ["failed"]
    assert "nothing provides podman" in outcomes[0].detail


# -- crc delegation ---------------------------------------------------------


def test_crc_delegates_to_the_managed_installer(app_ctx, tmp_path, monkeypatch) -> None:
    _home(app_ctx, tmp_path)
    seen: Dict[str, Any] = {}

    def fake_ensure(ctx: Any, *, which) -> tuple:
        seen["called"] = True
        return ("4.14", False)

    monkeypatch.setattr("aap_demo.infra.crc.ensure_managed_crc", fake_ensure)

    outcomes = toolchain.install_crc(app_ctx, which=_which({}))

    assert seen["called"] is True
    assert outcomes == [
        InstallOutcome("crc", "installed", "the pinned release, verified and installed")
    ]


def test_crc_reports_a_failed_installation(app_ctx, tmp_path, monkeypatch) -> None:
    _home(app_ctx, tmp_path)

    def fake_ensure(ctx: Any, *, which) -> tuple:
        raise AapDemoError("sign-in required", hint="run: crc login")

    monkeypatch.setattr("aap_demo.infra.crc.ensure_managed_crc", fake_ensure)

    outcomes = toolchain.install_crc(app_ctx)

    assert [o.status for o in outcomes] == ["failed"]
    assert outcomes[0].as_dict() == {
        "tool": "crc",
        "status": "failed",
        "detail": "sign-in required",
    }


# -- checksum edge cases -----------------------------------------------------


def test_verify_refuses_an_empty_checksum_file(tmp_path) -> None:
    """A truncated mirror response must fail cleanly, not with IndexError."""
    archive = tmp_path / "client.tar.gz"
    archive.write_bytes(b"payload")
    sums = tmp_path / "client.sha256"
    sums.write_bytes(b"")

    with pytest.raises(AapDemoError, match="Checksum file is empty"):
        toolchain._verify(archive, sums)


@pytest.mark.parametrize("brew", [True, False])
def test_missing_checksum_never_installs_archive(app_ctx, tmp_path, monkeypatch, fake_runner, brew):
    home = _home(app_ctx, tmp_path)
    target = home / ".local" / "bin" / "oc"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"original")
    archive = _tarball({"oc": b"new", "kubectl": b"new"})
    monkeypatch.setattr(toolchain, "_download", _fake_download({"client.tar.gz": archive}))
    tools = {"xattr": "/usr/bin/xattr"}
    if brew:
        tools["brew"] = "/opt/homebrew/bin/brew"
        fake_runner.ok("brew install kubernetes-cli")
    result = toolchain.install_clients(
        app_ctx, system="Darwin", machine="arm64", which=_which(tools)
    )
    assert result[0].status == ("installed" if brew else "manual")
    assert target.read_bytes() == b"original"
    assert not (target.parent / "kubectl").exists()
    assert not fake_runner.called("xattr")
