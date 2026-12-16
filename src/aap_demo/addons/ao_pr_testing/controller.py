"""Provision the two Controller templates and keep their secrets in credentials."""

from __future__ import annotations

import base64
import getpass
import json
import re
import secrets
import ssl
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

import yaml

from aap_demo.addons.ao import host_ollama, llm, wiring
from aap_demo.addons.ao.api import Http
from aap_demo.addons.ao_pr_testing.session import MANAGER, Session
from aap_demo.cluster import kubeconfig
from aap_demo.core import prompts
from aap_demo.core.errors import AddonError

RELEASE = "0.1.35"
PROJECT_URL = "https://github.com/RedHatOfficial/aap-demo.git"


# Pin the reviewed playbook tree separately from the installer that consumes it.
PROJECT_COMMIT = "f81b6885aa5dd857eac979eff5e4a32935fbb6c3"  # pragma: allowlist secret
SOURCE_COMMIT = "8ed95473dc37ac580369d68fca0851fc95d8b653"  # pragma: allowlist secret
EE_IMAGE = (
    "ghcr.io/aknochow/plaibook-ee@sha256:"
    "60642c16e054ee5ea1953cdab64b5da3b35bc2ff2ca4798b52dd345c0352d019"  # pragma: allowlist secret
)


def revision(session: Session, option: str, default: str) -> str:
    value = session.option(option, default)
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise AddonError(f"AO_PR_TESTING_{option} must be a full Git commit SHA.")
    return value


class Controller:
    def __init__(self, session: Session):
        self.http = session.http
        self.base = f"https://{session.routes.aap}/api/controller/v2"
        password = wiring._secret(session.ctx, "aap-admin-password", session.ctx.namespace)
        if not password:
            raise AddonError("Cannot read the AAP administrator credential.")
        self.headers = {
            "Authorization": "Basic " + base64.b64encode(("admin:" + password).encode()).decode()
        }

    def request(self, path: str, method: str = "GET", body: Any = None) -> Any:
        response = self.http.call(method, self.base + path, body=body, headers=self.headers)
        if not response.ok:
            raise AddonError(
                f"Controller {method} {path.split('?')[0]} failed (HTTP {response.status})."
            )
        return response.body

    def find(self, kind: str, name: str, **filters: Any) -> Optional[dict]:
        query = urlencode(dict(filters, name=name))
        result = self.request(f"/{kind}/?{query}")
        matches = [i for i in result["results"] if i["name"] == name]
        if len(matches) > 1 or result.get("next"):
            raise AddonError(f"Multiple {kind} match {name!r}.")
        return matches[0] if matches else None

    def ensure(self, kind: str, payload: dict) -> dict:
        payload.setdefault("description", MANAGER)
        legacy = {
            "credential_types": ("Addon-owned GitHub token injector for PR review comments.",),
            "credentials": (
                MANAGER + "; used for AAP project checkout.",
                MANAGER + "; used only to update the review comment on the target PR.",
            ),
            "projects": ("ansible-plaibook PR review project managed by ao-pr-testing",),
            "job_templates": ("Run ansible-plaibook PR review in the shared plaibook EE",),
        }
        filters = {"organization": payload["organization"]} if "organization" in payload else {}
        obj = self.find(kind, payload["name"], **filters)
        if obj:
            if obj.get("description") not in (MANAGER, *legacy.get(kind, ())):
                raise AddonError(f"Refusing to replace unrelated {kind} named {payload['name']}.")
            # Controller locks the input schema while a credential uses it.
            if kind == "credential_types":
                payload.pop("inputs")
            return self.request(f"/{kind}/{obj['id']}/", "PATCH", payload)
        return self.request(f"/{kind}/", "POST", payload)


