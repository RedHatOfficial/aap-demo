"""CI re-runs a workflow run only when GitHub never placed its failed jobs on a runner."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from typing import Dict, List

import pytest

ROOT = Path(__file__).resolve().parents[2]
REPO = "owner/repo"
UNPLACED = "The job was not acquired by Runner of type hosted even after multiple attempts"


def _script():
    path = ROOT / ".github/scripts/retry_unplaced_jobs.py"
    spec = importlib.util.spec_from_file_location("retry_unplaced_jobs", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeGh:
    """Answers ``gh api`` from canned jobs and annotations, and records every call."""

    def __init__(self, jobs: List[dict], notes: Dict[int, List[str]], *, rerun_rc: int = 0):
        self.jobs = jobs
        self.notes = notes
        self.rerun_rc = rerun_rc
        self.calls: List[List[str]] = []

    def __call__(self, argv: List[str]) -> "subprocess.CompletedProcess[str]":
        self.calls.append(argv)
        if argv[:3] == ["gh", "run", "rerun"]:
            return subprocess.CompletedProcess(argv, self.rerun_rc, "", "boom")
        path = argv[2]
        if "/jobs?" in path:
            page = int(path.rsplit("page=", 1)[1])
            batch = self.jobs[(page - 1) * 100 : page * 100]
            return subprocess.CompletedProcess(argv, 0, json.dumps({"jobs": batch}), "")
        job_id = int(path.split("/check-runs/")[1].split("/")[0])
        body = [{"message": text} for text in self.notes.get(job_id, [])]
        return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")

    @property
    def reran(self) -> bool:
        return any(call[:3] == ["gh", "run", "rerun"] for call in self.calls)


def _job(job_id: int, conclusion: str, name: str = "") -> dict:
    return {"id": job_id, "name": name or f"job {job_id}", "conclusion": conclusion}


def _main(gh: FakeGh, **env: str) -> int:
    return _script().main(["retry", REPO, "42", "1"], run=gh, env=env)


def test_reruns_when_every_failed_job_was_never_placed(capsys) -> None:
    gh = FakeGh(
        [_job(1, "success"), _job(2, "cancelled", "Unit (macos-latest, py3.13)")],
        {2: [UNPLACED, "Due to capacity constraints, jobs may queue longer."]},
    )
    assert _main(gh) == 0
    assert gh.calls[-1] == ["gh", "run", "rerun", "42", "--failed", "--repo", REPO]
    assert "Never placed on a runner: Unit (macos-latest, py3.13)" in capsys.readouterr().out
    assert gh.calls[0][2] == f"repos/{REPO}/actions/runs/42/attempts/1/jobs?per_page=100&page=1"


def test_a_real_failure_is_not_rerun(capsys) -> None:
    gh = FakeGh(
        [_job(1, "failure", "Unit (windows-latest, py3.9)"), _job(2, "cancelled")],
        {1: ["Process completed with exit code 1."], 2: [UNPLACED]},
    )
    assert _main(gh) == 0
    assert not gh.reran
    out = capsys.readouterr().out
    assert "Failed for another reason: Unit (windows-latest, py3.9)" in out
    assert "Not re-running" in out


def test_nothing_failed_means_nothing_to_do() -> None:
    gh = FakeGh([_job(1, "success"), _job(2, "skipped")], {})
    assert _main(gh) == 0
    assert not gh.reran
    assert len(gh.calls) == 1


def test_dry_run_reports_without_rerunning(capsys) -> None:
    gh = FakeGh([_job(2, "cancelled")], {2: [UNPLACED]})
    assert _main(gh, DRY_RUN="1") == 0
    assert not gh.reran
    assert "Would run: gh run rerun 42 --failed" in capsys.readouterr().out


def test_reads_every_page_of_jobs() -> None:
    jobs = [_job(i, "success") for i in range(1, 101)] + [_job(101, "cancelled")]
    gh = FakeGh(jobs, {101: [UNPLACED]})
    assert _main(gh) == 0
    assert gh.reran


def test_a_failed_rerun_fails_the_job() -> None:
    gh = FakeGh([_job(2, "cancelled")], {2: [UNPLACED]}, rerun_rc=1)
    with pytest.raises(SystemExit, match="gh run rerun failed: boom"):
        _main(gh)


def test_a_failed_api_call_fails_the_job() -> None:
    def broken(argv: List[str]) -> "subprocess.CompletedProcess[str]":
        return subprocess.CompletedProcess(argv, 1, "", "HTTP 403")

    with pytest.raises(SystemExit, match="HTTP 403"):
        _script().main(["retry", REPO, "42", "1"], run=broken, env={})


def test_wrong_arguments_print_usage(capsys) -> None:
    assert _script().main(["retry", REPO], run=FakeGh([], {}), env={}) == 2
    assert "Usage:" in capsys.readouterr().err
