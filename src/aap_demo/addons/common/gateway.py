"""Live gateway URL. Not the hub route string from ``aap.route_host_for``."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional, Tuple, cast

from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError


def _as_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return cast(Dict[str, Any], value)
    return {}


def aap_namespace(ctx: AppContext) -> str:
    return str(ctx.config.get("core.namespace") or "aap-operator")


def gateway_url(ctx: AppContext, *, namespace: str = "", platform_name: str = "") -> str:
    host, _ = gateway_route(ctx, namespace=namespace, platform_name=platform_name)
    return f"https://{host}"


def gateway_route(
    ctx: AppContext, *, namespace: str = "", platform_name: str = ""
) -> Tuple[str, str]:
    """Return the verified gateway host and its target Service ClusterIP, if assigned."""
    namespace = namespace or aap_namespace(ctx)
    pods, platform = _operator_gateway_pods(ctx, namespace, platform_name)
    if not pods:
        raise AddonError(
            "gateway deployment not found",
            hint=f"kubectl get deploy -n {namespace}",
        )
    route = _route_for_pods(ctx, namespace, pods, platform)
    if route is None:
        raise AddonError(
            "gateway route not found",
            hint=f"kubectl get route -n {namespace}",
        )
    return route


def _operator_gateway_pods(
    ctx: AppContext, namespace: str, platform_name: str
) -> Tuple[dict, Optional[dict]]:
    """Return ready pod UIDs and the platform requiring Route and Service checks.

    More than one matching deployment fails closed. A second object that
    only claims the platform UID must not become an alternate gateway.
    """
    platforms = dict(_named(ctx, "aap", namespace))
    if platform_name:
        platforms = {name: item for name, item in platforms.items() if name == platform_name}
    deploy_items = dict(_named(ctx, "deploy", namespace))
    candidates = {
        name: item
        for name, item in deploy_items.items()
        if _match_labels(item).get("app.kubernetes.io/component") == "aap-gateway"
        and _match_labels(item).get("app.kubernetes.io/managed-by") == "aap-operator"
    }
    deployments = {
        name: item
        for name, item in candidates.items()
        if _linked(item, platforms, "AnsibleAutomationPlatform")
    }
    platform = None
    # On CRC the operator can own the Route and Service but omit the Deployment
    # owner. Never substitute this path for an explicit, conflicting owner.
    if not deployments and len(platforms) == 1 and len(candidates) == 1:
        name, candidate = next(iter(candidates.items()))
        meta = _as_dict(candidate.get("metadata"))
        instance, platform = next(iter(platforms.items()))
        if (
            meta.get("ownerReferences") not in (None, [])
            or meta.get("deletionTimestamp")
            or _as_dict(platform.get("metadata")).get("deletionTimestamp")
            or name != f"{instance}-gateway"
            or _match_labels(candidate).get("app.kubernetes.io/name") != instance
        ):
            return {}, None
        deployments = candidates
    if len(deployments) != 1:
        return {}, None
    deploy_name, deploy = next(iter(deployments.items()))
    expected = _match_labels(deploy)
    replica_sets = dict(_named(ctx, "rs", namespace))
    owned_sets = {
        name
        for name, item in replica_sets.items()
        if name.startswith(f"{deploy_name}-")
        and _linked(item, deploy_items, "Deployment")
        and str(_owner_ref(item, "Deployment").get("name") or "") == deploy_name
    }
    pods = {}
    for name, item in _named(ctx, "pods", namespace):
        meta = _as_dict(item.get("metadata"))
        uid = str(meta.get("uid") or "")
        replica_set = str(_owner_ref(item, "ReplicaSet").get("name") or "")
        labels = _as_dict(meta.get("labels"))
        if not uid or not name.startswith(f"{replica_set}-"):
            continue
        if replica_set not in owned_sets or not _linked(item, replica_sets, "ReplicaSet"):
            continue
        if any(labels.get(key) != value for key, value in expected.items()):
            continue
        if _ready(item):
            pods[name] = uid
    return pods, platform


def _platform_owns(item: dict, platform: dict) -> bool:
    meta = _as_dict(item.get("metadata"))
    refs = meta.get("ownerReferences")
    name = _as_dict(platform.get("metadata")).get("name")
    return (
        not meta.get("deletionTimestamp")
        and isinstance(refs, list)
        and len(refs) == 1
        and _linked(item, {name: platform}, "AnsibleAutomationPlatform")
    )


def _route_for_pods(
    ctx: AppContext, namespace: str, pods: dict, platform: Optional[dict]
) -> Optional[Tuple[str, str]]:
    services = {}
    for name, item in _named(ctx, "svc", namespace):
        selector = _service_selector(item)
        if selector.get("app.kubernetes.io/component") != "aap-gateway":
            continue
        if selector.get("app.kubernetes.io/managed-by") != "aap-operator":
            continue
        endpoints = _endpoint_pods(ctx, namespace, name)
        if not endpoints or not set(endpoints) <= set(pods):
            continue
        if any(endpoints[pod] != pods[pod] for pod in endpoints):
            continue
        services[name] = item
    # The operator creates more than one service for the gateway (aap and aap-api).
    # All of them reach only the ready gateway pods, so the single route decides.
    if not services:
        return None
    routes = _items(ctx, "route", namespace)
    matches = []
    for item in routes:
        spec = _as_dict(item.get("spec"))
        target = _as_dict(spec.get("to"))
        service = services.get(str(target.get("name") or ""))
        if service is None:
            continue
        host = str(spec.get("host") or "").strip()
        if host:
            matches.append((host, item, service))
    if len(matches) != 1:
        return None
    host, route, service = matches[0]
    if platform is not None:
        spec = _as_dict(route.get("spec"))
        url = _as_dict(platform.get("status")).get("URL")
        if (
            not _platform_owns(service, platform)
            or not _platform_owns(route, platform)
            or _as_dict(spec.get("to")).get("kind") != "Service"
            or spec.get("alternateBackends")
            or spec.get("path")
            or url not in (f"https://{host}", f"https://{host}/")
            or sum(_as_dict(r.get("spec")).get("host") == host for r in routes) != 1
        ):
            return None
    return host, str(_as_dict(service.get("spec")).get("clusterIP") or "")


def _endpoint_pods(ctx: AppContext, namespace: str, service: str) -> dict:
    """Pod name to UID. An address without a Pod UID rejects the whole set."""
    result = ctx.runner.run(["kubectl", "get", "endpoints", service, "-n", namespace, "-o", "json"])
    if not result.ok:
        raise AddonError(
            "could not read gateway endpoints",
            hint=(result.stderr or result.stdout or "").strip() or None,
        )
    if not (result.stdout or "").strip():
        return {}
    try:
        document = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {}
    names: dict = {}
    for subset in document.get("subsets") or []:
        if not isinstance(subset, dict):
            continue
        for address in subset.get("addresses") or []:
            if not isinstance(address, dict):
                continue
            target = _as_dict(address.get("targetRef"))
            name = str(target.get("name") or "")
            uid = str(target.get("uid") or "")
            if target.get("kind") != "Pod" or not name or not uid or names.get(name, uid) != uid:
                return {}
            names[name] = uid
    return names


def _named(ctx: AppContext, kind: str, namespace: str):
    for item in _items(ctx, kind, namespace):
        meta = _as_dict(item.get("metadata"))
        name = str(meta.get("name") or "")
        if name:
            yield name, item


def _owner_ref(item: dict, kind: str) -> dict:
    meta = _as_dict(item.get("metadata"))
    refs = meta.get("ownerReferences")
    if not isinstance(refs, list):
        return {}
    for ref in refs:
        if not isinstance(ref, dict) or ref.get("kind") != kind or not ref.get("name"):
            continue
        if ref.get("controller") is True or (
            kind == "AnsibleAutomationPlatform" and "controller" not in ref
        ):
            return ref
    return {}


def _linked(child: dict, parents: dict, kind: str) -> bool:
    """True when the owner reference names that object and carries its UID."""
    ref = _owner_ref(child, kind)
    parent = parents.get(str(ref.get("name") or ""))
    ref_uid = str(ref.get("uid") or "")
    if not isinstance(parent, dict) or not ref_uid:
        return False
    meta = _as_dict(parent.get("metadata"))
    return ref_uid == str((meta or {}).get("uid") or "")


def _match_labels(item: dict) -> dict:
    spec = _as_dict(item.get("spec"))
    selector = _as_dict(spec.get("selector"))
    labels = _as_dict(selector.get("matchLabels"))
    return labels


def _service_selector(item: dict) -> dict:
    spec = _as_dict(item.get("spec"))
    selector = _as_dict(spec.get("selector"))
    return selector


def _ready(item: dict) -> bool:
    meta = _as_dict(item.get("metadata"))
    if meta.get("deletionTimestamp"):
        return False
    status = _as_dict(item.get("status"))
    if status.get("phase") != "Running":
        return False
    conditions = status.get("conditions")
    if not isinstance(conditions, list):
        return False
    return any(
        isinstance(condition, dict)
        and condition.get("type") == "Ready"
        and condition.get("status") == "True"
        for condition in conditions
    )


def _items(ctx: AppContext, kind: str, namespace: str) -> list:
    result = ctx.runner.run(["kubectl", "get", kind, "-n", namespace, "-o", "json"])
    if not result.ok:
        raise AddonError(
            f"could not list {kind} in {namespace}",
            hint=(result.stderr or result.stdout or "").strip() or None,
        )
    if not (result.stdout or "").strip():
        return []
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]
