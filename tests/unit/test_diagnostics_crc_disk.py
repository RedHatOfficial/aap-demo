"""``diagnostics/crc_disk.py``: the "CRC disk usage" section of ``aap-demo diagnose``."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, List, Optional

from aap_demo.diagnostics import checks as diagnose_checks
from aap_demo.diagnostics import crc_disk
from aap_demo.diagnostics.checks import _Recorder
from aap_demo.exec.runner import FakeRunner
from aap_demo.infra import crc_disk as infra_disk

GIB = 1024**3


def _file(path: Path, size: int) -> Path:
    """A sparse file of ``size`` bytes: measured, never written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    os.truncate(str(path), size)
    return path


def _usage(
    tmp_path: Path, *, cache_versions: Iterable[str] = (), log_bytes: int = 0
) -> infra_disk.DirUsage:
    bundles = []
    total = 0
    cache_bytes = 0
    for version in cache_versions:
        path = _file(
            tmp_path / ".crc" / "cache" / f"crc_microshift_vfkit_{version}_arm64.crcbundle",
            2 * GIB,
        )
        bundles.append(
            infra_disk.BundleFile(name=path.name, path=path, bytes=2 * GIB, version=version)
        )
        total += 2 * GIB
        cache_bytes += 2 * GIB
    if log_bytes:
        _file(tmp_path / ".crc" / "machines" / "crc" / "vfkit.log", log_bytes)
        total += log_bytes
    return infra_disk.DirUsage(
        crc_dir=tmp_path / ".crc",
        exists=True,
        total_bytes=total,
        cache_bytes=cache_bytes,
        log_bytes=log_bytes,
        bundles=tuple(sorted(bundles, key=lambda bundle: bundle.name)),
    )


def _probe(
    tmp_path: Path,
    usage: infra_disk.DirUsage,
    *,
    free: Optional[int] = 500 * GIB,
    in_use: Iterable[str] = (),
    limit: int = 50 * GIB,
    floor: int = 10 * GIB,
) -> crc_disk.DiskProbe:
    return crc_disk.DiskProbe(
        home=tmp_path,
        usage=lambda: usage,
        free_bytes=lambda: free,
        in_use=lambda: set(in_use),
        dir_limit_bytes=limit,
        min_free_bytes=floor,
    )


def _messages(rec: _Recorder) -> List[str]:
    return [check.message for check in rec.section.checks]


def test_reports_sizes_and_names_unused_bundles(tmp_path: Path) -> None:
    usage = _usage(tmp_path, cache_versions=["4.22.13", "4.21.0"], log_bytes=4096)
    rec = _Recorder()

    findings = crc_disk.check(_probe(tmp_path, usage, in_use=["4.22.13"]), rec)

    messages = _messages(rec)
    assert any("~/.crc uses 4.0 GiB" in message for message in messages)
    assert any("4.0 GiB cache, 4096 B logs, 0 B machines" in message for message in messages)
    assert any("Unused bundle" in message and "4.21.0" in message for message in messages)
    assert any(
        message.startswith("To free this space: rm ~/.crc/cache/crc_microshift_vfkit_4.21.0")
        for message in messages
    )
    assert [bundle.version for bundle in findings.unused] == ["4.21.0"]
    assert rec.warnings == 1
    assert rec.issues == 0


def test_absent_directory_is_informational_only(tmp_path: Path) -> None:
    usage = infra_disk.DirUsage(crc_dir=tmp_path / ".crc", exists=False)
    rec = _Recorder()

    findings = crc_disk.check(_probe(tmp_path, usage), rec)

    assert _messages(rec) == ["No ~/.crc directory yet; nothing to measure"]
    assert rec.issues == 0
    assert rec.warnings == 0
    assert findings.exists is False


def test_over_limit_and_low_free_both_warn(tmp_path: Path) -> None:
    # 2 GiB bundle + 4 KiB log: just over the 2 GiB limit, which counts as over.
    usage = _usage(tmp_path, cache_versions=["4.22.13"], log_bytes=4096)
    rec = _Recorder()

    findings = crc_disk.check(
        _probe(tmp_path, usage, free=4 * GIB, in_use=["4.22.13"], limit=2 * GIB), rec
    )

    messages = _messages(rec)
    assert any("over the 2.0 GiB limit (CRC_DIR_SIZE_LIMIT_GB)" in message for message in messages)
    assert any(
        "Only 4.0 GiB free" in message and "CRC_MIN_FREE_DISK_GB" in message for message in messages
    )
    assert findings.over_limit is True
    assert findings.low_free is True
    assert rec.warnings == 2


def test_zero_disables_a_threshold(tmp_path: Path) -> None:
    usage = _usage(tmp_path, cache_versions=["4.22.13"])
    rec = _Recorder()

    crc_disk.check(_probe(tmp_path, usage, free=1, in_use=["4.22.13"], limit=0, floor=0), rec)

    assert rec.warnings == 0


def test_unreadable_free_space_is_informational(tmp_path: Path) -> None:
    usage = _usage(tmp_path, cache_versions=["4.22.13"])
    rec = _Recorder()

    crc_disk.check(_probe(tmp_path, usage, free=None, in_use=["4.22.13"]), rec)

    assert "Could not read the free disk space" in _messages(rec)
    assert rec.warnings == 0


def test_a_stopped_vms_bundle_still_counts_as_in_use(tmp_path: Path) -> None:
    """CRC stopped: the in-use set comes from the machine config; no runner is involved."""
    _file(tmp_path / ".crc" / "cache" / "crc_microshift_vfkit_4.22.13_arm64.crcbundle", 2 * GIB)
    _file(tmp_path / ".crc" / "cache" / "crc_microshift_vfkit_4.21.0_arm64.crcbundle", 2 * GIB)
    machine = tmp_path / ".crc" / "machines" / "crc"
    machine.mkdir(parents=True)
    (machine / "config.json").write_text(
        '{"Driver": {"BundleName": "crc_microshift_vfkit_4.22.13_arm64.crcbundle"}}'
    )

    usage = infra_disk.collect(tmp_path)
    in_use = infra_disk.in_use_versions(tmp_path)
    rec = _Recorder()

    findings = crc_disk.check(_probe(tmp_path, usage, in_use=in_use), rec)

    messages = _messages(rec)
    assert any("Unused bundle" in message and "4.21.0" in message for message in messages)
    assert not any(
        "crc_microshift_vfkit_4.22.13_arm64.crcbundle (" in message for message in messages
    )
    assert [bundle.version for bundle in findings.unused] == ["4.21.0"]


def test_run_puts_the_disk_section_before_the_cluster(fake_runner: FakeRunner) -> None:
    fake_runner.fail("kubectl cluster-info")
    usage = infra_disk.DirUsage(crc_dir=Path("/nowhere/.crc"), exists=False)
    probe = crc_disk.DiskProbe(
        home=Path("/nowhere"),
        usage=lambda: usage,
        free_bytes=lambda: None,
        in_use=lambda: set(),
        dir_limit_bytes=0,
        min_free_bytes=0,
    )

    report = diagnose_checks.run(fake_runner, "aap-operator", disk=probe)

    assert [section.name for section in report.sections] == ["CRC disk usage", "Cluster"]
