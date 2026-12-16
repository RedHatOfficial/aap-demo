"""Reach the local Keycloak issuer from Gateway and AO on CRC."""

from __future__ import annotations

import json
import ssl
from copy import deepcopy
from urllib.parse import urlsplit

from aap_demo.addons.common import kube
from aap_demo.cluster import coredns, ingress_ca, preflight
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError
from aap_demo.core.waiting import wait_for

OWNER = "aap-demo.io/keycloak-issuer"
OWNER_AO = OWNER + "-ao"
KUBECTL_TIMEOUT = 30
VOLUME = "aap-demo-keycloak-ca"
DIRECTORY = "/var/run/aap-demo-keycloak"
BUNDLE = DIRECTORY + "/ca.crt"
TRUST_ENV = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
AO = "automation-orchestrator"

# Use the AO image's system and Python roots. The volume belongs to the pod
# and is read-only to the backend.
_BUILD = """
import os, ssl, certifi
from pathlib import Path
roots = {certifi.where(), ssl.get_default_verify_paths().cafile}
with open('/var/run/aap-demo-keycloak/ca.crt', 'w') as bundle:
    for path in sorted(filter(None, roots)):
        print(Path(path).read_text(), file=bundle)
    print(os.environ['INGRESS_CA'], file=bundle)
"""
_PROBE = """
import json, sys, urllib.request
issuer = sys.argv[1]
try:
    with urllib.request.urlopen(issuer + '/.well-known/openid-configuration', timeout=5) as r:
        if json.load(r)['issuer'] != issuer:
            sys.exit('Unexpected OIDC issuer')
except (OSError, ValueError, KeyError) as exc:
    sys.exit(str(exc))
"""


def local(ctx: AppContext, host: str) -> bool:
    if host not in ("keycloak.apps.127.0.0.1.nip.io", "keycloak.apps.crc.testing"):
        return False
    result = ctx.runner.run(
        ["kubectl", "config", "view", "--minify", "-o", preflight.SERVER_JSONPATH],
        timeout=KUBECTL_TIMEOUT,
    )
    if not result.ok or not result.stdout.strip():
        raise AddonError("Cannot determine the Kubernetes API host for Keycloak.")
    return urlsplit(result.stdout.strip()).hostname in preflight.LOCAL_API_HOSTS


def router_ca(ctx: AppContext) -> str:
    ca = ingress_ca.fetch_cluster_ca(ctx)
    if not ca:
        raise AddonError("Cannot read the CRC ingress CA.", hint="Set KEYCLOAK_CA_FILE and retry.")
    return ca


def _init(image: str, ca: str) -> dict:
    # Never put a private key or unrelated file content into the pod template.
    certs = "".join(
        ssl.DER_cert_to_PEM_cert(ssl.PEM_cert_to_DER_cert(pem))
        for pem in ingress_ca.pem_certificates(ca)
    )
    if not certs:
        raise AddonError("No certificates in the Keycloak CA bundle.")
    return {
        "name": VOLUME,
        "image": image,
        "command": ["python", "-c", _BUILD],
        "env": [{"name": "INGRESS_CA", "value": certs}],
        "volumeMounts": [{"name": VOLUME, "mountPath": DIRECTORY}],
        "securityContext": {
            "runAsNonRoot": True,
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
            "seccompProfile": {"type": "RuntimeDefault"},
        },
    }


def dns(ctx: AppContext, host: str, *, remove: bool = False) -> None:
    """Insert one marked rule and let CoreDNS reload it without a DNS outage."""
    name, ns = coredns.DNS_CONFIGMAP, coredns.DNS_NAMESPACE
    doc = kube.read_object(ctx, "configmap", name, namespace=ns)
    old = (doc or {}).get("data", {}).get("Corefile", "")
    rule = (
        f"    rewrite stop name exact {host} "
        f"{coredns.ROUTER_TARGET}.openshift-ingress.svc.cluster.local # aap-demo-keycloak\n"
    )
    if remove:
        if rule not in old:
            return
        new = old.replace(rule, "")
    else:
        if rule in old or coredns.rewrite_covers(old, host.split(".", 1)[1]):
            return
        anchor = "    kubernetes cluster.local"
        if old.count(anchor) != 1 or host in old or "reload" not in old:
            raise AddonError(
                f"Cannot safely add the CRC DNS rule for {host}.",
                hint="Check the openshift-dns Corefile and route resolution.",
            )
        new = old.replace(anchor, rule + anchor, 1)
    patch = [
        {"op": "test", "path": "/data/Corefile", "value": old},
        {"op": "replace", "path": "/data/Corefile", "value": new},
    ]
    kube.run_or_raise(
        ctx,
        ["kubectl", "patch", "configmap", name, "-n", ns, "--type=json", "-p", json.dumps(patch)],
        message="Could not update the Keycloak DNS rule",
    )


