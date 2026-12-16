"""Install the read-only OpenShift MCP and register it for operator inspection."""

from __future__ import annotations

import json
import re
import time
from typing import Optional

from aap_demo.addons.ao import instance, wiring
from aap_demo.addons.ao_pr_testing.session import HERE, MANAGER, NAME, OWNER, Session
from aap_demo.addons.common import kube
from aap_demo.core.errors import AddonError

ROLE = "ao-pr-testing-openshift-mcp-dev-read"
CREDENTIAL = "aap-demo OpenShift MCP Access"
INTEGRATION = "aap-demo OpenShift MCP"


def deployment(session: Session) -> Optional[dict]:
    selector = "app.kubernetes.io/instance=" + session.release
    deployments = json.loads(
        session.run(
            ["kubectl", "get", "deployment", "-n", session.namespace, "-l", selector, "-o", "json"]
        )
    )["items"]
    if not deployments:
        return None
    metadata = deployments[0]["metadata"]
    if (
        len(deployments) != 1
        or metadata.get("annotations", {}).get("meta.helm.sh/release-name") != session.release
        or metadata.get("labels", {}).get("app.kubernetes.io/name") != "redhat-openshift-mcp-server"
    ):
        raise AddonError("Unexpected deployment for the OpenShift MCP release.")
    return dict(deployments[0])


def owned(obj: dict) -> bool:
    return obj["metadata"].get("labels", {}).get(OWNER) == NAME


