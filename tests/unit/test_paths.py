"""Path classification, not literal strings.

Runs on the macOS, Linux, and Windows CI runners. It asserts the *classification*
— which class a file belongs to and which accessor returns it — as well as the
literal XDG roots, since aap-demo uses the same strict XDG-style layout
under ``$HOME`` on every OS (a deliberate deviation from platformdirs' native
per-OS conventions — see the module docstring in ``core/paths.py``), so unlike
native per-OS directories, the literal roots are *not* expected to differ
between the CI runners.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from aap_demo.core.paths import Paths, display_path, resolve_paths


def test_display_path_hides_the_home_directory(tmp_path: Path) -> None:
    secret = tmp_path / "pull-secret.txt"
    secret.write_text("x")
    assert display_path(secret, tmp_path) == "~/pull-secret.txt"
    outside = tmp_path.parent / "outside-home"
    assert display_path(outside, tmp_path) == str(outside)


def test_native_roots_are_absolute() -> None:
    paths = resolve_paths(env={"HOME": str(Path.home())})
    for root in (paths.config_dir, paths.cache_dir, paths.state_dir):
        assert root.is_absolute()
    assert "aap-demo" in str(paths.config_dir)


def test_roots_are_strict_xdg_under_home(tmp_path: Path) -> None:
    """Config, cache and state land under ``~/.config``, ``~/.cache``,
    ``~/.local/state`` on every OS, not a platform-native directory."""
    paths = resolve_paths(env={"HOME": str(tmp_path)})
    assert paths.config_dir == tmp_path / ".config" / "aap-demo"
    assert paths.cache_dir == tmp_path / ".cache" / "aap-demo"
    assert paths.state_dir == tmp_path / ".local" / "state" / "aap-demo"


def test_xdg_env_vars_override_the_defaults(tmp_path: Path) -> None:
    paths = resolve_paths(
        env={
            "HOME": str(tmp_path),
            "XDG_CONFIG_HOME": str(tmp_path / "custom-config"),
            "XDG_CACHE_HOME": str(tmp_path / "custom-cache"),
            "XDG_STATE_HOME": str(tmp_path / "custom-state"),
        }
    )
    assert paths.config_dir == tmp_path / "custom-config" / "aap-demo"
    assert paths.cache_dir == tmp_path / "custom-cache" / "aap-demo"
    assert paths.state_dir == tmp_path / "custom-state" / "aap-demo"


def test_blank_xdg_env_var_falls_back_to_the_default() -> None:
    """An XDG var set to empty/whitespace is treated as unset, per spec."""
    paths = resolve_paths(env={"HOME": "/home/demo", "XDG_CONFIG_HOME": "   "})
    assert paths.config_dir == Path("/home/demo/.config/aap-demo")


def test_aap_demo_dir_collapses_every_root(tmp_path: Path) -> None:
    paths = resolve_paths(env={"AAP_DEMO_DIR": str(tmp_path), "HOME": str(tmp_path)})
    assert paths.collapsed
    assert paths.config_dir == paths.cache_dir == paths.state_dir == tmp_path
    assert paths.config_file == tmp_path / "config.yaml"


def test_legacy_dir_is_derived_from_home(tmp_path: Path) -> None:
    paths = resolve_paths(env={"HOME": str(tmp_path)})
    assert paths.legacy_dir == tmp_path / ".aap-demo"


@pytest.mark.skipif(os.name == "nt", reason="Windows uses USERPROFILE when it is set")
def test_userprofile_does_not_move_paths_off_windows(tmp_path: Path) -> None:
    other = tmp_path / "profile"
    paths = resolve_paths(env={"HOME": str(tmp_path), "USERPROFILE": str(other)})
    assert paths.config_dir == tmp_path / ".config" / "aap-demo"


def test_windows_home_prefers_userprofile(monkeypatch) -> None:
    from aap_demo.core import paths as paths_mod

    monkeypatch.setattr(paths_mod.os, "name", "nt")
    env = {"USERPROFILE": r"C:\Users\demo", "HOME": r"C:\Git\home"}
    assert paths_mod.home_directory(env) == r"C:\Users\demo"


def test_windows_home_uses_home_when_userprofile_is_blank(monkeypatch) -> None:
    from aap_demo.core import paths as paths_mod

    monkeypatch.setattr(paths_mod.os, "name", "nt")
    assert paths_mod.home_directory({"USERPROFILE": "  ", "HOME": r"C:\Git\home"}) == r"C:\Git\home"


@pytest.mark.parametrize(
    ("accessor", "expected_class"),
    [
        ("config_file", "config"),
        ("kubeconfig", "state"),
        ("pull_secret", "state"),
        ("ingress_ca", "state"),
        ("ca_bundle", "state"),
        ("playbooks_repo", "cache"),
        ("last_update_check", "cache"),
    ],
)
def test_accessor_lands_in_its_class_root(
    tmp_paths: Paths, accessor: str, expected_class: str
) -> None:
    root = {
        "config": tmp_paths.config_dir,
        "state": tmp_paths.state_dir,
        "cache": tmp_paths.cache_dir,
    }[expected_class]
    assert root in getattr(tmp_paths, accessor).parents


def test_addon_state_and_cache_are_split(tmp_paths: Paths) -> None:
    assert tmp_paths.state_dir in tmp_paths.addon_dir("portal").parents
    assert tmp_paths.cache_dir in tmp_paths.addon_cache("portal").parents


def test_image_store_keeps_its_preset_segment(tmp_paths: Paths) -> None:
    assert tmp_paths.image_store("microshift").name == "microshift"
    assert tmp_paths.cache_dir in tmp_paths.image_store("microshift").parents


def test_paths_are_built_with_pathlib_not_string_concatenation() -> None:
    import ast
    import inspect

    from aap_demo.core import paths as paths_mod

    tree = ast.parse(inspect.getsource(paths_mod))
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            assert not (
                isinstance(node.right, ast.Constant) and str(node.right.value).startswith("/")
            ), "build paths with pathlib, never string concatenation"


# -- pull secret discovery --------------------------------------------------


def test_pull_secret_property_lives_under_state(tmp_paths: Paths) -> None:
    assert tmp_paths.pull_secret.parent == tmp_paths.state_dir


def test_ensure_dirs_creates_every_root(tmp_paths: Paths) -> None:
    tmp_paths.ensure_dirs()
    for root in (tmp_paths.config_dir, tmp_paths.cache_dir, tmp_paths.state_dir):
        assert root.is_dir()


@pytest.mark.skipif(os.name != "nt", reason="Windows profile layout")
def test_windows_separates_crc_home_from_shell_and_xdg(tmp_path, capsys):
    from aap_demo.cli import main
    from aap_demo.core.paths import previous_windows_config
    from aap_demo.exec.ssh import crc_machines_dir

    shell, profile = tmp_path / "shell", tmp_path / "profile"
    env = {"HOME": str(shell), "USERPROFILE": str(profile)}
    previous = shell / ".config" / "aap-demo" / "config.yaml"
    previous.parent.mkdir(parents=True)
    previous.write_text("core: {namespace: old}")
    paths = resolve_paths(env)
    assert paths.config_dir == profile / ".config" / "aap-demo"
    assert paths.state_dir == profile / ".local" / "state" / "aap-demo"
    assert paths.cache_dir == profile / ".cache" / "aap-demo"
    assert crc_machines_dir(env) == profile / ".crc" / "machines" / "crc"
    assert previous_windows_config(env, paths) == previous
    custom = tmp_path / "custom"
    override = dict(env, XDG_CONFIG_HOME=str(custom), XDG_STATE_HOME=str(custom))
    assert resolve_paths(override).config_dir == custom / "aap-demo"
    assert resolve_paths(override).state_dir == custom / "aap-demo"
    assert previous_windows_config(override, resolve_paths(override)) is None
    assert main.run(["config", "path"], env=env) == 0
    assert "AAP_DEMO_CONFIG" in capsys.readouterr().err
    assert previous.read_text() == "core: {namespace: old}"
