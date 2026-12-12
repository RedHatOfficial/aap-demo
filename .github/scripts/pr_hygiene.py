#!/usr/bin/env python3
"""Check a pull request against CONTRIBUTING.md before review.

- It links the issue it resolves (``Fixes #N``, ``Closes #N``, ``Resolves #N``,
  or an issue linked in the sidebar). The ``no-issue`` label skips this check.
- Its description has a Test Plan (or Testing) section with something filled in.
- Every commit has a ``Signed-off-by`` line (DCO).
- Every commit has a verified signature.

Maintainers (repository owners, members and collaborators) get errors that
fail the check. Everyone else gets the same notes as warnings and a passing
check, so first-time contributors are never blocked; a maintainer helps them
finish. Draft pull requests are skipped by the workflow.

Usage: pr_hygiene.py <owner/repo> <event.json>
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from typing import Any, Callable, Dict, List, Sequence

ENFORCED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
SKIP_ISSUE_LABEL = "no-issue"
GH_TIMEOUT_SECONDS = 120

Gh = Callable[[Sequence[str]], str]

_LINKED = """
query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){
  pullRequest(number:$number){closingIssuesReferences(first:1){totalCount}}}}"""

_SIGNOFF = re.compile(r"^Signed-off-by: .+ <[^>]+>\s*$", re.MULTILINE)
_TEST_HEADING = re.compile(
    r"^#{1,6}\s*(test plan|testing|tests?)\b.*$", re.IGNORECASE | re.MULTILINE
)
_HEADING = re.compile(r"^#{1,6}\s", re.MULTILINE)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_EMPTY_BOX = re.compile(r"^\s*[-*]\s*\[ \]")


def gh(args: Sequence[str]) -> str:
    result = subprocess.run(
        ["gh", *args], capture_output=True, text=True, timeout=GH_TIMEOUT_SECONDS, check=False
    )
    if result.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {result.stderr.strip()}")
    return result.stdout


def testing_section_filled(body: str) -> bool:
    """True when a Test Plan / Testing section has text beyond comments and empty boxes."""
    body = _COMMENT.sub("", body or "")
    match = _TEST_HEADING.search(body)
    if not match:
        return False
    rest = body[match.end() :]
    following = _HEADING.search(rest)
    section = rest[: following.start()] if following else rest
    lines = [line.strip() for line in section.splitlines() if line.strip()]
    return any(not _EMPTY_BOX.match(line) for line in lines)


def problems(pr: Dict[str, Any], commits: List[Dict[str, Any]], linked_issues: int) -> List[str]:
    found: List[str] = []
    labels = {label.get("name") for label in pr.get("labels") or []}
    if linked_issues == 0 and SKIP_ISSUE_LABEL not in labels:
        found.append(
            "Link the issue this resolves: add `Fixes #N` to the description "
            f"(or, when there is no issue, ask a maintainer for the `{SKIP_ISSUE_LABEL}` label)."
        )
    if not testing_section_filled(pr.get("body") or ""):
        found.append(
            "Fill in the Test Plan section of the description: what you ran and what happened."
        )
    no_signoff, unverified = [], []
    for item in commits:
        commit = item.get("commit") or {}
        label = f"{item.get('sha', '')[:7]} {(commit.get('message') or '').splitlines()[0][:60]}"
        if not _SIGNOFF.search(commit.get("message") or ""):
            no_signoff.append(label)
        if not (commit.get("verification") or {}).get("verified"):
            unverified.append(label)
    if no_signoff:
        found.append(
            "Commits without `Signed-off-by` (use `git commit -s`; fix with "
            "`git rebase --signoff origin/main`): " + "; ".join(no_signoff)
        )
    if unverified:
        found.append(
            "Commits without a verified signature (set up commit signing, then "
            "`git rebase -S origin/main`): " + "; ".join(unverified)
        )
    return found


def main(argv: Sequence[str], run: Gh = gh) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    repo, event_path = argv
    with open(event_path, encoding="utf-8") as handle:
        pr = json.load(handle)["pull_request"]
    owner, name = repo.split("/", 1)
    number = int(pr["number"])
    commits = json.loads(
        run(["api", "--paginate", "--slurp", f"repos/{repo}/pulls/{number}/commits"])
    )
    if commits and isinstance(commits[0], list):
        commits = [c for page in commits for c in page]
    linked = json.loads(
        run(
            [
                "api",
                "graphql",
                "-f",
                f"query={_LINKED}",
                "-f",
                f"owner={owner}",
                "-f",
                f"name={name}",
                "-F",
                f"number={number}",
            ]
        )
    )["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["totalCount"]

    found = problems(pr, commits, linked)
    enforced = pr.get("author_association") in ENFORCED
    level = "error" if enforced else "warning"
    for message in found:
        print(f"::{level}::{message}")
    if not found:
        print("Pull request checks passed.")
        return 0
    if not enforced:
        print("These are suggestions. A maintainer will help with anything left before merging.")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