def github_token(session: Session) -> str:
    token = session.ctx.env.get("AO_PR_TESTING_GITHUB_TOKEN", "").strip()
    file = Path(
        session.option(
            "GITHUB_CREDENTIALS_FILE",
            str(session.ctx.paths.legacy_dir / "ao-pr-testing-github-creds.yml"),
        )
    )
    if not token and file.is_file():
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
            token = data["github_token"]
            if not isinstance(token, str):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
            raise AddonError("Could not read the dedicated PR testing credential file.") from None
    repository = session.repository
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository) or repository.endswith(
        ("/.", "/..")
    ):
        raise AddonError("Invalid AO_PR_TESTING_GITHUB_REPOSITORY.")
    interactive = (
        not session.ctx.assume_yes and not session.ctx.quiet and prompts.can_ask(session.ctx.env)
    )
    entered = False
    while token or interactive:
        if not token:
            token = getpass.getpass(
                f"GitHub PAT for {repository} for Issues and PR writes (Enter to skip): "
            ).strip()
            entered = True
            if not token:
                break
        # An empty issue is rejected by GitHub before it can create a resource.
        result = Http(ssl.create_default_context()).call(
            "POST",
            f"https://api.github.com/repos/{repository}/issues",
            body={},
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/vnd.github+json",
            },
        )
        if result.status == 422:
            if entered:
                kubeconfig.write_private(file, yaml.safe_dump({"github_token": token}))
            return token
        if result.status not in (401, 403, 404):
            raise AddonError(f"GitHub permission check failed (HTTP {result.status}). Retry later.")
        session.ctx.console.warn(
            f"GitHub rejected the publishing credential (HTTP {result.status})."
        )
        token = ""
    return ""


def injected_credential(
    api: Controller,
    org: int,
    name: str,
    kind: str,
    field: str,
    variable: str,
    value: str,
    *,
    target: str = "extra_vars",
) -> int:
    schema = api.ensure(
        "credential_types",
        {
            "name": kind,
            "kind": "cloud",
            "inputs": {
                "fields": [{"id": field, "label": variable, "type": "string", "secret": True}],
                "required": [field],
            },
            "injectors": {target: {variable: "{{ " + field + " }}"}},
        },
    )
    return int(
        api.ensure(
            "credentials",
            {
                "name": name,
                "organization": org,
                "credential_type": schema["id"],
                "inputs": {field: value},
            },
        )["id"]
    )


def review_settings(
    session: Session, api: Controller, org_id: int, source_commit: str, credentials: list[int]
) -> dict:
    model = llm.settings(session.ctx)
    selected = session.option("PLAIBOOK_MODEL", model.model)
    if model.provider != "none":
        integration = session.ao.find("/integrations", name=model.integration)
        models = (
            session.ao.list_all(f"/integrations/{integration['id']}/models") if integration else []
        )
        selected = next(
            (
                m["model_id"]
                for m in models
                if m.get("model_id") == selected or (not selected and m.get("is_default"))
            ),
            "" if selected or not models else models[0].get("model_id", ""),
        )
    base = (
        session.option("PLAIBOOK_OPENAI_BASE_URL", model.base_url)
        if selected and model.provider != "none"
        else ""
    )
    review: dict[str, Any] = {
        "review_type": "pr",
        "post_results": False,
        "review_comment_enabled": False,
        "agent_family": "openai",
        "openai_base_url": base,
        "review_openai_model": selected if base else "",
        "use_sandbox": False,
        "review_explore_enabled": False,
        "review_ollama_compat": model.provider == "ollama" and bool(base),
        "review_run_ledger_host": "aap-plaibook",
        "plaibook_source_url": session.option(
            "PLAIBOOK_SOURCE_URL", "https://github.com/aknochow/ansible-plaibook.git"
        ),
        "plaibook_source_branch": source_commit,
        "aap_route_host": session.routes.aap,
        "ao_route_host": session.routes.ao,
    }
    # Keep provider keys in an encrypted Controller credential, never in
    # job-template extra_vars (visible to template readers).

    key = ""
    if base:
        key = session.option("PLAIBOOK_OPENAI_API_KEY", session.option("PLAIBOOK_API_KEY", ""))
        if not key and model.provider == "external":
            key = session.ctx.env.get("OPENAI_API_KEY") or llm.api_key(session.ctx) or ""
    if key:
        name = "aap-demo PR review model access"
        credentials.append(
            injected_credential(api, org_id, name, name, "key", "openai_api_key", key)
        )
    elif base and model.provider == "ollama":
        review["openai_api_key"] = wiring.OLLAMA_INPUTS["api_key"]
    if not base or (model.provider == "external" and not key):
        review.update(openai_base_url="", review_openai_model="", review_ollama_compat=False)
        session.ctx.console.warn(
            "Configure a working AO model before running model-based PR reviews."
        )
    elif model.provider == "ollama" and session.option("WARM_MODEL", "true") == "true":
        url = host_ollama.host_api(base) + "/api/generate"
        warmed = host_ollama.fetch(url, {"model": selected, "stream": False, "keep_alive": "30m"})
        if warmed is None:
            session.ctx.console.warn("Ollama will load the model on the first review.")
    return review


