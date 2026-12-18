"""Offline validation of the AO PR testing playbooks with Ansible."""

from __future__ import annotations

import base64
import hashlib
import hmac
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
        ("pr:" + repr(HOOK), SHA, None, SHA, ""),
        ("pr:" + repr(FLAT), SHA, None, SHA, ""),
        (FLAT, SHA[:7], None, SHA, ""),
        (json.dumps(HOOK), SHA, None, SHA, ""),
        (dict(HOOK, number=481), SHA[:7], None, SHA, ""),
        (dict(HOOK, number=482), SHA, None, SHA, "Only review a valid PR"),
        (dict(FLAT, repository="other/repo"), SHA, None, SHA, "Only review a valid PR"),
        (dict(FLAT, head_sha="unknown"), SHA, None, SHA, "Only review a valid PR"),
        (FLAT, SHA, None, "b" * 40, "Stop if the requested revision"),
        (FLAT, "abcdef1", None, SHA, "Verify Plaibook reviewed"),
        (None, None, FLAT, SHA, ""),
        (None, None, "forged", SHA, "Check the saved target"),
        (None, None, dict(FLAT, repository="other/repo"), SHA, "Check the saved target"),
        (None, None, FLAT, "b" * 40, "Stop if the requested revision"),
    ],
)
def test_pr_guards(tmp_path, trigger, commit, saved, live, failure):
    """Exercise the real Ansible guards offline, replacing only the GitHub read."""
    root = BRIDGE_PLAYBOOK.parent
    shutil.copytree(root / "filter_plugins", tmp_path / "filter_plugins")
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
        key = "fixture"
        data = base64.urlsafe_b64encode(json.dumps(saved).encode())
        signature = hmac.new(key.encode(), data, hashlib.sha256).hexdigest()
        envelope = signature + "." + data.decode()
        variables.update(
            play["vars"],
            review_signing_key=key,
            review_publication_payload=envelope if saved != "forged" else envelope + "x",
            github_token="fixture",
        )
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
        env=dict(
            os.environ,
            ANSIBLE_LOCAL_TEMP=str(tmp_path / "tmp"),
            ANSIBLE_REMOTE_TMP=str(tmp_path / "tmp"),
            ANSIBLE_NOCOLOR="1",
        ),
    )
    if failure:
        assert run.returncode == 2 and failure in run.stdout.split("TASK [")[-1], (
            run.stdout + run.stderr
        )
    else:
        assert run.returncode == 0, run.stdout + run.stderr


def run_tasks(tmp_path, tasks, variables, *, success=True):
    """Run actual local tasks, with HTTP responses supplied by the test.

    Both ANSIBLE_LOCAL_TEMP and ANSIBLE_REMOTE_TMP are set: local-connection
    tasks still consult the remote temporary-directory setting, and would
    otherwise write under ~/.ansible/tmp (#506).
    """
    root = BRIDGE_PLAYBOOK.parent
    shutil.copytree(root / "filter_plugins", tmp_path / "filter_plugins")
    fixture = tmp_path / "check.yml"
    fixture.write_text(
        yaml.safe_dump([dict(hosts="localhost", gather_facts=False, vars=variables, tasks=tasks)]),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", "-c", "local", str(fixture)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        env=dict(
            os.environ,
            ANSIBLE_LOCAL_TEMP=str(tmp_path / "tmp"),
            ANSIBLE_REMOTE_TMP=str(tmp_path / "tmp"),
            ANSIBLE_NOCOLOR="1",
        ),
    )
    assert result.returncode == (0 if success else 2), result.stdout + result.stderr
    return result.stdout


@pytest.mark.skipif(not shutil.which("ansible-playbook"), reason="requires Ansible")
@pytest.mark.parametrize("count", [101, 102, 3001])
def test_complete_file_set_required(tmp_path, count):
    all_tasks = yaml.safe_load(BRIDGE_PLAYBOOK.read_text(encoding="utf-8"))[0]["tasks"]
    start = next(i for i, t in enumerate(all_tasks) if t["name"].startswith("Initialize finding"))
    tasks = all_tasks[start : start + 5]
    block = tasks[1]["block"]
    read = block[3]
    assert "page={{ item }}" in read.pop("ansible.builtin.uri")["url"]
    read["ansible.builtin.set_fact"] = {"batch": "{{ pages[item - 1] }}"}
    block.insert(
        4,
        {
            "ansible.builtin.set_fact": {
                "github_pr_files": {
                    "results": (
                        "{{ github_pr_files.results "
                        "| map(attribute='ansible_facts.batch') | list }}"
                    )
                }
            }
        },
    )
    pages = [
        {"json": [{"filename": str(i)} for i in range(100)]},
        {"json": [{"filename": "last.py"}]},
    ]
    variables = dict(
        pages=pages,
        current_pr={"json": {"changed_files": count}},
        plaibook_result={"status": "ok"},
        plaibook_primary_target={"verdict": "FAIL"},
        plaibook_detail={"findings": [{"file": "last.py"}]},
    )
    tasks.append(
        {
            "ansible.builtin.assert": {
                "that": [
                    "review_effective_verdict == 'FAIL'",
                    "review_current_findings | length == 1",
                    "review_stale_findings | length == 0",
                ]
            }
        }
    )
    out = run_tasks(tmp_path, tasks, variables, success=count == 101)
    if count != 101:
        assert ("Incomplete GitHub" if count == 102 else "full PR diff") in out


