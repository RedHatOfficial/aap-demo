"""AO PR testing playbook contracts."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
BRIDGE_PLAYBOOK = REPO_ROOT / "addons/ao-pr-testing/playbooks/plaibook-review-bridge.yml"


def test_bridge_always_publishes_payload_when_publication_is_requested() -> None:
    playbook = yaml.safe_load(BRIDGE_PLAYBOOK.read_text(encoding="utf-8"))
    tasks = playbook[0]["tasks"]
    task = next(
        task for task in tasks if task["name"].startswith("Publish the complete review payload")
    )

    assert task["when"] == ["bridge_prepare_publication | bool"]
    assert "seal_review" in task["ansible.builtin.set_stats"]["data"]["review_publication_payload"]
    payload = task["vars"]["review_data"]
    assert "'status': plaibook_result.status | default('failed')" in payload
    assert "'head_sha': requested_sha" in payload