def _remove(doc: dict, container: dict, host: str, *, strict: bool = True) -> None:
    annotations = doc["metadata"].get("annotations", {})
    if OWNER not in annotations:
        return
    # Disable must still remove our trust mount if the route changed after installation.
    if strict and annotations[OWNER] != host:
        raise AddonError("Deployment already configured for another Keycloak route.")
    del annotations[OWNER]
    pod = doc["spec"]["template"]["spec"]
    for parent, field in ((pod, "volumes"), (pod, "initContainers"), (container, "volumeMounts")):
        if field in parent:
            parent[field] = [x for x in parent[field] if x["name"] != VOLUME]
    if "env" in container:
        container["env"] = [
            x for x in container["env"] if not (x["name"] in TRUST_ENV and x.get("value") == BUNDLE)
        ]


def _install(doc: dict, container: dict, host: str, ca: str) -> None:
    pod = doc["spec"]["template"]["spec"]
    mounts = container.setdefault("volumeMounts", [])
    env = container.setdefault("env", [])
    volumes = pod.setdefault("volumes", [])
    init = pod.setdefault("initContainers", [])
    if (
        any(x["name"] == VOLUME for x in volumes + init + mounts)
        or any(x["mountPath"] == DIRECTORY for x in mounts)
        or any(x["name"] in TRUST_ENV for x in env)
    ):
        raise AddonError("Existing trust configuration conflicts with the Keycloak CA mount.")
    doc["metadata"].setdefault("annotations", {})[OWNER] = host
    volumes.append({"name": VOLUME, "emptyDir": {}})
    init.append(_init(container["image"], ca))
    mounts.append({"name": VOLUME, "mountPath": DIRECTORY, "readOnly": True})
    env.extend({"name": name, "value": BUNDLE} for name in TRUST_ENV)


def ao_trust(ctx: AppContext, host: str, ca: str, *, remove: bool = False) -> None:
    name = AO + "-backend"
    doc = kube.read_object(ctx, "deployment", name, namespace=AO)
    if remove and (not doc or OWNER not in doc["metadata"].get("annotations", {})):
        return
    if not doc:
        raise AddonError(f"Missing {AO}/{name} deployment.")
    before = deepcopy(doc)
    pod = doc["spec"]["template"]["spec"]
    container = next((c for c in pod["containers"] if c["name"] == "backend"), None)
    if not container:
        raise AddonError("No backend container in AO deployment.")
    old = next((c for c in pod.get("initContainers", []) if c["name"] == VOLUME), None)
    _remove(doc, container, host, strict=not remove)
    if not remove:
        _install(doc, container, host, ca)
        # Kubernetes defaults fields such as resources and imagePullPolicy.
        # Keep the existing object when the managed fields already match.
        desired = pod["initContainers"][-1]
        if old and all(old.get(k) == v for k, v in desired.items()):
            pod["initContainers"][-1] = old
    if doc != before:
        # replace checks resourceVersion. Never send environment data via argv.
        saved = ctx.runner.run(
            ["kubectl", "replace", "-f", "-"], input=json.dumps(doc), timeout=KUBECTL_TIMEOUT
        )
        if not saved.ok:
            raise AddonError(
                "Could not update AO trust for Keycloak.", hint="Check access and retry."
            )
    kube.run_or_raise(
        ctx,
        ["kubectl", "rollout", "status", "deployment/" + name, "-n", AO, "--timeout=5m"],
        message="AO Keycloak trust rollout failed",
    )


def verify(ctx: AppContext, issuer: str, *, ao: bool) -> None:
    ns, deployment, app = (
        (AO, AO + "-backend", "backend") if ao else (ctx.namespace, "aap-gateway", "api")
    )
    argv = [
        "kubectl",
        "exec",
        "-n",
        ns,
        "deployment/" + deployment,
        "-c",
        app,
        "--",
        "python",
        "-c",
        _PROBE,
        issuer,
    ]

    # The ConfigMap change must propagate to the DNS pods and reload.
    def ready(_attempt: int) -> bool:
        return bool(ctx.runner.run(argv, timeout=15).ok)

    if not wait_for(ready, timeout=150, interval=5).ok:
        raise AddonError(
            f"Cannot verify Keycloak discovery from {ns}/{deployment}.",
            hint="Check route DNS, CA trust and permission to exec in the pod.",
        )
