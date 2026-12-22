"""Native V2 lifecycle for the AAP AnsibleMCPServer resource."""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable

import yaml

from aap_demo.addons.base import AddonKind
from aap_demo.addons.common import kube
from aap_demo.addons.common.state import enabled_names, set_enabled_names
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError
from aap_demo.core.output import is_structured, render
from aap_demo.core.paths import user_home

_CHECK = "Check cluster access"
_APPLY = "Apply the MCP Server resource"
_WAIT = "Wait for the operator to create the MCP Deployment"
_ROLLOUT = "Wait for the MCP Server rollout"
_CA = "Configure the MCP ingress certificate"
_CONNECT = "Check MCP integrations"
_STEPS = (_CHECK, _APPLY, _WAIT, _ROLLOUT, _CA, _CONNECT)


class McpServerAddon:
    name = "mcp-server"
    kind: AddonKind = "native"
    public = True
    needs_cluster = True

    def enable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        console = ctx.console
        visible = not (ctx.quiet or is_structured(ctx.output))
        standalone = visible and not console.task_states()
        if standalone:
            console.tasks(_STEPS)

        def stage(label: str) -> None:
            if standalone:
                console.step(label, timed=True)
            elif visible:
                console.progress(label)

        try:
            mcp_host = self._deploy(ctx, args, stage)
        except BaseException:
            if standalone:
                console.finish()
            raise
        if standalone:
            console.checkpoint("MCP integration checks finished")
            console.finish_checklist()
        _say(
            ctx,
            "MCP Server deployed",
            addon=self.name,
            enabled=True,
            endpoint=f"https://{mcp_host}/mcp",
        )
        return 0

    def _deploy(
        self, ctx: AppContext, args: argparse.Namespace, stage: Callable[[str], None]
    ) -> str:
        stage(_CHECK)
        _cluster(ctx)
        rollout_timeout = _rollout_timeout(ctx)
        aap_host = _route(ctx, "aap") or f"aap-{ctx.namespace}.apps.127.0.0.1.nip.io"
        domain = aap_host.split(".", 1)[1] if "." in aap_host else "apps.127.0.0.1.nip.io"
        mcp_host = f"aap-mcp-{ctx.namespace}.{domain}"
        public_base = _public_base(ctx, aap_host)
        stage(_APPLY)
        manifest = _manifest(ctx.namespace, aap_host, mcp_host, public_base)
        result = ctx.runner.run(["kubectl", "apply", "-f", "-"], input=manifest)
        if not result.ok:
            raise AddonError(
                "could not apply MCP server resource", hint=result.stderr.strip() or None
            )
        stage(_WAIT)
        for _ in range(18):
            if ctx.runner.run(
                ["kubectl", "get", "deployment", "aap-mcp-server", "-n", ctx.namespace]
            ).ok:
                break
            time.sleep(10)
        else:
            raise AddonError("MCP server deployment was not created by the operator")
        stage(_ROLLOUT)
        rollout = ctx.runner.run(
            [
                "kubectl",
                "rollout",
                "status",
                "deployment/aap-mcp-server",
                "-n",
                ctx.namespace,
                f"--timeout={rollout_timeout}",
            ]
        )
        if not rollout.ok:
            raise AddonError(
                "MCP server rollout did not complete", hint=rollout.stderr.strip() or None
            )
        stage(_CA)
        _apply_ingress_ca(ctx, rollout_timeout=rollout_timeout)
        stage(_CONNECT)
        if not getattr(args, "configure_claude", True):
            ctx.console.note("Skipping automatic Claude Code setup.")
        elif shutil.which("claude") is None:
            ctx.console.note("Claude CLI was not found; skipping automatic Claude Code setup.")
        else:
            token = _generate_token(ctx, aap_host)
            if token is None:
                _claude_setup_warning(ctx, mcp_host)
            elif not _configure_claude(ctx, mcp_host, token):
                _claude_setup_warning(ctx, mcp_host)
        _remember(ctx)
        try:
            from aap_demo.addons.ao import wiring

            wiring.wire(ctx, ctx.namespace)
        except AddonError as exc:
            ctx.console.warn(f"AO integration wiring failed: {exc.message}")
        return mcp_host

    def disable(self, ctx: AppContext, args: argparse.Namespace) -> int:
        del args
        result = ctx.runner.run(
            [
                "kubectl",
                "delete",
                "ansiblemcpserver",
                "aap-mcp-server",
                "-n",
                ctx.namespace,
                "--ignore-not-found",
            ]
        )
        if not result.ok:
            raise AddonError(
                "could not remove MCP server resources", hint=result.stderr.strip() or None
            )
        configmap = kube.read_object(ctx, "configmap", "aap-ingress-ca", namespace=ctx.namespace)
        if configmap is not None and _owned_configmap(json.dumps(configmap)):
            result = ctx.runner.run(
                [
                    "kubectl",
                    "delete",
                    "configmap",
                    "aap-ingress-ca",
                    "-n",
                    ctx.namespace,
                    "--ignore-not-found",
                ]
            )
            if not result.ok:
                raise AddonError(
                    "could not remove MCP server resources", hint=result.stderr.strip() or None
                )
        _forget(ctx)
        _say(ctx, "MCP Server removed", addon=self.name, enabled=False)
        return 0


