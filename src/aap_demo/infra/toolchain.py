"""Opt-in host toolchain installation behind ``aap-demo doctor --install-tools`` (#514).

Ports the dependency-install half of the legacy ``install.sh``: prefer an
existing package manager, and download verified binaries only where no package
manager can provide the tool. Nothing here runs unless the user passes
``--install-tools``; ``pipx install`` and ``create`` never call it.

CRC is delegated to ``infra.crc.ensure_managed_crc``, which already downloads
the pinned release, verifies its checksum, and falls back to printed manual
steps when the Red Hat sign-in cannot happen here.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from aap_demo.core.errors import AapDemoError
from aap_demo.exec.download import curl_argv
from aap_demo.exec.download import failed as download_failed

# Keep in sync with the pin in cluster.preflight.kubectl_install_hint; #515
# derives the hint's version from the OCP profiles and this should follow.
KUBECTL_VERSION = "v1.35.12"
OC_MIRROR = (
    "https://mirror.openshift.com/pub/openshift-v4/clients/ocp/stable/"
    "openshift-client-{suffix}.tar.gz"
)
KUBECTL_MIRROR = "https://dl.k8s.io/release/{version}/bin/linux/{arch}/kubectl"
HOMEBREW_INSTALL = (
    '/bin/bash -c "$(curl -fsSL '
    'https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
)
PODMAN_DOCS = "https://podman.io/getting-started/installation"
KUBECTL_DOCS = "https://kubernetes.io/docs/tasks/tools/"
#: The same winget IDs ``setup.py`` uses on Windows.
WINGET_PACKAGES = {
    "oc": "RedHat.OpenShift-Client",
    "kubectl": "Kubernetes.kubectl",
    "podman": "RedHat.Podman",
}
_ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
_OC_MAC_SUFFIX = {"arm64": "mac-arm64", "aarch64": "mac-arm64", "x86_64": "mac", "amd64": "mac"}


@dataclass
class InstallOutcome:
    """What one tool's install attempt ended as: ``installed``, ``manual`` or ``failed``."""

    tool: str
    status: str
    detail: str = ""

    def as_dict(self) -> Dict[str, str]:
        return {"tool": self.tool, "status": self.status, "detail": self.detail}


def _which(which: Optional[Callable[[str], Optional[str]]], name: str) -> Optional[str]:
    return (which or shutil.which)(name)


def install_bin_dir(ctx: Any) -> Path:
    home = ctx.env.get("HOME") or str(Path.home())
    return Path(home) / ".local" / "bin"


def _path_note(ctx: Any, bin_dir: Path) -> str:
    """install.sh's warning: the directory may not be on this shell's PATH yet."""
    entries = (ctx.env.get("PATH") or os.environ.get("PATH", "")).split(os.pathsep)
    if str(bin_dir) in entries:
        return ""
    return f'Add {bin_dir} to PATH: export PATH="{bin_dir}:$PATH"'


def _download(ctx: Any, url: str, dest: Path) -> None:
    result = ctx.runner.run(curl_argv(url, str(dest)))
    if not result.ok:
        raise download_failed(url.rsplit("/", 1)[-1], url)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verify(archive: Path, sums: Path) -> None:
    parts = sums.read_text(encoding="utf-8").split()
    if not parts:
        # A truncated mirror response must not crash with IndexError mid-install.
        raise AapDemoError(
            "Checksum file is empty",
            hint="The mirror returned no checksum; retry, or install the tool manually.",
        )
    expected = parts[0]
    actual = _sha256(archive)
    if expected != actual:
        raise AapDemoError(
            "Download checksum did not match",
            hint=f"Expected {expected}, got {actual}. The file may be corrupt; retry.",
        )


def _run_pkg(ctx: Any, argv: List[str], tool: str) -> List[InstallOutcome]:
    result = ctx.runner.run(argv, check=False)
    if result.ok:
        return [InstallOutcome(tool, "installed", " ".join(argv))]
    detail = (result.stderr or "").strip().splitlines()
    fallback = f"`{' '.join(argv)}` exited {result.returncode}"
    return [InstallOutcome(tool, "failed", detail[-1] if detail else fallback)]


def _manual(tool: str, detail: str) -> List[InstallOutcome]:
    return [InstallOutcome(tool, "manual", detail)]


def _winget(
    ctx: Any, tool: str, which: Optional[Callable[[str], Optional[str]]]
) -> List[InstallOutcome]:
    winget = _which(which, "winget")
    if not winget:
        return _manual(tool, "winget was not found; install from the vendor's site.")
    return _run_pkg(
        ctx,
        [
            winget,
            "install",
            "--id",
            WINGET_PACKAGES[tool],
            "-e",
            "--source",
            "winget",
            "--accept-package-agreements",
            "--accept-source-agreements",
            "--disable-interactivity",
        ],
        tool,
    )


def install_clients(
    ctx: Any,
    *,
    system: Optional[str] = None,
    machine: Optional[str] = None,
    which: Optional[Callable[[str], Optional[str]]] = None,
) -> List[InstallOutcome]:
    """The ``kubectl``/``oc`` client, by the platform's best source (install.sh's logic)."""
    system = system or platform.system()
    machine = machine or platform.machine()
    if system == "Darwin":
        return _install_macos_clients(ctx, machine, which)
    if system == "Linux":
        return _install_linux_kubectl(ctx, machine)
    if system == "Windows":
        return _winget(ctx, "oc", which) + _winget(ctx, "kubectl", which)
    return _manual(
        "kubectl or oc",
        f"Unsupported platform {system}; see {KUBECTL_DOCS}",
    )


