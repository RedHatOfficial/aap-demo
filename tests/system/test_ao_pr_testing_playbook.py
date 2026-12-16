"""Offline validation of the AO PR testing playbooks with Ansible."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
BRIDGE_PLAYBOOK = REPO_ROOT / "addons/ao-pr-testing/playbooks/plaibook-review-bridge.yml"


REPO = "RedHatOfficial/aap-demo"
SHA = "a" * 40
FLAT = {"repository": REPO, "pull_request_number": 481, "head_sha": SHA}
HOOK = {"repository": {"full_name": REPO}, "pull_request": {"number": 481, "head": {"sha": SHA}}}


@pytest.mark.skipif(not shutil.which("ansible-playbook"), reason="requires Ansible")
@pytest.mark.parametrize(
    ("trigger", "commit", "saved", "live", "failure"),
    [
        (FLAT, SHA[:7], None, SHA, ""),
        (json.dumps(HOOK), SHA, None, SHA, ""),
        (dict(HOOK, number=481), SHA[:7], None, SHA, ""),
        (dict(HOOK, number=482), SHA, None, SHA, "Only review a valid PR"),
        (dict(FLAT, repository="other/repo"), SHA, None, SHA, "Only review a valid PR"),
        (dict(FLAT, head_sha="unknown"), SHA, None, SHA, "Only review a valid PR"),
        (FLAT, SHA, None, "b" * 40, "Stop if the requested revision"),
        (FLAT, "abcdef1", None, SHA, "Verify Plaibook reviewed"),
        (None, None, FLAT, SHA, ""),
        (None, None, dict(FLAT, repository="other/repo"), SHA, "Check the saved target"),
        (None, None, FLAT, "b" * 40, "Stop if the requested revision"),
    ],
)
def test_pr_guards(tmp_path, trigger, commit, saved, live, failure):
    """Exercise the real Ansible guards offline, replacing only the GitHub read."""
    root = BRIDGE_PLAYBOOK.parent
    (tmp_path / "tasks").mkdir()
    check = Path("tasks/check-pr-head.yml")
    read, verify = yaml.safe_load((root / check).read_text(encoding="utf-8"))
    assert "ansible.builtin.uri" in read
    stub = {"ansible.builtin.set_fact": {"current_pr": {"json": {"head": {"sha": live}}}}}
    (tmp_path / check).write_text(yaml.safe_dump([stub, verify]), encoding="utf-8")
    variables = {"ao_pr_repository": REPO}
    if trigger is not None:
        tasks = yaml.safe_load(BRIDGE_PLAYBOOK.read_text(encoding="utf-8"))[0]["tasks"]
        guards = [
            tasks[0],
            next(t for t in tasks if t["name"].startswith("Verify Plaibook reviewed")),
        ]
        variables.update(
            ao_pr_input=trigger,
            plaibook_primary_target={"commit": commit},
            plaibook_result={"targets": [{"commit": commit}]},
        )
        target = f"review_targets_raw == 'https://github.com/{REPO}/pull/481'"
    else:
        publisher = root / "publish-plaibook-result.yml"
        play = yaml.safe_load(publisher.read_text(encoding="utf-8"))[0]
        guards = play["tasks"][:2]
        variables.update(play["vars"], review_publication_payload=saved, github_token="fixture")
        target = f"publication_repository == '{REPO}' and publication_number | int == 481"
    guards.append({"ansible.builtin.assert": {"that": target}})
    fixture = tmp_path / "guards.yml"
    fixture.write_text(
        yaml.safe_dump(
            [{"hosts": "localhost", "gather_facts": False, "vars": variables, "tasks": guards}]
        ),
        encoding="utf-8",
    )
    run = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", "-c", "local", str(fixture)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        env=dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "tmp"), ANSIBLE_NOCOLOR="1"),
    )
    if failure:
        assert run.returncode == 2 and failure in run.stdout.split("TASK [")[-1], (
            run.stdout + run.stderr
        )
    else:
        assert run.returncode == 0, run.stdout + run.stderr
