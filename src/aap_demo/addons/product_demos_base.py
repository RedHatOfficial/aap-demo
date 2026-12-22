"""Native lifecycle for the Product Demos bootstrap and base install job."""

from __future__ import annotations

import json
import math
import re
import time
from ipaddress import ip_address
from typing import List, Optional, Tuple
from urllib.parse import urlencode

import yaml

from aap_demo.addons.base import AddonKind
from aap_demo.addons.common.gateway import aap_namespace, gateway_route
from aap_demo.addons.common.kube import as_dict
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.addons.product_demos_api import (
    ProductDemosClient,
    RequestRejected,
    client_for_context,
)
from aap_demo.addons.shell import scripts_root
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError
from aap_demo.core.output import render

BASE_NAME = "product-demos-base"
BASE_TEMPLATE = "APD | Install Base Resources"
LEGACY_PROJECT = "Ansible Product Demos"
DEFAULT_EE = "Product Demos EE"
ACTIVE = ("new", "pending", "waiting", "running")
FAILED = ("failed", "error", "canceled")

_OVERLAY = """
import json
import sys
from pathlib import Path

from awx.main.models import Project

payload = json.load(sys.stdin)
project = Project.objects.get(pk=payload["project"])
project_root = project.get_project_path()
if not project_root:
    raise RuntimeError("Bootstrap project path is unavailable")
root = Path(project_root).resolve(strict=True)
for name, source in payload["playbooks"].items():
    destination = root / name
    try:
        if destination.is_symlink() or not destination.parent.resolve().is_relative_to(root):
            raise OSError("Overlay destination is outside the project or is a symlink")
        destination.write_text(source, encoding="utf-8")
        if destination.read_text(encoding="utf-8") != source:
            raise OSError("Overlay could not be verified")
    except OSError:
        if name == payload["required"]:
            raise
files = list(project.playbook_files or [])
added = [name for name in payload["register"] if name not in files]
if added:
    project.playbook_files = files + added
    project.save(update_fields=["playbook_files"])
"""


def completion(ctx: AppContext, name: str, message: str, *, enabled: bool) -> None:
    render(
        ctx.console,
        {"message": message, "addon": name, "enabled": enabled},
        output=ctx.output,
        text=lambda: message,
    )


def _id(resource: dict) -> int:
    value = resource.get("id")
    if type(value) is not int or value <= 0:
        raise AddonError("AAP returned a resource without a valid ID")
    return value


def _named_path(path: str, name: str) -> str:
    return f"{path}?{urlencode({'name': name})}"


def _org_resources(client: ProductDemosClient, path: str, name: str, org: int) -> List[dict]:
    matches = []
    for item in client.list_all("controller", _named_path(path, name)):
        summary_org = as_dict(as_dict(item.get("summary_fields")).get("organization")).get("id")
        item_org = item.get("organization")
        if item_org is None:
            item_org = summary_org
        if item.get("name") == name and type(item_org) is int and item_org == org:
            matches.append(item)
    return matches


def _upsert(
    client: ProductDemosClient,
    path: str,
    existing: Optional[dict],
    create: dict,
    update: dict,
) -> int:
    if existing is None:
        return _id(as_dict(client.call("controller", "POST", path, create).body))
    identifier = _id(existing)
    client.call("controller", "PATCH", f"{path}{identifier}/", update)
    return identifier


def _stored_secret(resource: Optional[dict], name: str) -> Optional[str]:
    # Controller replaces the entire inputs object on PATCH. Echo its
    # $encrypted$ placeholder to retain a masked secret across re-enables.
    value = as_dict(as_dict(resource).get("inputs")).get(name)
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _owned_token_ids(ctx: AppContext, client: ProductDemosClient, description: str) -> set[int]:
    try:
        return {
            item["id"]
            for item in client.list_all("gateway", "/tokens/")
            if item.get("description") == description
            and type(item.get("id")) is int
            and item["id"] > 0
        }
    except AddonError:
        ctx.console.warn(
            "Could not list Product Demos AAP tokens. Obsolete tokens were not retired."
        )
        return set()