def _rollout_timeout(ctx: AppContext) -> str:
    return ctx.env.get("MCP_ROLLOUT_TIMEOUT", "").strip() or "600s"


def _claude_setup_warning(ctx: AppContext, mcp_host: str) -> None:
    ctx.console.warn(
        "Claude Code setup was skipped or failed. The MCP service remains deployed without "
        "exposing credentials. Once AAP is healthy, rerun aap-demo enable mcp-server to retry."
    )
    ctx.console.note(
        f"If Claude Code reports a connection failure, verify {mcp_host} resolves on this host; "
        "on CRC, run aap-demo start to restore route DNS wiring, then retry."
    )


def _cluster(ctx: AppContext) -> None:
    result = ctx.runner.run(["kubectl", "cluster-info"])
    if not result.ok:
        raise AddonError("kubectl is not connected to a cluster")


def _route(ctx: AppContext, name: str) -> str:
    result = ctx.runner.run(
        ["kubectl", "get", "route", name, "-n", ctx.namespace, "-o", "jsonpath={.spec.host}"]
    )
    return result.stdout.strip() if result.ok else ""


def _public_base(ctx: AppContext, aap_host: str) -> str:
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
    if not result.ok or not result.stdout.strip():
        return f"http://aap.{ctx.namespace}.svc.cluster.local"
    return f"https://{aap_host}"


def _manifest(namespace: str, aap_host: str, mcp_host: str, public_base: str) -> str:
    document = {
        "apiVersion": "mcpserver.ansible.com/v1alpha1",
        "kind": "AnsibleMCPServer",
        "metadata": {
            "name": "aap-mcp-server",
            "namespace": namespace,
            "labels": {
                "app.kubernetes.io/name": "aap-mcp-server",
                "app.kubernetes.io/part-of": "aap",
                "app.kubernetes.io/managed-by": "aap-operator",
            },
        },
        "spec": {
            "public_base_url": public_base,
            "allow_write_operations": True,
            "hostname": mcp_host,
            "ingress_type": "Route",
            "route_tls_termination_mechanism": "Edge",
            "route_host": mcp_host,
            "service_type": "ClusterIP",
            "api": {
                "replicas": 1,
                "resource_requirements": {
                    "requests": {"cpu": "500m", "memory": "512Mi"},
                    "limits": {"cpu": "1000m", "memory": "1Gi"},
                },
            },
            "image_pull_policy": "IfNotPresent",
            "image_pull_secrets": ["redhat-operators-pull-secret"],
            "no_log": True,
        },
    }
    return yaml.safe_dump(document, sort_keys=False)


