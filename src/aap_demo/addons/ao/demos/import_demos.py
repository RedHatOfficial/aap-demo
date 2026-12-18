"""Import the upstream aap-orchestrator-demos workflows into Automation Orchestrator.

The upstream exports intentionally contain environment-specific placeholders.  This
adapter keeps the exports unchanged and fills in the credentials supplied by the
aap-demo wiring layer at import time.
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any

UPSTREAM_REPOSITORY = "https://github.com/ansible-tmm/aap-orchestrator-demos"
UPSTREAM_REF = "abcc1a1482a"


#: curl gives up on a stalled demo download after this many seconds.
DOWNLOAD_TIMEOUT = 300
SYNC_NOTE = "Synchronized from aap-orchestrator-demos by aap-demo"
#: Set by main(): the TLS context for AO API calls.
_CONTEXT: "ssl.SSLContext | None" = None


def archive_url(repository: str, ref: str) -> str:
    source = repository.rstrip("/").removesuffix(".git")
    if source == UPSTREAM_REPOSITORY:
        # Fetch the public tarball directly when the github.com redirect is unreachable.
        return f"https://codeload.github.com/ansible-tmm/aap-orchestrator-demos/tar.gz/{ref}"
    return f"{source}/archive/{ref}.tar.gz"


def download_archive(url: str, destination: Path) -> None:
    """Download a public archive using the host's native TLS trust."""
    download_env = os.environ.copy()
    # The local ingress CA is valid only for the MicroShift route. If it was
    # exported as a standalone bundle, passing it to curl replaces the host's
    # public/corporate roots and makes GitHub certificate validation fail.
    for variable in ("CURL_CA_BUNDLE", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        value = download_env.get(variable)
        if value and Path(value).name == "crc-ingress-ca.crt":
            download_env.pop(variable)
    try:
        subprocess.run(
            [
                "curl",
                "--fail",
                "--location",
                "--silent",
                "--show-error",
                "--retry",
                "3",
                "--retry-connrefused",
                "--output",
                str(destination),
                url,
            ],
            check=True,
            capture_output=True,
            text=True,
            env=download_env,
            timeout=DOWNLOAD_TIMEOUT,
        )
        if not destination.is_file() or destination.stat().st_size == 0:
            raise RuntimeError("curl returned no demo archive")
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"downloading {url} took longer than {DOWNLOAD_TIMEOUT}s; check the network and retry"
        ) from exc
    except FileNotFoundError:
        # curl is part of the aap-demo prerequisites, but retain a portable
        # fallback for minimal Python-only test environments.
        with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT) as response:
            destination.write_bytes(response.read())
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip() or f"curl exited with status {exc.returncode}"
        raise RuntimeError(detail) from exc


