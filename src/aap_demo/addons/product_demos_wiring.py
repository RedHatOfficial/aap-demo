"""Reconcile the credentials installed by the Product Demos playbooks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from aap_demo.addons.common.gateway import aap_namespace
from aap_demo.addons.common.kube import as_dict
from aap_demo.addons.product_demos_api import ProductDemosClient, RequestRejected
from aap_demo.addons.product_demos_base import _id, _job_hostname, _named_path, _org_resources
from aap_demo.addons.product_demos_domains import APD_ORGANIZATION, DOMAINS
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, AddonError
from aap_demo.exec import kubectl

CREDENTIALS = "/credentials/"
SERVICE_ACCOUNT = "apd-openshift-demo"
BINDING = "apd-openshift-demo-admin"


def _credential(client: ProductDemosClient, org: int, name: str) -> Optional[dict]:
    return next(iter(_org_resources(client, CREDENTIALS, name, org)), None)


def _patch_inputs(client: ProductDemosClient, target: int, inputs: dict) -> None:
    client.call("controller", "PATCH", f"{CREDENTIALS}{target}/", {"inputs": inputs})


def _update_aap(ctx: AppContext, client: ProductDemosClient, org: int) -> None:
    credential = _credential(client, org, "AAP Credential")
    if credential is None:
        return
    target = _id(credential)
    hostname = _job_hostname(ctx, client, aap_namespace(ctx))
    response = client.call(
        "gateway",
        "POST",
        "/tokens/",
        {"description": "APD AAP callback (aap-demo)", "scope": "write"},
    )
    token = as_dict(response.body).get("token")
    if not isinstance(token, str) or not token.strip():
        raise AddonError("Could not get an AAP callback token")
    try:
        _patch_inputs(client, target, {"host": hostname, "oauth_token": token, "verify_ssl": False})
    except RequestRejected:
        # A timeout may follow a successful PATCH. Only revoke a known, unused new token.
        token_id = as_dict(response.body).get("id")
        if response.status == 201 and type(token_id) is int and token_id > 0:
            client.call("gateway", "DELETE", f"/tokens/{token_id}/")
        raise


def _kubectl_output(ctx: AppContext, *args: str) -> str:
    result = kubectl.run(ctx.runner, *args)
    if not result.ok:
        raise AddonError("Could not configure the OpenShift demo service account")
    return result.stdout.strip()


def _create_openshift_token(ctx: AppContext) -> str:
    namespace = aap_namespace(ctx)
    if not _kubectl_output(
        ctx, "get", "serviceaccount", SERVICE_ACCOUNT, "-n", namespace, "--ignore-not-found"
    ):
        _kubectl_output(ctx, "create", "serviceaccount", SERVICE_ACCOUNT, "-n", namespace)

    binding = _kubectl_output(
        ctx, "get", "clusterrolebinding", BINDING, "--ignore-not-found", "-o", "json"
    )
    if not binding:
        _kubectl_output(
            ctx,
            "create",
            "clusterrolebinding",
            BINDING,
            "--clusterrole=cluster-admin",
            f"--serviceaccount={namespace}:{SERVICE_ACCOUNT}",
        )
    else:
        try:
            binding_data = as_dict(json.loads(binding))
        except ValueError:
            binding_data = {}
        role = {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": "ClusterRole",
            "name": "cluster-admin",
        }
        subject = {"kind": "ServiceAccount", "namespace": namespace, "name": SERVICE_ACCOUNT}
        subjects = binding_data.get("subjects")
        if (
            binding_data.get("roleRef") != role
            or not isinstance(subjects, list)
            or subject not in subjects
        ):
            raise AddonError(
                "The existing OpenShift demo binding does not grant the expected access"
            )

    return _kubectl_output(
        ctx, "create", "token", SERVICE_ACCOUNT, "-n", namespace, "--duration=8760h"
    )


def _update_openshift(ctx: AppContext, client: ProductDemosClient, org: int) -> None:
    credential = _credential(client, org, "OpenShift Credential")
    if credential is None:
        ctx.console.warn(
            "OpenShift Credential was not found in the Product Demos organization. "
            "Check Credentials in AAP before running OpenShift demos."
        )
        return

    target = _id(credential)
    host = ctx.env.get("OPENSHIFT_API_HOST") or DOMAINS["openshift"].openshift_api_host
    token = (ctx.env.get("OPENSHIFT_BEARER_TOKEN") or "").strip()
    if not token:
        result = kubectl.run(
            ctx.runner,
            "config",
            "view",
            "--minify",
            "--raw",
            "-o",
            "jsonpath={.users[0].user.token}",
        )
        if result.ok:
            token = result.stdout.strip()
    if not token:
        token = _create_openshift_token(ctx)
    if not token:
        raise AddonError("Could not get an OpenShift bearer token")
    _patch_inputs(client, target, {"host": host, "bearer_token": token, "verify_ssl": False})


def _galaxy_token(ctx: AppContext) -> str:
    token_file = ctx.env.get("GALAXY_TOKEN_FILE")
    if token_file:
        token = "".join(Path(token_file).read_text(encoding="utf-8").split())
        if not token:
            raise AddonError("The Galaxy token file is empty")
        return token

    try:
        stored = ctx.secrets.get("galaxy-token") if ctx.secrets.available() else None
    except Exception:  # noqa: BLE001 - keyring backends can raise provider-specific errors
        raise AddonError("Could not read the Galaxy token from the credential store") from None
    return "".join((stored or "").split())


def _update_galaxy(ctx: AppContext, client: ProductDemosClient, org: int) -> None:
    token = _galaxy_token(ctx)
    if not token:
        return
    failed = False
    for name in ("Automation Hub Certified Content", "Automation Hub Validated Content"):
        try:
            credential = _credential(client, org, name)
            if credential is not None:
                _patch_inputs(
                    client, _id(credential), {**as_dict(credential.get("inputs")), "token": token}
                )
        except AddonError:
            failed = True
    if failed:
        raise AddonError("Could not update at least one Automation Hub credential")


def update_apd_credentials(ctx: AppContext, client: ProductDemosClient) -> None:
    try:
        organization = client.find(
            "controller", _named_path("/organizations/", APD_ORGANIZATION), name=APD_ORGANIZATION
        )
    except AddonError:
        organization = None
    if organization is None:
        raise AddonError("Could not find the Product Demos organization in AAP")
    org = _id(organization)

    failed = []
    for label, update in (
        ("AAP", _update_aap),
        ("OpenShift", _update_openshift),
        ("Galaxy", _update_galaxy),
    ):
        try:
            update(ctx, client, org)
        except (AapDemoError, OSError, ValueError):
            failed.append(f"{label} credentials were not updated.")
    if failed:
        raise AddonError(" ".join(failed))


def wire_credentials(ctx: AppContext, client: ProductDemosClient) -> None:
    try:
        update_apd_credentials(ctx, client)
    except AddonError as exc:
        ctx.console.warn(str(exc))
        ctx.console.warn("Product demos are installed. Run aap-demo enable again to retry wiring.")
