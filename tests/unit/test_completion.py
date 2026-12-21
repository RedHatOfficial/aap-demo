"""``aap-demo completion``: one parser, every shell; only where the script goes differs."""

from __future__ import annotations

import argparse
import codecs
import re
from pathlib import Path

import pytest

from aap_demo.cli import completion


@pytest.mark.parametrize("shell", sorted(completion.SHELLS))
def test_every_shell_gets_a_script_for_aap_demo(shell: str, monkeypatch) -> None:
    monkeypatch.setattr(completion, "_launcher", lambda: None)
    script = completion.SHELLS[shell].script()
    assert "aap-demo" in script


def test_powershell_aliases_the_launcher_so_tab_shows_no_extension(monkeypatch) -> None:
    launcher = Path(r"C:\Users\o'neil\.local\bin\aap-demo.exe")
    monkeypatch.setattr(completion, "_launcher", lambda: launcher)
    script = completion._powershell_script()
    first = script.splitlines()[0]
    assert first == (
        r"Set-Alias -Name aap-demo -Value 'C:\Users\o''neil\.local\bin\aap-demo.exe' -Scope Global"
    )
    assert "Register-ArgumentCompleter -Native -CommandName aap-demo" in script


def test_powershell_skips_empty_choices(monkeypatch) -> None:
    """``--cr`` has an empty choice. PowerShell drops every completion when one is empty."""
    monkeypatch.setattr(completion, "_launcher", lambda: None)
    script = completion._powershell_script()
    # The filter must survive argcomplete template changes: every reader of
    # the completion file has to skip empty lines before ForEach-Object sees
    # them. A template that stops reading the file at all fails loudly here.
    readers = re.findall(r"\$completion_file\s*\|([^\n]*)", script)
    assert readers, "the PowerShell script no longer reads the completion file"
    for rest in readers:
        assert rest.strip().startswith("Where-Object { $_ } | ForEach-Object"), rest


@pytest.mark.parametrize("reader", ["Get-Content", "Get-Content -Encoding UTF8"])
def test_powershell_preserves_reader_options(monkeypatch, reader: str) -> None:
    monkeypatch.setattr(completion, "_launcher", lambda: None)
    source = f"{reader} $completion_file | ForEach-Object {{ $_ }}"
    monkeypatch.setattr(completion, "_argcomplete", lambda shell: source)
    script = completion._powershell_script()
    assert f"{reader} $completion_file | Where-Object {{ $_ }} | ForEach-Object" in script


def test_powershell_filters_multiple_readers_once(monkeypatch) -> None:
    monkeypatch.setattr(completion, "_launcher", lambda: None)
    filtered = "Where-Object { $_ } | ForEach-Object { $_ }"
    existing = f"Get-Content -Encoding UTF8 $completion_file | {filtered}"
    source = (
        "Get-Content $completion_file|\n    ForEach-Object { $_ }\n"
        f"{existing}\n"
        "Get-Content $completion_file | ForEach-Object { $_ }"
    )
    monkeypatch.setattr(completion, "_argcomplete", lambda shell: source)
    assert completion._powershell_script() == (
        f"Get-Content $completion_file|\n    {filtered}\n"
        f"{existing}\n"
        f"Get-Content $completion_file | {filtered}\n"
    )


@pytest.mark.parametrize("reader", ["Get-Content", "Get-Content -Encoding UTF8"])
def test_powershell_preserves_reader_options(monkeypatch, reader: str) -> None:
    monkeypatch.setattr(completion, "_launcher", lambda: None)
    source = f"{reader} $completion_file | ForEach-Object {{ $_ }}"
    monkeypatch.setattr(completion, "_argcomplete", lambda shell: source)
    script = completion._powershell_script()
    assert f"{reader} $completion_file | Where-Object {{ $_ }} | ForEach-Object" in script


def test_launcher_finds_the_exe_pip_strips_from_argv(tmp_path: Path, monkeypatch) -> None:
    exe = tmp_path / "aap-demo.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(completion.sys, "argv", [str(tmp_path / "aap-demo")])
    assert completion._launcher() == exe.resolve()


def test_loader_is_added_once_and_replaced_in_place(tmp_path: Path) -> None:
    rc = tmp_path / ".bashrc"
    rc.write_text("export A=1\n", encoding="utf-8")
    assert completion.add_loader(rc, "old line") is True
    assert completion.add_loader(rc, "new line") is True
    assert completion.add_loader(rc, "new line") is False
    text = rc.read_text(encoding="utf-8")
    assert text.count(completion.BEGIN) == 1
    assert "old line" not in text
    assert text.startswith("export A=1\n")
    assert "new line" in text