def request(base: str, token: str, method: str, path: str, body: Any = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        f"{base.rstrip('/')}{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    context = _CONTEXT or ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, context=context, timeout=60) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(f"{method} {path} returned HTTP {exc.code}: {detail}") from exc


def items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        value = payload.get("resources", payload.get("results", []))
        return value if isinstance(value, list) else []
    return []


def validate_existing_workflow_project(
    workflow: dict[str, Any],
    project_id: str,
) -> None:
    """Reject updates that would bind a workflow to another project's credentials."""
    existing_project_id = workflow.get("project_id")
    if existing_project_id is not None and str(existing_project_id) != str(project_id):
        raise ValueError(
            "existing workflow belongs to a different AO project "
            f"({existing_project_id}); target project is {project_id}. "
            "Move or recreate the workflow in the target project before syncing."
        )


@contextmanager
def workflow_sources(source_dir: str | None, repository: str, ref: str):
    """Yield upstream workflows without storing exports in this repository."""
    if source_dir:
        yield Path(source_dir)
        return

    source_url = archive_url(repository, ref)
    with tempfile.TemporaryDirectory(prefix="aap-demo-ao-demos-") as temp_dir:
        archive_path = Path(temp_dir) / "demos.tar.gz"
        try:
            download_archive(source_url, archive_path)
            extract_dir = Path(temp_dir) / "source"
            extract_dir.mkdir()
            with tarfile.open(archive_path, "r:gz") as archive:
                root = extract_dir.resolve()
                members = archive.getmembers()
                for member in members:
                    # Only plain files and directories: a link could point a
                    # later member outside the extraction directory.
                    if not (member.isfile() or member.isdir()):
                        raise RuntimeError("upstream demo archive contains a link or device")
                    target = (root / member.name).resolve()
                    if target != root and root not in target.parents:
                        raise RuntimeError("upstream demo archive contains an unsafe path")
                if hasattr(tarfile, "data_filter"):
                    archive.extractall(extract_dir, members=members, filter="data")
                else:
                    archive.extractall(extract_dir, members=members)
        except (OSError, RuntimeError, tarfile.TarError, urllib.error.URLError) as exc:
            raise RuntimeError(
                f"unable to download upstream demos from {source_url}: {exc}"
            ) from exc

        roots = [path for path in extract_dir.iterdir() if path.is_dir()]
        if len(roots) != 1 or not (roots[0] / "demos").is_dir():
            raise RuntimeError(
                f"upstream demo archive does not contain a demos directory: {source_url}"
            )
        yield roots[0]


def normalize(
    document: dict[str, Any],
    aap_credential_id: str,
    aap_integration_id: str | None = None,
    fallback_name: str | None = None,
    agent_credential_id: str | None = None,
    agent_integration_id: str | None = None,
    agent_model_id: str | None = None,
    mcp_integration_id: str | None = None,
    mcp_credential_id: str | None = None,
    webhook_service_account_id: str | None = None,
) -> dict[str, Any]:
    workflow = dict(document)
    workflow.setdefault("schema_version", "2.0.0")
    if fallback_name:
        workflow.setdefault("name", fallback_name)

    for node in [*workflow.get("triggers", []), *workflow.get("nodes", [])]:
        # Older upstream exports used config; AO 2026.8 expects parameters.
        if "parameters" not in node and "config" in node:
            node["parameters"] = node.pop("config")
        parameters = node.setdefault("parameters", {})
        if node.get("type") == "webhook_trigger":
            # AO 2026.9 requires at least one authorized service account.
            # Older exports predate the field, so preserve explicit allowlists
            # and bind otherwise-unrestricted demo webhooks to our local caller.
            if webhook_service_account_id:
                parameters.setdefault(
                    "authorized_service_account_ids", [webhook_service_account_id]
                )
        elif node.get("type") == "agentic":
            if "response_schema" in parameters and "responseSchema" not in parameters:
                parameters["responseSchema"] = parameters.pop("response_schema")
            # SELECTED with an empty list is rejected by AO.  The demo MCP server
            # is deliberately wired with all discovered tools, so ALL is the most
            # faithful portable default for exports that did not carry selections.
            if parameters.get("tool_selection_strategy") == "SELECTED" and not parameters.get(
                "tool_selections"
            ):
                parameters["tool_selection_strategy"] = "ALL"
                parameters.pop("tool_selections", None)
            elif "tool_selection_strategy" not in parameters:
                parameters["tool_selection_strategy"] = "ALL"
            # Upstream exports contain environment-specific LLM credential IDs and
            # model names (e.g. "claude-sonnet-4-6") that AO rejects when the local
            # provider is Ollama.  Clear stale fields and re-bind using the correct
            # AO schema: credential_id + integration_id + llm_model_id (UUID
            # of the LLMModel record).
            parameters.pop("model", None)
            if agent_credential_id:
                parameters["credential_id"] = agent_credential_id
                if agent_integration_id:
                    parameters["integration_id"] = agent_integration_id
                else:
                    parameters.pop("integration_id", None)
                if agent_model_id:
                    parameters["llm_model_id"] = agent_model_id
                else:
                    parameters.pop("llm_model_id", None)
            else:
                parameters.pop("credential_id", None)
                parameters.pop("integration_id", None)
                parameters.pop("llm_model_id", None)
            # Bind the MCP server credential via integration_connections so the
            # "Connections" panel in the workflow builder is pre-populated.
            if (
                mcp_integration_id
                and mcp_credential_id
                and parameters.get("tool_selection_strategy")
            ):
                parameters["integration_connections"] = [
                    {"integration_id": mcp_integration_id, "credential_id": mcp_credential_id}
                ]
            else:
                # Do not carry an upstream or previously configured credential
                # into a workflow when the local MCP binding is unavailable.
                parameters.pop("integration_connections", None)
        elif node.get("type") == "aap_job_template":
            # Always bind AAP nodes to the credential created by aap-demo. The
            # upstream exports may contain a valid-looking UUID from another AO.
            parameters["credential_id"] = aap_credential_id
            if aap_integration_id:
                # AO keeps the runtime credential and the selected AAP
                # integration as separate fields. Set both so the workflow
                # builder opens with the aap-demo AAP integration selected.
                parameters["integration_id"] = aap_integration_id
            if isinstance(parameters.get("job_template_id"), str) and parameters[
                "job_template_id"
            ].startswith(("YOUR_", "REPLACE_WITH_")):
                parameters.pop("job_template_id")

    return workflow


def import_workflows(args: argparse.Namespace) -> int:
    base = f"https://{args.route}/api/v1"
    projects = items(request(base, args.token, "GET", "/projects?limit=100"))
    project_id = args.project_id or next((p["id"] for p in projects if p.get("is_default")), None)
    project_id = project_id or (projects[0]["id"] if projects else None)
    if not project_id:
        raise RuntimeError("Automation Orchestrator has no project to receive demo workflows")

    service_account_name = "aap-demo webhook caller"
    service_accounts = items(request(base, args.token, "GET", "/service_accounts?limit=100"))
    webhook_service_account = next(
        (
            account
            for account in service_accounts
            if account.get("name") == service_account_name
            and account.get("project_id") == project_id
        ),
        None,
    )
    if not webhook_service_account:
        webhook_service_account = request(
            base,
            args.token,
            "POST",
            "/service_accounts",
            {
                "name": service_account_name,
                "description": "Authorizes webhook-triggered workflows synchronized by aap-demo",
                "project_id": project_id,
            },
        )
        print(f"  ✓ AO service account created: {service_account_name}")
    webhook_service_account_id = webhook_service_account.get("id")
    if not webhook_service_account_id:
        raise RuntimeError("AO webhook service account did not return an id")

    existing = items(request(base, args.token, "GET", "/workflows?limit=100"))
    existing_by_name = {w.get("name"): w for w in existing}
    existing_by_source = {
        w.get("labels", {}).get("source_file"): w
        for w in existing
        if w.get("labels", {}).get("source_file")
    }
    with workflow_sources(args.source_dir, args.repository, args.ref) as source_dir:
        sources = sorted(
            source_dir.glob("*.json") if args.source_dir else source_dir.rglob("ao/*.json")
        )
        if not sources:
            raise RuntimeError(f"no workflow exports found in {source_dir}")
        raw_names = []
        for source in sources:
            raw_names.append(json.loads(source.read_text()).get("name") or source.stem)
        name_counts = {name: raw_names.count(name) for name in set(raw_names)}
        imported = 0
        for source, raw_name in zip(sources, raw_names):
            document = json.loads(source.read_text())
            workflow = normalize(
                document,
                args.aap_credential_id,
                args.aap_integration_id,
                source.stem,
                args.agent_credential_id,
                args.agent_integration_id,
                args.agent_model_id,
                args.mcp_integration_id,
                args.mcp_credential_id,
                webhook_service_account_id,
            )
            name = workflow.get("name") or source.stem
            if name_counts.get(raw_name, 0) > 1 and source.stem.endswith("-legacy"):
                name = f"{name} (legacy)"
            workflow["name"] = name
            payload = {
                "name": name,
                "description": workflow.get("description"),
                "labels": {
                    "aap-demo": "true",
                    "source": "ansible-tmm/aap-orchestrator-demos",
                    "source_file": source.name,
                },
                "workflow_definition": workflow,
                "project_id": project_id,
            }
            current = existing_by_source.get(source.name) or existing_by_name.get(name)
            if current:
                validate_existing_workflow_project(current, project_id)
                request(
                    base,
                    args.token,
                    "PATCH",
                    f"/workflows/{current['id']}",
                    {
                        "description": payload["description"],
                        "labels": payload["labels"],
                        "workflow_definition": workflow,
                        "change_description": SYNC_NOTE,
                    },
                )
                action = "updated"
            else:
                created = request(base, args.token, "POST", "/workflows", payload)
                existing_by_name[name] = created
                existing_by_source[source.name] = created
                action = "imported"
            print(f"  ✓ {action}: {name}")
            imported += 1
    print(f"✓ AO demos synchronized ({imported} workflows, project {project_id})")
    return 0


def main(argv: "list[str] | None" = None, *, context: "ssl.SSLContext | None" = None) -> int:
    global _CONTEXT
    _CONTEXT = context
    parser = argparse.ArgumentParser()
    parser.add_argument("--route", required=True, help="AO route hostname")
    parser.add_argument("--token", required=True)
    parser.add_argument("--source-dir", help="Local workflow directory (testing override)")
    parser.add_argument("--repository", default=UPSTREAM_REPOSITORY)
    parser.add_argument("--ref", default=UPSTREAM_REF)
    parser.add_argument("--aap-credential-id", required=True)
    parser.add_argument("--aap-integration-id")
    parser.add_argument("--agent-credential-id")
    parser.add_argument(
        "--agent-integration-id", help="AO LLM provider integration UUID for agentic nodes"
    )
    parser.add_argument(
        "--agent-model-id", help="AO LLMModel UUID to set as llm_model_id on agentic nodes"
    )
    parser.add_argument(
        "--mcp-integration-id", help="AO MCP integration ID for tool connection credentials"
    )
    parser.add_argument(
        "--mcp-credential-id", help="AO MCP credential ID for tool connection credentials"
    )
    parser.add_argument("--project-id")
    args = parser.parse_args(argv)
    try:
        return import_workflows(args)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"WARNING: AO demo synchronization skipped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
