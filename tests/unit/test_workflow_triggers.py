"""Pull request workflows run for every base branch (#611).

Every ``pull_request`` trigger used to filter to ``main`` (or ``main`` and
``master``), so a stacked pull request against a feature or integration
branch ran no checks at all: PR #607 merged into an integration branch
without a single workflow running. The triggers must stay base-agnostic.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"

# Workflows that must keep a pull_request trigger; dropping one silently
# removes a check from every pull request.
PR_CHECK_WORKFLOWS = (
    "commitlint.yaml",
    "host-trust.yaml",
    "lint.yaml",
    "pr-checks.yaml",
    "pr-hygiene.yaml",
    "python-tests.yaml",
    "status-badges.yaml",
    "test.yaml",
    "version-check.yaml",
)


def _on_block(path: Path) -> object:
    # BaseLoader keeps the bare ``on`` key a string, matching quoted "on".
    document = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    if not isinstance(document, dict):
        return None
    return document.get("on")


def _triggers_on_pull_request(on: object) -> bool:
    if isinstance(on, dict):
        return "pull_request" in on
    if isinstance(on, list):
        return "pull_request" in on
    return False


def _pr_filter_offenders(directory: Path) -> list[str]:
    offenders = []
    for path in sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")]):
        on = _on_block(path)
        if not isinstance(on, dict):
            continue
        trigger = on.get("pull_request")
        if not isinstance(trigger, dict):
            continue
        for key in ("branches", "branches-ignore"):
            if key in trigger:
                offenders.append(f"{path.name}: pull_request {key} = {trigger[key]!r}")
    return offenders


def test_pull_request_triggers_do_not_filter_base_branches() -> None:
    offenders = _pr_filter_offenders(WORKFLOWS)
    assert not offenders, (
        "pull_request triggers must not filter by base branch, or stacked pull "
        "requests against an integration branch run no checks; remove the "
        "filter so the workflow runs for every base:\n" + "\n".join(offenders)
    )


def test_pr_check_workflows_keep_their_pull_request_trigger() -> None:
    missing = []
    for name in PR_CHECK_WORKFLOWS:
        path = WORKFLOWS / name
        on = _on_block(path) if path.is_file() else None
        if not _triggers_on_pull_request(on):
            missing.append(name)
    assert not missing, "workflows lost their pull_request trigger:\n" + "\n".join(missing)


@pytest.mark.parametrize("suffix", ["yaml", "yml"])
def test_filter_policy_reports_only_base_filters(tmp_path: Path, suffix: str) -> None:
    filtered = tmp_path / f"filtered.{suffix}"
    filtered.write_text("on:\n  pull_request:\n    branches: [main, master]\n", encoding="utf-8")
    ignored = tmp_path / f"ignored.{suffix}"
    ignored.write_text(
        "on:\n  pull_request:\n    branches-ignore: [release/**]\n", encoding="utf-8"
    )
    clean = tmp_path / f"clean.{suffix}"
    clean.write_text(
        "on:\n  pull_request:\n    types: [opened]\npush:\n  branches: [main]\n",
        encoding="utf-8",
    )
    sequence = tmp_path / f"sequence.{suffix}"
    sequence.write_text("on: [pull_request, push]\n", encoding="utf-8")
    push_only = tmp_path / f"push-only.{suffix}"
    push_only.write_text("on:\n  push:\n    branches: [main]\n", encoding="utf-8")
    assert _pr_filter_offenders(tmp_path) == [
        f"filtered.{suffix}: pull_request branches = ['main', 'master']",
        f"ignored.{suffix}: pull_request branches-ignore = ['release/**']",
    ]
