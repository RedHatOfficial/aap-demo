"""Every ``actions/checkout`` step disables credential persistence (#528).

PR #419 hardened all workflow checkout steps with ``persist-credentials:
false``; this test keeps the standard so it is not reintroduced.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Tuple

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"


def _checkout_steps(path: Path) -> Iterator[Tuple[str, int, dict]]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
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
            if isinstance(uses, str) and uses.startswith("actions/checkout@"):
                yield job_id, index + 1, step


def test_checkouts_do_not_persist_credentials() -> None:
    offenders = []
    for path in sorted(WORKFLOWS.glob("*.yaml")):
        for job_id, step_number, step in _checkout_steps(path):
            with_block: Any = step.get("with")
            value = with_block.get("persist-credentials") if isinstance(with_block, dict) else None
            if not (value is False or str(value).strip().lower() == "false"):
                name = step.get("name") or step.get("uses")
                offenders.append(f"{path.name} job {job_id} step {step_number} ({name})")

    assert not offenders, (
        "actions/checkout steps keep the repository token; "
        "add `with: persist-credentials: false`:\n" + "\n".join(offenders)
    )
