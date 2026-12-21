"""Native, low-resource AAP monitoring addon.

The first release uses standalone Prometheus/Grafana and json-exporter. The exporter
queries the AAP Gateway's controller API with a supplied least-privilege Secret;
Prometheus never talks directly to the controller or Metrics Service.
"""

from __future__ import annotations

import argparse
import base64
import json
import secrets
import time
from pathlib import Path
from typing import Any, Dict, List

from aap_demo.addons import monitoring_credential
from aap_demo.addons.base import AddonKind
from aap_demo.addons.common import gateway, kube
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.cluster import pull_secret
from aap_demo.cluster.ingress_ca import fetch_cluster_ca
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError
from aap_demo.exec import kubectl

NAME = "monitoring"
NAMESPACE = "aap-monitoring"
STATE_PASSWORD = "grafana-admin-password"  # pragma: allowlist secret
GRAFANA_USER = "admin"
OWNERSHIP_TOKEN = "namespace-ownership-token"
NAMESPACE_UID = "namespace-uid"
NAMESPACE_DELETE_POLLS = 100
NAMESPACE_DELETE_INTERVAL = 3
NAMESPACE_DELETE_NOTICE_POLLS = 5
MANAGED_BY = "aap-demo-monitoring"
OWNERSHIP_LABEL = "app.kubernetes.io/managed-by"
OWNERSHIP_TOKEN_LABEL = "aap-demo-monitoring-token"
PROMETHEUS_IMAGE = (
    "quay.io/prometheus/prometheus:v3.16.0@sha256:"
    "9332054523223e2ddc18d8101799d54a4a8d823b030c53216f063a6c117773cd"  # pragma: allowlist secret
)
JSON_EXPORTER_IMAGE = (
    "quay.io/prometheuscommunity/json-exporter:v0.8.0@sha256:"
    "3aad20d41a0b31dfaaf7ab1a091440e92a82a61ef68b76750eac0ad50a983652"  # pragma: allowlist secret
)
GRAFANA_IMAGE = (
    "docker.io/grafana/grafana:13.3.1@sha256:"
    "0615ec4fbd4072004b7d86b46ded63013a74b7d6eb1119273dd89e8fa25c13cf"  # pragma: allowlist secret
)


def _doc(kind: str, name: str, *, labels: Dict[str, str] | None = None, **body: Any) -> dict:
    metadata: Dict[str, Any] = {"name": name, "namespace": NAMESPACE}
    if labels:
        metadata["labels"] = labels
    return {"apiVersion": body.pop("apiVersion", "v1"), "kind": kind, "metadata": metadata, **body}


def _manifest(documents: List[dict]) -> str:
    return "\n---\n".join(json.dumps(document, sort_keys=True) for document in documents)


def _labels(component: str) -> Dict[str, str]:
    return {
        "app.kubernetes.io/managed-by": "aap-demo-monitoring",
        "app.kubernetes.io/name": component,
    }


def _dashboard() -> dict:
    return {
        "id": None,
        "uid": "aap-overview",
        "title": "AAP Platform Overview",
        "schemaVersion": 39,
        "version": 1,
        "refresh": "30s",
        "panels": [
            {
                "id": 1,
                "type": "stat",
                "title": "AAP jobs in history",
                "gridPos": {"h": 5, "w": 8, "x": 0, "y": 0},
                "targets": [{"expr": "aap_jobs_total", "refId": "A"}],
            },
            {
                "id": 2,
                "type": "timeseries",
                "title": "Prometheus scrape health",
                "gridPos": {"h": 8, "w": 16, "x": 8, "y": 0},
                "targets": [{"expr": 'up{job="aap-monitoring-adapter"}', "refId": "A"}],
            },
        ],
        "templating": {"list": []},
        "time": {"from": "now-6h", "to": "now"},
    }