def install_mcp(session: Session) -> tuple[str, str]:
    ns = session.namespace
    host = session.option(
        "MCP_HOST", "ao-pr-testing-openshift-mcp." + session.routes.aap.partition(".")[2]
    )
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise AddonError("Invalid OpenShift MCP host.")
    current = kube.read_object(session.ctx, "namespace", ns)
    if not current:
        session.run(
            ["kubectl", "create", "-f", "-"],
            data=json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "Namespace",
                    "metadata": {"name": ns, "labels": {OWNER: NAME}},
                }
            ),
        )
    elif not deployment(session) and not owned(current):
        raise AddonError(f"Refusing to adopt unrelated namespace {ns}.")
    pull = "redhat-operators-pull-secret"
    if not kube.read_object(session.ctx, "secret", pull, namespace=ns):
        src = kube.read_object(session.ctx, "secret", pull, namespace=session.ctx.namespace)
        if src:
            session.run(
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
    chart = session.option("CHART", "openshift-helm-charts/redhat-openshift-mcp-server")
    if chart.startswith("openshift-helm-charts/"):
        session.run(
            [
                "helm",
                "repo",
                "add",
                "openshift-helm-charts",
                "https://charts.openshift.io",
                "--force-update",
            ]
        )
    # Require a bearer token. In passthrough mode the Kubernetes API authenticates
    # it and authorizes each tool request against the caller's RBAC.
    session.run(
        [
            "helm",
            "upgrade",
            "--install",
            session.release,
            chart,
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
    selector = "app.kubernetes.io/instance=" + session.release
    dep = deployment(session)
    if not dep:
        raise AddonError("Missing OpenShift MCP deployment.")
    sa = dep["spec"]["template"]["spec"].get("serviceAccountName")
    if not sa or sa == "default":
        raise AddonError("Missing dedicated OpenShift MCP service account.")
    grant_route_access(session, sa)
    for _ in range(30):
        route = session.run(
            [
                "kubectl",
                "get",
                "route",
                "-n",
                ns,
                "-l",
                selector,
                "-o",
                "jsonpath={range .items[*]}{.spec.host}{end}",
            ]
        )
        if route == host:
            break
        time.sleep(2)
    else:
        raise AddonError("Expected OpenShift MCP route missing after Helm install.")
    session.routes.extra_hosts = [route]
    if instance.is_local_host(route):
        instance.pin_route_hosts(session.ctx, session.ctx.namespace, extra_hosts=[route])
    wiring.network_access(session.ctx, session.routes, session.ctx.namespace)
    token = session.run(["kubectl", "create", "token", sa, "-n", ns, "--duration=24h"])
    if not token:
        raise AddonError("Could not create the MCP access token.")
    return route, register(session, route, token)


def register(session: Session, route: str, token: str) -> str:
    """Bind the short-lived bearer credential to AO's MCP discovery requests."""
    credential = session.option("OPENSHIFT_CREDENTIAL_NAME", CREDENTIAL)
    name = session.option("MCP_INTEGRATION_NAME", INTEGRATION)
    current = session.find("/integrations", name)
    existing = session.find("/credentials", credential)
    if current and current.get("description") != MANAGER:
        raise AddonError(f"Refusing to replace unrelated AO integration {name}.")
    # v1 used the shared wiring description for this one dedicated credential.
    legacy = (
        credential == CREDENTIAL
        and current
        and name == INTEGRATION
        and existing
        and existing.get("description") == wiring.DESCRIPTION
    )
    if existing and not legacy and existing.get("description") != MANAGER:
        raise AddonError(f"Refusing to replace unrelated AO credential {credential}.")
    kind = session.find("/credential_types", "HTTP Bearer Token")
    if not kind:
        raise AddonError("AO bearer credential type missing.")
    path = f"/projects/{session.project}/credentials"
    payload = {"name": credential, "description": MANAGER, "inputs": {"token": token}}
    if existing:
        if (
            existing.get("project_id", session.project) != session.project
            or existing.get("credential_type_id", kind["id"]) != kind["id"]
        ):
            raise AddonError("OpenShift MCP credential type or project does not match.")
        credential_id = existing["id"]
        session.ao_request("PATCH", path + "/" + credential_id, payload)
    else:
        credential_id = session.ao_request(
            "POST", path, dict(payload, credential_type_id=kind["id"])
        )["id"]
    config = {
        "integration_type": "mcp_server",
        "base_url": f"https://{route}/mcp",
        "insecure_skip_tls_verify": False,
    }
    if session.routes.ca:
        config["ca_certificate"] = session.routes.ca
    body = {
        "name": name,
        "description": MANAGER,
        "configuration": config,
        "management_credential_id": credential_id,
        "enabled": True,
        "scope": "global",
        "labels": {"addon": NAME, "access": "read-only"},
    }
    if current:
        iid = current["id"]
        session.ao_request("PATCH", "/integrations/" + iid, body)
    else:
        iid = session.ao_request(
            "POST", "/integrations", dict(body, integration_type="mcp_server")
        )["id"]
    session.ao_request("POST", f"/integrations/{iid}/refresh", {})
    wiring.enable_tools(session.ao, iid)
    if not session.ao.list_all(f"/integrations/{iid}/tools?limit=100"):
        raise AddonError(
            "AO could not discover OpenShift MCP tools.", hint="Check the route and retry enable."
        )
    return str(iid)


def remove_mcp(session: Session) -> None:
    ns = kube.read_object(session.ctx, "namespace", session.namespace)
    if ns:
        if owned(ns) or ((session.state / "state.json").is_file() and deployment(session)):
            session.run(
                [
                    "helm",
                    "uninstall",
                    session.release,
                    "-n",
                    session.namespace,
                    "--ignore-not-found",
                ]
            )
        if owned(ns):
            session.run(["kubectl", "delete", "namespace", session.namespace, "--ignore-not-found"])
    for kind in ("clusterrolebinding", "clusterrole"):
        obj = kube.read_object(session.ctx, kind, ROLE)
        if obj and owned(obj):
            session.run(["kubectl", "delete", kind, ROLE, "--ignore-not-found"])
    if session.routes.ao and session.routes.extra_hosts:
        if any(instance.is_local_host(host) for host in session.routes.extra_hosts):
            instance.pin_route_hosts(session.ctx, session.ctx.namespace, extra_hosts=[])
        session.routes.extra_hosts = []
        wiring.network_access(session.ctx, session.routes, session.ctx.namespace)


def grant_route_access(session: Session, sa: str) -> None:
    """Add only the route reads missing from OpenShift view."""
    ns = session.namespace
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
                    "name": ROLE,
                },
                "subjects": [{"kind": "ServiceAccount", "name": sa, "namespace": ns}],
            },
        ),
    ]
    for kind, extra in policies:
        existing = kube.read_object(session.ctx, kind, ROLE)
        if existing and not owned(existing):
            if any(existing.get(field) != value for field, value in extra.items()):
                raise AddonError(f"Refusing to replace unrelated {kind} {ROLE}.")
            continue  # Reuse an identical legacy rule without claiming it.
        session.run(
            ["kubectl", "apply", "-f", "-"],
            data=json.dumps(
                {
                    "apiVersion": "rbac.authorization.k8s.io/v1",
                    "kind": kind,
                    "metadata": {"name": ROLE, "labels": {OWNER: NAME}},
                    **extra,
                }
            ),
        )
