"""CRC download, checksum, and archive extraction. No network."""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import tarfile
import zipfile
from pathlib import Path

import pytest

from aap_demo.core.errors import AapDemoError, PrerequisiteError
from aap_demo.diagnostics import crc_host
from aap_demo.exec.download import CONNECT_TIMEOUT_SECONDS, SPEED_LIMIT_BYTES, SPEED_TIME_SECONDS
from aap_demo.exec.runner import CompletedCommand, FakeRunner
from aap_demo.infra import crc_install
from aap_demo.infra.crc import managed_crc_release


def _tarball() -> bytes:
    payload = b"#!/bin/sh\n"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as tar:
        info = tarfile.TarInfo("crc-linux-2.64.0-amd64/crc")
        info.size = len(payload)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _odc_header(*, name: str, mode: int, data: bytes) -> bytes:
    raw_name = name.encode() + b"\0"
    fields = [
        f"{0o070707:06o}",
        f"{0:06o}",
        f"{0:06o}",
        f"{mode:06o}",
        f"{0:06o}",
        f"{0:06o}",
        f"{1:06o}",
        f"{0:06o}",
        f"{0:011o}",
        f"{len(raw_name):06o}",
        f"{len(data):011o}",
    ]
    return "".join(fields).encode() + raw_name + data


def test_install_linux_tarball_verifies_the_checksum_and_prefers_the_binary(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path
) -> None:
    blob = _tarball()
    digest = hashlib.sha256(blob).hexdigest()
    filename = "crc-linux-amd64.tar.xz"
    app_ctx.env["HOME"] = str(tmp_path)
    app_ctx.env["AAP_DEMO_CRC_INSTALL_OS"] = "Linux"
    app_ctx.env["AAP_DEMO_CRC_INSTALL_MACHINE"] = "x86_64"

    def curl(argv):
        dest = Path(argv[argv.index("-o") + 1])
        url = argv[-1]
        if url.endswith("sha256sum.txt"):
            dest.write_text(f"{digest}  {filename}\n", encoding="utf-8")
        else:
            dest.write_bytes(blob)
        return CompletedCommand(argv=tuple(argv), returncode=0, stdout="")

    fake_runner.register("curl", curl)
    fake_runner.ok("ps -axo command=")
    install_dir = crc_install.install_managed_release(app_ctx, current=None)

    assert (install_dir / "crc").read_bytes() == b"#!/bin/sh\n"
    assert (tmp_path / ".local" / "bin" / "crc").read_bytes() == b"#!/bin/sh\n"
    assert app_ctx.env["PATH"].split(os.pathsep)[0] == str(install_dir)
    assert managed_crc_release() in str(install_dir)


def test_macos_setup_uses_the_same_crc_as_the_next_shell(
    app_ctx, fake_runner: FakeRunner, monkeypatch, tmp_path: Path
) -> None:
    def extract(ctx, archive, dest):
        (dest / "crc").write_bytes(b"crc-bin")

    # No OS override here: the lister follows the host, so both are registered.
    fake_runner.ok("ps -axo command=")
    fake_runner.ok("powershell -NoProfile -NonInteractive -Command")
    app_ctx.env["HOME"] = str(tmp_path)
    monkeypatch.setattr(crc_install, "_extract_macos_pkg", extract)
    archive = tmp_path / crc_install.archive_filename("Darwin", "arm64")
    installed = crc_install._install_from_archive(app_ctx, archive, managed_crc_release(), None)

    published = tmp_path / ".local" / "bin"
    assert installed == published
    assert (published / "crc").read_bytes() == b"crc-bin"
    assert app_ctx.env["PATH"].split(os.pathsep)[0] == str(published)
    assert app_ctx.runner.env["PATH"] == app_ctx.env["PATH"]