def _apply_ingress_ca(ctx: AppContext, *, rollout_timeout: str = "") -> None:
    result = ctx.runner.run(
        [
            "kubectl",
            "get",
            "secret",
            "router-certs-default",
            "-n",
            "openshift-ingress",
            "-o",
            "json",
        ]
    )
    if not result.ok:
        raise AddonError(
            "could not read the ingress certificate", hint=result.stderr.strip() or None
        )
    try:
        encoded = (json.loads(result.stdout or "{}").get("data") or {}).get("tls.crt", "")
        chain = base64.b64decode(encoded).decode()
    except (ValueError, UnicodeError, json.JSONDecodeError, binascii.Error) as exc:
        raise AddonError("could not decode the ingress certificate") from exc
    if "-----BEGIN CERTIFICATE-----" not in chain:
        raise AddonError("could not decode the ingress certificate")
    certs = chain.split("-----END CERTIFICATE-----")
    ca = next(
        (part + "-----END CERTIFICATE-----" for part in certs[1:] if "BEGIN CERTIFICATE" in part),
        chain,
    )
    manifest = yaml.safe_dump(
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": "aap-ingress-ca",
                "namespace": ctx.namespace,
                "labels": {
                    "app.kubernetes.io/managed-by": "aap-demo",
                    "app.kubernetes.io/name": "mcp-server",
                },
            },
            "data": {"ca.crt": ca},
        },
        sort_keys=False,
    )
    existing = ctx.runner.run(
        ["kubectl", "get", "configmap", "aap-ingress-ca", "-n", ctx.namespace, "-o", "json"]
    )
    if existing.ok:
        if not _owned_configmap(existing.stdout):
            raise AddonError("aap-ingress-ca already exists and is not managed by mcp-server")
        command = "apply"
    elif "not found" in existing.stderr.lower():
        command = "create"
    else:
        raise AddonError(
            "could not inspect existing ingress CA ConfigMap",
            hint=existing.stderr.strip() or None,
        )
    applied = ctx.runner.run(["kubectl", command, "-f", "-"], input=manifest)
    if not applied.ok:
        raise AddonError(
            "could not apply the ingress CA ConfigMap", hint=applied.stderr.strip() or None
        )
    deployment = ctx.runner.run(
        ["kubectl", "get", "deployment", "aap-mcp-server", "-n", ctx.namespace, "-o", "json"]
    )
    if not deployment.ok:
        raise AddonError(
            "could not inspect MCP server deployment", hint=deployment.stderr.strip() or None
        )
    try:
        pod_spec = json.loads(deployment.stdout)["spec"]["template"]["spec"]
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise AddonError("could not inspect MCP server deployment") from exc
    containers = pod_spec.get("containers")
    if not isinstance(containers, list) or not containers:
        raise AddonError("could not configure MCP ingress CA: deployment has no containers")
    container = containers[0]
    operations: list[dict[str, object]] = []
    _append_named_item(
        operations,
        pod_spec,
        "volumes",
        "ingress-ca",
        {"name": "ingress-ca", "configMap": {"name": "aap-ingress-ca"}},
        "/spec/template/spec",
    )
    _append_named_item(
        operations,
        container,
        "volumeMounts",
        "ingress-ca",
        {
            "name": "ingress-ca",
            "mountPath": "/etc/ssl/ingress-ca",
            "readOnly": True,
        },
        "/spec/template/spec/containers/0",
    )
    _append_named_item(
        operations,
        container,
        "env",
        "NODE_EXTRA_CA_CERTS",
        {"name": "NODE_EXTRA_CA_CERTS", "value": "/etc/ssl/ingress-ca/ca.crt"},
        "/spec/template/spec/containers/0",
    )
    if operations:
        patched = ctx.runner.run(
            [
                "kubectl",
                "patch",
                "deployment",
                "aap-mcp-server",
                "-n",
                ctx.namespace,
                "--type=json",
                "-p",
                json.dumps(operations),
            ]
        )
        if not patched.ok:
            current = ctx.runner.run(
                [
                    "kubectl",
                    "get",
                    "deployment",
                    "aap-mcp-server",
                    "-n",
                    ctx.namespace,
                    "-o",
                    "json",
                ]
            )
            if not current.ok or not _deployment_has_ingress_ca(current.stdout):
                raise AddonError(
                    "could not configure MCP ingress CA", hint=patched.stderr.strip() or None
                )
        if not ctx.quiet and not is_structured(ctx.output):
            ctx.console.progress("Waiting for MCP Server to roll out the ingress certificate")
        rollout = ctx.runner.run(
            [
                "kubectl",
                "rollout",
                "status",
                "deployment/aap-mcp-server",
                "-n",
                ctx.namespace,
                f"--timeout={rollout_timeout or _rollout_timeout(ctx)}",
            ]
        )
        if not rollout.ok:
            raise AddonError(
                "MCP server rollout did not complete", hint=rollout.stderr.strip() or None
            )


def _owned_configmap(payload: str) -> bool:
    try:
        labels = json.loads(payload).get("metadata", {}).get("labels", {})
    except (TypeError, json.JSONDecodeError):
        return False
    return (
        labels.get("app.kubernetes.io/managed-by") == "aap-demo"
        and labels.get("app.kubernetes.io/name") == "mcp-server"
    )


def _deployment_has_ingress_ca(payload: str) -> bool:
    try:
        pod_spec = json.loads(payload)["spec"]["template"]["spec"]
        container = (pod_spec.get("containers") or [{}])[0]
    except (KeyError, TypeError, json.JSONDecodeError):
        return False
    return (
        any(item.get("name") == "ingress-ca" for item in pod_spec.get("volumes", []))
        and any(item.get("name") == "ingress-ca" for item in container.get("volumeMounts", []))
        and any(item.get("name") == "NODE_EXTRA_CA_CERTS" for item in container.get("env", []))
    )


