"""``infra/crc_disk.py``: sizes, the bundle inventory, and the free-space command."""

from __future__ import annotations

from pathlib import Path

import pytest

from aap_demo.exec.runner import FakeRunner
from aap_demo.infra import crc_disk


def _file(path: Path, size: int) -> Path:
    """Keep fixtures small even on filesystems without sparse files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    assert size <= 65536
    path.write_bytes(bytes(size))
    return path


def _bundle(home: Path, version: str, size: int = 1024) -> Path:
    return _file(home / ".crc" / "cache" / f"crc_microshift_vfkit_{version}_arm64.crcbundle", size)


def test_collect_measures_the_directory_without_reading_it(tmp_path: Path) -> None:
    cache = _bundle(tmp_path, "4.22.13", 2 * 1024)
    _file(tmp_path / ".crc" / "machines" / "crc" / "disk.img", 3 * 1024)
    _file(tmp_path / ".crc" / "machines" / "crc" / "vfkit.log", 4096)
    _file(tmp_path / ".crc" / "daemon.log", 2048)

    usage = crc_disk.collect(tmp_path)

    assert usage.exists is True
    assert usage.total_bytes == 5 * 1024 + 4096 + 2048
    assert usage.cache_bytes == 2 * 1024
    assert usage.log_bytes == 4096 + 2048
    assert usage.machines_bytes == 3 * 1024
    assert [b.name for b in usage.bundles] == [cache.name]
    assert usage.bundles[0].version == "4.22.13"
    assert usage.bundles[0].path == cache


def test_collect_of_a_missing_directory_reports_absent(tmp_path: Path) -> None:
    usage = crc_disk.collect(tmp_path / "nowhere")

    assert usage.exists is False
    assert usage.total_bytes == 0
    assert usage.bundles == ()


def test_unused_bundles_need_the_vm_bundle_even_when_crc_is_stopped(tmp_path: Path) -> None:
    """CRC stopped: the in-use set still comes from the machine config, no runner."""
    keep = _bundle(tmp_path, "4.22.13")
    old = _bundle(tmp_path, "4.21.0")
    machine = tmp_path / ".crc" / "machines" / "crc"
    machine.mkdir(parents=True)
    (machine / "config.json").write_text(
        '{"Driver": {"BundleName": "crc_microshift_vfkit_4.22.13_arm64.crcbundle"}}'
    )

    usage = crc_disk.collect(tmp_path)
    in_use = crc_disk.in_use_versions(tmp_path)

    assert in_use == {"4.22.13"}
    assert crc_disk.unused_bundles(usage, in_use) == (
        crc_disk.BundleFile(name=old.name, path=old, bytes=old.stat().st_size, version="4.21.0"),
    )
    assert keep.exists() and old.exists()


def test_requested_versions_keep_their_bundles(tmp_path: Path) -> None:
    _bundle(tmp_path, "4.22.13")
    _bundle(tmp_path, "4.22.14")
    usage = crc_disk.collect(tmp_path)

    in_use = crc_disk.in_use_versions(tmp_path, requested=["4.22.14"])

    assert [b.name for b in crc_disk.unused_bundles(usage, in_use)] == [
        "crc_microshift_vfkit_4.22.13_arm64.crcbundle"
    ]
    assert crc_disk.version_in_use("4.22.14", ["4.22"]) is True
    assert crc_disk.version_in_use("4.23.0", ["4.22"]) is False
    assert crc_disk.version_in_use("4.22.14", ["not a version"]) is False


def test_a_bundle_with_no_version_in_its_name_is_never_named(tmp_path: Path) -> None:
    mystery = _file(tmp_path / ".crc" / "cache" / "mystery.crcbundle", 10)
    usage = crc_disk.collect(tmp_path)

    assert crc_disk.unused_bundles(usage, set()) == ()
    assert mystery.exists()


def test_crc_version_output_reads_the_installed_crc_version() -> None:
    runner = FakeRunner()
    runner.ok("crc version", stdout="CRC version: 2.64.0\nMicroShift version: 4.22.13\n")

    text = crc_disk.crc_version_output(runner)

    assert "MicroShift version: 4.22.13" in text


def test_crc_version_output_is_empty_when_the_probe_fails() -> None:
    failing = FakeRunner()
    failing.fail("crc version")
    assert crc_disk.crc_version_output(failing) == ""

    unregistered = FakeRunner()
    assert crc_disk.crc_version_output(unregistered) == ""


def test_format_bytes_reports_a_readers_unit() -> None:
    assert crc_disk.format_bytes(46 * 1024**3 + 200 * 1024**2) == "46.2 GiB"
    assert crc_disk.format_bytes(512 * 1024**2) == "512 MiB"
    assert crc_disk.format_bytes(9216) == "9216 B"
    assert crc_disk.format_bytes(0) == "0 B"


def test_thresholds_come_from_the_environment() -> None:
    assert crc_disk.dir_limit_bytes({}) == 50 * 1024**3
    assert crc_disk.min_free_bytes({}) == 10 * 1024**3
    assert crc_disk.dir_limit_bytes({"CRC_DIR_SIZE_LIMIT_GB": "20"}) == 20 * 1024**3
    assert crc_disk.dir_limit_bytes({"CRC_DIR_SIZE_LIMIT_GB": "0"}) == 0
    assert crc_disk.dir_limit_bytes({"CRC_DIR_SIZE_LIMIT_GB": "huge"}) == 50 * 1024**3
    assert crc_disk.min_free_bytes({"CRC_MIN_FREE_DISK_GB": "2.5"}) == int(2.5 * 1024**3)


def test_free_disk_bytes_is_none_when_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_path: str) -> None:
        raise OSError("no such filesystem")

    monkeypatch.setattr(crc_disk.shutil, "disk_usage", boom)

    assert crc_disk.free_disk_bytes(tmp_path) is None


def test_remove_command_names_each_bundle_and_nothing_else(tmp_path: Path) -> None:
    inside = tmp_path / ".crc" / "cache" / "crc_microshift_vfkit_4.21.0_arm64.crcbundle"

    outside = tmp_path.parent / "odd name.crcbundle"
    command = crc_disk.remove_command([inside, outside], tmp_path)

    assert command == f"rm ~/.crc/cache/crc_microshift_vfkit_4.21.0_arm64.crcbundle '{outside}'"


def test_remove_command_quotes_a_home_path_with_a_space(tmp_path: Path) -> None:
    spaced = tmp_path / "odd name.crcbundle"

    assert crc_disk.remove_command([spaced], tmp_path) == "rm ~/'odd name.crcbundle'"


def test_unknown_usage_suppresses_removal_advice(tmp_path: Path) -> None:
    _bundle(tmp_path, "4.22.13")
    usage = crc_disk.collect(tmp_path)
    failed = crc_disk.in_use_versions(tmp_path, crc_version_output="")
    assert crc_disk.unused_bundles(usage, failed) == ()
    machine = tmp_path / ".crc" / "machines" / "crc"
    machine.mkdir(parents=True)
    (machine / "config.json").write_text("invalid")
    unknown = crc_disk.in_use_versions(tmp_path, crc_version_output="MicroShift version: 4.23.0")
    assert crc_disk.unused_bundles(usage, unknown) == ()


def test_only_recognized_microshift_files_are_candidates(tmp_path: Path) -> None:
    _bundle(tmp_path, "4.22.13")
    _file(tmp_path / ".crc/cache/crc_vfkit_4.21.0_arm64.crcbundle", 1)
    _file(tmp_path / ".crc/cache/crc_microshift_vfkit_4.21.0_$USER.crcbundle", 1)
    assert crc_disk.unused_bundles(crc_disk.collect(tmp_path), {"4.22.13"}) == ()


def test_nonfinite_threshold_keeps_default() -> None:
    assert crc_disk.dir_limit_bytes({"CRC_DIR_SIZE_LIMIT_GB": "inf"}) == 50 * 1024**3