def _revoke_new_token(ctx: AppContext, client: ProductDemosClient, response: object) -> None:
    status = getattr(response, "status", None)
    token_id = as_dict(as_dict(getattr(response, "body", None))).get("id")
    if status != 201 or type(token_id) is not int or token_id <= 0:
        return
    try:
        client.call("gateway", "DELETE", f"/tokens/{token_id}/")
    except AddonError:
        ctx.console.warn("Could not remove the unused Product Demos AAP token")


def _retire_tokens(
    ctx: AppContext, client: ProductDemosClient, description: str, token_ids: set[int]
) -> None:
    for token_id in token_ids:
        try:
            client.call("gateway", "DELETE", f"/tokens/{token_id}/")
        except AddonError:
            ctx.console.warn("Could not retire an obsolete Product Demos AAP token")


def _cleanup(
    ctx: AppContext, client: ProductDemosClient, path: str, matches: List[dict], *, keep: int = 0
) -> None:
    for item in matches:
        identifier = _id(item)
        if identifier != keep:
            try:
                client.call("controller", "DELETE", f"{path}{identifier}/")
            except AddonError:
                ctx.console.warn(f"Could not remove obsolete AAP resource {path}{identifier}/")


def cleanup_projects(ctx: AppContext, client: ProductDemosClient, org: int, project: int) -> None:
    # The setup playbooks can recreate a legacy project in Default on each run.
    path = "/projects/"
    try:
        matches = _org_resources(client, path, LEGACY_PROJECT, org)
        _cleanup(ctx, client, path, matches, keep=project)
    except AddonError:
        ctx.console.warn("Could not check for duplicate Product Demos projects in Default.")


def _wait_settings(
    ctx: AppContext, key: str, *, defaults: Tuple[int, float] = (60, 5)
) -> Tuple[int, float]:
    attempts_name = f"{key}_ATTEMPTS"
    delay_name = f"{key}_DELAY"
    try:
        attempts = int(ctx.env.get(attempts_name) or defaults[0])
        delay = float(ctx.env.get(delay_name) or defaults[1])
    except ValueError:
        raise AddonError(f"{attempts_name} and {delay_name} must be numbers") from None
    if attempts < 1 or not math.isfinite(delay) or delay < 0:
        raise AddonError(f"{attempts_name} must be positive and {delay_name} must be nonnegative")
    return attempts, delay


def _wait_for_default_org(ctx: AppContext, client: ProductDemosClient) -> int:
    attempts, delay = _wait_settings(ctx, "APD_API_WAIT")
    ctx.console.note("Waiting for the AAP Controller API")
    for attempt in range(1, attempts + 1):
        try:
            organization = client.find(
                "controller", _named_path("/organizations/", "Default"), name="Default"
            )
            if organization is not None:
                return _id(organization)
        except AddonError:
            pass
        if attempt < attempts:
            time.sleep(delay)
    raise AddonError("AAP Controller API is not ready", hint="Check aap-demo status and retry.")


def _require_subscription(client: ProductDemosClient) -> None:
    config = as_dict(client.call("controller", "GET", "/config/").body)
    license_info = as_dict(config.get("license_info"))
    if (
        license_info.get("valid_key") is not True
        or license_info.get("license_type") == "UNLICENSED"
    ):
        raise AddonError(
            "AAP does not have a registered subscription",
            hint="Register a subscription in AAP under Settings → Subscription, then retry.",
        )


def _gateway_override(raw: str, host: str, service_ip: str) -> Optional[str]:
    invalid = AddonError("Invalid default instance group pod_spec_override")
    if not isinstance(raw, str):
        raise invalid
    try:
        override = yaml.safe_load(raw) if raw.strip() else {}
        if not isinstance(override, dict):
            raise invalid
        spec = override.setdefault("spec", {})
        if not isinstance(spec, dict) or not isinstance(spec.get("hostAliases", []), list):
            raise invalid
        aliases = spec.get("hostAliases", [])
        merged = []
        current = []
        for alias in aliases:
            if not isinstance(alias, dict) or not isinstance(alias.get("ip"), str):
                raise invalid
            ip_address(alias["ip"])
            names = alias.get("hostnames")
            if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
                raise invalid
            current.extend([alias["ip"]] * names.count(host))
            if host not in names:
                merged.append(alias)
            elif any(n != host for n in names):
                merged.append({**alias, "hostnames": [n for n in names if n != host]})
        if current == [service_ip]:
            return None
        for alias in merged:
            if alias["ip"] == service_ip:
                alias["hostnames"] = [*alias["hostnames"], host]
                break
        else:
            merged.append({"ip": service_ip, "hostnames": [host]})
        spec["hostAliases"] = merged
        return json.dumps(override, allow_nan=False)
    except (yaml.YAMLError, ValueError, TypeError, RecursionError):
        raise invalid from None