def test_a_utf16_crlf_profile_stays_utf16_crlf(tmp_path: Path) -> None:
    profile = tmp_path / "profile.ps1"
    profile.write_bytes(codecs.BOM_UTF16_LE + "Set-Location C:\\\r\n".encode("utf-16-le"))
    completion.add_loader(profile, "if (Test-Path 'x') { . 'x' }")
    raw = profile.read_bytes()
    assert raw.startswith(codecs.BOM_UTF16_LE)
    text = raw.decode("utf-16")
    assert "Set-Location C:\\\r\n" in text
    assert f"{completion.BEGIN}\r\n" in text
    assert "\n" not in text.replace("\r\n", "")


def test_powershell_install_writes_the_script_and_loads_it_from_each_profile(
    app_ctx, tmp_path: Path, monkeypatch
) -> None:
    profiles = [tmp_path / "WindowsPowerShell" / "profile.ps1", tmp_path / "PowerShell" / "p.ps1"]
    monkeypatch.setattr(completion, "_launcher", lambda: None)
    shell = completion.SHELLS["powershell"]
    monkeypatch.setitem(
        completion.SHELLS,
        "powershell",
        completion.Shell(
            script=shell.script,
            filename=shell.filename,
            startup_files=lambda ctx: profiles,
            loader=shell.loader,
            encoding=shell.encoding,
        ),
    )

    changed = completion.install(app_ctx, "powershell")
    script = app_ctx.paths.state_dir / "completion" / "aap-demo.ps1"
    assert changed == [script, *profiles]
    assert script.read_bytes().startswith(codecs.BOM_UTF8)
    for profile in profiles:
        assert completion._powershell_loader(script) in profile.read_text(encoding="utf-8")

    assert completion.install(app_ctx, "powershell") == [script]


def test_uninstall_removes_the_line_and_script_and_keeps_the_rest(app_ctx, tmp_path) -> None:
    app_ctx.env = {"HOME": str(tmp_path)}
    rc = tmp_path / ".bashrc"
    rc.write_text("export A=1\n", encoding="utf-8")
    completion.install(app_ctx, "bash")
    script = app_ctx.paths.state_dir / "completion" / "aap-demo.bash"
    assert script.is_file()

    assert completion.uninstall(app_ctx, "bash") == [rc, script]
    assert rc.read_text(encoding="utf-8") == "export A=1\n"
    assert not script.exists()
    assert completion.uninstall(app_ctx, "bash") == []


def test_fish_installs_where_fish_looks_and_edits_no_startup_file(app_ctx, tmp_path) -> None:
    app_ctx.env = {"HOME": str(tmp_path)}
    changed = completion.install(app_ctx, "fish")
    assert changed == [tmp_path / ".config" / "fish" / "completions" / "aap-demo.fish"]


def test_no_startup_file_says_which_line_to_add(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(completion, "_profiles", lambda ctx: [])
    shell = completion.SHELLS["powershell"]
    monkeypatch.setitem(
        completion.SHELLS,
        "powershell",
        completion.Shell(
            script=lambda: "x\n",
            filename=shell.filename,
            startup_files=lambda ctx: [],
            loader=shell.loader,
        ),
    )
    with pytest.raises(completion.AapDemoError) as excinfo:
        completion.install(app_ctx, "powershell")
    assert "Test-Path" in (excinfo.value.hint or "")


@pytest.mark.parametrize(
    ("system", "shell_env", "expected"),
    [("Windows", "", "powershell"), ("Linux", "/bin/zsh", "zsh"), ("Darwin", "/bin/tcsh", "bash")],
)
def test_default_shell(monkeypatch, system, shell_env, expected) -> None:
    monkeypatch.setattr(completion.platform, "system", lambda: system)
    assert completion.default_shell({"SHELL": shell_env}) == expected


def test_install_warns_when_powershell_will_not_load_the_profile(app_ctx, monkeypatch) -> None:
    monkeypatch.setattr(completion, "install", lambda ctx, shell: [])
    monkeypatch.setattr(completion, "_execution_policy", lambda ctx: "Restricted")
    args = argparse.Namespace(shell="powershell", install=True)
    assert completion.completion(app_ctx, args) == 0
    assert "Set-ExecutionPolicy -Scope CurrentUser RemoteSigned" in (
        app_ctx.console.stdout + app_ctx.console.stderr
    )


@pytest.mark.parametrize(
    ("stdout", "expected"), [("\n", "Restricted"), ("RemoteSigned\n", "RemoteSigned")]
)
def test_unset_policy_means_the_windows_default(app_ctx, monkeypatch, stdout, expected) -> None:
    from aap_demo.exec.runner import FakeRunner

    monkeypatch.setattr(completion.shutil, "which", lambda name: name)
    app_ctx.runner = FakeRunner().ok(["powershell", "-NoProfile"], stdout=stdout)
    assert completion._execution_policy(app_ctx) == expected
    assert "'Process'" in app_ctx.runner.calls[0].argv[-1]
