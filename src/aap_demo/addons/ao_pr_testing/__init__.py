"""Native installation of the AO pull-request validation workflow."""

from __future__ import annotations

import argparse
import getpass
import json
import re
import ssl
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import yaml

from aap_demo.addons.ao import host_ollama, instance, llm, wiring
from aap_demo.addons.ao.api import AoClient, Http, tls_context
from aap_demo.addons.base import AddonKind
from aap_demo.addons.common import kube
from aap_demo.addons.common.controller import Controller
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.cluster import kubeconfig
from aap_demo.core import prompts
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError

NAME = "ao-pr-testing"
MANAGER = "Managed by the ao-pr-testing addon"
OWNER = "app.kubernetes.io/managed-by"
HERE = Path(__file__).parent
RELEASE = "0.1.35"


class Install:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.namespace = self.option("MCP_NAMESPACE", "openshift-mcp-server")
        self.release = self.option("MCP_RELEASE", "ao-pr-testing-openshift-mcp")
        self.state = Path(self.option("STATE_DIR", str(ctx.paths.legacy_dir / NAME)))
        self.routes = wiring.Routes.read(ctx, ctx.namespace)
        self.http = Http(tls_context(ctx))
        self.ao = AoClient(self.http, self.routes.ao)
        self.workflow = self.option("WORKFLOW_NAME", "aap-demo PR Validation")

    def option(self, key: str, default: str) -> str:
        return self.ctx.env.get("AO_PR_TESTING_" + key) or default

    def run(self, argv: list, *, data: str = "") -> str:
        out = self.ctx.runner.run(argv, input=data or None)
        if not out.ok:
            # Payloads include credentials. Never echo a failed apply body.
            raise AddonError(
                f"{argv[0]} {argv[1]} failed.", hint=out.stderr.strip() if not data else None
            )
        return str(out.stdout).strip()

    def ao_request(self, method: str, path: str, body: Any = None) -> dict:
        response = self.ao.call(method, path, body)
        if not response.ok:
            raise AddonError(f"AO {method} {path} failed (HTTP {response.status}).")
        return dict(response.body or {})

    def github_token(self) -> str:
        token = self.ctx.env.get("AO_PR_TESTING_GITHUB_TOKEN", "")
        file = Path(
            self.option(
                "GITHUB_CREDENTIALS_FILE",
                str(self.ctx.paths.legacy_dir / "ao-pr-testing-github-creds.yml"),
            )
        )
        if not token and file.is_file():
            token = (yaml.safe_load(file.read_text(encoding="utf-8")) or {}).get("github_token", "")
        repository = self.option("GITHUB_REPOSITORY", "RedHatOfficial/aap-demo")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise AddonError("Invalid AO_PR_TESTING_GITHUB_REPOSITORY.")
        interactive = (
            not self.ctx.assume_yes and not self.ctx.quiet and prompts.can_ask(self.ctx.env)
        )
        entered = False
        while token or interactive:
            if not token:
                token = getpass.getpass(
                    "GitHub PAT for publishing reviews (Enter to skip): "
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
            self.ctx.console.warn(
                f"GitHub rejected the publishing credential (HTTP {result.status})."
            )
            token = ""
        return ""

    def provision_jobs(self) -> tuple:
        api = Controller(self.ctx)

        def ensure(kind: str, payload: dict) -> dict:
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
            obj = api.find(kind, payload["name"], **filters)
            if obj:
                if obj.get("description") not in (MANAGER, *legacy.get(kind, ())):
                    raise AddonError(
                        f"Refusing to replace unrelated {kind} named {payload['name']}."
                    )
                return api.request(f"/{kind}/{obj['id']}/", "PATCH", payload)
            return api.request(f"/{kind}/", "POST", payload)

        version = self.option("PLAIBOOK_RELEASE", RELEASE)
        org = api.find("organizations", "Default")
        if not org:
            raise AddonError("Default AAP organization is missing.")
        org_id = org["id"]
        ee = ensure(
            "execution_environments",
            {
                "name": self.option("EE_NAME", "plaibook-ee"),
                "image": self.option("EE_IMAGE", f"ghcr.io/aknochow/plaibook-ee:{version}"),
                "pull": "always",
                "description": MANAGER,
            },
        )
        token = self.github_token()
        project = {
            "name": self.option("PLAIBOOK_PROJECT_NAME", "aap-demo Plaibook Review"),
            "organization": org_id,
            "scm_type": "git",
            "scm_url": self.option(
                "PLAIBOOK_PROJECT_URL", "https://github.com/RedHatOfficial/aap-demo.git"
            ),
            "scm_branch": self.option("PLAIBOOK_PROJECT_BRANCH", "main"),
            "scm_update_on_launch": True,
            "scm_delete_on_update": False,
            "description": MANAGER,
        }
        credential = None
        if token:
            name = self.option("GITHUB_CREDENTIAL_TYPE_NAME", "aap-demo GitHub PR Comment Token")
            credtype = ensure(
                "credential_types",
                {
                    "name": name,
                    "description": MANAGER,
                    "kind": "cloud",
                    "inputs": {
                        "fields": [
                            {
                                "id": "token",
                                "label": "GitHub token",
                                "type": "string",
                                "secret": True,
                            }
                        ],
                        "required": ["token"],
                    },
                    "injectors": {"extra_vars": {"github_token": "{{ token }}"}},
                },
            )
            credential = ensure(
                "credentials",
                {
                    "name": self.option("GITHUB_CREDENTIAL_NAME", name),
                    "description": MANAGER,
                    "organization": org_id,
                    "credential_type": credtype["id"],
                    "inputs": {"token": token},
                },
            )
            scm_type = api.find(
                "credential_types", self.option("GITHUB_SCM_CREDENTIAL_TYPE_NAME", "Source Control")
            )
            if not scm_type:
                raise AddonError("AAP Source Control credential type is missing.")
            scm = ensure(
                "credentials",
                {
                    "name": self.option(
                        "GITHUB_SCM_CREDENTIAL_NAME", "aap-demo GitHub Source Control Token"
                    ),
                    "description": MANAGER,
                    "organization": org_id,
                    "credential_type": scm_type["id"],
                    "inputs": {"username": "x-access-token", "password": token},
                },
            )
            project["credential"] = scm["id"]
        project_id = ensure("projects", project)["id"]
        inventory_name = self.option(
            "PLAIBOOK_INVENTORY_NAME", "aap-demo Plaibook Review Inventory"
        )
        inventory = api.find("inventories", inventory_name, organization=org_id) or api.request(
            "/inventories/",
            "POST",
            {"name": inventory_name, "organization": org_id, "description": MANAGER},
        )
        model = llm.settings(self.ctx)
        selected = self.option("PLAIBOOK_MODEL", model.model)
        if model.provider != "none":
            integration = self.ao.find("/integrations", name=model.integration)
            models = (
                self.ao.list_all(f"/integrations/{integration['id']}/models") if integration else []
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
            self.option("PLAIBOOK_OPENAI_BASE_URL", model.base_url)
            if selected and model.provider != "none"
            else ""
        )
        review = {
            "review_type": "pr",
            "post_results": False,
            "review_comment_enabled": True,
            "agent_family": "openai",
            "openai_base_url": base,
            "review_openai_model": selected if base else "",
            "use_sandbox": False,
            "review_explore_enabled": False,
            "review_ollama_compat": model.provider == "ollama" and bool(base),
            "review_run_ledger_host": "aap-plaibook",
            "plaibook_source_url": self.option(
                "PLAIBOOK_SOURCE_URL", "https://github.com/aknochow/ansible-plaibook.git"
            ),
            "plaibook_source_branch": self.option("PLAIBOOK_SOURCE_BRANCH", "v" + version),
            "aap_route_host": self.routes.aap,
            "ao_route_host": self.routes.ao,
        }
        # Keep provider keys in an encrypted Controller credential, never in
        # job-template extra_vars (visible to template readers).
        credentials = [credential["id"]] if credential else []
        key = (
            self.option(
                "PLAIBOOK_OPENAI_API_KEY",
                self.option(
                    "PLAIBOOK_API_KEY",
                    self.ctx.env.get("OPENAI_API_KEY") or llm.api_key(self.ctx) or "",
                ),
            )
            if base
            else ""
        )
        if key:
            ct = ensure(
                "credential_types",
                {
                    "name": "aap-demo PR review model access",
                    "kind": "cloud",
                    "description": MANAGER,
                    "inputs": {
                        "fields": [
                            {
                                "id": "key",
                                "label": "Model API key",
                                "type": "string",
                                "secret": True,
                            }
                        ],
                        "required": ["key"],
                    },
                    "injectors": {"extra_vars": {"openai_api_key": "{{ key }}"}},
                },
            )
            credentials.append(
                ensure(
                    "credentials",
                    {
                        "name": "aap-demo PR review model access",
                        "organization": org_id,
                        "credential_type": ct["id"],
                        "inputs": {"key": key},
                        "description": MANAGER,
                    },
                )["id"]
            )
        elif base and model.provider == "ollama":
            review["openai_api_key"] = "ollama"
        if not base or (model.provider == "external" and not key):
            review.update(openai_base_url="", review_openai_model="", review_ollama_compat=False)
            self.ctx.console.warn(
                "Configure a working AO model before running model-based PR reviews."
            )
        elif model.provider == "ollama" and self.option("WARM_MODEL", "true") == "true":
            url = host_ollama.host_api(base) + "/api/generate"
            warmed = host_ollama.fetch(
                url, {"model": selected, "stream": False, "keep_alive": "30m"}
            )
            if warmed is None:
                self.ctx.console.warn("Ollama will load the model on the first review.")
        templates = [
            (
                self.option("PLAIBOOK_JOB_TEMPLATE_NAME", "aap-demo | Plaibook PR Review"),
                self.option(
                    "PLAIBOOK_PLAYBOOK", "addons/ao-pr-testing/playbooks/plaibook-review-bridge.yml"
                ),
                review,
                credentials,
            ),
            (
                self.option(
                    "PLAIBOOK_PUBLISH_JOB_TEMPLATE_NAME", "aap-demo | Publish Plaibook PR Review"
                ),
                self.option(
                    "PLAIBOOK_PUBLISH_PLAYBOOK",
                    "addons/ao-pr-testing/playbooks/publish-plaibook-result.yml",
                ),
                {},
                [credential["id"]] if credential else [],
            ),
        ]
        deadline = time.monotonic() + 300
        while True:
            status = api.request(f"/projects/{project_id}/").get("status")
            if status == "successful":
                available = api.request(f"/projects/{project_id}/playbooks/")
                available = (
                    available.get("results", available.get("playbooks", []))
                    if isinstance(available, dict)
                    else available
                )
                paths = {p if isinstance(p, str) else p["name"] for p in available or []}
                if all(t[1] in paths for t in templates):
                    break
            if status in {"failed", "error", "canceled"} or time.monotonic() > deadline:
                raise AddonError(
                    f"PR validation playbooks unavailable in Controller project ({status})."
                )
            time.sleep(5)
        ids = []
        for name, path, extra, creds in templates:
            tmpl = ensure(
                "job_templates",
                {
                    "name": name,
                    "description": MANAGER,
                    "job_type": "run",
                    "organization": org_id,
                    "project": project_id,
                    "inventory": inventory["id"],
                    "execution_environment": ee["id"],
                    "ask_variables_on_launch": True,
                    "playbook": path,
                    "timeout": int(self.option("JOB_TIMEOUT", "1800")),
                    "extra_vars": json.dumps(extra),
                },
            )
            target = f"/job_templates/{tmpl['id']}/credentials/"
            existing = api.request(target)["results"]
            for c in existing:
                if c.get("description") == MANAGER and c["id"] not in creds:
                    api.request(target, "POST", {"id": c["id"], "disassociate": True})
            for cid in creds:
                if all(c["id"] != cid for c in existing):
                    api.request(target, "POST", {"id": cid})
            ids.append(tmpl["id"])
        return tuple(ids)

    def install_mcp(self) -> tuple:
        ns = self.namespace
        host = self.option(
            "MCP_HOST", "ao-pr-testing-openshift-mcp." + self.routes.aap.partition(".")[2]
        )
        current = kube.read_object(self.ctx, "namespace", ns)
        if not current:
            self.run(
                ["kubectl", "create", "-f", "-"],
                data=json.dumps(
                    {
                        "apiVersion": "v1",
                        "kind": "Namespace",
                        "metadata": {"name": ns, "labels": {OWNER: NAME}},
                    }
                ),
            )
        elif current["metadata"].get("labels", {}).get(OWNER) != NAME:
            legacy = kube.read_object(self.ctx, "deployment", self.release, namespace=ns)
            if (
                not legacy
                or legacy["metadata"].get("annotations", {}).get("meta.helm.sh/release-name")
                != self.release
            ):
                raise AddonError(f"Refusing to adopt unrelated namespace {ns}.")
        pull = "redhat-operators-pull-secret"
        if not kube.read_object(self.ctx, "secret", pull, namespace=ns):
            src = kube.read_object(self.ctx, "secret", pull, namespace=self.ctx.namespace)
            if src:
                self.run(
                    ["kubectl", "create", "-f", "-"],
                    data=json.dumps(
                        {
                            "apiVersion": "v1",
                            "kind": "Secret",
                            "metadata": {"name": pull, "namespace": ns},
                            "type": src["type"],
                            "data": src["data"],
                        }
                    ),
                )
        self.run(
            [
                "helm",
                "repo",
                "add",
                "openshift-helm-charts",
                "https://charts.openshift.io",
                "--force-update",
            ]
        )
        self.run(
            [
                "helm",
                "upgrade",
                "--install",
                self.release,
                self.option("CHART", "openshift-helm-charts/redhat-openshift-mcp-server"),
                "-n",
                ns,
                "-f",
                str(HERE / "chart-values.json"),
                "--set-string",
                "ingress.host=" + host,
                "--wait",
                "--timeout",
                "5m",
            ]
        )
        selector = "app.kubernetes.io/instance=" + self.release
        dep = json.loads(
            self.run(["kubectl", "get", "deployment", "-n", ns, "-l", selector, "-o", "json"])
        )["items"]
        if len(dep) != 1:
            raise AddonError("Expected a single OpenShift MCP deployment.")
        sa = dep[0]["spec"]["template"]["spec"]["serviceAccountName"]
        role = "ao-pr-testing-openshift-mcp-dev-read"
        policies: list[tuple[str, dict]] = [
            (
                "ClusterRole",
                {
                    "rules": [
                        {
                            "apiGroups": ["route.openshift.io"],
                            "resources": ["routes"],
                            "verbs": ["get", "list", "watch"],
                        }
                    ]
                },
            ),
            (
                "ClusterRoleBinding",
                {
                    "roleRef": {
                        "apiGroup": "rbac.authorization.k8s.io",
                        "kind": "ClusterRole",
                        "name": role,
                    },
                    "subjects": [{"kind": "ServiceAccount", "name": sa, "namespace": ns}],
                },
            ),
        ]
        for kind, extra in policies:
            existing = kube.read_object(self.ctx, kind, role)
            if existing and existing["metadata"].get("labels", {}).get(OWNER) != NAME:
                if any(existing.get(field) != value for field, value in extra.items()):
                    raise AddonError(f"Refusing to replace unrelated {kind} {role}.")
            self.run(
                ["kubectl", "apply", "-f", "-"],
                data=json.dumps(
                    {
                        "apiVersion": "rbac.authorization.k8s.io/v1",
                        "kind": kind,
                        "metadata": {"name": role, "labels": {OWNER: NAME}},
                        **extra,
                    }
                ),
            )
        route = self.run(
            [
                "kubectl",
                "get",
                "route",
                "-n",
                ns,
                "-l",
                selector,
                "-o",
                "jsonpath={.items[0].spec.host}",
            ]
        )
        if not route:
            raise AddonError("OpenShift MCP route missing after Helm install.")
        token = self.run(["kubectl", "create", "token", sa, "-n", ns, "--duration=24h"])
        credential_name = self.option("OPENSHIFT_CREDENTIAL_NAME", "aap-demo OpenShift MCP Access")
        integration_name = self.option("MCP_INTEGRATION_NAME", "aap-demo OpenShift MCP")
        for path, name in (("credentials", credential_name), ("integrations", integration_name)):
            item = self.ao.find("/" + path, name=name)
            if item and item.get("description") not in {wiring.DESCRIPTION, MANAGER}:
                raise AddonError(f"Refusing to replace unrelated AO {path} named {name}.")
        cred = wiring.ensure_credential(
            self.ao,
            credential_name,
            "HTTP Bearer Token",
            {"token": token},
        )
        self.routes.extra_hosts = [route]
        if instance.is_local_host(route):
            instance.pin_route_hosts(self.ctx, self.ctx.namespace, extra_hosts=[route])
        wiring.network_access(self.ctx, self.routes, self.ctx.namespace)
        url = "https://" + route + "/mcp"
        config = {
            "integration_type": "mcp_server",
            "base_url": url,
            **wiring._tls(url, self.ctx.paths.ingress_ca.read_text(encoding="utf-8")),
        }
        integration = wiring.ensure_integration(
            self.ao,
            integration_name,
            "mcp_server",
            config,
            cred,
            discover=True,
        )
        return route, integration

    def webhook(self) -> str:
        account = self.ao.find(
            "/service_accounts", name="aap-demo webhook caller"
        ) or self.ao_request(
            "POST",
            "/service_accounts",
            {
                "name": "aap-demo webhook caller",
                "description": "Authorizes webhook-triggered workflows managed by aap-demo",
                "project_id": self.ao.default_project(),
            },
        )
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        client = self.state / "webhook-client-id"
        secret = self.state / "webhook-client-secret"
        if client.is_file() and secret.is_file():
            response = self.http.call(
                "POST",
                self.ao.base + "/auth/token",
                body=urlencode(
                    {
                        "grant_type": "client_credentials",
                        "client_id": client.read_text().strip(),
                        "client_secret": secret.read_text().strip(),
                    }
                ).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if response.field("access_token"):
                return str(account["id"])
        info = self.ao_request(
            "POST",
            f"/service_accounts/{account['id']}/credentials",
            {"credential_type": "client_credentials", "grace_period_seconds": 3600},
        )
        for path, field in [
            (client, "identifier"),
            (secret, "client_secret"),
            (self.state / "webhook-credential-id", "id"),
        ]:
            kubeconfig.write_private(path, str(info[field]))
        return str(account["id"])

    def enable(self) -> None:
        if not self.routes.ao or not self.routes.aap:
            raise AddonError(
                "AO PR testing needs AAP and Automation Orchestrator.",
                hint="Run aap-demo deploy and aap-demo enable ao first.",
            )
        self.ao.login(wiring._secret(self.ctx, wiring.ADMIN_SECRET, wiring.NAMESPACE))
        jobs = self.provision_jobs()
        host, integration = self.install_mcp()
        definition = json.loads((HERE / "workflow.json").read_text())
        definition["name"] = self.workflow
        webhook = self.option("WEBHOOK_PATH", "aap-demo-pr-validation")
        definition["triggers"][0]["parameters"] = {
            "webhook_path": webhook,
            "authorized_service_account_ids": [self.webhook()],
        }
        aap = self.ao.find("/integrations", name=wiring.AAP_INTEGRATION)
        cred = self.ao.find("/credentials", name=wiring.AAP_CREDENTIAL)
        if not aap or not cred:
            raise AddonError("AO's AAP connection is missing.", hint="Run aap-demo wire.")
        for node, job in zip(definition["nodes"], jobs):
            node["parameters"].update(
                job_template_id=job, integration_id=aap["id"], credential_id=cred["id"]
            )
        validation = self.ao_request(
            "POST", "/workflows/validate", {"workflow_definition": definition}
        )
        if (
            validation.get("valid") is False
            or validation.get("errors")
            or validation.get("has_errors")
        ):
            raise AddonError("AO rejected the PR validation workflow.")
        existing = self.ao.find("/workflows", name=self.workflow) or self.ao.find(
            "/workflows", name="aap-demo Feature Smoke Test"
        )
        payload = {
            "name": self.workflow,
            "project_id": self.ao.default_project(),
            "description": definition["description"],
            "labels": {"aap-demo": "true", "addon": NAME, "purpose": "pull-request-validation"},
            "workflow_definition": definition,
        }
        if existing:
            if existing.get("labels", {}).get("addon") != NAME:
                raise AddonError("Refusing to replace an unrelated AO workflow.")
            wid = existing["id"]
            self.ao_request(
                "PATCH",
                f"/workflows/{wid}",
                dict(
                    payload,
                    expected_version=existing["current_version"],
                    change_description=MANAGER,
                ),
            )
        else:
            wid = self.ao_request("POST", "/workflows", payload)["id"]
        version = self.ao_request("GET", f"/workflows/{wid}")["current_version"]
        self.ao_request(
            "POST",
            f"/workflows/{wid}/versions/{version}/publish",
            {"expected_version": version, "change_description": MANAGER},
        )
        kubeconfig.write_private(
            self.state / "state.json",
            json.dumps(
                {
                    "workflow_id": wid,
                    "openshift_integration_id": integration,
                    "openshift_mcp_route": host,
                    "webhook_path": webhook,
                }
            ),
        )

    def disable(self) -> None:
        if self.routes.ao:
            self.ao.login(wiring._secret(self.ctx, wiring.ADMIN_SECRET, wiring.NAMESPACE))
            workflow = self.ao.find("/workflows", name=self.workflow)
            if workflow and workflow.get("labels", {}).get("addon") == NAME:
                self.ao_request("DELETE", "/workflows/" + workflow["id"])
            for path, name in [
                ("integrations", self.option("MCP_INTEGRATION_NAME", "aap-demo OpenShift MCP")),
                (
                    "credentials",
                    self.option("OPENSHIFT_CREDENTIAL_NAME", "aap-demo OpenShift MCP Access"),
                ),
            ]:
                obj = self.ao.find("/" + path, name=name)
                if obj and obj.get("description") in {wiring.DESCRIPTION, MANAGER}:
                    target = f"/{path}/{obj['id']}"
                    if path == "credentials":
                        target = f"/projects/{self.ao.default_project()}" + target
                    self.ao_request("DELETE", target)
            credential = self.state / "webhook-credential-id"
            account = self.ao.find("/service_accounts", name="aap-demo webhook caller")
            if account and credential.is_file():
                response = self.ao.call(
                    "DELETE",
                    f"/service_accounts/{account['id']}/credentials/{credential.read_text().strip()}",
                )
                if not response.ok and response.status != 404:
                    raise AddonError("Could not revoke webhook credential.")
        ns = kube.read_object(self.ctx, "namespace", self.namespace)
        if ns:
            owned = ns["metadata"].get("labels", {}).get(OWNER) == NAME
            deployment = kube.read_object(
                self.ctx, "deployment", self.release, namespace=self.namespace
            )
            if (
                not owned
                and (deployment or {})
                .get("metadata", {})
                .get("annotations", {})
                .get("meta.helm.sh/release-name")
                != self.release
            ):
                raise AddonError(f"Refusing to change unrelated namespace {self.namespace}.")
            self.run(
                ["helm", "uninstall", self.release, "-n", self.namespace, "--ignore-not-found"]
            )
            if ns["metadata"].get("labels", {}).get(OWNER) == NAME:
                self.run(["kubectl", "delete", "namespace", self.namespace, "--ignore-not-found"])
        for kind in ("clusterrolebinding", "clusterrole"):
            self.run(["kubectl", "delete", kind, "-l", f"{OWNER}={NAME}", "--ignore-not-found"])
        for file in (
            "state.json",
            "github-credential-id",
            "webhook-client-id",
            "webhook-client-secret",
            "webhook-credential-id",
        ):
            (self.state / file).unlink(missing_ok=True)


class PrTestingAddon:
    name = NAME
    kind: AddonKind = "native"
    public = True
    needs_cluster = True

    def enable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        Install(ctx).enable()
        set_enabled_names(ctx, list(dict.fromkeys([*enabled_names(ctx), NAME])), save=True)
        ctx.console.success("AO PR validation workflow published")
        return 0

    def disable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        Install(ctx).disable()
        set_enabled_names(ctx, [n for n in enabled_names(ctx) if n != NAME], save=True)
        ctx.console.success("AO PR testing disabled")
        return 0