def _job_hostname(ctx: AppContext, client: ProductDemosClient, namespace: str) -> str:
    result = ctx.runner.run(
        [
            "kubectl",
            "get",
            "ingresses.config/cluster",
            "-o",
            "jsonpath={.spec.domain}",
            "--request-timeout=5s",
        ]
    )
    if (
        result.ok
        and result.stdout.strip()
        and ".nip.io" not in client.route
        and "127.0.0.1" not in client.route
    ):
        return f"https://{client.route}"

    # The local job pod reaches the MicroShift gateway through the route's verified Service.
    host, service_ip = gateway_route(ctx, namespace=namespace)
    if host != client.route:
        raise AddonError("The verified gateway route changed before configuring MicroShift jobs")
    try:
        service_ip = str(ip_address(service_ip))
    except ValueError:
        raise AddonError("The verified gateway Service has no usable ClusterIP") from None
    group = client.find("controller", "/instance_groups/?name=default", name="default")
    if group is None:
        raise AddonError("Could not configure MicroShift job networking for Product Demos")
    override = _gateway_override(group.get("pod_spec_override", ""), host, service_ip)
    if override is not None:
        client.call(
            "controller",
            "PATCH",
            f"/instance_groups/{_id(group)}/",
            {"pod_spec_override": override},
        )
    return f"http://{client.route}"


def _installer_credential(
    ctx: AppContext, client: ProductDemosClient, org: int, hostname: str
) -> int:
    path = "/credential_types/"
    name = "APD Installer Credentials"
    injectors = {
        "env": {
            "AAP_HOSTNAME": "{{ aap_hostname }}",
            "AAP_USERNAME": "{{ aap_username }}",
            "AAP_PASSWORD": "{{ aap_password }}",
            "AAP_TOKEN": '{{ aap_token | default("", true) }}',
        }
    }
    credential_type = _upsert(
        client,
        path,
        client.find("controller", _named_path(path, name), name=name),
        {
            "name": name,
            "description": "Injects AAP credentials for product-demos installer",
            "kind": "cloud",
            "inputs": {
                "fields": [
                    {"id": "aap_hostname", "label": "AAP Hostname", "type": "string"},
                    {"id": "aap_username", "label": "AAP Username", "type": "string"},
                    {
                        "id": "aap_password",
                        "label": "AAP Password",
                        "type": "string",
                        "secret": True,
                    },
                    {
                        "id": "aap_token",
                        "label": "AAP OAuth Token",
                        "type": "string",
                        "secret": True,
                    },
                ]
            },
            "injectors": injectors,
        },
        {"injectors": injectors},
    )
    path = "/credentials/"
    name = "APD Installer - AAP Admin"
    existing = next(iter(_org_resources(client, path, name, org)), None)
    if existing is not None:
        _id(existing)
    token = _stored_secret(existing, "aap_token")
    old_tokens: set[int] = set()
    token_response = None
    if token is None:
        description = "APD installer (aap-demo)"
        old_tokens = _owned_token_ids(ctx, client, description)
        token_response = client.call(
            "gateway", "POST", "/tokens/", {"description": description, "scope": "write"}
        )
        token = as_dict(token_response.body).get("token")
        if not isinstance(token, str) or not token.strip():
            _revoke_new_token(ctx, client, token_response)
            raise AddonError("AAP did not return an OAuth token for the APD installer")
    inputs: dict[str, object] = {
        "aap_hostname": hostname,
        "aap_username": client.username,
        "aap_password": client.password,
    }
    if token:
        inputs["aap_token"] = token
    settings = {"credential_type": credential_type, "inputs": inputs}
    try:
        identifier = _upsert(
            client,
            path,
            existing,
            {
                "name": name,
                "description": "AAP admin credentials for installing product-demos",
                "organization": org,
                **settings,
            },
            settings,
        )
    except RequestRejected:
        if token_response is not None:
            _revoke_new_token(ctx, client, token_response)
        raise
    if token_response is not None:
        _retire_tokens(ctx, client, "APD installer (aap-demo)", old_tokens)
    return identifier