def _append_named_item(
    operations: list[dict[str, object]],
    owner: dict,
    field: str,
    name: str,
    value: dict,
    parent_path: str,
) -> None:
    current = owner.get(field)
    if isinstance(current, list):
        if not any(item.get("name") == name for item in current if isinstance(item, dict)):
            operations.append({"op": "add", "path": f"{parent_path}/{field}/-", "value": value})
    elif current is None:
        operations.append({"op": "add", "path": f"{parent_path}/{field}", "value": [value]})
    else:
        raise AddonError(f"could not configure MCP ingress CA: deployment {field} is not an array")


def _generate_token(ctx: AppContext, aap_host: str) -> str | None:
    password = ctx.runner.run(
        [
            "kubectl",
            "get",
            "secret",
            "aap-admin-password",
            "-n",
            ctx.namespace,
            "-o",
            "jsonpath={.data.password}",
        ]
    )
    if not password.ok or not password.stdout.strip():
        return None
    try:
        admin_password = base64.b64decode(password.stdout.strip(), validate=True).decode()
    except (binascii.Error, UnicodeError):
        return None
    token_request = '{"description":"claude-mcp","scope":"write"}'
    curl_config = (
        f"url = {_curl_config_value(f'https://{aap_host}/api/gateway/v1/tokens/')}\n"
        f"user = {_curl_config_value(f'admin:{admin_password}')}\n"
        "request = POST\n"
        f"header = {_curl_config_value('Content-Type: application/json')}\n"
        f"data = {_curl_config_value(token_request)}\n"
    )
    argv = [
        "curl",
        "--silent",
        "--show-error",
        "--fail",
        "--max-time",
        "30",
    ]
    if ctx.paths.ingress_ca.is_file():
        argv.extend(["--cacert", str(ctx.paths.ingress_ca)])
    argv.extend(["--config", "-"])
    response = ctx.runner.run(
        argv,
        input=curl_config,
    )
    if not response.ok:
        return None
    try:
        token = json.loads(response.stdout).get("token")
    except (TypeError, json.JSONDecodeError):
        return None
    return token if isinstance(token, str) and token else None


def _curl_config_value(value: str) -> str:
    """Quote one value for curl's double-quoted config-file syntax."""
    return json.dumps(value)


def _configure_claude(ctx: AppContext, mcp_host: str, token: str) -> bool:
    config_path = user_home(ctx.env) / ".claude.json"
    try:
        if config_path.exists():
            document = json.loads(config_path.read_text(encoding="utf-8"))
        else:
            document = {}
    except (OSError, json.JSONDecodeError):
        ctx.console.warn(
            "Could not inspect Claude Code user configuration; leaving the existing entry "
            "unchanged."
        )
        return False
    if not isinstance(document, dict):
        ctx.console.warn(
            "Claude Code user configuration is not a JSON object; leaving it unchanged."
        )
        return False
    servers = document.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        ctx.console.warn("Claude Code mcpServers configuration is invalid; leaving it unchanged.")
        return False
    servers["aap-demo"] = {
        "type": "http",
        "url": f"https://{mcp_host}/mcp",
        "headers": {"Authorization": f"Bearer {token}"},
    }
    try:
        _write_claude_config(config_path, document)
    except OSError:
        ctx.console.warn(
            "Could not write Claude Code user configuration; the existing configuration was "
            "left unchanged."
        )
        return False

    ca_path = ctx.paths.ingress_ca
    client_env = None
    if ca_path.is_file():
        client_env = {"NODE_EXTRA_CA_CERTS": str(ca_path)}
        ctx.console.note(
            "For future Claude Code sessions, set NODE_EXTRA_CA_CERTS to "
            f"{ca_path} before launching Claude Code so Node trusts the CRC ingress CA."
        )

    status = ctx.runner.run(["claude", "mcp", "get", "aap-demo"], env=client_env)
    status_text = f"{status.stdout}\n{status.stderr}".lower()
    if not status.ok or "failed to connect" in status_text:
        ctx.console.warn(
            f"Claude Code could not connect to {mcp_host}. Verify the hostname resolves on this "
            "host; on CRC, run aap-demo start to restore route DNS wiring, then retry."
        )
    return True


def _write_claude_config(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            os.chmod(temporary_path, 0o600)
            json.dump(document, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _remember(ctx: AppContext) -> None:
    names = enabled_names(ctx)
    if "mcp-server" not in names:
        names.append("mcp-server")
    set_enabled_names(ctx, names, save=True)


def _forget(ctx: AppContext) -> None:
    set_enabled_names(ctx, [name for name in enabled_names(ctx) if name != "mcp-server"], save=True)


def _say(ctx: AppContext, message: str, **fields: object) -> None:
    if is_structured(ctx.output):
        render(ctx.console, {"message": message, **fields}, output=ctx.output)
    else:
        ctx.console.out(message)
        for key, value in fields.items():
            ctx.console.out(f"  {key.replace('_', ' ').title()}: {value}")
