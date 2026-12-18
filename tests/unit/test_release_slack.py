"""Unit tests for the Slack release announcement script.

The script is a standalone stdlib file under ``.github/scripts`` (it runs
in CI without the package installed), so these tests load it by path with
importlib instead of importing a module from ``aap_demo``.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import yaml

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


def test_only_a_new_github_release_calls_the_notification_workflow() -> None:
    workflows = ROOT / ".github/workflows"
    jobs = yaml.safe_load((workflows / "pypi-publish.yaml").read_text(encoding="utf-8"))["jobs"]
    release = jobs["release"]
    notify = jobs["notify"]
    assert notify["needs"] == "release"
    assert "!cancelled()" in notify["if"]
    assert "needs.release.result == 'success'" in notify["if"]
    assert "needs.release.outputs.created_tag != ''" in notify["if"]
    assert notify["uses"] == "./.github/workflows/release-notify.yaml"
    assert notify["with"]["tag"] == "${{ needs.release.outputs.created_tag }}"
    assert notify["permissions"] == {"contents": "read"}
    assert list(notify["secrets"]) == ["SLACK_BOT_TOKEN"]
    assert release["outputs"]["created_tag"] == "${{ steps.create.outputs.tag }}"
    create = next(step for step in release["steps"] if step.get("id") == "create")
    assert create["if"] == "steps.existing.outputs.exists == 'false'"
    assert create["run"].index("gh release create") < create["run"].index('echo "tag=v$VERSION"')

    # BaseLoader preserves the literal key "on".
    triggers = yaml.load(
        (workflows / "release-notify.yaml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )["on"]
    assert triggers["workflow_call"]["inputs"]["tag"]["required"] == "true"
    assert triggers["workflow_call"]["secrets"]["SLACK_BOT_TOKEN"]["required"] == "true"
    assert triggers["release"]["types"] == ["published"]
    assert "channel" in triggers["workflow_dispatch"]["inputs"]


def test_release_posts_once_with_the_requested_tag_and_channel(monkeypatch) -> None:
    rs = load_script()
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test")
    monkeypatch.setenv("SLACK_CHANNEL", "test-channel")
    monkeypatch.setenv("RELEASE_TAG", "v1.2.3rc1")
    monkeypatch.setenv("RELEASE_URL", "https://example.test/releases/v1.2.3rc1")
    monkeypatch.setenv("RELEASE_BODY", "Release notes")
    send = Mock(return_value=io.BytesIO(b'{"ok":true}'))
    monkeypatch.setattr(rs.urllib.request, "urlopen", send)
    rs.main()
    send.assert_called_once()
    request = send.call_args.args[0]
    assert request.full_url == "https://slack.com/api/chat.postMessage"
    payload = json.loads(request.data)
    assert payload["channel"] == "test-channel"
    assert "v1.2.3rc1" in payload["text"]
    assert "Release notes" in payload["text"]