def _bootstrap_project(
    ctx: AppContext, client: ProductDemosClient, org: int, name: str, repo: str, branch: str
) -> int:
    path = "/projects/"
    current = _org_resources(client, path, name, org)
    legacy = _org_resources(client, path, LEGACY_PROJECT, org) if name != LEGACY_PROJECT else []
    matches = current + legacy
    settings = {
        "name": name,
        "scm_url": repo,
        "scm_branch": branch,
        "scm_update_on_launch": False,
        "scm_clean": True,
    }
    identifier = _upsert(
        client,
        path,
        next(iter(matches), None),
        {
            "description": "Bootstrap SCM project for APD install-apd.yml (Default org)",
            "organization": org,
            "scm_type": "git",
            **settings,
        },
        settings,
    )
    _cleanup(ctx, client, path, matches, keep=identifier)
    template_path = "/job_templates/"
    _cleanup(
        ctx,
        client,
        template_path,
        _org_resources(client, template_path, "APD | Install Domain Demo", org),
    )
    return identifier


def _status(body: dict) -> str:
    status = body.get("status")
    return status if status in (*ACTIVE, *FAILED, "successful", "never updated") else "unknown"


def _read_resource(client: ProductDemosClient, path: str) -> dict:
    try:
        return as_dict(client.call("controller", "GET", path).body)
    except AddonError:
        return {}


def _sync_project(
    ctx: AppContext, client: ProductDemosClient, project: int, attempts: int, delay: float
) -> None:
    project_path = f"/projects/{project}/"
    ctx.console.note("Starting AAP bootstrap project sync")
    update: Optional[int]
    try:
        body = as_dict(client.call("controller", "POST", f"{project_path}update/").body)
        update = _id(body)
    except AddonError:
        state = _read_resource(client, project_path)
        if _status(state) not in ACTIVE:
            raise AddonError(
                f"Could not start project sync for AAP project {project}",
                hint=f"Check https://{client.route}/api/controller/v2{project_path}update/.",
            ) from None
        current = as_dict(as_dict(state.get("summary_fields")).get("current_update"))
        update_id = state.get("current_update") or current.get("id")
        update = update_id if type(update_id) is int and update_id > 0 else None

    path = f"/project_updates/{update}/" if update is not None else project_path
    for attempt in range(1, attempts + 1):
        status = _status(_read_resource(client, path))
        if status == "successful":
            return
        if status in FAILED:
            break
        if attempt < attempts:
            time.sleep(delay)
    record = f"https://{client.route}/api/controller/v2{path}"
    hint = f"Check the project record at {record}."
    if update is not None:
        hint = f"Check the project update at {record} and its output at {record}stdout/."
    raise AddonError(
        f"Project sync for AAP project {project} did not complete successfully ({status})",
        hint=hint,
    )


def _controller_pod(ctx: AppContext, namespace: str) -> str:
    argv = ["kubectl", "get", "pods", "-n", namespace]
    phase = "--field-selector=status.phase=Running"
    for selector in (
        "app.kubernetes.io/name=aap-controller-task",
        "app.kubernetes.io/component=task",
        "app.kubernetes.io/name=controller-task",
    ):
        result = ctx.runner.run(
            [*argv, "-l", selector, phase, "-o", "jsonpath={.items[0].metadata.name}"]
        )
        if result.ok and result.stdout.strip():
            return result.stdout.strip()
    result = ctx.runner.run(
        [
            *argv,
            phase,
            "-o",
            r'jsonpath={range .items[*]}{.metadata.name}{"\n"}{end}',
        ]
    )
    if result.ok:
        for name in result.stdout.splitlines():
            if re.search("controller.*task", name):
                return name
    raise AddonError("Could not find an AAP Controller task pod for the bootstrap overlay")