def _install_macos_clients(
    ctx: Any, machine: str, which: Optional[Callable[[str], Optional[str]]]
) -> List[InstallOutcome]:
    suffix = _OC_MAC_SUFFIX.get(machine)
    if suffix is None:
        return _manual("kubectl or oc", f"Unsupported architecture {machine}; see {KUBECTL_DOCS}")
    url = OC_MIRROR.format(suffix=suffix)
    bin_dir = install_bin_dir(ctx)
    installed: List[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        archive = work / "client.tar.gz"
        _download(ctx, url, archive)
        sums = work / "client.sha256"
        try:
            _download(ctx, url + ".sha256", sums)
        except AapDemoError:
            # Never install or remove quarantine from an unverified download.
            if _which(which, "brew"):
                return _run_pkg(ctx, ["brew", "install", "kubernetes-cli"], "kubectl or oc")
            return _manual(
                "kubectl or oc",
                f"Checksum unavailable. Install a verified client from {KUBECTL_DOCS}",
            )
        _verify(archive, sums)
        members = _extract(archive, work, ("oc", "kubectl"))
        for name in members:
            source = work / name
            target = bin_dir / name
            bin_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            target.chmod(0o755)
            # The mirror archive can carry macOS quarantine metadata; clear it
            # only after the checksum passed so Gatekeeper accepts the client.
            if _which(which, "xattr"):
                ctx.runner.run(["xattr", "-d", "com.apple.quarantine", str(target)])
            installed.append(name)
    if "kubectl" not in installed:
        if _which(which, "brew"):
            return _run_pkg(ctx, ["brew", "install", "kubernetes-cli"], "kubectl or oc")
        return _manual(
            "kubectl or oc",
            f"The archive carried no kubectl and Homebrew is missing: {HOMEBREW_INSTALL}",
        )
    note = _path_note(ctx, bin_dir)
    detail = f"{', '.join(installed)} to {bin_dir}. {note}".strip()
    return [InstallOutcome("kubectl or oc", "installed", detail)]


def _install_linux_kubectl(ctx: Any, machine: str) -> List[InstallOutcome]:
    arch = _ARCH.get(machine)
    if arch is None:
        return _manual("kubectl or oc", f"Unsupported architecture {machine}; see {KUBECTL_DOCS}")
    base = KUBECTL_MIRROR.format(version=KUBECTL_VERSION, arch=arch)
    bin_dir = install_bin_dir(ctx)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        archive = work / "kubectl"
        sums = work / "kubectl.sha256"
        # dl.k8s.io always publishes the checksum, and #514 requires verifying
        # downloads made without a package manager, so this one is mandatory.
        _download(ctx, base, archive)
        _download(ctx, base + ".sha256", sums)
        _verify(archive, sums)
        target = bin_dir / "kubectl"
        bin_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(archive, target)
        target.chmod(0o755)
    note = _path_note(ctx, bin_dir)
    detail = f"kubectl {KUBECTL_VERSION} to {target}. {note}".strip()
    return [InstallOutcome("kubectl or oc", "installed", detail)]


def _extract(archive: Path, dest: Path, names: tuple) -> List[str]:
    """Copy the named members out of a tarball, ignoring directory entries."""
    found: List[str] = []
    with tarfile.open(archive) as tar:
        available = {member.name.rsplit("/", 1)[-1]: member for member in tar.getmembers()}
        for name in names:
            member = available.get(name)
            if member is None or not member.isfile():
                continue
            handle = tar.extractfile(member)
            if handle is None:
                continue
            (dest / name).write_bytes(handle.read())
            found.append(name)
    return found


def install_podman(
    ctx: Any,
    *,
    system: Optional[str] = None,
    which: Optional[Callable[[str], Optional[str]]] = None,
) -> List[InstallOutcome]:
    """podman from the platform package manager; CRC's VMs need it."""
    system = system or platform.system()
    if system == "Darwin":
        if _which(which, "brew"):
            return _run_pkg(ctx, ["brew", "install", "podman"], "podman")
        return _manual("podman", f"Homebrew is required: {HOMEBREW_INSTALL}")
    if system == "Linux":
        if _which(which, "dnf"):
            return _run_pkg(ctx, ["sudo", "dnf", "install", "-y", "podman"], "podman")
        if _which(which, "apt-get"):
            return _run_pkg(ctx, ["sudo", "apt-get", "install", "-y", "podman"], "podman")
        return _manual("podman", f"No dnf or apt-get found; see {PODMAN_DOCS}")
    if system == "Windows":
        return _winget(ctx, "podman", which)
    return _manual("podman", f"Unsupported platform {system}; see {PODMAN_DOCS}")


def install_crc(
    ctx: Any, *, which: Optional[Callable[[str], Optional[str]]] = None
) -> List[InstallOutcome]:
    """Delegate to the managed CRC release installer, checksum and manual fallback included."""
    from aap_demo.infra import crc as infra_crc

    try:
        infra_crc.ensure_managed_crc(ctx, which=which or shutil.which)
    except (AapDemoError, OSError) as exc:
        return [InstallOutcome("crc", "failed", getattr(exc, "message", str(exc)))]
    return [InstallOutcome("crc", "installed", "the pinned release, verified and installed")]