def wait_for_playbooks(api: Controller, project_id: int, playbooks: set[str], commit: str) -> None:
    # A failed checkout must be retried even when the project already exists.
    sync = f"/projects/{project_id}/"
    if api.request(sync).get("status") not in ("pending", "waiting", "running"):
        api.request(sync + "update/", "POST")
    deadline = time.monotonic() + 300
    while True:
        project = api.request(sync)
        status = project.get("status")
        if status == "successful":
            if project.get("scm_revision") != commit:
                raise AddonError("Controller did not sync the pinned PR testing revision.")
            available = api.request(sync + "playbooks/")
            available = (
                available.get("results", available.get("playbooks", []))
                if isinstance(available, dict)
                else available
            )
            paths = {p if isinstance(p, str) else p["name"] for p in available or []}
            if playbooks <= paths:
                break
        if status in {"failed", "error", "canceled"} or time.monotonic() > deadline:
            raise AddonError(
                f"PR validation playbooks unavailable in Controller project ({status})."
            )
        time.sleep(5)


def signing_credential(api: Controller, org: int) -> int:
    # Reuse the encrypted key so a publication retry survives another enable.
    name = "aap-demo PR artifact authentication"
    current = api.find("credentials", name, organization=org)
    if current:
        if current.get("description") != MANAGER:
            raise AddonError("Refusing to use an unrelated PR signing credential.")
        return int(current["id"])
    return injected_credential(
        api, org, name, name, "key", "review_signing_key", secrets.token_hex(32)
    )


def restrict_launch(api: Controller, template: int, variable: str) -> None:
    # AAP only accepts survey variables when prompting for arbitrary extra vars is off.
    spec = {
        "question_name": variable,
        "question_description": "",
        "variable": variable,
        "type": "textarea",
        "required": True,
        "min": 1,
        "max": 131072 if variable == "ao_pr_input" else 1048576,
        "default": "",
        "choices": "",
    }
    api.request(
        f"/job_templates/{template}/survey_spec/",
        "POST",
        {
            "name": "PR validation",
            "description": MANAGER,
            "spec": [spec],
        },
    )