def test_extract_windows_msi_archive_extracts_crc_and_support_binaries(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path
) -> None:
    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w") as bundle:
        bundle.writestr("crc-windows-amd64.msi", b"verified MSI fixture")
    blob = archive_buffer.getvalue()
    archive = tmp_path / "crc-windows-installer.zip"
    archive.write_bytes(blob)
    destination = tmp_path / "extracted"
    destination.mkdir()

    def msiexec(argv):
        assert argv[1] == "/a"
        assert Path(argv[2]).suffix.lower() == ".msi"
        target_arg = next(arg for arg in argv if arg.startswith("TARGETDIR="))
        extracted_root = Path(target_arg.partition("=")[2])
        bundle_dir = extracted_root / "PFiles64" / "Red Hat OpenShift Local"
        bundle_dir.mkdir(parents=True)
        for name in (
            "crc.exe",
            "crc-admin-helper-windows.exe",
            "crc-background-launcher.exe",
        ):
            (bundle_dir / name).write_bytes(name.encode())
        return CompletedCommand(argv=tuple(argv), returncode=0, stdout="")

    fake_runner.register("msiexec.exe", msiexec)
    crc_install.extract_crc_zip(app_ctx, archive, destination)

    for name in (
        "crc.exe",
        "crc-admin-helper-windows.exe",
        "crc-background-launcher.exe",
    ):
        assert (destination / name).read_bytes() == name.encode()
    assert not fake_runner.called("curl")


def test_publish_does_not_overwrite_windows_crc_install(
    tmp_path: Path,
) -> None:
    if os.name != "nt":
        pytest.skip("Windows CRC install path")
    install_dir = tmp_path / "managed"
    install_dir.mkdir()
    (install_dir / "crc.exe").write_bytes(b"managed crc")
    system_dir = tmp_path / "system"
    system_dir.mkdir()
    current = system_dir / "crc.exe"
    current.write_bytes(b"system crc")

    crc_install._publish(install_dir, str(current), tmp_path / "home")

    assert current.read_bytes() == b"system crc"
    assert (tmp_path / "home" / ".local" / "bin" / "crc.exe").read_bytes() == b"managed crc"


def test_a_stalled_crc_download_names_the_url_and_asks_for_a_retry(app_ctx, fake_runner) -> None:
    app_ctx.env["AAP_DEMO_CRC_INSTALL_OS"] = "Linux"
    app_ctx.env["AAP_DEMO_CRC_INSTALL_MACHINE"] = "x86_64"
    fake_runner.fail("curl")

    with pytest.raises(AapDemoError, match="Failed to download CRC") as caught:
        crc_install.install_managed_release(app_ctx, current=None)

    url = crc_install.mirror_url(managed_crc_release(), "sha256sum.txt")
    assert url in (caught.value.hint or "")
    assert "Retry" in (caught.value.hint or "")
    command = fake_runner.commands[0]
    assert f"--connect-timeout {CONNECT_TIMEOUT_SECONDS}" in command
    assert f"--speed-limit {SPEED_LIMIT_BYTES}" in command
    assert f"--speed-time {SPEED_TIME_SECONDS}" in command
    assert command.endswith(url)


def test_extract_gzip_odc_unpacks_the_macos_payload_layout(tmp_path: Path) -> None:
    directory = _odc_header(name="usr/local/crc", mode=0o040755, data=b"")
    binary = _odc_header(name="usr/local/crc/crc", mode=0o100755, data=b"crc-bin")
    trailer = _odc_header(name="TRAILER!!!", mode=0, data=b"")
    payload = tmp_path / "Payload"
    payload.write_bytes(gzip.compress(directory + binary + trailer))

    dest = tmp_path / "out"
    crc_install.extract_gzip_odc(payload, dest)

    assert (dest / "usr" / "local" / "crc" / "crc").read_bytes() == b"crc-bin"


def test_remove_old_bundle_cache_deletes_only_the_named_version(tmp_path: Path) -> None:
    cache = tmp_path / ".crc" / "cache"
    cache.mkdir(parents=True)
    old = cache / "crc_microshift_vfkit_4.21.0_arm64"
    old.mkdir()
    (old / "bundle").write_text("old", encoding="utf-8")
    keep = cache / "crc_microshift_vfkit_4.22.13_arm64"
    keep.mkdir()

    assert crc_install.remove_old_bundle_cache(tmp_path, "4.21.0") == 1
    assert not old.exists()
    assert keep.is_dir()


