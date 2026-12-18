"""Every ``actions/checkout`` step disables credential persistence (#528).

PR #419 hardened all workflow checkout steps with ``persist-credentials:
false``; this test keeps the standard so it is not reintroduced.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator, Tuple

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"


def _checkout_steps(path: Path) -> Iterator[Tuple[str, int, dict]]:
    # Keep scalar spelling so YAML 1.1 values like off do not turn into False.
    document = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    if not isinstance(document, dict):
        return
    jobs = document.get("jobs")
    if not isinstance(jobs, dict):
        return
    for job_id, job in jobs.items():
        steps = job.get("steps") if isinstance(job, dict) else None
        for index, step in enumerate(steps or []):
            if not isinstance(step, dict):
                continue
            uses = step.get("uses")
            if isinstance(uses, str) and uses.strip().lower().startswith("actions/checkout@"):
                yield job_id, index + 1, step


def _offenders(directory: Path) -> list[str]:
    offenders = []
    for path in sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")]):
        for job_id, step_number, step in _checkout_steps(path):
            with_block = step.get("with")
            value = with_block.get("persist-credentials") if isinstance(with_block, dict) else None
            if not isinstance(value, str) or value.strip().lower() != "false":
                name = step.get("name") or step.get("uses")
                offenders.append(f"{path.name} job {job_id} step {step_number} ({name})")

    return offenders


def test_checkouts_do_not_persist_credentials() -> None:
    offenders = _offenders(WORKFLOWS)
    assert not offenders, (
        "actions/checkout steps keep the repository token; "
        "add `with: persist-credentials: false`:\n" + "\n".join(offenders)
    )


@pytest.mark.parametrize("suffix", ["yaml", "yml"])
def test_checkout_policy_reports_only_unsafe_steps(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"example.{suffix}"
    path.write_text(
        """jobs:
  build:
    steps:
      - uses: actions/checkout@v4
        with: {persist-credentials: false}
      - uses: actions/checkout@v4
        with: {persist-credentials: "false"}
      - uses: actions/setup-python@v5
      - uses: actions/checkout@v4
      - uses: Actions/Checkout@v4
        with: {persist-credentials: true}
      - uses: actions/checkout@v4
        with: {persist-credentials: off}
""",
        encoding="utf-8",
    )
    assert _offenders(tmp_path) == [
        f"{path.name} job build step 4 (actions/checkout@v4)",
        f"{path.name} job build step 5 (Actions/Checkout@v4)",
        f"{path.name} job build step 6 (actions/checkout@v4)",
    ]


def test_workflow_only_changes_trigger_python_tests() -> None:
    workflow = (WORKFLOWS / "python-tests.yaml").read_text(encoding="utf-8")
    triggers = yaml.load(workflow, Loader=yaml.BaseLoader)["on"]
    for event in ("pull_request", "push"):
        paths = triggers[event]["paths"]
        for suffix in ("yaml", "yml"):
            assert f".github/workflows/*.{suffix}" in paths