def _playbook_overlays(playbook: str) -> dict:
    path_pattern = r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*[A-Za-z0-9_][A-Za-z0-9_.-]*\.ya?ml"
    if not re.fullmatch(path_pattern, playbook):
        raise AddonError("APD_INSTALL_PLAYBOOK must name a bundled YAML playbook")
    addon = scripts_root() / BASE_NAME
    patched = "install-apd.yml"
    directory = addon / ("patches" if playbook == patched else "playbooks")
    source = directory / playbook
    if not source.resolve().is_relative_to(directory.resolve()):
        raise AddonError("APD_INSTALL_PLAYBOOK must name a bundled YAML playbook")
    try:
        overlays = {playbook: source.read_text(encoding="utf-8")}
    except (OSError, UnicodeError):
        raise AddonError("Could not read the configured Product Demos bootstrap playbook") from None
    if playbook != patched:
        try:
            overlays[patched] = (addon / "patches" / patched).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            pass
    return {
        "playbooks": overlays,
        "required": playbook,
        "register": [] if playbook == patched else [playbook],
    }


def _apply_overlays(
    ctx: AppContext, namespace: str, pod: str, project: int, overlays: dict
) -> None:
    result = ctx.runner.run(
        [
            "kubectl",
            "exec",
            "-i",
            "-n",
            namespace,
            pod,
            "--",
            "awx-manage",
            "shell",
            "-c",
            _OVERLAY,
        ],
        input=json.dumps({"project": project, **overlays}),
    )
    if not result.ok:
        raise AddonError(
            "Could not apply the Product Demos bootstrap playbook overlays",
            hint="Check the Controller task pod and retry product-demos-base.",
        )


def _job_wait_settings(ctx: AppContext) -> Tuple[int, float]:
    return _wait_settings(ctx, "APD_JOB_WAIT", defaults=(160, 3))


def monitor_job(
    ctx: AppContext, client: ProductDemosClient, job: int, label: str, *, wait: Tuple[int, float]
) -> None:
    attempts, delay = wait
    output = f"https://{client.route}/#/jobs/playbook/{job}/output"
    ctx.console.note(f"{label} started (job {job}). View progress at {output}")
    previous = status = "unknown"
    for attempt in range(1, attempts + 1):
        status = _status(_read_resource(client, f"/jobs/{job}/"))
        if status == "successful":
            ctx.console.success(f"{label} completed (job {job})")
            return
        if status in FAILED:
            raise AddonError(
                f"{label} failed (job {job}, {status})", hint=f"View job output at {output}."
            )
        if status != previous:
            ctx.console.note(f"{label} status: {status}")
            previous = status
        if attempt < attempts:
            time.sleep(delay)
    raise AddonError(
        f"{label} did not finish before the timeout (job {job}, {status})",
        hint=f"Check the existing job at {output} before retrying. The job may still be running.",
    )


