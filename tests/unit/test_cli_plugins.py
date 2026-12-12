"""Command plugins (ADR-051): discovery, safety, dispatch, help and version."""

from __future__ import annotations

import argparse
import json
import types
from pathlib import Path
from typing import Any, Callable, List, Optional

import pytest

from aap_demo.cli import main as main_mod
from aap_demo.cli import plugins


class _Dist:
    def __init__(self, name: str, version: str) -> None:
        self.metadata = {"Name": name}
        self.version = version


class _EntryPoint:
    def __init__(self, name: str, obj: Any, dist: str = "demo-plugin") -> None:
        self.name = name
        self._obj = obj
        self.dist = _Dist(dist, "1.2.3")

    def load(self) -> Any:
        if isinstance(self._obj, BaseException):
            raise self._obj
        return self._obj


def _plugin(
    register: Optional[Callable[[Any], None]] = None, api: Any = 1
) -> types.SimpleNamespace:
    def default(add: Any) -> None:
        p = add("Say hello")
        p.add_argument("--name", default="world")
        p.set_defaults(func=lambda ctx, args: ctx.console.out(f"hello {args.name}") or 0)

    return types.SimpleNamespace(AAP_DEMO_PLUGIN_API=api, register=register or default)


@pytest.fixture()
def installed(monkeypatch: pytest.MonkeyPatch) -> List[_EntryPoint]:
    found: List[_EntryPoint] = []
    monkeypatch.setattr(plugins, "_entry_points", lambda: list(found))
    monkeypatch.delenv(plugins.DISABLE_ENV, raising=False)
    return found


def _run(tmp_path: Path, argv: List[str], **extra: str) -> int:
    env = {"AAP_DEMO_DIR": str(tmp_path / "home"), "HOME": str(tmp_path), **extra}
    return main_mod.run(argv, env=env)


def _choices() -> List[str]:
    parser = main_mod.build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return list(sub.choices)


def test_plugin_command_runs_with_global_options(
    installed: List[_EntryPoint], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    installed.append(_EntryPoint("hello", _plugin()))
    assert _run(tmp_path, ["hello", "--name", "team"]) == 0
    assert "hello team" in capsys.readouterr().out
    assert plugins.loaded == [plugins.Plugin("hello", "demo-plugin", "1.2.3")]


def test_help_marks_plugin_commands(installed: List[_EntryPoint]) -> None:
    installed.append(_EntryPoint("hello", _plugin()))
    assert "Say hello (plugin)" in main_mod.build_parser().format_help()


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (_EntryPoint("deploy", _plugin()), "already exists"),
        (_EntryPoint("Bad_Name", _plugin()), "lowercase"),
        (_EntryPoint("hello", ImportError("no module named hello")), "could not be loaded"),
        (_EntryPoint("hello", _plugin(api=2)), "plugin API 2"),
        (_EntryPoint("hello", types.SimpleNamespace(AAP_DEMO_PLUGIN_API=1)), "no register"),
        (_EntryPoint("hello", _plugin(register=lambda add: None)), "did not call add"),
    ],
)
def test_unusable_plugins_are_skipped(
    installed: List[_EntryPoint], entry: _EntryPoint, reason: str
) -> None:
    installed.append(entry)
    names = _choices()
    assert "hello" not in names and "Bad_Name" not in names
    assert "deploy" in names
    assert len(plugins.skipped) == 1 and reason in plugins.skipped[0].reason


def test_a_plugin_that_fails_in_register_leaves_no_command(installed: List[_EntryPoint]) -> None:
    def broken(add: Any) -> None:
        add("Half registered").add_argument("--x")
        raise RuntimeError("boom")

    installed.append(_EntryPoint("broken", _plugin(register=broken)))
    installed.append(_EntryPoint("hello", _plugin()))
    parser = main_mod.build_parser()
    names = _choices()
    assert "broken" not in names and "hello" in names
    assert "Half registered" not in parser.format_help()
    assert "RuntimeError: boom" in plugins.skipped[0].reason


def test_skipped_plugins_warn_once_and_other_commands_still_work(
    installed: List[_EntryPoint], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    installed.append(_EntryPoint("hello", ImportError("missing dependency")))
    assert _run(tmp_path, ["version"]) == 0
    err = capsys.readouterr().err
    assert err.count("Skipped the aap-demo plugin command 'hello'") == 1
    assert "AAP_DEMO_NO_PLUGINS=1" in err


def test_no_plugin_warnings_with_structured_output(
    installed: List[_EntryPoint], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    installed.append(_EntryPoint("hello", ImportError("missing dependency")))
    assert _run(tmp_path, ["--output", "json", "version"]) == 0
    captured = capsys.readouterr()
    assert "Skipped" not in captured.err
    assert json.loads(captured.out)["plugins"] == []


def test_disable_env_turns_discovery_off(
    installed: List[_EntryPoint], monkeypatch: pytest.MonkeyPatch
) -> None:
    installed.append(_EntryPoint("hello", _plugin()))
    monkeypatch.setenv(plugins.DISABLE_ENV, "1")
    assert "hello" not in _choices()
    assert plugins.loaded == [] and plugins.skipped == []


def test_version_lists_loaded_plugins(
    installed: List[_EntryPoint], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    installed.append(_EntryPoint("hello", _plugin()))
    assert _run(tmp_path, ["--output", "json", "version"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["plugins"] == [
        {"name": "hello", "distribution": "demo-plugin", "version": "1.2.3"}
    ]
    assert _run(tmp_path, ["version"]) == 0
    assert "plugin:   hello (demo-plugin 1.2.3)" in capsys.readouterr().out


def test_a_plugin_whose_attributes_raise_is_skipped(installed: List[_EntryPoint]) -> None:
    class _Hostile:
        def __getattr__(self, name: str) -> Any:
            raise RuntimeError(f"no {name}")

    installed.append(_EntryPoint("hostile", _Hostile()))
    installed.append(_EntryPoint("hello", _plugin()))
    names = _choices()
    assert "hostile" not in names and "hello" in names
    assert "could not be inspected: RuntimeError" in plugins.skipped[0].reason


def test_broken_distribution_metadata_is_tolerated(installed: List[_EntryPoint]) -> None:
    class _BrokenDist:
        @property
        def metadata(self) -> Any:
            raise ValueError("malformed METADATA")

    entry = _EntryPoint("hello", _plugin())
    entry.dist = _BrokenDist()  # type: ignore[assignment]
    installed.append(entry)
    assert "hello" in _choices()
    assert plugins.loaded == [plugins.Plugin("hello", "unknown", "")]


def test_listing_failure_does_not_break_aap_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> List[Any]:
        raise OSError("bad metadata")

    monkeypatch.setattr(plugins, "_entry_points", broken)
    monkeypatch.delenv(plugins.DISABLE_ENV, raising=False)
    assert "deploy" in _choices()
    assert "could not list plugins" in plugins.skipped[0].reason
