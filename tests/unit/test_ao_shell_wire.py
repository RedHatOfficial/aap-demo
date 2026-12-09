"""Regression coverage for the Bash AO wiring helpers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON_WIRE = REPO_ROOT / "includes" / "addon-wire.sh"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="requires a POSIX Bash environment")


def _run_bash(tmp_path: Path, body: str, **env: str) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "exercise-wire.sh"
    script.write_text(
        f"#!/usr/bin/env bash\nset -euo pipefail\nsource {ADDON_WIRE}\n{body}\n",
        encoding="utf-8",
    )
    return subprocess.run(
        ["bash", str(script)],
        cwd=REPO_ROOT,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def test_optional_ollama_host_failure_keeps_other_allowed_hosts(tmp_path: Path) -> None:
    result = _run_bash(
        tmp_path,
        """
wire_aap_route_host() { printf 'aap.apps.example.test\\n'; }
wire_ao_route_host() { printf 'ao.apps.example.test\\n'; }
wire_mcp_route_host() { printf 'mcp.apps.example.test\\n'; }
wire_ollama_allowed_host() { return 1; }
wire_ao_integration_allowed_hosts_json
""",
    )

    assert result.returncode == 0, result.stderr
    hosts = json.loads(result.stdout)
    assert "aap.apps.example.test" in hosts
    assert "ao.apps.example.test" in hosts
    assert "mcp.apps.example.test" in hosts
    assert "aap.aap-operator.svc.cluster.local" in hosts
    assert "aap-mcp-server.aap-operator.svc.cluster.local" in hosts


def test_ao_rollout_wait_reports_each_success(tmp_path: Path) -> None:
    result = _run_bash(
        tmp_path,
        """
kubectl() {
  printf 'deployment "%s" successfully rolled out\\n' "${3#deployment/}"
}
if wire_ao_wait_for_workload_rollout; then result=0; else result=$?; fi
printf 'RESULT=%s\\n' "$result"
""",
    )

    assert result.returncode == 0, result.stderr
    for deployment in (
        "automation-orchestrator-backend",
        "automation-orchestrator-worker",
        "automation-orchestrator-background-worker",
    ):
        assert f"Waiting for {deployment} rollout" in result.stdout
        assert f"{deployment} rollout complete" in result.stdout
    assert "RESULT=0" in result.stdout


def test_ao_rollout_failure_is_reported_and_returned_after_all_waits(
    tmp_path: Path,
) -> None:
    result = _run_bash(
        tmp_path,
        """
kubectl() {
  local deployment=${3#deployment/}
  if [ "$deployment" = automation-orchestrator-worker ]; then
    printf 'deployment timed out\\n' >&2
    return 1
  fi
  printf 'deployment "%s" successfully rolled out\\n' "$deployment"
}
if wire_ao_wait_for_workload_rollout; then result=0; else result=$?; fi
printf 'RESULT=%s\\n' "$result"
""",
    )

    assert result.returncode == 0, result.stderr
    assert "Rollout failed for automation-orchestrator-worker" in result.stderr
    assert "automation-orchestrator-background-worker rollout complete" in result.stdout
    assert "RESULT=1" in result.stdout
