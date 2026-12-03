"""config.yaml round-trip, header regeneration, and layered resolution."""

from __future__ import annotations

from pathlib import Path

import pytest

from aap_demo.core import config as config_mod
from aap_demo.core import schema
from aap_demo.core.errors import ConfigError


def test_resolution_order_cli_beats_env_beats_file_beats_default() -> None:
    assert config_mod.resolve(env={}).get("crc.cpus") == 8
    assert config_mod.resolve(file_data={"crc": {"cpus": 10}}, env={}).get("crc.cpus") == 10
    assert (
        config_mod.resolve(file_data={"crc": {"cpus": 10}}, env={"CRC_CPUS": "12"}).get("crc.cpus")
        == 12
    )
    assert (
        config_mod.resolve(
            file_data={"crc": {"cpus": 10}},
            env={"CRC_CPUS": "12"},
            overrides={"crc": {"cpus": 16}},
        ).get("crc.cpus")
        == 16
    )


def test_empty_env_var_does_not_override() -> None:
    assert (
        config_mod.resolve(file_data={"crc": {"cpus": 10}}, env={"CRC_CPUS": ""}).get("crc.cpus")
        == 10
    )


def test_legacy_env_name_still_works() -> None:
    assert config_mod.resolve(env={"NAMESPACE": "other"}).get("core.namespace") == "other"
    assert config_mod.resolve(env={"AAP_DEMO_NAMESPACE": "other"}).get("core.namespace") == "other"


def test_canonical_env_name_beats_legacy_when_both_are_set() -> None:
    resolved = config_mod.resolve(env={"AAP_DEMO_NAMESPACE": "new-ns", "NAMESPACE": "old-ns"})
    assert resolved.get("core.namespace") == "new-ns"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("true", True), ("1", True), ("yes", True), ("false", False), ("0", False)],
)
def test_boolean_env_coercion(raw: str, expected: bool) -> None:
    assert config_mod.resolve(env={"AAP_DEMO_TRUST_CA": raw}).get("trust.install_ca") is expected


def test_array_env_coercion() -> None:
    assert config_mod.resolve(env={"ADDONS": "a, b ,c"}).get("addons.enabled") == ["a", "b", "c"]


def test_out_of_range_value_reports_the_json_path() -> None:
    with pytest.raises(ConfigError) as excinfo:
        config_mod.resolve(env={"CRC_CPUS": "96"})
    assert "crc.cpus" in str(excinfo.value)
    assert "maximum" in str(excinfo.value)


@pytest.mark.parametrize(
    ("env", "key", "flag", "variable"),
    [
        ({"CRC_CPUS": "1"}, "crc.cpus", "--cpus", "CRC_CPUS"),
        ({"CRC_MEMORY": "4096"}, "crc.memory_mb", "--memory", "CRC_MEMORY"),
    ],
)
def test_vm_size_below_the_minimum_names_every_place_to_set_it(
    env: dict, key: str, flag: str, variable: str
) -> None:
    with pytest.raises(ConfigError) as excinfo:
        config_mod.resolve(env=env)
    assert key in excinfo.value.message
    assert "less than the minimum" in excinfo.value.message
    assert excinfo.value.hint == (
        f"Correct whichever one sets it: the {flag} flag, the {variable} environment variable, "
        f"or the {key} config key."
    )


def test_an_unknown_key_has_no_place_to_set_it() -> None:
    with pytest.raises(ConfigError) as excinfo:
        config_mod.resolve(env={}, file_data={"crc": {"nope": 1}})
    assert excinfo.value.hint is None


def test_section_validation_keeps_the_hint() -> None:
    with pytest.raises(ConfigError) as excinfo:
        schema.validate({"cpus": 1}, section_name="crc")
    assert "--cpus" in (excinfo.value.hint or "")


def test_unknown_top_level_key_is_rejected() -> None:
    with pytest.raises(ConfigError):
        config_mod.resolve(file_data={"nonsense": {}}, env={})


def test_unknown_key_inside_a_section_is_rejected() -> None:
    with pytest.raises(ConfigError):
        config_mod.resolve(file_data={"crc": {"nonsense": 1}}, env={})


# -- persistence ------------------------------------------------------------


