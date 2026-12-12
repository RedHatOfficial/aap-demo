"""Host facts: one reader per fact, an OS-specific one only where needed."""

from __future__ import annotations

import pytest

from aap_demo.core import host


@pytest.mark.parametrize("system", ["Linux", "Darwin", "Windows"])
def test_cpus_are_read_the_same_way_everywhere(monkeypatch, system) -> None:
    monkeypatch.setattr(host.os, "cpu_count", lambda: 12)
    monkeypatch.setitem(host.MEMORY_READERS, "Windows", lambda: 1)
    monkeypatch.setattr(host, "_sysconf_memory_mb", lambda: 1)
    assert host.resources(system)[0] == 12


def test_unknown_cpu_count_is_zero(monkeypatch) -> None:
    monkeypatch.setattr(host.os, "cpu_count", lambda: None)
    assert host.cpu_count() == 0


@pytest.mark.parametrize(("system", "expected"), [("Linux", 2), ("Darwin", 2), ("Windows", 3)])
def test_memory_uses_sysconf_unless_the_os_has_its_own_reader(
    monkeypatch, system, expected
) -> None:
    monkeypatch.setattr(host, "_sysconf_memory_mb", lambda: 2)
    monkeypatch.setitem(host.MEMORY_READERS, "Windows", lambda: 3)
    assert host.memory_mb(system) == expected


def test_sysconf_memory_is_pages_times_page_size(monkeypatch) -> None:
    values = {"SC_PHYS_PAGES": 4 * 1024 * 1024, "SC_PAGE_SIZE": 4096}
    monkeypatch.setattr(host.os, "sysconf", lambda name: values[name], raising=False)
    assert host._sysconf_memory_mb() == 16384


def test_missing_sysconf_reads_as_unknown(monkeypatch) -> None:
    def missing(_name):
        raise ValueError("unrecognized configuration name")

    monkeypatch.setattr(host.os, "sysconf", missing, raising=False)
    assert host._sysconf_memory_mb() == 0


@pytest.mark.parametrize(("system", "expected"), [("Linux", 512), ("Darwin", 0), ("Windows", 0)])
def test_only_linux_swap_counts(monkeypatch, system, expected) -> None:
    monkeypatch.setitem(host.SWAP_READERS, "Linux", lambda: 512)
    assert host.swap_mb(system) == expected


def test_this_host_is_readable() -> None:
    """Runs the real reader for whatever platform the tests run on."""
    cpus, memory_mb = host.resources()
    assert cpus > 0
    assert memory_mb > 0
