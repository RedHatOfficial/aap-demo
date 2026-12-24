"""Sizes and the bundle inventory of the OpenShift Local directory (``~/.crc``).

Two read-only callers (issue #287): ``aap-demo diagnose`` reports what the
directory holds (see :mod:`aap_demo.diagnostics.crc_disk`), and ``aap-demo
create`` warns before it spends more disk. Nothing here deletes: aap-demo
reports and names the command that frees the space; the user runs it.
"""

from __future__ import annotations

import math
import os
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, List, Mapping, Optional, Set, Tuple

from aap_demo.core.errors import AapDemoError
from aap_demo.core.paths import display_path
from aap_demo.infra import crc as infra_crc
from aap_demo.infra import ocp_version

GIB = 1024 * 1024 * 1024
MIB = 1024 * 1024

#: Warn when all of ``~/.crc`` grows past this size (``CRC_DIR_SIZE_LIMIT_GB``).
DEFAULT_DIR_LIMIT_GB = 50.0
#: Warn when the disk holding ``~/.crc`` has less space free (``CRC_MIN_FREE_DISK_GB``).
DEFAULT_MIN_FREE_GB = 10.0

DIR_LIMIT_ENV = "CRC_DIR_SIZE_LIMIT_GB"
MIN_FREE_ENV = "CRC_MIN_FREE_DISK_GB"

#: ``crc version`` is a probe, not work: bound it so a wedged CLI cannot
#: stall create or diagnose.
CRC_VERSION_TIMEOUT_SECONDS = 10.0

#: The version inside a bundle name, as in
#: ``crc_microshift_vfkit_4.22.13_arm64.crcbundle``.
_BUNDLE_VERSION_RE = re.compile(
    r"crc_microshift_[a-zA-Z0-9-]+_(\d+\.\d+\.\d+)_[a-zA-Z0-9-]+\.crcbundle"
)


@dataclass(frozen=True)
class BundleFile:
    """One cached bundle, with the version its name carries (``None`` when it has none)."""

    name: str
    path: Path
    bytes: int
    version: Optional[str]


@dataclass(frozen=True)
class DirUsage:
    """What :func:`collect` measured. Unreadable parts count as zero bytes."""

    crc_dir: Path
    exists: bool
    total_bytes: int = 0
    cache_bytes: int = 0
    log_bytes: int = 0
    machines_bytes: int = 0
    bundles: Tuple[BundleFile, ...] = ()


def collect(home: Path) -> DirUsage:
    """Measure ``~/.crc``: total, cache, logs, machines, and the cached bundles.

    Reads sizes only, and works whether CRC is running or not. Symlinks are
    skipped rather than followed, so a link cannot point the walk outside the
    directory.
    """
    crc_dir = Path(home) / ".crc"
    if crc_dir.is_symlink() or not crc_dir.is_dir():
        return DirUsage(crc_dir=crc_dir, exists=False)

    total = cache = logs = machines = 0
    bundles: List[BundleFile] = []
    for root, _dirnames, filenames in os.walk(str(crc_dir), followlinks=False):
        root_path = Path(root)
        parts = root_path.relative_to(crc_dir).parts
        top = parts[0] if parts else ""
        bundle_dir = top == "cache" and len(parts) == 1
        for name in filenames:
            path = root_path / name
            try:
                if path.is_symlink():
                    continue
                size = path.stat().st_size
            except OSError:
                continue
            total += size
            if name.endswith(".log"):
                logs += size
            elif top == "cache":
                cache += size
            elif top == "machines":
                machines += size
            if bundle_dir and name.endswith(".crcbundle"):
                bundles.append(
                    BundleFile(name=name, path=path, bytes=size, version=_bundle_version(name))
                )
    bundles.sort(key=lambda bundle: bundle.name)
    return DirUsage(
        crc_dir=crc_dir,
        exists=True,
        total_bytes=total,
        cache_bytes=cache,
        log_bytes=logs,
        machines_bytes=machines,
        bundles=tuple(bundles),
    )


def _bundle_version(name: str) -> Optional[str]:
    match = _BUNDLE_VERSION_RE.fullmatch(name)
    return match.group(1) if match else None


def free_disk_bytes(home: Path) -> Optional[int]:
    """Free bytes on the filesystem holding ``home``, or ``None`` when unreadable."""
    try:
        return shutil.disk_usage(str(home)).free
    except OSError:
        return None


