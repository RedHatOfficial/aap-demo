"""PR hygiene: maintainers' PRs must link an issue, fill in a Test Plan, and sign and sign off
commits; other contributors only get warnings."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pytest

ROOT = Path(__file__).resolve().parents[2]
SIGNED_OFF = "fix: thing\n\nSigned-off-by: A Person <a@example.com>\n"
BODY = "## Summary\n\nDoes it.\n\n## Test Plan\n\n- [x] Unit tests pass\n"


def _script():
    path = ROOT / ".github/scripts/pr_hygiene.py"
    spec = importlib.util.spec_from_file_location("pr_hygiene", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _commit(message: str = SIGNED_OFF, verified: bool = True) -> Dict[str, Any]:
    return {"sha": "a" * 40, "commit": {"message": message, "verification": {"verified": verified}}}


def _run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    association: str,
    body: str = BODY,
    commits: Sequence[Dict[str, Any]] = (),
    linked: int = 1,
    labels: Sequence[str] = (),
) -> tuple:
    event = tmp_path / "event.json"
    pr = {
        "number": 7,
        "body": body,
        "author_association": association,
        "labels": [{"name": n} for n in labels],
    }
    event.write_text(json.dumps({"pull_request": pr}))
    calls: List[List[str]] = []

    def fake(args: Sequence[str]) -> str:
        calls.append(list(args))
        if args[1] == "graphql":
            return json.dumps(
                {
                    "data": {
                        "repository": {
                            "pullRequest": {"closingIssuesReferences": {"totalCount": linked}}
                        }
                    }
                }
            )
        return json.dumps([list(commits or [_commit()])])

    rc = _script().main(["owner/repo", str(event)], run=fake)
    return rc, capsys.readouterr().out


def test_a_clean_maintainer_pr_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = _run(tmp_path, capsys, association="MEMBER")
    assert rc == 0 and "passed" in out


def test_maintainer_problems_fail_with_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = _run(
        tmp_path,
        capsys,
        association="COLLABORATOR",
        body="## Test Plan\n\n- [ ] x\n",
        commits=[_commit("fix: x\n", verified=False)],
        linked=0,
    )
    assert rc == 1
    assert out.count("::error::") == 4
    for text in ("Fixes #N", "Test Plan", "Signed-off-by", "verified signature"):
        assert text in out


def test_outside_contributors_only_get_warnings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = _run(
        tmp_path,
        capsys,
        association="FIRST_TIME_CONTRIBUTOR",
        body="",
        commits=[_commit("fix: x\n", verified=False)],
        linked=0,
    )
    assert rc == 0
    assert "::error::" not in out and out.count("::warning::") == 4
    assert "maintainer will help" in out


def test_no_issue_label_skips_the_issue_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = _run(tmp_path, capsys, association="OWNER", linked=0, labels=["no-issue"])
    assert rc == 0, out


@pytest.mark.parametrize(
    ("body", "filled"),
    [
        (BODY, True),
        ("## Testing\n\nRan pytest: 1777 passed.\n", True),
        (
            "## Test Plan\n<!-- list commands -->\n- [ ] Unit tests pass\n\n"
            "## Checklist\n- [x] a\n",
            False,
        ),
        ("## Summary\n\nNo tests section.\n", False),
    ],
)
def test_testing_section_needs_real_content(body: str, filled: bool) -> None:
    assert _script().testing_section_filled(body) is filled
