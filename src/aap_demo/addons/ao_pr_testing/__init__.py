"""Developer-only PR validation for an existing Automation Orchestrator (ADR-024)."""

from __future__ import annotations

import argparse
import json
import re
from urllib.parse import urlencode

from aap_demo.addons.ao import wiring
from aap_demo.addons.ao_pr_testing.controller import provision_jobs
from aap_demo.addons.ao_pr_testing.mcp import CREDENTIAL, INTEGRATION, install_mcp, remove_mcp
from aap_demo.addons.ao_pr_testing.session import HERE, MANAGER, NAME, Session
from aap_demo.addons.base import AddonKind
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.cluster import kubeconfig
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError

WEBHOOK_ACCOUNT = "aap-demo PR testing webhook"
LEGACY_ACCOUNT = "aap-demo webhook caller"


class Install(Session):
    def installed_workflow(self) -> dict | None:
        state = self.state / "state.json"
        if state.is_file():
            try:
                saved = json.loads(state.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise AddonError("Cannot read the saved PR testing state.") from exc
            if not isinstance(saved, dict):
                raise AddonError("Invalid PR testing state.")
            wid = saved.get("workflow_id")
            if wid is not None:
                if not isinstance(wid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", wid):
                    raise AddonError("Invalid saved workflow ID.")
                response = self.ao.get(f"/workflows/{wid}")
                if response.status != 404:
                    obj = response.body
                    if not response.ok or not isinstance(obj, dict) or obj.get("id") != wid:
                        raise AddonError("Could not verify the saved PR testing workflow.")
                    if obj.get("project_id", self.project) != self.project:
                        raise AddonError("Saved workflow belongs to another AO project.")
                    return obj
        return self.find("/workflows", name=self.workflow)

    def revoke_webhook(self) -> None:
        credential = self.state / "webhook-credential-id"
        if not credential.is_file():
            return
        saved = self.state / "webhook-account-id"
        name = WEBHOOK_ACCOUNT if saved.is_file() else LEGACY_ACCOUNT
        account = self.find("/service_accounts", name=name)
        if account:
            if saved.is_file() and account["id"] != saved.read_text().strip():
                raise AddonError("Webhook service account changed. Check the saved state.")
            cid = credential.read_text().strip()
            if not cid or not cid.replace("-", "").isalnum():
                raise AddonError("Invalid saved webhook credential ID.")
            response = self.ao.call(
                "DELETE", f"/service_accounts/{account['id']}/credentials/{cid}"
            )
            if not response.ok and response.status != 404:
                raise AddonError("Could not revoke webhook credential.")
        credential.unlink()

    def webhook(self) -> str:
        account = self.find("/service_accounts", name=WEBHOOK_ACCOUNT)
        if account and (
            account.get("project_id") != self.project or account.get("description") != MANAGER
        ):
            raise AddonError("Refusing to use an unrelated webhook service account.")
        if not account:
            account = self.ao_request(
                "POST",
                "/service_accounts",
                {"name": WEBHOOK_ACCOUNT, "description": MANAGER, "project_id": self.project},
            )
        saved = self.state / "webhook-account-id"
        if not saved.is_file():
            # Migrate only this installation's credential, never the shared account.
            self.revoke_webhook()
        elif saved.read_text().strip() != account["id"]:
            raise AddonError("Webhook service account changed. Check the saved state.")
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        client = self.state / "webhook-client-id"
        secret = self.state / "webhook-client-secret"
        if (
            client.is_file()
            and secret.is_file()
            and (self.state / "webhook-credential-id").is_file()
        ):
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
            if response.status >= 500:
                raise AddonError("Could not verify the existing webhook credential. Retry later.")
            if response.ok and response.field("access_token"):
                return str(account["id"])
        self.revoke_webhook()
        kubeconfig.write_private(saved, str(account["id"]))
        info = self.ao_request(
            "POST",
            f"/service_accounts/{account['id']}/credentials",
            {"credential_type": "client_credentials", "grace_period_seconds": 3600},
        )
        if not all(info.get(k) for k in ("identifier", "client_secret", "id")):
            raise AddonError("AO did not return a complete webhook credential.")
        for path, field in [
            (client, "identifier"),
            (secret, "client_secret"),
            (self.state / "webhook-credential-id", "id"),
        ]:
            kubeconfig.write_private(path, str(info[field]))
        return str(account["id"])

    def enable(self) -> None:
        webhook = self.option("WEBHOOK_PATH", "aap-demo-pr-validation")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", webhook):
            raise AddonError("Expected a single webhook path segment.")
        if not self.routes.ao or not self.routes.aap:
            raise AddonError(
                "AO PR testing needs AAP and Automation Orchestrator.",
                hint="Run aap-demo deploy and aap-demo enable ao first.",
            )
        self.ao.login(wiring._secret(self.ctx, wiring.ADMIN_SECRET, wiring.NAMESPACE))
        self.project = self.ao.default_project()
        if not self.project:
            raise AddonError("No AO project for PR validation.")
        aap = self.find("/integrations", name=wiring.AAP_INTEGRATION)
        cred = self.find("/credentials", name=wiring.AAP_CREDENTIAL)
        if (
            not aap
            or not cred
            or aap.get("integration_type", "ansible_automation_platform")
            != "ansible_automation_platform"
            or cred.get("project_id", self.project) != self.project
        ):
            raise AddonError("AO's AAP connection is missing.", hint="Run aap-demo enable ao.")
        existing = self.installed_workflow() or self.find(
            "/workflows", name="aap-demo Feature Smoke Test"
        )
        if existing and (existing.get("labels") or {}).get("addon") != NAME:
            raise AddonError("Refusing to replace an unrelated AO workflow.")
        self.run(["helm", "version", "--short"])
        self.ctx.console.info("Preparing the Controller review and publication templates...")
        self.ctx.console.addon_step("Prepare Controller templates")
        jobs = provision_jobs(self)
        self.ctx.console.info("Installing the read-only OpenShift MCP server...")
        self.ctx.console.addon_step("Install the review MCP server")
        host, integration = install_mcp(self)
        definition = json.loads((HERE / "workflow.json").read_text())
        definition["name"] = self.workflow
        definition["triggers"][0]["parameters"] = {
            "webhook_path": webhook,
            "authorized_service_account_ids": [self.webhook()],
        }
        for node, job in zip(definition["nodes"], jobs):
            node["parameters"].update(
                job_template_id=job, integration_id=aap["id"], credential_id=cred["id"]
            )
        self.ctx.console.addon_step("Validate and publish the review workflow")
        validation = self.ao_request(
            "POST", "/workflows/validate", {"workflow_definition": definition}
        )
        if (
            validation.get("valid") is False
            or validation.get("is_valid") is False
            or validation.get("errors")
            or validation.get("has_errors")
        ):
            raise AddonError("AO rejected the PR validation workflow.")
        payload = {
            "name": self.workflow,
            "project_id": self.project,
            "description": definition["description"],
            "labels": {"aap-demo": "true", "addon": NAME, "purpose": "pull-request-validation"},
            "workflow_definition": definition,
        }
        if existing:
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
        ca = self.state / "webhook-ca.crt"
        if self.routes.ca:
            kubeconfig.write_private(ca, self.routes.ca)
        else:
            ca.unlink(missing_ok=True)
        kubeconfig.write_private(
            self.state / "state.json",
            json.dumps(
                {
                    "workflow_id": wid,
                    "openshift_integration_id": integration,
                    "openshift_mcp_route": host,
                    "webhook_path": webhook,
                    "webhook_host": self.routes.ao,
                }
            ),
        )

    def disable(self) -> None:
        if not self.routes.ao and (self.state / "webhook-credential-id").is_file():
            raise AddonError(
                "AO route missing. Restore AO and retry to revoke the webhook credential."
            )
        if self.routes.ao:
            self.ao.login(wiring._secret(self.ctx, wiring.ADMIN_SECRET, wiring.NAMESPACE))
            self.project = self.ao.default_project()
            if not self.project:
                raise AddonError("No AO project for PR validation.")
            workflow = self.installed_workflow()
            if workflow and (workflow.get("labels") or {}).get("addon") == NAME:
                self.ao_request("DELETE", "/workflows/" + workflow["id"])
            for path, name in [
                ("integrations", "aap-demo GitHub MCP"),
                (
                    "credentials",
                    self.option("GITHUB_CREDENTIAL_NAME", "aap-demo GitHub PR Comment Token"),
                ),
                ("integrations", self.option("MCP_INTEGRATION_NAME", INTEGRATION)),
                (
                    "credentials",
                    self.option("OPENSHIFT_CREDENTIAL_NAME", CREDENTIAL),
                ),
            ]:
                obj = self.find("/" + path, name=name)
                if obj and obj.get("description") == MANAGER:
                    target = f"/{path}/{obj['id']}"
                    if path == "credentials":
                        target = f"/projects/{self.project}" + target
                    self.ao_request("DELETE", target)
            self.revoke_webhook()
            account = self.find("/service_accounts", name=WEBHOOK_ACCOUNT)
            saved = self.state / "webhook-account-id"
            if (
                account
                and saved.is_file()
                and saved.read_text().strip() == account["id"]
                and account.get("description") == MANAGER
                and account.get("project_id") == self.project
            ):
                self.ao_request("DELETE", f"/service_accounts/{account['id']}")
        remove_mcp(self)
        for file in (
            "state.json",
            "github-credential-id",
            "webhook-account-id",
            "webhook-ca.crt",
            "webhook-client-id",
            "webhook-client-secret",
            "webhook-credential-id",
        ):
            (self.state / file).unlink(missing_ok=True)


class PrTestingAddon:
    name = NAME
    kind: AddonKind = "native"
    public = False
    needs_cluster = True

    def enable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        ctx.console.addon_step("Check AO and AAP access")
        Install(ctx).enable()
        set_enabled_names(ctx, list(dict.fromkeys([*enabled_names(ctx), NAME])), save=True)
        ctx.console.success("AO PR validation workflow published")
        return 0

    def disable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        Install(ctx).disable()
        set_enabled_names(ctx, [n for n in enabled_names(ctx) if n != NAME], save=True)
        ctx.console.success("AO PR testing disabled")
        return 0
