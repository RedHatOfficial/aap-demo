"""Unit tests for the Slack release announcement script.

The script is a standalone stdlib file under ``.github/scripts`` (it runs
in CI without the package installed), so these tests load it by path with
importlib instead of importing a module from ``aap_demo``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "release_slack.py"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_slack", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_trim_body_truncates_long_notes() -> None:
    rs = load_script()
    body = "* line\n" * 500

    result = rs.trim_body(body)

    assert result.endswith("- see the release.")
    assert f"... {len(body)} characters" in result
    assert len(result) < len(body)


def test_trim_body_collapses_blank_lines_and_drops_whats_changed() -> None:
    rs = load_script()
    body = "\n\n## What's Changed\n\n\n* fix a thing\n\n\n"

    result = rs.trim_body(body)

    assert "What's Changed" not in result  # the headline already says it
    assert result == "* fix a thing"
    assert "\n\n\n" not in result


def test_trim_body_strips_at_from_handles() -> None:
    rs = load_script()

    result = rs.trim_body("* fix a by @aknochow in https://github.com/pull/1")

    assert "@aknochow" not in result
    assert "by aknochow in https://github.com/pull/1" in result


def test_trim_body_breaks_backtick_runs_of_three_or_more() -> None:
    rs = load_script()

    for run in ("```", "````", "`````", "embedded ``` fence and ```` one"):
        result = rs.trim_body(f"* notes with {run} inside")
        assert "```" not in result, run


def test_contributor_links_dedupe_and_preserve_order() -> None:
    rs = load_script()
    body = (
        "* fix a by @aknochow in https://github.com/pull/1\n"
        "* fix b by @ChadMF in https://github.com/pull/2\n"
        "* fix c by @aknochow in https://github.com/pull/3"
    )

    links = rs.contributor_links(body)

    assert links == [
        "<https://github.com/aknochow|@aknochow>",
        "<https://github.com/ChadMF|@ChadMF>",
    ]


def test_contributor_links_ignore_bare_at_words() -> None:
    rs = load_script()
    body = "* Fix @cached_property handling by @aknochow in https://github.com/pull/1"

    links = rs.contributor_links(body)

    assert links == ["<https://github.com/aknochow|@aknochow>"]
