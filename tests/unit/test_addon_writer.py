"""Guard the full read-modify-write interval for add-on operations."""

from pathlib import Path

import pytest

from aap_demo.cli.addon_writer import addon_writer
from aap_demo.core.errors import ConfigError


def test_competing_commands_cannot_replace_the_same_config(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    with addon_writer("enable", config, {}):
        config.write_text("addons: {enabled: [fleet]}\n", encoding="utf-8")
        for command in ("enable", "disable"):
            with pytest.raises(ConfigError, match="another add-on command|Another add-on command"):
                with addon_writer(command, config, {}):
                    pytest.fail("second writer entered")
        for command in ("cancel", "status"):
            with addon_writer(command, config, {}):
                pass
        with addon_writer("enable", tmp_path / "other.yaml", {}):
            pass

    with pytest.raises(ConfigError, match="changed during startup"):
        with addon_writer("disable", config, {}):
            pytest.fail("stale writer entered")
    with addon_writer("disable", config, {"addons": {"enabled": ["fleet"]}}):
        pass


def test_addon_failure_releases_lock(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    with pytest.raises(RuntimeError, match="failed"):
        with addon_writer("disable", config, {}):
            raise RuntimeError("failed")
    with addon_writer("enable", config, {}):
        pass