def _documents(
    password: str,
    aap_password: str,
    aap_username: str,
    gateway_url: str,
    aap_namespace: str,
    ownership_token: str,
    gateway_ca: str,
    *,
    gateway_token: str = "",
) -> List[dict]:
    ownership = {OWNERSHIP_LABEL: MANAGED_BY, OWNERSHIP_TOKEN_LABEL: ownership_token}
    prometheus_config = {
        "global": {"scrape_interval": "30s"},
        "scrape_configs": [
            {
                "job_name": "aap-monitoring-adapter",
                "metrics_path": "/probe",
                "params": {
                    "module": ["aap_jobs"],
                    "target": [f"{gateway_url.rstrip('/')}/api/controller/v2/jobs/?page_size=1"],
                },
                "static_configs": [
                    {"targets": ["json-exporter.aap-monitoring.svc.cluster.local:7979"]}
                ],
            },
            {"job_name": "prometheus", "static_configs": [{"targets": ["localhost:9090"]}]},
        ],
    }
    if gateway_token:
        http_client_config: Dict[str, Any] = {
            "authorization": {
                "type": "Bearer",
                "credentials_file": "/etc/aap-monitoring/aap-token",
            }
        }
    else:
        http_client_config = {
            "basic_auth": {
                "username": aap_username,
                "password_file": "/etc/aap-monitoring/aap-password",
            }
        }
    if gateway_ca:
        http_client_config["tls_config"] = {"ca_file": "/etc/aap-monitoring-ca/ca.crt"}
    exporter_config = {
        "modules": {
            "aap_jobs": {
                "http_client_config": http_client_config,
                "metrics": [
                    {
                        "name": "aap_jobs_total",
                        "path": "{ .count }",
                        "help": "Number of jobs returned by the AAP controller API.",
                    }
                ],
            }
        }
    }
    documents = [
        _doc(
            "Namespace",
            NAMESPACE,
            apiVersion="v1",
            metadata={"name": NAMESPACE, "labels": ownership},
        ),
        _doc(
            "Secret",
            "grafana-admin",
            type="Opaque",
            stringData={"admin-user": GRAFANA_USER, "admin-password": password},
        ),
        _doc(
            "Secret",
            "aap-gateway-credentials",
            type="Opaque",
            stringData={"password": aap_password, "token": gateway_token},
        ),
        _doc(
            "ConfigMap",
            "prometheus-config",
            data={"prometheus.yml": json.dumps(prometheus_config, sort_keys=True)},
        ),
        _doc(
            "ConfigMap",
            "json-exporter-config",
            data={"config.yml": json.dumps(exporter_config, sort_keys=True)},
        ),
        _doc(
            "ConfigMap",
            "grafana-dashboard",
            data={"aap-overview.json": json.dumps(_dashboard(), sort_keys=True)},
        ),
        _doc(
            "ConfigMap",
            "grafana-provisioning",
            data={
                "datasources.yaml": (
                    "apiVersion: 1\ndatasources:\n"
                    "- name: Prometheus\n  type: prometheus\n"
                    "  access: proxy\n  url: http://prometheus:9090\n"
                    "  isDefault: true\n"
                ),
                "dashboards.yaml": (
                    "apiVersion: 1\nproviders:\n"
                    "- name: aap-demo\n  type: file\n  updateIntervalSeconds: 30\n"
                    "  options:\n    path: /var/lib/grafana/dashboards\n"
                ),
            },
        ),
        _doc(
            "PersistentVolumeClaim",
            "prometheus-data",
            spec={"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "2Gi"}}},
        ),
        _deployment(
            "prometheus",
            PROMETHEUS_IMAGE,
            ["--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.retention.time=24h"],
        ),
        _deployment(
            "json-exporter",
            JSON_EXPORTER_IMAGE,
            ["--config.file=/etc/json-exporter/config.yml"],
            gateway_ca=bool(gateway_ca),
        ),
        _deployment("grafana", GRAFANA_IMAGE, []),
        _doc(
            "Service",
            "prometheus",
            spec={"selector": _labels("prometheus"), "ports": [{"name": "http", "port": 9090}]},
        ),
        _doc(
            "Service",
            "json-exporter",
            spec={"selector": _labels("json-exporter"), "ports": [{"name": "http", "port": 7979}]},
        ),
        _doc(
            "NetworkPolicy",
            "json-exporter-network",
            apiVersion="networking.k8s.io/v1",
            spec={
                "podSelector": {"matchLabels": _labels("json-exporter")},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [
                    {
                        "from": [{"podSelector": {"matchLabels": _labels("prometheus")}}],
                        "ports": [{"protocol": "TCP", "port": 7979}],
                    }
                ],
                "egress": [
                    {
                        "to": [
                            {
                                "namespaceSelector": {
                                    "matchLabels": {"kubernetes.io/metadata.name": aap_namespace}
                                },
                                "podSelector": {
                                    "matchLabels": {
                                        "app.kubernetes.io/component": "aap-gateway",
                                        "app.kubernetes.io/managed-by": "aap-operator",
                                    }
                                },
                            }
                        ],
                        "ports": [
                            {"protocol": "TCP", "port": 8000},
                            {"protocol": "TCP", "port": 443},
                        ],
                    },
                    {
                        "to": [
                            {
                                "namespaceSelector": {
                                    "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                                },
                                "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                            }
                        ],
                        "ports": [
                            {"protocol": "UDP", "port": 53},
                            {"protocol": "TCP", "port": 53},
                            {"protocol": "UDP", "port": 5353},
                            {"protocol": "TCP", "port": 5353},
                        ],
                    },
                    {
                        "to": [
                            {
                                "namespaceSelector": {
                                    "matchLabels": {"kubernetes.io/metadata.name": "openshift-dns"}
                                },
                                "podSelector": {
                                    "matchLabels": {
                                        "dns.operator.openshift.io/daemonset-dns": "default"
                                    }
                                },
                            }
                        ],
                        "ports": [
                            {"protocol": "UDP", "port": 53},
                            {"protocol": "TCP", "port": 53},
                            {"protocol": "UDP", "port": 5353},
                            {"protocol": "TCP", "port": 5353},
                        ],
                    },
                    {
                        "to": [
                            {
                                "namespaceSelector": {
                                    "matchLabels": {
                                        "kubernetes.io/metadata.name": "openshift-ingress"
                                    }
                                },
                                "podSelector": {
                                    "matchLabels": {
                                        (
                                            "ingresscontroller.operator.openshift.io/"
                                            "deployment-ingresscontroller"
                                        ): "default"
                                    }
                                },
                            }
                        ],
                        "ports": [{"protocol": "TCP", "port": 443}],
                    },
                ],
            },
        ),
        _doc(
            "Service",
            "grafana",
            spec={"selector": _labels("grafana"), "ports": [{"name": "http", "port": 3000}]},
        ),
        _doc(
            "Route",
            "grafana",
            apiVersion="route.openshift.io/v1",
            spec={
                "to": {"kind": "Service", "name": "grafana"},
                "port": {"targetPort": "http"},
                "tls": {"termination": "edge"},
            },
        ),
    ]
    if gateway_ca:
        documents.insert(
            3,
            _doc("Secret", "aap-gateway-ca", type="Opaque", stringData={"ca.crt": gateway_ca}),
        )
    return documents


def _deployment(name: str, image: str, command: List[str], *, gateway_ca: bool = False) -> dict:
    volumes: List[Dict[str, Any]] = []
    mounts: List[Dict[str, Any]] = []
    if name == "prometheus":
        volumes = [
            {"name": "config", "configMap": {"name": "prometheus-config"}},
            {"name": "data", "persistentVolumeClaim": {"claimName": "prometheus-data"}},
        ]
        mounts = [
            {"name": "config", "mountPath": "/etc/prometheus"},
            {"name": "data", "mountPath": "/prometheus"},
        ]
    elif name == "json-exporter":
        volumes = [
            {"name": "config", "configMap": {"name": "json-exporter-config"}},
            {
                "name": "password",
                "secret": {
                    "secretName": "aap-gateway-credentials",  # pragma: allowlist secret
                    "items": [
                        {"key": "password", "path": "aap-password"},
                        {"key": "token", "path": "aap-token"},
                    ],
                },
            },
        ]
        mounts = [
            {"name": "config", "mountPath": "/etc/json-exporter"},
            {"name": "password", "mountPath": "/etc/aap-monitoring", "readOnly": True},
        ]
        if gateway_ca:
            volumes.append(
                {
                    "name": "ca",
                    "secret": {
                        "secretName": "aap-gateway-ca",  # pragma: allowlist secret
                        "items": [{"key": "ca.crt", "path": "ca.crt"}],
                    },
                }
            )
            mounts.append(
                {
                    "name": "ca",
                    "mountPath": "/etc/aap-monitoring-ca/ca.crt",
                    "subPath": "ca.crt",
                    "readOnly": True,
                }
            )
    else:
        volumes = [
            {"name": "dashboard", "configMap": {"name": "grafana-dashboard"}},
            {"name": "provisioning", "configMap": {"name": "grafana-provisioning"}},
            {  # pragma: allowlist secret
                "name": "credentials",
                "secret": {"secretName": "grafana-admin"},  # pragma: allowlist secret
            },
        ]
        mounts = [
            {
                "name": "dashboard",
                "mountPath": "/var/lib/grafana/dashboards/aap-overview.json",
                "subPath": "aap-overview.json",
            },
            {
                "name": "provisioning",
                "mountPath": "/etc/grafana/provisioning/datasources/datasources.yaml",
                "subPath": "datasources.yaml",
            },
            {
                "name": "provisioning",
                "mountPath": "/etc/grafana/provisioning/dashboards/dashboards.yaml",
                "subPath": "dashboards.yaml",
            },
        ]
    env = []
    if name == "grafana":
        env = [
            {
                "name": "GF_SECURITY_ADMIN_USER",
                "valueFrom": {"secretKeyRef": {"name": "grafana-admin", "key": "admin-user"}},
            },
            {
                "name": "GF_SECURITY_ADMIN_PASSWORD",
                "valueFrom": {"secretKeyRef": {"name": "grafana-admin", "key": "admin-password"}},
            },
        ]
    container = {
        "name": name,
        "image": image,
        "args": command,
        "ports": [
            {
                "name": "http",
                "containerPort": {"prometheus": 9090, "json-exporter": 7979, "grafana": 3000}[name],
            }
        ],
        "resources": {
            "requests": {"cpu": "50m", "memory": "128Mi"},
            "limits": {"cpu": "500m", "memory": "512Mi"},
        },
        "volumeMounts": mounts,
        "env": env,
    }
    return _doc(
        "Deployment",
        name,
        apiVersion="apps/v1",
        labels=_labels(name),
        spec={
            "replicas": 1,
            "selector": {"matchLabels": _labels(name)},
            **({"strategy": {"type": "Recreate"}} if name == "prometheus" else {}),
            "template": {
                "metadata": {"labels": _labels(name)},
                "spec": {
                    "automountServiceAccountToken": False,
                    "containers": [container],
                    "volumes": volumes,
                },
            },
        },
    )


def _wait_for_readiness(ctx: AppContext) -> None:
    for name in ("prometheus", "json-exporter", "grafana"):
        result = kubectl.run(
            ctx.runner,
            "rollout",
            "status",
            f"deployment/{name}",
            "--timeout=180s",
            "-n",
            NAMESPACE,
        )
        if result.ok:
            deployment = kube.read_object(ctx, "deployment", name, namespace=NAMESPACE)
            if deployment and _deployment_is_currently_ready(deployment):
                continue
        diagnostics = kubectl.run(ctx.runner, "get", "pods", "-n", NAMESPACE, "-o", "wide")
        detail = diagnostics.stdout or diagnostics.stderr or ""
        raise AddonError(
            f"monitoring deployment {name!r} did not become ready",
            hint=detail.strip() or (result.stderr or result.stdout or "").strip() or None,
        )


def _deployment_is_currently_ready(deployment: Dict[str, Any]) -> bool:
    metadata = deployment.get("metadata", {})
    spec = deployment.get("spec", {})
    status = deployment.get("status", {})
    generation = metadata.get("generation")
    observed = status.get("observedGeneration")
    replicas = int(spec.get("replicas", 1) or 1)
    return (
        generation is not None
        and observed == generation
        and int(status.get("replicas", 0) or 0) == replicas
        and int(status.get("updatedReplicas", 0) or 0) == replicas
        and int(status.get("readyReplicas", 0) or 0) == replicas
        and int(status.get("availableReplicas", 0) or 0) == replicas
    )


def _route_host(route: Dict[str, Any] | None) -> str:
    if not route:
        return ""
    ingress = route.get("status", {}).get("ingress") or []
    for entry in ingress:
        admitted = any(
            condition.get("type") == "Admitted" and condition.get("status") == "True"
            for condition in entry.get("conditions", [])
        )
        if admitted and entry.get("host"):
            return str(entry["host"])
    return ""


def _wait_for_namespace_gone(ctx: AppContext, uid: str) -> None:
    """Block until the deleted namespace is gone.

    The ownership token is the only proof the namespace is ours. It must outlive a
    ``Terminating`` namespace, so a timeout keeps the local state and a retry still works.
    """
    _progress(ctx, f"Removing the {NAMESPACE} namespace; this can take a few minutes...")
    for poll in range(NAMESPACE_DELETE_POLLS):
        current = kube.read_object(ctx, "namespace", NAMESPACE)
        if current is None or (uid and current.get("metadata", {}).get("uid") != uid):
            return
        if poll and poll % NAMESPACE_DELETE_NOTICE_POLLS == 0:
            elapsed = poll * NAMESPACE_DELETE_INTERVAL
            _progress(ctx, f"Still waiting for {NAMESPACE} to terminate ({elapsed}s)...")
        time.sleep(NAMESPACE_DELETE_INTERVAL)
    raise AddonError(
        f"the {NAMESPACE!r} namespace is still terminating",
        hint=(
            "Local state was kept so 'aap-demo disable monitoring' can be retried. "
            f"Check 'kubectl get all -n {NAMESPACE}' for pods stuck terminating."
        ),
    )


def _wait_for_route(ctx: AppContext) -> str:
    for _ in range(60):
        route = kube.read_object(ctx, "route", "grafana", namespace=NAMESPACE)
        host = _route_host(route)
        if host:
            return host
        time.sleep(3)
    raise AddonError("the Grafana route was not admitted")


def _gateway_ca(ctx: AppContext) -> str:
    secret_name = str(ctx.env.get("AAP_MONITORING_GATEWAY_CA_SECRET") or "router-ca")
    secret = kube.read_object(ctx, "secret", secret_name, namespace="openshift-ingress-operator")
    if secret is None:
        return fetch_cluster_ca(ctx) or ""
    data = secret.get("data", {})
    for key in ("tls.crt", "ca.crt"):
        encoded = data.get(key)
        if encoded:
            try:
                return base64.b64decode(encoded).decode("utf-8")
            except (ValueError, UnicodeDecodeError) as exc:
                raise AddonError("the OpenShift ingress CA Secret is invalid") from exc
    raise AddonError(
        f"the OpenShift ingress CA Secret {secret_name!r} has no tls.crt or ca.crt data"
    )


def _namespace_uid_path(state_dir: Path) -> Path:
    return state_dir / NAMESPACE_UID


def _persist_namespace_uid(namespace: Dict[str, Any], uid_path: Path) -> str:
    uid = str(namespace.get("metadata", {}).get("uid") or "")
    if not uid:
        raise AddonError("monitoring namespace has no stable UID")
    uid_path.parent.mkdir(parents=True, exist_ok=True)
    uid_path.write_text(uid + "\n", encoding="utf-8")
    uid_path.chmod(0o600)
    return uid


class MonitoringAddon:
    name = NAME
    kind: AddonKind = "native"
    public = True
    needs_cluster = True

    def enable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        actions = list(getattr(args, "addon_args", None) or [])
        if actions and actions[0] == "populate":
            raise AddonError(
                "monitoring populate is not available until the Gateway data contract is validated"
            )
        if actions:
            raise AddonError(f"unsupported monitoring action: {actions[0]}")
        ctx.console.addon_step("Check monitoring namespace ownership")
        state_dir = ctx.paths.addon_dir(NAME)
        namespace = kube.read_object(ctx, "namespace", NAMESPACE)
        ownership_token_path = state_dir / OWNERSHIP_TOKEN
        namespace_uid_path = _namespace_uid_path(state_dir)
        if namespace is not None:
            _verify_namespace_ownership(
                namespace, ownership_token_path, namespace_uid_path, recover_uid=True
            )
            ownership_token = ownership_token_path.read_text(encoding="utf-8").strip()
        else:
            ownership_token = secrets.token_hex(16)
            state_dir.mkdir(parents=True, exist_ok=True)
            ownership_token_path.write_text(ownership_token + "\n", encoding="utf-8")
            ownership_token_path.chmod(0o600)
        state_dir.mkdir(parents=True, exist_ok=True)
        password_path = state_dir / STATE_PASSWORD
        password = (
            password_path.read_text(encoding="utf-8").strip()
            if password_path.exists()
            else secrets.token_urlsafe(24)
        )
        if not password_path.exists():
            password_path.write_text(password + "\n", encoding="utf-8")
            password_path.chmod(0o600)
        ctx.console.addon_step("Prepare monitoring credentials")
        aap_password, aap_username, gateway_url, gateway_token = _gateway_credential(ctx)
        gateway_ca = _gateway_ca(ctx)
        documents = _documents(
            password,
            aap_password,
            aap_username,
            gateway_url,
            ctx.namespace,
            ownership_token,
            gateway_ca,
            gateway_token=gateway_token,
        )
        if namespace is None:
            created = kubectl.run(
                ctx.runner, "create", "-f", "-", "-o", "json", input=_manifest([documents[0]])
            )
            if created.ok:
                try:
                    created_namespace = json.loads(created.stdout or "{}")
                except json.JSONDecodeError:
                    created_namespace = {}
                if not isinstance(created_namespace, dict) or not created_namespace.get(
                    "metadata", {}
                ).get("uid"):
                    created_namespace = kube.read_object(ctx, "namespace", NAMESPACE) or {}
                _persist_namespace_uid(created_namespace, namespace_uid_path)
                namespace = created_namespace
            else:
                existing = kube.read_object(ctx, "namespace", NAMESPACE)
                if existing is None:
                    raise AddonError(
                        "could not create the monitoring namespace",
                        hint=(created.stderr or created.stdout or "").strip() or None,
                    )
                _verify_namespace_ownership(
                    existing, ownership_token_path, namespace_uid_path, recover_uid=True
                )
                namespace = existing
        ctx.console.addon_step("Apply monitoring resources")
        pull_secret.ensure(ctx, NAMESPACE)
        kube.apply_or_raise(
            ctx,
            _manifest(documents if namespace is None else documents[1:]),
            message="could not install monitoring addon",
        )
        for name in ("prometheus", "json-exporter"):
            result = kubectl.run(
                ctx.runner, "rollout", "restart", f"deployment/{name}", "-n", NAMESPACE
            )
            if not result.ok:
                raise AddonError(
                    f"could not restart monitoring deployment {name!r}",
                    hint=(result.stderr or result.stdout or "").strip() or None,
                )
        ctx.console.addon_step("Wait for monitoring services")
        _wait_for_readiness(ctx)
        ctx.console.addon_step("Wait for the Grafana route")
        route = _wait_for_route(ctx)
        names = enabled_names(ctx)
        if NAME not in names:
            names.append(NAME)
        set_enabled_names(ctx, names, save=True)
        _say(
            ctx,
            "Monitoring enabled",
            namespace=NAMESPACE,
            grafana_route=f"https://{route}",
            grafana_user=GRAFANA_USER,
            **_password_fields(ctx, password),
        )
        return 0

    def disable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        del args
        namespace = kube.read_object(ctx, "namespace", NAMESPACE)
        if namespace is None:
            _remove_reader(ctx)
            _remove_state(ctx)
            set_enabled_names(ctx, [name for name in enabled_names(ctx) if name != NAME], save=True)
            _say(ctx, "Monitoring disabled", namespace=NAMESPACE)
            return 0
        state_dir = ctx.paths.addon_dir(NAME)
        _verify_namespace_ownership(
            namespace, state_dir / OWNERSHIP_TOKEN, state_dir / NAMESPACE_UID
        )
        uid = namespace.get("metadata", {}).get("uid")
        result = ctx.runner.run(
            ["kubectl", "delete", "--raw", f"/api/v1/namespaces/{NAMESPACE}", "-f", "-"],
            input=json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "DeleteOptions",
                    "preconditions": {"uid": uid},
                }
            ),
        )
        if not result.ok:
            raise AddonError(
                "could not remove monitoring addon",
                hint=(result.stderr or result.stdout or "").strip(),
            )
        _wait_for_namespace_gone(ctx, str(uid or ""))
        _remove_reader(ctx)
        set_enabled_names(ctx, [name for name in enabled_names(ctx) if name != NAME], save=True)
        _remove_state(ctx)
        _say(ctx, "Monitoring disabled", namespace=NAMESPACE)
        return 0

    def status(self, ctx: AppContext, args: argparse.Namespace) -> int:
        del args
        namespace = kube.read_object(ctx, "namespace", NAMESPACE)
        deployment_states = {}
        if namespace:
            for name in ("prometheus", "json-exporter", "grafana"):
                deployment = kube.read_object(ctx, "deployment", name, namespace=NAMESPACE)
                deployment_states[name] = bool(
                    deployment and _deployment_is_currently_ready(deployment)
                )
        route = _route_host(kube.read_object(ctx, "route", "grafana", namespace=NAMESPACE))
        ready = bool(namespace) and all(deployment_states.values()) and bool(route)
        credentials = grafana_credentials(ctx)
        _say(
            ctx,
            "Monitoring status",
            namespace=NAMESPACE,
            readiness="ready" if ready else "not-ready",
            grafana_route=f"https://{route}" if route else None,
            grafana_user=credentials[0] if credentials else None,
            **_password_fields(ctx, credentials[1] if credentials else None),
        )
        return 0 if ready else 1


SHOW_PASSWORD_ENV = "AAP_MONITORING_SHOW_PASSWORD"  # pragma: allowlist secret


def show_password(ctx: AppContext) -> bool:
    """Printing the Grafana password is opt-in so it stays out of logs and shell history."""
    return str(ctx.env.get(SHOW_PASSWORD_ENV) or "").lower() in ("1", "true", "yes")


def _password_fields(ctx: AppContext, password: str | None) -> dict[str, str | None]:
    fields: dict[str, str | None] = {
        "credential_file": str(ctx.paths.addon_dir(NAME) / STATE_PASSWORD)
    }
    if show_password(ctx) and password:
        fields["grafana_password"] = password
    return fields


def grafana_credentials(ctx: AppContext) -> tuple[str, str] | None:
    """The local Grafana login saved by ``enable``, or None when it was never enabled."""
    path = ctx.paths.addon_dir(NAME) / STATE_PASSWORD
    try:
        password = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return (GRAFANA_USER, password) if password else None


def _progress(ctx: AppContext, message: str) -> None:
    """A progress line so a slow step is not mistaken for a hang; not for json or yaml output."""
    if ctx.output not in ("json", "yaml"):
        ctx.console.info(message)


def _say(ctx: AppContext, message: str, **fields: object) -> None:
    if ctx.output in ("json", "yaml"):
        from aap_demo.core.output import render

        render(ctx.console, {"message": message, **fields}, output=ctx.output)
    else:
        ctx.console.out(message)
        for key, value in fields.items():
            if value:
                ctx.console.out(f"{key}: {value}")


def _verify_namespace_ownership(
    namespace: Dict[str, Any], token_path: Path, uid_path: Path, *, recover_uid: bool = False
) -> None:
    metadata = namespace.get("metadata", {})
    labels = metadata.get("labels", {})
    if labels.get(OWNERSHIP_LABEL) != MANAGED_BY:
        raise AddonError(
            f"refusing to use unowned namespace {NAMESPACE!r}",
            hint="The namespace is not labeled as managed by the monitoring addon.",
        )
    if (
        not token_path.exists()
        or labels.get(OWNERSHIP_TOKEN_LABEL) != token_path.read_text(encoding="utf-8").strip()
    ):
        raise AddonError(
            f"refusing to use unowned namespace {NAMESPACE!r}",
            hint="The monitoring ownership token does not match.",
        )
    actual_uid = str(metadata.get("uid") or "")
    if recover_uid and not uid_path.exists() and actual_uid:
        _persist_namespace_uid(namespace, uid_path)
        return
    if not uid_path.exists() or actual_uid != uid_path.read_text(encoding="utf-8").strip():
        raise AddonError(
            f"refusing to use unowned namespace {NAMESPACE!r}",
            hint="The monitoring namespace UID does not match.",
        )


def _remove_reader(ctx: AppContext) -> None:
    """Best-effort removal of the auto-provisioned reader; never blocks disable."""
    try:
        monitoring_credential.remove_reader(ctx, ctx.namespace)
    except AddonError:
        pass


def _remove_state(ctx: AppContext) -> None:
    state_dir = ctx.paths.addon_dir(NAME)
    if state_dir.exists():
        for child in state_dir.iterdir():
            if child.is_file():
                child.unlink()
        state_dir.rmdir()


def _gateway_credential(ctx: AppContext) -> tuple[str, str, str, str]:
    """A read-only HTTPS Gateway credential: supplied by the user or provisioned for aap-demo."""
    secret_name = str(ctx.env.get("AAP_MONITORING_CREDENTIAL_SECRET") or "")
    gateway_url = str(ctx.env.get("AAP_MONITORING_GATEWAY_URL") or "")
    if not secret_name:
        gateway_url = gateway_url or gateway.gateway_url(ctx, namespace=ctx.namespace)
        if not gateway_url.startswith("https://"):
            raise AddonError("monitoring needs an HTTPS Gateway URL")
        token = monitoring_credential.ensure_reader(ctx, ctx.namespace, gateway_url)
        return "", "", gateway_url, token
    gateway_url = gateway_url or gateway.gateway_url(ctx, namespace=ctx.namespace)
    if not gateway_url.startswith("https://"):
        raise AddonError(
            "monitoring needs a read-only HTTPS Gateway credential",
            hint="AAP_MONITORING_GATEWAY_URL must be an HTTPS Gateway URL.",
        )
    key = str(ctx.env.get("AAP_MONITORING_CREDENTIAL_KEY") or "password")
    username_key = str(ctx.env.get("AAP_MONITORING_CREDENTIAL_USERNAME_KEY") or "username")
    secret = kube.read_object(ctx, "secret", secret_name, namespace=ctx.namespace)
    if secret is None:
        raise AddonError(f"monitoring credential Secret {secret_name!r} was not found")
    try:
        data = secret["data"]
        password = base64.b64decode(data[key]).decode("utf-8")
        username = base64.b64decode(data[username_key]).decode("utf-8")
        return password, username, gateway_url, ""
    except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
        raise AddonError(
            f"monitoring credential Secret has no usable {key!r} and {username_key!r} data"
        ) from exc