def test_save_regenerates_the_header_and_preserves_values(tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    config = config_mod.resolve(env={})
    config.set("crc.cpus", 12)
    config.save(target)

    text = target.read_text()
    assert text.startswith("# aap-demo configuration.")
    assert "config edit" in text
    assert "NO credentials" in text

    reloaded = config_mod.load(target, env={})
    assert reloaded.get("crc.cpus") == 12


def test_save_does_not_write_environment_values(tmp_path: Path) -> None:
    # Issue #375: one `QUIET=true aap-demo enable ...` made quiet permanent.
    target = tmp_path / "config.yaml"
    config_mod.resolve(env={}).save(target)
    config = config_mod.load(target, env={"QUIET": "true", "NAMESPACE": "scratch"})
    assert config.get("core.quiet") is True
    config.set("addons.enabled", ["ao"])
    config.save()

    reloaded = config_mod.load(target, env={})
    assert reloaded.get("core.quiet") is False
    assert reloaded.get("core.namespace") == config_mod.resolve(env={}).get("core.namespace")
    assert reloaded.get("addons.enabled") == ["ao"]


def test_save_does_not_write_flag_overrides(tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    config = config_mod.resolve(env={}, overrides={"crc": {"cpus": 16}}, path=target)
    config.set("crc.memory_mb", 20480)
    config.save()

    reloaded = config_mod.load(target, env={})
    assert reloaded.get("crc.cpus") == 8
    assert reloaded.get("crc.memory_mb") == 20480


def test_save_keeps_file_values_and_set_values_over_env(tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    config_mod.write(target, {"core": {"quiet": True}, "crc": {"cpus": 10}})
    config = config_mod.load(target, env={"CRC_CPUS": "12"})
    config.set("crc.cpus", 14)
    config.save()

    reloaded = config_mod.load(target, env={})
    assert reloaded.get("core.quiet") is True
    assert reloaded.get("crc.cpus") == 14


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        ("", False),
        ("false", False),
        ("0", False),
        ("no", False),
        ("true", True),
        ("TRUE", True),
        ("1", True),
        ("yes", True),
    ],
)
def test_is_true_reads_boolean_environment_values(value, expected) -> None:
    assert config_mod.is_true(value) is expected


def test_save_uses_schema_key_order(tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    config_mod.resolve(env={}).save(target)
    body = [line for line in target.read_text().splitlines() if line and not line.startswith("#")]
    sections = [
        line.rstrip(":") for line in body if not line.startswith(" ") and line.endswith(":")
    ]
    assert sections == ["core", "crc", "deploy", "trust", "addons", "playbooks", "gui", "secrets"]


def test_write_is_atomic_and_leaves_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    config_mod.write(target, config_mod.resolve(env={}).as_dict())
    assert not list(tmp_path.glob("*.tmp"))


def test_set_validates_immediately() -> None:
    config = config_mod.resolve(env={})
    with pytest.raises(ConfigError):
        config.set("crc.cpus", 999)


def test_set_coerces_string_values_by_schema_type() -> None:
    config = config_mod.resolve(env={})
    config.set("crc.cpus", "12")
    assert config.get("crc.cpus") == 12
    config.set("trust.install_ca", "false")
    assert config.get("trust.install_ca") is False


def test_removed_mkcert_setting_is_dropped(tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    target.write_text("trust:\n  mkcert: false\n  install_ca: false\n", encoding="utf-8")
    config = config_mod.load(target, env={})
    assert config.get("trust.install_ca") is False
    assert "mkcert" not in config.section("trust")
    ignored = config_mod.resolve(env={"AAP_DEMO_MKCERT": "false"})
    assert "mkcert" not in ignored.section("trust")


def test_missing_file_resolves_to_defaults(tmp_path: Path) -> None:
    assert config_mod.load(tmp_path / "absent.yaml", env={}).get("crc.cpus") == 8


def test_non_mapping_file_is_a_config_error(tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    target.write_text("- a\n- b\n")
    with pytest.raises(ConfigError):
        config_mod.read_yaml(target)


def test_a_generated_text_output_in_the_file_uses_the_default() -> None:
    config = config_mod.resolve(file_data={"core": {"output": "text"}}, env={})
    assert config.get("core.output") == "rich"


def test_an_explicit_text_output_still_means_basic() -> None:
    config = config_mod.resolve(
        file_data={"core": {"output": "text"}}, env={"AAP_DEMO_OUTPUT": "text"}
    )
    assert config.get("core.output") == "basic"
