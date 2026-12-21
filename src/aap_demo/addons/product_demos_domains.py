"""Native lifecycle shared by the six Product Demos domain add-ons."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional, Tuple

from aap_demo.addons.base import AddonKind
from aap_demo.addons.common.kube import as_dict
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.addons.product_demos_api import ProductDemosClient
from aap_demo.addons.product_demos_base import (
    BASE_NAME,
    DEFAULT_EE,
    LEGACY_PROJECT,
    _cleanup,
    _id,
    _job_wait_settings,
    _named_path,
    _org_resources,
    _upsert,
    cleanup_projects,
    completion,
    ensure_base,
    monitor_job,
)
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError

APD_ORGANIZATION = "Ansible Product Demos (APD)"
RUN_DEMOS = "Run demo job templates"


@dataclass(frozen=True)
class Domain:
    category: str
    addon_name: str
    display_name: str
    template_prefix: str
    next_steps: Tuple[str, ...]
    public: bool = False
    openshift_api_host: Optional[str] = None

    @property
    def template_name(self) -> str:
        return f"APD | Install {self.display_name} Demos"


DOMAINS = {
    "linux": Domain(
        "linux",
        "product-demo-linux",
        "Linux",
        "LINUX",
        (
            "Configure the 'Insights Inventory' credential with your Red Hat account",
            "Add managed Linux hosts to the inventory",
            RUN_DEMOS,
        ),
    ),
    "windows": Domain(
        "windows",
        "product-demo-windows",
        "Windows",
        "WINDOWS",
        (
            "Configure the 'APD Machine Credential' with Windows credentials",
            "Add Windows hosts to the inventory",
            RUN_DEMOS,
        ),
    ),
    "network": Domain("network", "product-demo-network", "Network", "NETWORK", (RUN_DEMOS,)),
    "cloud": Domain(
        "cloud",
        "product-demo-cloud",
        "Cloud",
        "CLOUD",
        (
            "Configure the 'AWS' credential with your AWS access keys",
            "Run cloud provisioning demo templates",
        ),
    ),
    "openshift": Domain(
        "openshift",
        "product-demo-openshift",
        "OpenShift",
        "OPENSHIFT",
        (
            "Verify the OpenShift Credential in AAP before running demos. "
            "Check the bearer token and API host ({api_host}).",
            "Run OpenShift demo templates",
        ),
        openshift_api_host="https://kubernetes.default.svc:443",
    ),
    "satellite": Domain(
        "satellite",
        "product-demo-satellite",
        "Satellite",
        "SATELLITE",
        (
            "Update Satellite credentials (see addons/product-demo-satellite/README.md)",
            RUN_DEMOS,
        ),
        public=True,
    ),
}


def _install_domain(ctx: AppContext, client: ProductDemosClient, domain: Domain) -> None:
    job_wait = _job_wait_settings(ctx)
    organization = client.find(
        "controller", _named_path("/organizations/", "Default"), name="Default"
    )
    if organization is None:
        raise AddonError("Could not find the Default organization in AAP")
    org = _id(organization)
    project_name = ctx.env.get("APD_BOOTSTRAP_PROJECT_NAME") or "APD Bootstrap Project"
    projects = _org_resources(client, "/projects/", project_name, org)
    if not projects and project_name != LEGACY_PROJECT:
        projects = _org_resources(client, "/projects/", LEGACY_PROJECT, org)
    ee_name = ctx.env.get("PRODUCT_DEMOS_EE_NAME") or DEFAULT_EE
    environments = _org_resources(client, "/execution_environments/", ee_name, org)
    credentials = _org_resources(client, "/credentials/", "APD Installer - AAP Admin", org)
    if not projects or not environments or not credentials:
        raise AddonError(
            "The Default organization is missing the bootstrap project, execution environment, "
            "or installer credential"
        )

    if client.bootstrap_project_id is None:
        if len(projects) != 1:
            raise AddonError(
                "Multiple bootstrap projects found in the Default organization; "
                "run aap-demo enable product-demos-base to select one"
            )
        project = _id(projects[0])
    else:
        project = client.bootstrap_project_id
        if project not in {_id(item) for item in projects}:
            raise AddonError(
                "The selected bootstrap project is missing from the Default organization; "
                "run aap-demo enable product-demos-base again"
            )
    cleanup_projects(ctx, client, org, project)
    settings = {
        "project": project,
        "execution_environment": _id(environments[0]),
        "playbook": "setup_demo.yml",
        "ask_variables_on_launch": False,
        "extra_vars": json.dumps(
            {
                "demo": domain.category,
                "_aap_version": ctx.env.get("APD_AAP_VERSION") or "2.7",
                "apd_ee_image": ctx.env.get("PRODUCT_DEMOS_EE")
                or "quay.io/ansible-product-demos/apd-ee-27:latest",
                "aap_validate_certs": False,
            }
        ),
    }
    path = "/job_templates/"
    name = domain.template_name
    matches = _org_resources(client, path, name, org)
    template = _upsert(
        client,
        path,
        next(iter(matches), None),
        {
            "name": name,
            "description": (
                f"Install Ansible Product Demos {domain.category} domain via setup_demo.yml"
            ),
            "organization": org,
            "job_type": "run",
            "inventory": 1,
            **settings,
        },
        settings,
    )
    client.attach_credential(template, _id(credentials[0]))
    launch = client.call("controller", "POST", f"/job_templates/{template}/launch/")
    job = _id(as_dict(launch.body))
    try:
        monitor_job(ctx, client, job, domain.template_name, wait=job_wait)
    finally:
        cleanup_projects(ctx, client, org, project)
    _cleanup(ctx, client, path, matches, keep=template)


def install_domain(ctx: AppContext, client: ProductDemosClient, domain: Domain) -> None:
    ctx.console.addon_step(f"Install {domain.display_name} demos")
    try:
        _install_domain(ctx, client, domain)
    except AddonError as exc:
        retry = (
            f"Run aap-demo enable {domain.addon_name} to retry. "
            f"In AAP, look for '{domain.template_name}' under Templates."
        )
        hint = f"{exc.hint} {retry}" if exc.hint else retry
        raise AddonError(
            f"{domain.display_name} demo installation failed. {exc}", hint=hint
        ) from None


class ProductDemoDomainAddon:
    kind: AddonKind = "native"
    needs_cluster = True

    def __init__(self, domain: Domain) -> None:
        self.domain = domain
        self.name = domain.addon_name
        self.public = domain.public

    def enable(self, ctx: AppContext, args: object) -> int:
        from aap_demo.addons.product_demos_wiring import wire_credentials

        client = ensure_base(ctx)
        install_domain(ctx, client, self.domain)
        enabled = enabled_names(ctx)
        for name in (self.name, BASE_NAME):
            if name not in enabled:
                enabled.append(name)
        set_enabled_names(ctx, enabled, save=True)
        ctx.console.addon_step("Connect demo credentials")
        wire_credentials(ctx, client)
        ctx.console.note(f"Log into AAP at https://{client.route} and open '{APD_ORGANIZATION}'.")
        api_host = (
            "OPENSHIFT_API_HOST"
            if ctx.env.get("OPENSHIFT_API_HOST")
            else self.domain.openshift_api_host
        )
        for step in self.domain.next_steps:
            ctx.console.note(step.format(api_host=api_host))
        completion(ctx, self.name, f"{self.domain.display_name} demos enabled", enabled=True)
        return 0

    def disable(self, ctx: AppContext, args: object) -> int:
        ctx.console.note(
            f"To remove {self.domain.display_name} demo job templates, open '{APD_ORGANIZATION}' "
            f"in the AAP UI, go to Templates, and delete templates starting with "
            f"'{self.domain.template_prefix} |'."
        )
        set_enabled_names(
            ctx, [name for name in enabled_names(ctx) if name != self.name], save=True
        )
        completion(ctx, self.name, f"{self.domain.display_name} demos disabled", enabled=False)
        return 0
