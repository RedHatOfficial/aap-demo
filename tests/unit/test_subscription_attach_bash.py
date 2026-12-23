"""The subscription-attach bash addon attaches after auto-selection and bounds every API call.

Regression tests for #409: the interactive fallback used to ``return 0`` right
after auto-selecting a subscription, so the attach POST never ran and the addon
reported success without attaching. The subscriptions and attach curls also had
no connection or total timeouts, so an unresponsive gateway could hang deploy.
"""

from __future__ import annotations

import json
import os
import pty
import shutil
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "addons" / "subscription-attach" / "deploy.sh"

SUBSCRIPTIONS = [
    {
        "product_name": "Red Hat Ansible Automation Platform",
        "valid_key": True,
        "subscription_name": "Developer Subscription",
        "subscription_id": "dev-1",
    },
    {
        "product_name": "Red Hat Ansible Automation Platform",
        "valid_key": True,
        "subscription_name": "Premium Subscription",
        "subscription_id": "prem-2",
    },
]

LICENSED_CONFIG = {
    "license_info": {
        "valid_key": True,
        "license_type": "self-service",
        "subscription_name": "Developer Subscription",
    }
}

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")


@pytest.fixture()
def harness(tmp_path: Path):
    """Extract attach_subscription() and run it against mocked kubectl/curl."""
    source = SCRIPT.read_text(encoding="utf-8")
    body = source.split("\nattach_subscription() {", 1)[1].split("\nmain() {", 1)[0]
    subs_json = tmp_path / "subscriptions.json"
    subs_json.write_text(json.dumps(SUBSCRIPTIONS), encoding="utf-8")
    config_json = tmp_path / "config.json"
    config_json.write_text(json.dumps(LICENSED_CONFIG), encoding="utf-8")
    curl_log = tmp_path / "curl.log"
    stubs = """
info() { echo "INFO: $*"; }
warn() { echo "WARN: $*" >&2; }
error() { echo "ERROR: $*" >&2; }
sleep() { :; }
kubectl() {
  case "$*" in
    *route*) echo "aap.example.com" ;;
    *aap-admin-password*) echo "cHdk" ;;
    *) echo "" ;;
  esac
}
base64() { cat; }
curl() {
  printf '%s\\n' "${*//$'\\n'/ }" >> "__CURL_LOG__"
  local url
  for url; do :; done
  case "$url" in
    *config/subscriptions/*) cat "__SUBS_JSON__" ;;
    *config/attach/*) echo '{"id": 1}' ;;
    *config/*) cat "__CONFIG_JSON__" ;;
    *) echo '{}' ;;
  esac
}
NAMESPACE=aap
"""
    stubs = (
        stubs.replace("__CURL_LOG__", str(curl_log))
        .replace("__SUBS_JSON__", str(subs_json))
        .replace("__CONFIG_JSON__", str(config_json))
    )
    script_path = tmp_path / "attach_test.sh"
    script_path.write_text(
        stubs + "\nattach_subscription() {\n" + body + "\nattach_subscription\n",
        encoding="utf-8",
    )
    return script_path, curl_log


def _run(
    script_path: Path, *, pty_stdin: bool, write: bytes = b"", interactive: bool = False
) -> subprocess.CompletedProcess:
    """Run the extracted function; pty_stdin makes `[ -t 0 ]` true."""
    env = dict(os.environ)
    if interactive:
        env["SUBSCRIPTION_INTERACTIVE"] = "true"
    if not pty_stdin:
        return subprocess.run(
            ["bash", str(script_path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=90,
            env=env,
        )
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        ["bash", str(script_path)],
        stdin=slave,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    os.close(slave)
    if write:
        os.write(master, write)
        # Let the child's `read` consume the line before the master closes;
        # closing first can discard the queued input and force the fallback.
        time.sleep(0.5)
    os.close(master)  # closing the master EOFs the `read -t 60`, falling back at once
    out, err = proc.communicate(timeout=90)
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def _attach_line(curl_log: Path) -> str:
    lines = curl_log.read_text(encoding="utf-8").splitlines()
    attach = [line for line in lines if "config/attach/" in line]
    assert attach, "the attach POST never ran; curl calls:\n" + "\n".join(lines)
    return attach[0]


def test_automatic_mode_attaches_and_bounds_every_curl(harness) -> None:
    script_path, curl_log = harness
    result = _run(script_path, pty_stdin=False)
    assert result.returncode == 0, result.stderr
    for line in curl_log.read_text(encoding="utf-8").splitlines():
        assert "--connect-timeout 10" in line, line
        assert "--max-time 30" in line, line
    assert "dev-1" in _attach_line(curl_log)


def test_interactive_timeout_falls_through_to_attach(harness) -> None:
    script_path, curl_log = harness
    # pty stdin satisfies `[ -t 0 ]`; closing the master EOFs the selection
    # `read`, which is the timeout/empty-selection fallback path. Before the
    # fix this returned from the function and the attach POST never ran.
    result = _run(script_path, pty_stdin=True, interactive=True)
    assert result.returncode == 0, result.stderr
    assert "dev-1" in _attach_line(curl_log)


def test_interactive_manual_selection_uses_choice(harness) -> None:
    script_path, curl_log = harness
    result = _run(script_path, pty_stdin=True, write=b"2\n", interactive=True)
    assert result.returncode == 0, result.stderr
    assert "prem-2" in _attach_line(curl_log)
