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
AO_PR_TESTING_DEPLOY = REPO_ROOT / "addons" / "ao-pr-testing" / "deploy.sh"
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
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "AAP_DEMO_DIR": str(tmp_path / ".aap-demo"),
            "AO_STATE_DIR": str(tmp_path / ".aap-demo" / "ao"),
            "NAMESPACE": "aap-operator",
            "AO_NAMESPACE": "automation-orchestrator",
            "KUBECONFIG": str(tmp_path / "kubeconfig"),
            **env,
        },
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
  if [ "$1" = get ]; then return 0; fi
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
  if [ "$1" = get ]; then return 0; fi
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
    assert "Rollout failed for automation-orchestrator-worker (kubectl exit 1)" in result.stderr
    assert "automation-orchestrator-background-worker rollout complete" in result.stdout
    assert "RESULT=1" in result.stdout


def test_ao_rollout_wait_skips_missing_deployments(tmp_path: Path) -> None:
    result = _run_bash(
        tmp_path,
        """
kubectl() {
  if [ "$1" = get ] && [ "$3" = automation-orchestrator-background-worker ]; then
    return 1
  fi
  if [ "$1" = get ]; then return 0; fi
  printf 'deployment "%s" successfully rolled out\\n' "${3#deployment/}"
}
if wire_ao_wait_for_workload_rollout; then result=0; else result=$?; fi
printf 'RESULT=%s\\n' "$result"
""",
    )

    assert result.returncode == 0, result.stderr
    assert "automation-orchestrator-backend rollout complete" in result.stdout
    assert "automation-orchestrator-worker rollout complete" in result.stdout
    assert "Skipping automation-orchestrator-background-worker rollout" in result.stdout
    assert "Waiting for automation-orchestrator-background-worker rollout" not in result.stdout
    assert "RESULT=0" in result.stdout


def test_ao_rollout_wait_uses_configured_timeout(tmp_path: Path) -> None:
    result = _run_bash(
        tmp_path,
        """
kubectl() {
  if [ "$1" = get ]; then return 0; fi
  printf 'TIMEOUT=%s\\n' "$6"
}
wire_ao_wait_for_workload_rollout
""",
        AO_ROLLOUT_TIMEOUT="7",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("TIMEOUT=--timeout=7s") == 3


def test_network_access_shares_one_rollout_deadline(tmp_path: Path) -> None:
    result = _run_bash(
        tmp_path,
        """
wire_ao_deployed() { return 0; }
wire_aap_deployed() { return 0; }
wire_ao_integration_allowed_hosts_json() { printf '["aap.apps.example.test"]\\n'; }
wire_ao_route_host_aliases() { printf 'HOST_ALIASES_DEADLINE=%s\\n' "$1"; }
wire_ao_network_access_current() { return 1; }
wire_ao_patch_deployment_env() { return 0; }
wire_ao_wait_for_workload_rollout() { printf 'ALLOW_LIST_DEADLINE=%s\\n' "$1"; }
wire_ao_restart_remaining_ao_deployments() { :; }
kubectl() { return 0; }
wire_ao_network_access
""",
        AO_ROLLOUT_TIMEOUT="13",
    )

    assert result.returncode == 0, result.stderr
    host_deadline = next(
        line.split("=", 1)[1]
        for line in result.stdout.splitlines()
        if line.startswith("HOST_ALIASES_DEADLINE=")
    )
    allowlist_deadline = next(
        line.split("=", 1)[1]
        for line in result.stdout.splitlines()
        if line.startswith("ALLOW_LIST_DEADLINE=")
    )
    assert host_deadline == allowlist_deadline


def test_already_configured_network_access_still_checks_rollout(tmp_path: Path) -> None:
    result = _run_bash(
        tmp_path,
        """
wire_ao_deployed() { return 0; }
wire_aap_deployed() { return 0; }
wire_ao_integration_allowed_hosts_json() { printf '["aap.apps.example.test"]\\n'; }
wire_ao_route_host_aliases() { return 0; }
wire_ao_network_access_current() { return 0; }
wire_ao_wait_for_workload_rollout() { return 1; }
if wire_ao_network_access; then result=0; else result=$?; fi
printf 'RESULT=%s\\n' "$result"
""",
    )

    assert result.returncode == 0, result.stderr
    assert "AO integration allow-list already configured" in result.stdout
    assert "workloads are not healthy" in result.stderr
    assert "RESULT=1" in result.stdout


def test_host_alias_rollout_failure_warns_but_network_rollout_failure_returns_error(
    tmp_path: Path,
) -> None:
    result = _run_bash(
        tmp_path,
        """
wire_ao_deployed() { return 0; }
wire_aap_deployed() { return 0; }
wire_ao_integration_allowed_hosts_json() { printf '["aap.apps.example.test"]\\n'; }
wire_ao_route_host_aliases() { printf 'HOST_ALIASES_ATTEMPTED\\n'; return 1; }
wire_ao_network_access_current() { return 1; }
wire_ao_patch_deployment_env() { printf 'PATCHED=%s\\n' "$1"; return 0; }
wire_ao_wait_for_workload_rollout() { printf 'ALLOW_LIST_ROLLOUT_ATTEMPTED\\n'; return 1; }
kubectl() { return 0; }
if wire_ao_network_access; then result=0; else result=$?; fi
printf 'RESULT=%s\\n' "$result"
""",
    )

    assert result.returncode == 0, result.stderr
    assert "AO hostAliases could not be refreshed; continuing" in result.stderr
    assert result.stdout.count("PATCHED=") == 3
    assert "ALLOW_LIST_ROLLOUT_ATTEMPTED" in result.stdout
    assert "RESULT=1" in result.stdout


def test_route_host_aliases_returns_error_when_router_ip_is_missing(tmp_path: Path) -> None:
    result = _run_bash(
        tmp_path,
        """
wire_ao_deployed() { return 0; }
wire_ingress_router_ip() { return 0; }
if wire_ao_route_host_aliases; then result=0; else result=$?; fi
printf 'RESULT=%s\\n' "$result"
""",
    )

    assert result.returncode == 0, result.stderr
    assert "ingress router ClusterIP not found" in result.stderr
    assert "RESULT=1" in result.stdout


def test_ao_pr_testing_route_wait_reports_rollout_failure(tmp_path: Path) -> None:
    deploy_source = AO_PR_TESTING_DEPLOY.read_text(encoding="utf-8")
    function_body = deploy_source.split("allow_openshift_mcp_route() {", 1)[1].split("\n}\n", 1)[0]
    result = _run_bash(
        tmp_path,
        f"""
wire_ingress_router_ip() {{ printf '10.0.0.1\\n'; }}
wire_ao_route_hosts_json() {{ printf '[]\\n'; }}
wire_ao_patch_deployment_env() {{ return 0; }}
wire_ao_wait_for_workload_rollout() {{ return 1; }}
kubectl() {{ return 0; }}
warn() {{ printf 'WARN: %s\\n' "$*" >&2; }}
die() {{ printf 'DIE: %s\\n' "$*" >&2; return 1; }}
MCP_ROUTE_HOST=ao-pr-testing-openshift-mcp.apps.example.test
allow_openshift_mcp_route() {{
{function_body}
}}
if allow_openshift_mcp_route; then result=0; else result=$?; fi
printf 'RESULT=%s\\n' "$result"
""",
    )

    assert result.returncode == 0, result.stderr
    assert (
        "DIE: AO workloads did not roll out after adding the OpenShift MCP route" in result.stderr
    )
    assert "RESULT=1" in result.stdout