def test_remove_old_bundle_cache_handles_readonly_windows_files(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows CRC bundle attributes")
    cache = tmp_path / ".crc" / "cache"
    old = cache / "crc_microshift_hyperv_4.22.0_amd64"
    old.mkdir(parents=True)
    private_key = old / "id_ecdsa_crc"
    private_key.write_text("private key", encoding="utf-8")
    private_key.chmod(0o444)

    assert crc_install.remove_old_bundle_cache(tmp_path, "4.22.0") == 1
    assert not old.exists()


def test_install_file_gives_the_target_a_new_inode(tmp_path: Path) -> None:
    """macOS kills a signed binary overwritten in place, with exit 137."""
    source = tmp_path / "new"
    source.write_text("new")
    dest = tmp_path / "crc"
    dest.write_text("old")
    earlier = tmp_path / "earlier"
    os.link(dest, earlier)

    crc_install._install_file(source, dest)

    assert dest.read_text() == "new"
    # A hard link to the old inode keeps the old bytes only after a rename.
    assert earlier.read_text() == "old"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["crc", "earlier", "new"]


# --- Windows: the MSI needs administrator rights, so the person chooses ---

_MSI = b"msi payload"


def _windows_zip() -> bytes:
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        msi = zipfile.ZipInfo("crc-windows-amd64.msi", date_time=(2020, 1, 1, 0, 0, 0))
        bundle.writestr(msi, _MSI)
    return buffer.getvalue()


def test_windows_zip_is_stable_across_local_times(monkeypatch) -> None:
    times = iter(((2026, 12, 14, 15, 0, 0), (2026, 12, 14, 15, 0, 2)))
    monkeypatch.setattr(zipfile.time, "localtime", lambda _timestamp: next(times))

    assert _windows_zip() == _windows_zip()


def _windows(
    app_ctx,
    fake_runner: FakeRunner,
    tmp_path: Path,
    *,
    msi_exit: int = 0,
    daemon_listing: str = "",
) -> Path:
    """A Windows host whose Program Files is under tmp_path. Returns CRC's install dir."""
    blob = _windows_zip()
    digest = hashlib.sha256(blob).hexdigest()
    filename = "crc-windows-installer.zip"
    app_ctx.env.update(
        {
            "HOME": str(tmp_path),
            "AAP_DEMO_CRC_INSTALL_OS": "Windows",
            "AAP_DEMO_CRC_INSTALL_MACHINE": "AMD64",
            "ProgramW6432": str(tmp_path / "Program Files"),
        }
    )
    installed = crc_install.windows_install_dir(app_ctx.env)

    def curl(argv):
        dest = Path(argv[argv.index("-o") + 1])
        if argv[-1].endswith("sha256sum.txt"):
            dest.write_text(f"{digest}  {filename}\n", encoding="utf-8")
        else:
            dest.write_bytes(blob)
        return CompletedCommand(argv=tuple(argv), returncode=0, stdout="")

    def powershell(argv):
        script = argv[-1]
        if "Stop-Process" in script:  # the stale-daemon stopper
            return CompletedCommand(argv=tuple(argv), returncode=0, stdout="")
        if "Win32_Process" in script:  # the process lister install and diagnose share
            return CompletedCommand(argv=tuple(argv), returncode=0, stdout=daemon_listing)
        if msi_exit in (0, 3010):
            installed.mkdir(parents=True, exist_ok=True)
            (installed / "crc.exe").write_bytes(b"MZ")
        return CompletedCommand(argv=tuple(argv), returncode=msi_exit, stdout="")

    fake_runner.register("curl", curl)
    fake_runner.register("powershell", powershell)
    return installed


def _answers(monkeypatch, *answers):
    """Script the person's answers to prompts.choose, in order."""
    queue = list(answers)
    asked = []

    def choose(question, options, *, default, read=None):
        asked.append(question)
        return queue.pop(0)

    monkeypatch.setattr(crc_install.prompts, "choose", choose)
    return asked


def test_windows_yes_runs_the_msi_elevated_and_prefers_program_files(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path
) -> None:
    installed = _windows(app_ctx, fake_runner, tmp_path)
    app_ctx.assume_yes = True

    result = crc_install.install_managed_release(
        app_ctx, current=r"C:\old\crc.exe", current_version="2.63.0"
    )

    assert result == installed
    assert app_ctx.env["PATH"].split(os.pathsep)[0] == str(installed)
    script = next(c.argv[-1] for c in reversed(fake_runner.calls) if "-Verb RunAs" in c.argv[-1])
    assert "-Verb RunAs" in script and "msiexec.exe" in script
    assert "crc-windows-amd64.msi" in script and "/passive" in script
    assert any(p.read_bytes() == _MSI for p in tmp_path.rglob("crc-windows-amd64.msi"))
    # Nothing is unpacked into the profile: the MSI owns crc.exe and its services.
    assert not (tmp_path / ".local" / "bin" / "crc.exe").exists()


def test_windows_first_install_asks_to_sign_out_before_continuing(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path
) -> None:
    _windows(app_ctx, fake_runner, tmp_path)
    app_ctx.assume_yes = True

    with pytest.raises(PrerequisiteError, match="Sign out of Windows") as caught:
        crc_install.install_managed_release(app_ctx, current=None)

    assert "crc-users" in (caught.value.hint or "")
    assert "aap-demo create" in (caught.value.hint or "")


def test_windows_restart_required_also_stops_for_a_sign_in(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path
) -> None:
    _windows(app_ctx, fake_runner, tmp_path, msi_exit=3010)
    app_ctx.assume_yes = True

    with pytest.raises(PrerequisiteError, match="Sign out of Windows"):
        crc_install.install_managed_release(app_ctx, current=r"C:\old\crc.exe")


def test_windows_installer_failure_points_at_its_log(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path
) -> None:
    _windows(app_ctx, fake_runner, tmp_path, msi_exit=1603)
    app_ctx.assume_yes = True

    with pytest.raises(AapDemoError, match="msiexec exit 1603") as caught:
        crc_install.install_managed_release(app_ctx, current=r"C:\old\crc.exe")

    assert "crc-msi-install.log" in (caught.value.hint or "")


def test_windows_without_a_terminal_prints_the_steps_and_downloads_nothing_big(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    _windows(app_ctx, fake_runner, tmp_path)
    monkeypatch.setattr(crc_install.prompts, "can_ask", lambda env: False)

    with pytest.raises(PrerequisiteError, match="then run aap-demo create again") as caught:
        crc_install.install_managed_release(app_ctx, current=r"C:\old\crc.exe", ready=lambda: True)

    hint = caught.value.hint or ""
    release = managed_crc_release()
    assert crc_install.mirror_url(release, "crc-windows-installer.zip") in hint
    assert "Get-FileHash" in hint and hashlib.sha256(_windows_zip()).hexdigest().upper() in hint
    assert "Sign out" not in hint  # CRC was installed before
    assert not fake_runner.called("powershell")
    assert all(c.argv[-1].endswith("sha256sum.txt") for c in fake_runner.calls)


def test_windows_install_it_yourself_then_retry_continues_create(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    installed = _windows(app_ctx, fake_runner, tmp_path)
    monkeypatch.setattr(crc_install.prompts, "can_ask", lambda env: True)
    asked = _answers(monkeypatch, "2", "r", "r")
    checks = iter([False, True])

    def ready() -> bool:
        # The first retry comes before the person has run the MSI; then they run it.
        found = next(checks)
        installed.mkdir(parents=True, exist_ok=True)
        (installed / "crc.exe").write_bytes(b"MZ")
        return found

    result = crc_install.install_managed_release(
        app_ctx, current=r"C:\old\crc.exe", current_version="2.63.0", ready=ready
    )

    assert result == installed
    assert len(asked) == 3 and "retry" in asked[1]
    assert app_ctx.env["PATH"].split(os.pathsep)[0] == str(installed)
    assert not fake_runner.called("powershell")
    lines = " ".join(app_ctx.console.stdout_lines)
    assert "not installed yet" in lines and "found" in lines


def test_windows_quit_from_the_retry_prompt_stops_with_the_steps(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    _windows(app_ctx, fake_runner, tmp_path)
    monkeypatch.setattr(crc_install.prompts, "can_ask", lambda env: True)
    _answers(monkeypatch, "2", "q")

    with pytest.raises(PrerequisiteError, match="then run aap-demo create again"):
        crc_install.install_managed_release(app_ctx, current=r"C:\old\crc.exe", ready=lambda: False)


def test_windows_declined_permission_prompt_offers_install_it_yourself(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    _windows(app_ctx, fake_runner, tmp_path, msi_exit=1223)
    monkeypatch.setattr(crc_install.prompts, "can_ask", lambda env: True)
    asked = _answers(monkeypatch, "1", None)  # install now; then end of input at retry

    with pytest.raises(PrerequisiteError, match="then run aap-demo create again"):
        crc_install.install_managed_release(app_ctx, current=r"C:\old\crc.exe", ready=lambda: False)

    assert fake_runner.called("powershell")
    assert len(asked) == 2 and "retry" in asked[1]


def test_linux_never_asks_because_it_needs_no_administrator(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    def no_prompt(*_args, **_kwargs):
        raise AssertionError("Linux install must not prompt")

    monkeypatch.setattr(crc_install.prompts, "choose", no_prompt)
    blob = _tarball()
    digest = hashlib.sha256(blob).hexdigest()
    app_ctx.env.update(
        {
            "HOME": str(tmp_path),
            "AAP_DEMO_CRC_INSTALL_OS": "Linux",
            "AAP_DEMO_CRC_INSTALL_MACHINE": "x86_64",
        }
    )

    def curl(argv):
        dest = Path(argv[argv.index("-o") + 1])
        if argv[-1].endswith("sha256sum.txt"):
            dest.write_text(f"{digest}  crc-linux-amd64.tar.xz\n", encoding="utf-8")
        else:
            dest.write_bytes(blob)
        return CompletedCommand(argv=tuple(argv), returncode=0, stdout="")

    fake_runner.register("curl", curl)
    fake_runner.ok("ps -axo command=")
    install_dir = crc_install.install_managed_release(app_ctx, current=None, ready=lambda: False)
    assert (install_dir / "crc").is_file()


def test_elevated_msiexec_quotes_paths_for_powershell() -> None:
    argv = crc_install.elevated_msiexec_argv(Path("C:/Users/o'brien/crc.msi"), Path("C:/l.log"))
    script = argv[-1]
    assert argv[:4] == ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
    assert "o''brien" in script  # single quote doubled inside a PowerShell literal
    assert "catch { exit 1223 }" in script


def _listable(monkeypatch) -> None:
    """Pretend every process lister exists, so the OS under test drives the flow on any host."""
    monkeypatch.setattr(crc_host.shutil, "which", lambda name: rf"C:\fake\{name}")


def test_stop_stale_daemon_stops_a_daemon_from_another_binary_on_windows(
    app_ctx, fake_runner: FakeRunner, monkeypatch
) -> None:
    app_ctx.env["AAP_DEMO_CRC_INSTALL_OS"] = "Windows"
    _listable(monkeypatch)
    installed = Path(r"C:\Program Files\Red Hat OpenShift Local\crc.exe")
    stopper = tuple(crc_install.WINDOWS_STOPPER)
    fake_runner.register(stopper, CompletedCommand(argv=stopper, returncode=0))
    fake_runner.ok(
        "powershell -NoProfile -NonInteractive -Command",
        f'"{installed}" daemon\n"C:\\Users\\old\\crc.exe" daemon\n',
    )

    crc_install._stop_stale_daemon(app_ctx, installed)

    stops = [c for c in fake_runner.calls if c.argv == stopper]
    assert len(stops) == 1
    assert stops[0].env == {
        "AAP_STALE_CRC_PATH": r"C:\Users\old\crc.exe",
        "AAP_STALE_CRC_COMMAND": r'"C:\Users\old\crc.exe" daemon',
    }


def test_stop_stale_daemon_leaves_a_daemon_from_the_installed_binary_alone_on_windows(
    app_ctx, fake_runner: FakeRunner, monkeypatch
) -> None:
    app_ctx.env["AAP_DEMO_CRC_INSTALL_OS"] = "Windows"
    _listable(monkeypatch)
    installed = Path(r"C:\Program Files\Red Hat OpenShift Local\crc.exe")
    # normcase folds case and separators: this is the installed binary's own daemon.
    fake_runner.ok(
        "powershell -NoProfile -NonInteractive -Command",
        '"c:\\program files\\red hat openshift local\\crc.exe" daemon\n',
    )

    crc_install._stop_stale_daemon(app_ctx, installed)

    assert len(fake_runner.calls) == 1  # listed once; nothing stale to stop


def test_stop_stale_daemon_stops_a_unix_daemon_from_another_binary(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    app_ctx.env["AAP_DEMO_CRC_INSTALL_OS"] = "Linux"
    _listable(monkeypatch)
    fake_runner.ok("ps -axo command=", "/usr/local/bin/crc daemon\n/usr/bin/crc daemon\n")
    stopper = ("pkill", "-f", "^/usr/local/bin/crc[[:space:]]+daemon([[:space:]]|$)")
    fake_runner.register(stopper, CompletedCommand(argv=stopper, returncode=0))

    crc_install._stop_stale_daemon(app_ctx, Path("/usr/bin/crc"))

    assert [c.argv for c in fake_runner.calls if c.argv[0] == "pkill"] == [stopper]


def test_stop_stale_daemon_ignores_start_and_version_processes(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    app_ctx.env["AAP_DEMO_CRC_INSTALL_OS"] = "Linux"
    _listable(monkeypatch)
    fake_runner.ok("ps -axo command=", "/usr/local/bin/crc start\n/usr/local/bin/crc version\n")

    crc_install._stop_stale_daemon(app_ctx, tmp_path / ".local" / "bin" / "crc")

    assert len(fake_runner.calls) == 1  # a running start is not a daemon


def test_stop_stale_daemon_gives_up_when_the_host_cannot_be_listed(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    app_ctx.env["AAP_DEMO_CRC_INSTALL_OS"] = "Linux"
    monkeypatch.setattr(crc_host.shutil, "which", lambda name: None)

    crc_install._stop_stale_daemon(app_ctx, tmp_path / ".local" / "bin" / "crc")

    assert fake_runner.calls == []


def test_stop_stale_daemon_gives_up_when_the_listing_fails(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    app_ctx.env["AAP_DEMO_CRC_INSTALL_OS"] = "Linux"
    _listable(monkeypatch)
    fake_runner.fail("ps -axo command=")

    crc_install._stop_stale_daemon(app_ctx, tmp_path / ".local" / "bin" / "crc")

    assert len(fake_runner.calls) == 1  # listed once, then left alone


def test_windows_stopper_stops_only_daemon_command_lines() -> None:
    argv = crc_install.WINDOWS_STOPPER
    script = argv[-1]
    assert argv[:4] == ("powershell", "-NoProfile", "-NonInteractive", "-Command")
    assert "Name='crc.exe'" in script  # the same query the shared lister uses
    assert "$_.ExecutablePath -eq $env:AAP_STALE_CRC_PATH" in script
    assert "$_.CommandLine.Trim() -ceq $env:AAP_STALE_CRC_COMMAND" in script
    assert "Stop-Process -Id $_.ProcessId -Force" in script
    assert "-ErrorAction SilentlyContinue" in script


def test_windows_msi_install_stops_a_daemon_left_by_another_release(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    _windows(
        app_ctx,
        fake_runner,
        tmp_path,
        daemon_listing='"C:\\Users\\old\\crc.exe" daemon\n',
    )
    _listable(monkeypatch)
    app_ctx.assume_yes = True

    crc_install.install_managed_release(
        app_ctx, current=r"C:\old\crc.exe", current_version="2.63.0"
    )

    assert any("Stop-Process" in c.argv[-1] for c in fake_runner.calls)


def test_windows_msi_install_leaves_a_daemon_from_the_installed_release_alone(
    app_ctx, fake_runner: FakeRunner, tmp_path: Path, monkeypatch
) -> None:
    install_dir = tmp_path / "Program Files" / "Red Hat OpenShift Local"
    _windows(
        app_ctx,
        fake_runner,
        tmp_path,
        daemon_listing=f'"{install_dir}\\crc.exe" daemon\n',
    )
    _listable(monkeypatch)
    app_ctx.assume_yes = True

    result = crc_install.install_managed_release(
        app_ctx, current=r"C:\old\crc.exe", current_version="2.63.0"
    )

    assert result == install_dir
    assert not any("Stop-Process" in c.argv[-1] for c in fake_runner.calls)
