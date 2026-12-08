#!/usr/bin/env python3
"""Re-run a workflow run whose only failures are jobs GitHub never placed on a runner.

GitHub sometimes gives up on a hosted job before any runner picks it up, most
often on macOS arm64. The job ends cancelled after about 15 minutes, with no
steps and the annotation "The job was not acquired by Runner of type hosted
even after multiple attempts". Re-running it is the fix.

- Every failed or cancelled job of the attempt carries that annotation:
  ``gh run rerun --failed``.
- Any job failed for another reason: nothing is re-run. The run needs a person
  anyway, and re-running would hide a flaky failure behind a retry.
- No failed jobs: nothing to do.

The workflow caps the attempts, so a runner shortage that lasts does not
re-run forever.

Usage: retry_unplaced_jobs.py <owner/repo> <run id> <attempt>
Set DRY_RUN=1 to report without re-running.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Callable, List, Mapping, Tuple

#: The text GitHub puts on a job it could not place on a hosted runner.
UNPLACED = "was not acquired by Runner"
Runner = Callable[[List[str]], "subprocess.CompletedProcess[str]"]

#: Bound on each gh call, so a stalled API request fails the job instead of hanging it.
GH_TIMEOUT_SECONDS = 120


def _run(argv: List[str]) -> "subprocess.CompletedProcess[str]":
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, check=False, timeout=GH_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired:
        raise SystemExit(f"{' '.join(argv)} did not finish within {GH_TIMEOUT_SECONDS}s") from None


def _gh_json(argv: List[str], run: Runner) -> object:
    result = run(argv)
    if result.returncode != 0:
        raise SystemExit(f"{' '.join(argv)} failed: {(result.stderr or result.stdout).strip()}")
    return json.loads(result.stdout or "null")


def failed_jobs(
    repo: str, run_id: str, attempt: str, *, run: Runner = _run
) -> List[Tuple[int, str]]:
    """``(job id, name)`` for each failed or cancelled job of one attempt."""
    jobs: List[Tuple[int, str]] = []
    page = 1
    while True:
        data = _gh_json(
            [
                "gh",
                "api",
                f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs"
                f"?per_page=100&page={page}",
            ],
            run,
        )
        batch = data.get("jobs", []) if isinstance(data, dict) else []
        for job in batch:
            if job.get("conclusion") in ("failure", "cancelled"):
                jobs.append((int(job["id"]), str(job.get("name", job["id"]))))
        if len(batch) < 100:
            return jobs
        page += 1


def unplaced(repo: str, job_id: int, *, run: Runner = _run) -> bool:
    """True when GitHub's annotations say no runner ever picked the job up."""
    data = _gh_json(["gh", "api", f"repos/{repo}/check-runs/{job_id}/annotations"], run)
    notes = data if isinstance(data, list) else []
    return any(UNPLACED in str(note.get("message", "")) for note in notes)


def main(argv: List[str], *, run: Runner = _run, env: Mapping[str, str] = os.environ) -> int:
    if len(argv) != 4:
        print("Usage: retry_unplaced_jobs.py <owner/repo> <run id> <attempt>", file=sys.stderr)
        return 2
    repo, run_id, attempt = argv[1:]
    jobs = failed_jobs(repo, run_id, attempt, run=run)
    if not jobs:
        print("No failed jobs.")
        return 0
    others = []
    for job_id, name in jobs:
        if unplaced(repo, job_id, run=run):
            print(f"Never placed on a runner: {name}")
        else:
            others.append(name)
            print(f"Failed for another reason: {name}")
    if others:
        print("Not re-running: a job failed for another reason.")
        return 0
    command = ["gh", "run", "rerun", run_id, "--failed", "--repo", repo]
    if env.get("DRY_RUN"):
        print("Would run: " + " ".join(command))
        return 0
    result = run(command)
    if result.returncode != 0:
        raise SystemExit(f"gh run rerun failed: {(result.stderr or result.stdout).strip()}")
    print(f"Re-running the failed jobs of run {run_id}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
