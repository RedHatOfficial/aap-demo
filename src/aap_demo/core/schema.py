"""JSON Schema documents — the single source of truth.

Neither an argparse argument nor a GUI form field may introduce a setting that
is not defined here. The documents are hand-written YAML shipped as package
data; ``core/schema.py`` loads, merges, and validates against them. There is
deliberately no schema-builder DSL, no code generation, and no registry class —
a dict, a merge, and a validator.
"""

from __future__ import annotations

import functools
from typing import Any, Dict, Iterator, List, Optional, Tuple

import jsonschema
import yaml

SCHEMA_PACKAGE = "aap_demo.data.schema"

#: Order sections appear in ``config.yaml`` and in generated help.
SECTION_ORDER = (
    "core",
    "crc",
    "deploy",
    "trust",
    "addons",
    "playbooks",
    "gui",
    "secrets",
)


def _read_schema_files() -> Dict[str, Dict[str, Any]]:
    try:  # Python 3.9 has importlib.resources.files
        from importlib.resources import files
    except ImportError:  # pragma: no cover - 3.8 and below are unsupported
        raise

    docs: Dict[str, Dict[str, Any]] = {}
    for entry in files(SCHEMA_PACKAGE).iterdir():
        if not entry.name.endswith(".yaml"):
            continue
        # Pure-Python SafeLoader only: never CSafeLoader, so installing the tool
        # never needs a compiler.
        docs[entry.name[: -len(".yaml")]] = yaml.safe_load(entry.read_text(encoding="utf-8"))
    return docs


@functools.lru_cache(maxsize=1)
def _documents() -> Dict[str, Dict[str, Any]]:
    docs = _read_schema_files()
    unknown = set(docs) - set(SECTION_ORDER)
    if unknown:
        raise RuntimeError(f"schema documents not listed in SECTION_ORDER: {sorted(unknown)}")
    return docs


def sections() -> List[str]:
    docs = _documents()
    return [name for name in SECTION_ORDER if name in docs]


def section(name: str) -> Dict[str, Any]:
    docs = _documents()
    if name not in docs:
        raise KeyError(f"unknown schema section: {name!r}")
    return docs[name]


@functools.lru_cache(maxsize=1)
def root() -> Dict[str, Any]:
    """The merged document every consumer validates against."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "aap-demo/config",
        "title": "aap-demo configuration",
        "type": "object",
        "additionalProperties": False,
        "properties": {
            **{"schema_version": {"type": "integer", "const": 1, "default": 1}},
            **{name: section(name) for name in sections()},
        },
    }


def iter_properties() -> Iterator[Tuple[str, str, Dict[str, Any]]]:
    """Yield ``(section, key, property)`` for every property in every document."""
    for name in sections():
        for key, prop in section(name)["properties"].items():
            yield name, key, prop


def defaults() -> Dict[str, Any]:
    out: Dict[str, Any] = {"schema_version": 1}
    for name in sections():
        block: Dict[str, Any] = {}
        for key, prop in section(name)["properties"].items():
            if "default" in prop:
                block[key] = prop["default"]
        out[name] = block
    return out


def env_map() -> Dict[str, Tuple[str, str]]:
    """``ENV_VAR -> (section, key)``, including the legacy names.

    This is the same table that makes the env vars work, so the migration has no
    second mapping to drift against.
    """
    mapping: Dict[str, Tuple[str, str]] = {}
    for name, key, prop in iter_properties():
        # Emit legacy names first so canonical x-env wins in env_overlay().
        for annotation in ("x-env-legacy", "x-env"):
            var = prop.get(annotation)
            if var:
                mapping[var] = (name, key)
    return mapping


def config_paths() -> Dict[str, Tuple[str, str]]:
    """``x-config`` dotted path -> ``(section, key)``."""
    mapping: Dict[str, Tuple[str, str]] = {}
    for name, key, prop in iter_properties():
        path = prop.get("x-config")
        if path:
            mapping[path] = (name, key)
    return mapping


def cli_flag(prop: Dict[str, Any], key: str) -> Optional[List[str]]:
    """Option strings for a property, or None when it carries ``x-cli: false``."""
    spec = prop.get("x-cli", {})
    if spec is False:
        return None
    if isinstance(spec, dict):
        if "flags" in spec:
            return list(spec["flags"])
        if "flag" in spec:
            return [spec["flag"]]
    return ["--" + key.replace("_", "-")]


def cli_help(prop: Dict[str, Any]) -> Optional[str]:
    """Help text for a property's flag.

    ``description`` says what the setting does. A ``--no-*`` flag does the
    opposite, so it gives its own text in ``x-cli: {help: ...}``.
    """
    spec = prop.get("x-cli", {})
    if isinstance(spec, dict) and "help" in spec:
        return str(spec["help"])
    return prop.get("description")


def validate(instance: Dict[str, Any], section_name: Optional[str] = None) -> None:
    """Validate against the root document or one section.

    Errors are reported by ``json_path`` so a bad value reads the same whether it
    came from a flag, an env var, the config file, or the API.
    """
    from aap_demo.core.errors import ConfigError

    doc = root() if section_name is None else section(section_name)
    validator = jsonschema.Draft202012Validator(doc)
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.absolute_path))
    if not errors:
        return
    first = errors[0]
    path = first.json_path.lstrip("$.") or "<root>"
    location = list(first.absolute_path)
    if section_name is not None:
        location.insert(0, section_name)
    raise ConfigError(
        f"{path}: {first.message}",
        hint=_where_to_set(location),
        # Any unknown key counts, even when another error is reported first.
        unknown_setting=any(e.validator == "additionalProperties" for e in errors),
    )


def _where_to_set(location: List[Any]) -> Optional[str]:
    """The flag, env var, and config key that can change one setting."""
    if len(location) != 2 or location[0] not in sections():
        return None
    name, key = location
    prop = section(name).get("properties", {}).get(key)
    if prop is None:
        return None
    flags = cli_flag(prop, key)
    places = [
        f"the {flags[0]} flag" if flags else "",
        f"the {prop['x-env']} environment variable" if prop.get("x-env") else "",
        f"the {prop['x-config']} config key" if prop.get("x-config") else "",
    ]
    named = [place for place in places if place]
    if not named:
        return None
    # Config validates before arguments are parsed, so a flag cannot override a
    # bad env or file value. Point at the source to correct, not a way around it.
    if len(named) > 1:
        return f"Correct whichever one sets it: {', '.join(named[:-1])}, or {named[-1]}."
    return f"Correct {named[0]}."


def check_documents() -> None:
    """Assert every shipped document is itself a valid JSON Schema."""
    for name in sections():
        jsonschema.Draft202012Validator.check_schema(section(name))
    jsonschema.Draft202012Validator.check_schema(root())
