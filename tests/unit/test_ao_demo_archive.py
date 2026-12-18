"""The demo archive is extracted without following links (ADR-045)."""

from __future__ import annotations

import io
import tarfile
import warnings
from pathlib import Path

import pytest

from aap_demo.addons.ao.demos import import_demos


def test_only_the_public_demo_repository_uses_github_download_host() -> None:
    ref = "abcc1a1482a"
    assert import_demos.archive_url(import_demos.UPSTREAM_REPOSITORY + ".git", ref) == (
        f"https://codeload.github.com/ansible-tmm/aap-orchestrator-demos/tar.gz/{ref}"
    )
    mirror = "https://git.example.org/team/demos"
    assert import_demos.archive_url(mirror + ".git/", ref) == f"{mirror}/archive/{ref}.tar.gz"


@pytest.mark.parametrize("empty_file", [True, False])
def test_download_retries_connection_refusals_and_requires_output(
    monkeypatch, tmp_path, empty_file
) -> None:
    destination = tmp_path / "demos.tar.gz"

    def fake_curl(argv, **kwargs):
        assert argv[argv.index("--retry") + 1] == "3"
        assert "--retry-connrefused" in argv
        assert kwargs["timeout"] == import_demos.DOWNLOAD_TIMEOUT
        if empty_file:
            destination.touch()

    monkeypatch.setattr(import_demos.subprocess, "run", fake_curl)
    with pytest.raises(RuntimeError, match="no demo archive"):
        import_demos.download_archive("https://example.invalid/demos.tar.gz", destination)


def _archive(path: Path, *, extra: str | None = None) -> None:
    with tarfile.open(path, "w:gz") as archive:
        data = b"{}"
        info = tarfile.TarInfo("repo/demos/ao/flow.json")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
        if extra == "symlink":
            evil = tarfile.TarInfo("repo/symlink")
            evil.type = tarfile.SYMTYPE
            evil.linkname = "/tmp"
            archive.addfile(evil)
        elif extra == "hardlink":
            evil = tarfile.TarInfo("repo/hardlink")
            evil.type = tarfile.LNKTYPE
            evil.linkname = "repo/demos/ao/flow.json"
            archive.addfile(evil)
        elif extra == "device":
            evil = tarfile.TarInfo("repo/device")
            evil.type = tarfile.FIFOTYPE
            archive.addfile(evil)
        elif extra == "traversal":
            evil = tarfile.TarInfo("../escape")
            evil.size = len(data)
            archive.addfile(evil, io.BytesIO(data))


def _workflow_sources(monkeypatch, tmp_path, source: Path):
    monkeypatch.setattr(
        import_demos, "download_archive", lambda _url, dest: dest.write_bytes(source.read_bytes())
    )
    return import_demos.workflow_sources(None, "https://example.test/repo", "main")


def test_extractall_uses_data_filter_when_available(monkeypatch, tmp_path) -> None:
    if not hasattr(tarfile, "data_filter"):
        pytest.skip("this Python runtime does not provide tarfile extraction filters")

    source = tmp_path / "upstream.tar.gz"
    _archive(source)
    original_extractall = tarfile.TarFile.extractall
    calls = []

    def record_extractall(self, *args, **kwargs):
        calls.append(kwargs.copy())
        return original_extractall(self, *args, **kwargs)

    monkeypatch.setattr(tarfile.TarFile, "extractall", record_extractall)
    with _workflow_sources(monkeypatch, tmp_path, source) as root:
        assert (root / "demos" / "ao" / "flow.json").read_text() == "{}"
    assert calls[0]["filter"] == "data"


class _LegacyTarfile:
    """Stands in for a Python older than 3.12: no ``data_filter`` symbol.

    Deleting ``tarfile.data_filter`` from the real module does not work on
    Python 3.14+, where ``TarFile.extractall()`` resolves the module-level
    symbol itself even when the caller omits ``filter`` (#508).
    """

    def __getattr__(self, name: str):
        if name == "data_filter":
            raise AttributeError(name)
        return getattr(tarfile, name)


def test_safe_archive_uses_legacy_extractall_without_filter_support(monkeypatch, tmp_path) -> None:
    source = tmp_path / "upstream.tar.gz"
    _archive(source)
    original_extractall = tarfile.TarFile.extractall
    calls = []

    def record_extractall(self, *args, **kwargs):
        calls.append(kwargs.copy())
        return original_extractall(self, *args, **kwargs)

    monkeypatch.setattr(import_demos, "tarfile", _LegacyTarfile())
    monkeypatch.setattr(tarfile.TarFile, "extractall", record_extractall)
    with warnings.catch_warnings():
        # Some system Python builds warn when this legacy compatibility path
        # calls extractall without a filter argument.
        warnings.filterwarnings(
            "ignore",
            message="The default behavior of tarfile extraction has been changed",
            category=RuntimeWarning,
        )
        with _workflow_sources(monkeypatch, tmp_path, source) as root:
            assert (root / "demos" / "ao" / "flow.json").read_text() == "{}"
    assert "filter" not in calls[0]


@pytest.mark.parametrize("extra", ["symlink", "hardlink", "device"])
def test_links_and_devices_in_the_archive_are_refused(monkeypatch, tmp_path, extra: str) -> None:
    source = tmp_path / "upstream.tar.gz"
    _archive(source, extra=extra)
    sources = _workflow_sources(monkeypatch, tmp_path, source)
    with pytest.raises(RuntimeError, match="link or device"):
        with sources:
            pass


def test_archive_paths_outside_extraction_directory_are_refused(monkeypatch, tmp_path) -> None:
    source = tmp_path / "upstream.tar.gz"
    _archive(source, extra="traversal")
    sources = _workflow_sources(monkeypatch, tmp_path, source)
    with pytest.raises(RuntimeError, match="unsafe path"):
        with sources:
            pass


def test_regular_archive_is_extracted(monkeypatch, tmp_path) -> None:
    source = tmp_path / "upstream.tar.gz"
    _archive(source)
    sources = _workflow_sources(monkeypatch, tmp_path, source)
    with sources as root:
        assert (root / "demos" / "ao" / "flow.json").is_file()