@pytest.mark.skipif(not shutil.which("ansible-playbook"), reason="requires Ansible")
def test_only_edit_publisher_records_and_do_not_publish_process_output(tmp_path):
    play = yaml.safe_load(
        (BRIDGE_PLAYBOOK.parent / "publish-plaibook-result.yml").read_text(encoding="utf-8")
    )[0]
    tasks = [
        t
        for t in play["tasks"]
        if t["name"].startswith(("Select the existing", "Build the marked"))
    ]
    marker = "<!-- aap-demo-plaibook-"

    def entries(kind):
        body = f"{marker}{kind} -->\n(https://github.com/{REPO}/pull/481)"
        good = {"user": {"id": 1}, "body": body, "number": 5, "id": 5}
        return {
            "json": [dict(good, user={"id": 2}, number=1, id=1), dict(good, body=None, id=2), good]
        }

    issues = entries("stale-findings")
    good = issues["json"][-1]
    issues["json"][:0] = [
        dict(good, pull_request={}, number=3),
        dict(good, body=good["body"].replace("481", "4810"), number=4),
    ]
    variables = dict(
        publisher={"json": {"id": 1}},
        github_open_issues=issues,
        github_review_comments=entries("review"),
        publication_repository=REPO,
        publication_number=481,
        publication_token="fixture",
        publication_payload={"verdict": "BLOCKED", "error": "private-output"},
    )
    tasks.append(
        {
            "ansible.builtin.assert": {
                "that": [
                    "github_review_comment_id | int == 5",
                    "github_stale_issue_id | int == 5",
                    "'private-output' not in review_comment_body",
                ]
            }
        }
    )
    run_tasks(tmp_path, tasks, variables)


@pytest.mark.skipif(not shutil.which("ansible-playbook"), reason="requires Ansible")
@pytest.mark.parametrize("record,failed", [(0, ""), (5, ""), (5, "issue"), (5, "comment")])
def test_publication_preserves_write_results_for_retry(tmp_path, record, failed):
    """Exercise the write branches without making network requests."""
    play = yaml.safe_load(
        (BRIDGE_PLAYBOOK.parent / "publish-plaibook-result.yml").read_text(encoding="utf-8")
    )[0]
    tasks = []
    for task in play["tasks"]:
        if task.get("register", "").endswith("_write"):
            # A skipped task also sets its register. Preserve Ansible's real
            # register semantics so a skipped POST cannot hide a failed PATCH.
            request = task.pop("ansible.builtin.uri")
            kind = "issue" if "issue" in task["register"] else "comment"
            task["mock_write"] = {
                "method": request["method"],
                "url": request["url"],
                "status": 403 if failed == kind else request["status_code"],
            }
            tasks.append(task)
    library = tmp_path / "library"
    library.mkdir()
    (library / "mock_write.py").write_text(
        """#!/usr/bin/python
from ansible.module_utils.basic import AnsibleModule
module = AnsibleModule(argument_spec=dict(method={}, url={}, status=dict(type="int")))
module.exit_json(**module.params)
""",
        encoding="utf-8",
    )
    tasks.append(play["tasks"][-1])
    method = "PATCH" if record else "POST"
    base = f"https://api.github.com/repos/{REPO}/issues"
    expected = {
        "github_stale_issue_write": base + ("/5" if record else ""),
        "github_review_comment_write": base + ("/comments/5" if record else "/481/comments"),
    }
    assertions = []
    for name, url in expected.items():
        assertions.extend([f"{name}.method == '{method}'", f"{name}.url == '{url}'"])
    tasks.append({"ansible.builtin.assert": {"that": assertions}})
    variables = dict(
        publication_repository=REPO,
        publication_number=481,
        publication_token="fixture",
        publication_payload={"verdict": "BLOCKED"},
        review_comment_body="review",
        stale_findings_issue_body="issue",
        github_review_comment_id=record,
        github_stale_issue_id=record,
    )
    out = run_tasks(tmp_path, tasks, variables, success=not failed)
    if failed:
        assert "GitHub publication failed" in out