def provision_jobs(session: Session) -> tuple[int, int]:
    api = Controller(session)
    version = session.option("PLAIBOOK_RELEASE", RELEASE)
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[\w.-]+)?", version):
        raise AddonError("AO_PR_TESTING_PLAIBOOK_RELEASE must be a release number.")
    project_commit = revision(session, "PLAIBOOK_PROJECT_BRANCH", PROJECT_COMMIT)
    source_commit = revision(
        session, "PLAIBOOK_SOURCE_BRANCH", SOURCE_COMMIT if version == RELEASE else ""
    )
    image = session.option("EE_IMAGE", EE_IMAGE if version == RELEASE else "")
    if not re.fullmatch(r"[^@\s]+@sha256:[0-9a-f]{64}", image):
        raise AddonError("AO_PR_TESTING_EE_IMAGE must use a SHA-256 digest.")
    timeout = session.option("JOB_TIMEOUT", "1800")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", timeout):
        raise AddonError("AO_PR_TESTING_JOB_TIMEOUT must be a positive number of seconds.")
    token = github_token(session)
    org = api.find("organizations", "Default")
    if not org:
        raise AddonError("Default AAP organization is missing.")
    org_id = org["id"]
    ee = api.ensure(
        "execution_environments",
        {
            "name": session.option("EE_NAME", "plaibook-ee"),
            "image": image,
            "pull": "always",
        },
    )
    project: dict[str, Any] = {
        "credential": None,
        "name": session.option("PLAIBOOK_PROJECT_NAME", "aap-demo Plaibook Review"),
        "organization": org_id,
        "scm_type": "git",
        "scm_url": session.option("PLAIBOOK_PROJECT_URL", PROJECT_URL),
        "scm_branch": project_commit,
        # Fetch by object ID even before the reviewed playbooks land on the default branch.
        "scm_refspec": f"+{project_commit}:refs/remotes/origin/ao-pr-testing",
        "scm_update_on_launch": False,
        "allow_override": False,
        "scm_delete_on_update": True,
    }
    common = [signing_credential(api, org_id)]
    # On arm64 CRC the pinned EE can exit in OpenSSL before Ansible starts (#436).
    # Limit the workaround to these two jobs and this exact image.
    if image == EE_IMAGE and session.routes.aap.endswith(".apps.127.0.0.1.nip.io"):
        architectures = session.run(
            ["kubectl", "get", "nodes", "-o", "jsonpath={.items[*].status.nodeInfo.architecture}"]
        )
        if set(architectures.split()) == {"arm64"}:
            runtime = "aap-demo Plaibook CRC arm64"
            common.append(
                injected_credential(
                    api, org_id, runtime, runtime, "armcap", "OPENSSL_armcap", "0", target="env"
                )
            )
    publish = common.copy()
    if token:
        name = session.option("GITHUB_CREDENTIAL_TYPE_NAME", "aap-demo GitHub PR Comment Token")
        publish.append(
            injected_credential(
                api,
                org_id,
                session.option("GITHUB_CREDENTIAL_NAME", name),
                name,
                "token",
                "github_token",
                token,
            )
        )
    project_id = api.ensure("projects", project)["id"]
    inventory_name = session.option("PLAIBOOK_INVENTORY_NAME", "aap-demo Plaibook Review Inventory")
    inventory = api.find("inventories", inventory_name, organization=org_id) or api.request(
        "/inventories/",
        "POST",
        {"name": inventory_name, "organization": org_id, "description": MANAGER},
    )
    credentials = common.copy()
    review = review_settings(session, api, org_id, source_commit, credentials)
    templates = [
        (
            session.option("PLAIBOOK_JOB_TEMPLATE_NAME", "aap-demo | Plaibook PR Review"),
            session.option(
                "PLAIBOOK_PLAYBOOK", "addons/ao-pr-testing/playbooks/plaibook-review-bridge.yml"
            ),
            review,
            credentials,
            "ao_pr_input",
        ),
        (
            session.option(
                "PLAIBOOK_PUBLISH_JOB_TEMPLATE_NAME", "aap-demo | Publish Plaibook PR Review"
            ),
            session.option(
                "PLAIBOOK_PUBLISH_PLAYBOOK",
                "addons/ao-pr-testing/playbooks/publish-plaibook-result.yml",
            ),
            {},
            publish,
            "review_publication_payload",
        ),
    ]
    wait_for_playbooks(api, project_id, {t[1] for t in templates}, project_commit)
    ids = []
    for name, path, extra, creds, variable in templates:
        tmpl = api.ensure(
            "job_templates",
            {
                "name": name,
                "job_type": "run",
                "organization": org_id,
                "project": project_id,
                "inventory": inventory["id"],
                "execution_environment": ee["id"],
                "ask_variables_on_launch": False,
                "ask_scm_branch_on_launch": False,
                "ask_credential_on_launch": False,
                "ask_execution_environment_on_launch": False,
                "survey_enabled": False,
                "playbook": path,
                "timeout": int(timeout),
                "extra_vars": json.dumps(dict(extra, ao_pr_repository=session.repository)),
            },
        )
        target = f"/job_templates/{tmpl['id']}/credentials/"
        attached = api.request(target)
        if attached.get("next"):
            raise AddonError(f"Unexpected number of credentials attached to {name}.")
        existing = attached["results"]
        for c in existing:
            if c["id"] not in creds:
                if not c.get("description", "").startswith(MANAGER):
                    raise AddonError(f"Unexpected credential attached to {name}.")
                api.request(target, "POST", {"id": c["id"], "disassociate": True})
        for cid in creds:
            if all(c["id"] != cid for c in existing):
                api.request(target, "POST", {"id": cid})
        restrict_launch(api, tmpl["id"], variable)
        api.request(f"/job_templates/{tmpl['id']}/", "PATCH", {"survey_enabled": True})
        ids.append(tmpl["id"])
    return ids[0], ids[1]