def ensure_base(ctx: AppContext) -> ProductDemosClient:
    """Reconcile the Default org bootstrap resources and run the base install."""
    ctx.console.addon_step("Check Product Demos prerequisites")
    job_wait = _job_wait_settings(ctx)
    client = client_for_context(ctx)
    org = _wait_for_default_org(ctx, client)
    _require_subscription(client)

    attempts, delay = _wait_settings(ctx, "APD_PROJECT_SYNC")
    namespace = aap_namespace(ctx)
    version = ctx.env.get("APD_AAP_VERSION") or "2.7"
    repo = ctx.env.get("PRODUCT_DEMOS_REPO") or "https://github.com/ansible/product-demos"
    branch = ctx.env.get("PRODUCT_DEMOS_BRANCH") or "main"
    image = ctx.env.get("PRODUCT_DEMOS_EE") or "quay.io/ansible-product-demos/apd-ee-27:latest"
    project_name = ctx.env.get("APD_BOOTSTRAP_PROJECT_NAME") or "APD Bootstrap Project"
    ee_name = ctx.env.get("PRODUCT_DEMOS_EE_NAME") or DEFAULT_EE
    playbook = ctx.env.get("APD_INSTALL_PLAYBOOK") or "install-apd-aap-demo.yml"
    overlays = _playbook_overlays(playbook)

    ctx.console.addon_step("Prepare Product Demos credentials")
    hostname = _job_hostname(ctx, client, namespace)
    credential = _installer_credential(ctx, client, org, hostname)
    project = _bootstrap_project(ctx, client, org, project_name, repo, branch)
    ctx.console.addon_step("Synchronize the bootstrap project")
    _sync_project(ctx, client, project, attempts, delay)
    pod = _controller_pod(ctx, namespace)
    _apply_overlays(ctx, namespace, pod, project, overlays)
    client.call(
        "controller",
        "PATCH",
        f"/projects/{project}/",
        {"scm_update_on_launch": False, "scm_clean": True},
    )

    path = "/execution_environments/"
    ee_settings = {"image": image, "pull": "missing"}
    matches = _org_resources(client, path, ee_name, org)
    ee = _upsert(
        client,
        path,
        next(iter(matches), None),
        {
            "name": ee_name,
            "description": "Official Ansible Product Demos execution environment",
            "organization": org,
            **ee_settings,
        },
        ee_settings,
    )

    path = "/job_templates/"
    extra = {"_aap_version": version, "apd_ee_image": image, "aap_validate_certs": False}
    settings = {
        "project": project,
        "playbook": playbook,
        "execution_environment": ee,
        "extra_vars": json.dumps({"apd_git_repo": repo, "apd_git_repo_branch": branch, **extra}),
    }
    matches = _org_resources(client, path, BASE_TEMPLATE, org)
    template = _upsert(
        client,
        path,
        next(iter(matches), None),
        {
            "name": BASE_TEMPLATE,
            "description": (
                "Install Ansible Product Demos foundation (organization, project, EE, credentials)"
            ),
            "organization": org,
            "job_type": "run",
            "inventory": 1,
            "ask_variables_on_launch": False,
            **settings,
        },
        settings,
    )
    _cleanup(ctx, client, path, matches, keep=template)
    client.attach_credential(template, credential)
    _apply_overlays(ctx, namespace, pod, project, overlays)
    ctx.console.addon_step("Install the Product Demos base")
    launch = client.call("controller", "POST", f"{path}{template}/launch/", {"extra_vars": extra})
    job = _id(as_dict(launch.body))
    try:
        monitor_job(ctx, client, job, "APD base install", wait=job_wait)
    finally:
        cleanup_projects(ctx, client, org, project)
    client.bootstrap_project_id = project
    return client


class ProductDemosBaseAddon:
    name = BASE_NAME
    kind: AddonKind = "native"
    public = False
    needs_cluster = True

    def enable(self, ctx: AppContext, args: object) -> int:
        from aap_demo.addons.product_demos_wiring import wire_credentials

        client = ensure_base(ctx)
        enabled = enabled_names(ctx)
        if self.name not in enabled:
            enabled.append(self.name)
        set_enabled_names(ctx, enabled, save=True)
        ctx.console.addon_step("Connect Product Demos credentials")
        wire_credentials(ctx, client)
        completion(ctx, self.name, "Product Demos base enabled", enabled=True)
        ctx.console.note(
            "Run aap-demo enable product-demos to install the five default domains. "
            "Include satellite in PRODUCT_DEMOS_DOMAINS to opt in during that install. "
            "Run aap-demo enable product-demo-linux to install just Linux."
        )
        ctx.console.note(f"Open AAP at https://{client.route}.")
        return 0

    def disable(self, ctx: AppContext, args: object) -> int:
        from aap_demo.addons.product_demos_domains import DOMAINS
        from aap_demo.addons.product_demos_wiring import revoke_openshift_demo_access

        enabled = enabled_names(ctx)
        domain_names = {domain.addon_name for domain in DOMAINS.values()}
        dependents = [name for name in enabled if name == "product-demos" or name in domain_names]
        if dependents:
            raise AddonError(
                f"Cannot disable {self.name} while {', '.join(dependents)} are enabled",
                hint="Disable them first: "
                + "; ".join(f"aap-demo disable {name}" for name in dependents),
            )
        revoke_openshift_demo_access(ctx, enabled=self.name in enabled)
        ee_name = ctx.env.get("PRODUCT_DEMOS_EE_NAME") or DEFAULT_EE
        ctx.console.note(
            "To remove APD resources, open Organizations in the AAP UI and delete "
            "'Ansible Product Demos (APD)'. "
            f"Optionally remove '{ee_name}' from Execution Environments."
        )
        set_enabled_names(ctx, [name for name in enabled if name != self.name], save=True)
        completion(ctx, self.name, "Product Demos base disabled", enabled=False)
        return 0