def format_bytes(size: int) -> str:
    """``"46.2 GiB"``, ``"512 MiB"``, or ``"9216 B"``."""
    if size >= GIB:
        return f"{size / GIB:.1f} GiB"
    if size >= MIB:
        return f"{size // MIB} MiB"
    return f"{size} B"


def in_use_versions(
    home: Path, *, crc_version_output: Optional[str] = None, requested: Iterable[str] = ()
) -> Optional[Set[str]]:
    """The versions to keep, or None when live use cannot be ruled out.

    Three optional sources: the bundle the VM was built from (read from the
    machine config, so a stopped VM still counts), the bundle the installed
    ``crc`` ships (from ``crc version`` output), and explicitly requested
    versions (``CRC_VERSION``/``crc.version`` or ``--ocp-version``/
    ``crc.ocp_version``).
    """
    versions: Set[str] = set()
    vm_version = infra_crc.machine_bundle_version(Path(home))
    if vm_version:
        versions.add(vm_version)
    elif (home / ".crc" / "machines" / "crc").exists():
        return None
    bundled = infra_crc.bundled_microshift_version(crc_version_output or "")
    if crc_version_output is not None and not bundled:
        return None
    if bundled:
        versions.add(bundled)
    for value in requested:
        value = str(value or "").strip()
        if value:
            versions.add(value)
    return versions


def version_in_use(bundle_version: Optional[str], in_use: Iterable[str]) -> bool:
    """True when a bundle's version is one to keep.

    Matching follows :func:`aap_demo.infra.ocp_version.matches`: ``4`` keeps
    any 4.x bundle, ``4.22`` keeps 4.22.z, and an exact version only itself.
    A bundle whose name carries no version is kept, because the report must
    never name a bundle that is in use.
    """
    if not bundle_version:
        return True
    for wanted in in_use:
        wanted = str(wanted or "").strip()
        if not wanted:
            continue
        try:
            if ocp_version.matches(wanted, bundle_version):
                return True
        except AapDemoError:
            continue
    return False


def unused_bundles(usage: DirUsage, in_use: Optional[Iterable[str]]) -> Tuple[BundleFile, ...]:
    """Cached bundles no in-use version needs. Safe with CRC stopped."""
    if in_use is None:
        return ()
    wanted = tuple(in_use)
    return tuple(bundle for bundle in usage.bundles if not version_in_use(bundle.version, wanted))


def crc_version_output(runner: Any) -> str:
    """``crc version`` output, or ``""`` when crc is missing or the probe fails.

    A probe failure must not stop create or diagnose, so anything the runner
    raises counts as no output.
    """
    try:
        result = runner.run(["crc", "version"], timeout=CRC_VERSION_TIMEOUT_SECONDS)
    except Exception:  # a probe, never fatal
        return ""
    if not getattr(result, "ok", False):
        return ""
    return str(getattr(result, "stdout", "") or "")


def remove_command(paths: Iterable[Path], home: Path) -> str:
    """The ``rm`` line that frees the named bundles, and nothing else.

    Leave the home prefix expandable and quote the rest as one shell word.
    """
    shown = []
    for path in paths:
        text = display_path(Path(path), home)
        shown.append("~/" + shlex.quote(text[2:]) if text.startswith("~/") else shlex.quote(text))
    return "rm " + " ".join(shown)


def dir_limit_bytes(env: Optional[Mapping[str, str]] = None) -> int:
    """The ``CRC_DIR_SIZE_LIMIT_GB`` threshold in bytes; 0 disables the check."""
    return int(_env_gib(env, DIR_LIMIT_ENV, DEFAULT_DIR_LIMIT_GB) * GIB)


def min_free_bytes(env: Optional[Mapping[str, str]] = None) -> int:
    """The ``CRC_MIN_FREE_DISK_GB`` floor in bytes; 0 disables the check."""
    return int(_env_gib(env, MIN_FREE_ENV, DEFAULT_MIN_FREE_GB) * GIB)


def _env_gib(env: Optional[Mapping[str, str]], name: str, default_gb: float) -> float:
    """A positive GiB setting as a float.

    A blank or unparseable value keeps the default; ``0`` disables the check.
    """
    raw = str((env or {}).get(name, "") or "").strip()
    if not raw:
        return default_gb
    try:
        value = float(raw)
    except ValueError:
        return default_gb
    if not math.isfinite(value * GIB):
        return default_gb
    return max(value, 0.0)
