"""Configure Gateway and AO as consumers of the local Keycloak realm."""

from __future__ import annotations

import argparse
import base64
import json
import re
import ssl
from pathlib import Path
from typing import Any, NamedTuple, Optional
from urllib.parse import quote, urlencode, urljoin, urlsplit

from aap_demo.addons import keycloak, keycloak_crc
from aap_demo.addons.ao.api import MAX_PAGES, AoClient, Http, Response
from aap_demo.addons.common import kube
from aap_demo.cluster import ingress_ca
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError
from aap_demo.core.output import render
from aap_demo.core.waiting import wait_for


class GroupMap(NamedTuple):
    kind: str
    role: str | None
    organization: str | None
    revoke: bool


GROUPS = {
    "aap-admins": GroupMap("is_superuser", None, None, True),
    "aap-auditors": GroupMap("role", "Platform Auditor", None, False),
    "aap-operators": GroupMap("organization", "Organization Admin", "AAP Demo", False),
    "aap-developers": GroupMap("organization", "Organization Member", "AAP Demo", False),
}


# Validation responses can include the rejected request, including credential fields.
_SENSITIVE = re.compile(r"secret|password|token|authorization|cookie|^input$", re.I)


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: "[redacted]" if _SENSITIVE.search(k) else _redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str) and re.search(
        r"(?i)\b(?:bearer|basic)\s+\S+|(?:secret|password|token|authorization|cookie)[\"']?"
        r"(?:\s*[:=]|\s+(?:value\s+)?[\"'])",
        value,
    ):
        return "[redacted]"
    return value


def checked(response: Response, action: str) -> Any:
    if not response.ok:
        message = f"{action} failed (HTTP {response.status})."
        if response.body:
            message += " " + json.dumps(_redact(response.body))[:200]
        raise AddonError(message)
    return response.body


def _value(state: Path, name: str, *, required: bool = True) -> str:
    p = state / name
    try:
        value = p.read_text(encoding="utf-8").strip() if p.is_file() else ""
    except OSError as exc:
        raise AddonError(f"Could not read {p}") from exc
    if required and not value:
        raise AddonError(f"Missing {p}", hint="Run aap-demo enable keycloak first.")
    return value


def _host(ctx: AppContext, name: str, namespace: str) -> str:
    host = keycloak._route(ctx, name, namespace)
    if not host or any(char in host for char in "/@?#:"):
        raise AddonError(f"Missing or invalid route in namespace {namespace}.")
    return host


def _password(ctx: AppContext, name: str, ns: str) -> str:
    obj = kube.read_object(ctx, "secret", name, namespace=ns) or {}
    try:
        return base64.b64decode(obj["data"]["password"], validate=True).decode()
    except (KeyError, ValueError, UnicodeError) as exc:
        raise AddonError(f"Missing or invalid password in {ns}/{name}.") from exc


def _trust_gateway(ctx: AppContext, ca: str) -> None:
    def items(kind: str, *args: str) -> list:
        result = ctx.runner.run(
            ["kubectl", "get", kind, "-n", ctx.namespace, *args, "-o", "json"],
            timeout=keycloak_crc.KUBECTL_TIMEOUT,
        )
        if not result.ok:
            raise AddonError(f"Could not inspect {kind} in {ctx.namespace}.")
        return list(json.loads(result.stdout)["items"])

    platforms = items("aap")
    if len(platforms) != 1:
        raise AddonError("Expected one AAP custom resource for Gateway CA configuration.")
    aap = platforms[0]
    configured = aap["spec"].get("bundle_cacert_secret")
    name = configured or "bundle-ca-secret"
    secret = kube.read_object(ctx, "secret", name, namespace=ctx.namespace)
    if configured and secret is None:
        raise AddonError(f"AAP references missing CA bundle Secret {name}.")
    try:
        existing = (
            base64.b64decode(secret["data"]["bundle-ca.crt"], validate=True).decode()
            if secret
            else ""
        )
        bundle = ingress_ca.pem_certificates(existing)
        if secret and not bundle:
            raise ValueError("empty certificate bundle")
        seen = set()
        incoming = ingress_ca.pem_certificates(ca)
        if not incoming:
            raise ValueError("empty CA")
        for pem in bundle + incoming:
            ssl.create_default_context(cadata=pem)
        for pem in bundle:
            seen.add(ingress_ca.fingerprint(pem))
        additions = []
        for pem in incoming:
            fingerprint = ingress_ca.fingerprint(pem)
            if fingerprint not in seen:
                additions.append(pem)
                seen.add(fingerprint)
    except (KeyError, ValueError, ssl.SSLError) as exc:
        raise AddonError(f"Invalid CA bundle for {name}.") from exc
    if additions:
        merged = "\n".join([existing.rstrip(), *additions]).strip() + "\n"
        # Preserve the entire existing Secret, including unrelated data. replace
        # checks its resourceVersion so concurrent writers cannot be overwritten.
        resource = secret or {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "namespace": ctx.namespace},
        }
        resource.setdefault("data", {})["bundle-ca.crt"] = base64.b64encode(
            merged.encode()
        ).decode()
        saved = ctx.runner.run(
            ["kubectl", "replace" if secret else "create", "-f", "-"],
            input=json.dumps(resource),
            timeout=keycloak_crc.KUBECTL_TIMEOUT,
        )
        if not saved.ok:
            raise AddonError(
                f"Could not save Gateway CA Secret {name}.", hint="Check permissions and retry."
            )
    if not configured:
        kube.run_or_raise(
            ctx,
            [
                "kubectl",
                "patch",
                "aap",
                aap["metadata"]["name"],
                "-n",
                ctx.namespace,
                "--type=merge",
                "-p",
                json.dumps({"spec": {"bundle_cacert_secret": name}}),
            ],
            message="Could not set Gateway CA bundle",
        )
    deployments = items("deployment", "-l", "app.kubernetes.io/component=aap-gateway")
    if not deployments:
        raise AddonError("Gateway Deployment not found for CA rollout.")
    timeout = "--timeout=" + ctx.env.get("AAP_GATEWAY_ROLLOUT_TIMEOUT", "5m")
    for dep in deployments:
        target = "deployment/" + dep["metadata"]["name"]
        # The AAP operator updates the Deployment asynchronously. Rollout status
        # alone can succeed against the previous revision before the CA is mounted.
        volume = f'.spec.template.spec.volumes[?(@.secret.secretName=="{name}")].secret.secretName'
        kube.run_or_raise(
            ctx,
            [
                "kubectl",
                "wait",
                target,
                "-n",
                ctx.namespace,
                f"--for=jsonpath={{{volume}}}={name}",
                timeout,
            ],
            message="Gateway did not pick up the CA bundle",
        )
        kube.run_or_raise(
            ctx,
            [
                "kubectl",
                "rollout",
                "status",
                target,
                "-n",
                ctx.namespace,
                timeout,
            ],
            message="Gateway CA rollout failed",
        )


def _aap(
    ctx: AppContext,
    http: Http,
    state: Path,
    issuer: str,
    host: str,
    key: str,
    maps: bool,
) -> None:
    name = ctx.env.get("KEYCLOAK_AAP_AUTHENTICATOR_NAME", "Keycloak lab")
    password = _password(ctx, "aap-admin-password", ctx.namespace)
    admin_password = _value(state, "admin-password")
    secret = _value(state, "aap-client-secret")
    base = f"https://{host}/api/gateway/v1/"
    auth = {"Authorization": "Basic " + base64.b64encode(("admin:" + password).encode()).decode()}

    def read_page(page: str, endpoint: str) -> dict:
        # The ingress route can return 503 briefly after the Gateway rollout.
        # Only retry idempotent reads. Never replay a create or update.
        def available(_attempt: int) -> Response | None:
            result = http.call("GET", page, headers=auth)
            return None if result.status == 503 else result

        result = wait_for(available, timeout=60, interval=3)
        if not result.ok:
            raise AddonError(
                "Gateway route still unavailable (HTTP 503).",
                hint="Check the Gateway rollout and retry.",
            )
        response = checked(result.value, "Looking up " + endpoint)
        if not isinstance(response, dict):
            raise AddonError(f"Invalid Gateway list response for {endpoint}.")
        return response

    def upsert(endpoint: str, payload: dict, query: dict) -> dict:
        url = base + endpoint + "/"
        page = url + "?" + urlencode(dict(query, name=payload["name"]))
        matches: list = []
        visited = set()
        for _ in range(MAX_PAGES):
            if urlsplit(page).netloc != host or not page.startswith(base) or page in visited:
                raise AddonError("Invalid Gateway pagination URL.")
            visited.add(page)
            response = read_page(page, endpoint)
            records = response.get("results", response.get(endpoint))
            if not isinstance(records, list) or any(
                not isinstance(x, dict) or "name" not in x or "id" not in x for x in records
            ):
                raise AddonError(f"Invalid Gateway list response for {endpoint}.")
            matches.extend(x for x in records if x["name"] == payload["name"])
            if not response.get("next"):
                break
            page = urljoin(page, response["next"])
        else:
            raise AddonError(f"Gateway returned more than {MAX_PAGES} pages for {endpoint}.")
        if len(matches) > 1:
            raise AddonError(f"Multiple {endpoint} match {payload['name']}.")
        if matches:
            if endpoint == "authenticators" and matches[0].get("type") != payload["type"]:
                raise AddonError("A different Gateway authenticator already uses this name.")
            url += quote(str(matches[0]["id"]), safe="") + "/"
        obj = checked(
            http.call("PATCH" if matches else "POST", url, body=payload, headers=auth),
            "Saving " + endpoint,
        )
        if not obj and not matches:
            raise AddonError(f"Missing {endpoint} response.")
        return obj or matches[0]

    obj = upsert(
        "authenticators",
        {
            "name": name,
            "enabled": True,
            "create_objects": True,
            "remove_users": False,
            "type": "ansible_base.authentication.authenticator_plugins.keycloak",
            "configuration": {
                "ACCESS_TOKEN_URL": issuer + "/protocol/openid-connect/token",
                "AUTHORIZATION_URL": issuer + "/protocol/openid-connect/auth",
                "GROUPS_CLAIM": "groups",
                "KEY": "aap-demo-aap",
                "PUBLIC_KEY": key,
                "SECRET": secret,
                "ADDITIONAL_UNVERIFIED_ARGS": {"VERIFY_SSL": True},
            },
        },
        {},
    )
    detail = checked(
        http.call("GET", f"{base}authenticators/{quote(str(obj['id']), safe='')}/", headers=auth),
        "Reading Gateway callback",
    )
    if not detail.get("slug"):
        raise AddonError("AAP authenticator has no callback slug.")
    callback = (
        ctx.env.get("KEYCLOAK_AAP_REDIRECT_URI")
        or _value(state, "aap-redirect-uri", required=False)
        or f"https://{host}/api/gateway/social/complete/{quote(detail['slug'], safe='')}/"
    )
    keycloak._validate_redirect(callback, host, "", strict=False)
    kcbase = issuer.split("/realms/")[0]
    token = checked(
        http.call(
            "POST",
            kcbase + "/realms/master/protocol/openid-connect/token",
            body=urlencode(
                {
                    "client_id": "admin-cli",
                    "grant_type": "password",
                    "username": "admin",
                    "password": admin_password,
                }
            ).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        ),
        "Keycloak login",
    ).get("access_token")
    if not token:
        raise AddonError("Keycloak returned no access token.")
    clients = issuer.replace("/realms/", "/admin/realms/", 1) + "/clients"
    headers = {"Authorization": "Bearer " + token}
    found = checked(
        http.call("GET", clients + "?clientId=aap-demo-aap", headers=headers),
        "Finding Keycloak client",
    )
    if len(found) != 1:
        raise AddonError("Expected one aap-demo-aap client.")
    url = clients + "/" + quote(found[0]["id"], safe="")
    client = checked(http.call("GET", url, headers=headers), "Reading Keycloak client")
    client["redirectUris"] = [callback]
    client.setdefault("attributes", {})["post.logout.redirect.uris"] = f"https://{host}/"
    checked(http.call("PUT", url, body=client, headers=headers), "Saving Keycloak callback")
    if maps:
        for group, (kind, role, org, revoke) in GROUPS.items():
            upsert(
                "authenticator_maps",
                {
                    "name": "Keycloak " + group,
                    "authenticator": obj["id"],
                    "map_type": kind,
                    "triggers": {"groups": {"has_or": [group]}},
                    "role": role,
                    "organization": org,
                    "team": None,
                    "revoke": revoke,
                },
                {"authenticator": obj["id"]},
            )


def _ao(
    ctx: AppContext,
    http: Http,
    state: Path,
    issuer: str,
    host: str,
    redirect: str,
    maps: bool,
) -> None:
    ao = AoClient(http, host)
    ao.login(
        _password(ctx, "automation-orchestrator-initial-admin-password", "automation-orchestrator")
    )
    name = ctx.env.get("KEYCLOAK_AO_PROVIDER_NAME", "Keycloak lab")

    def find(path: str, name: str) -> Optional[dict]:
        url = path
        seen = set()
        for _ in range(MAX_PAGES):
            if url in seen:
                raise AddonError("AO returned a repeated pagination cursor.")
            seen.add(url)
            page = checked(ao.get(url), "Reading " + path)
            if not isinstance(page, dict) or not isinstance(page.get("resources"), list):
                raise AddonError(f"Invalid AO response for {path}: expected a resources list.")
            rows = page["resources"]
            if any(
                not isinstance(row, dict) or not row.get("name") or not row.get("id")
                for row in rows
            ):
                raise AddonError(f"Invalid AO resource in {path}: expected a name and ID.")
            found = next((row for row in rows if row["name"] == name), None)
            if found or not page.get("next"):
                return found
            url = path + "?" + urlencode({"cursor": page["next"]})
        raise AddonError(f"AO returned more than {MAX_PAGES} pages for {path}.")

    endpoint = "/identity_providers"
    provider = find(endpoint, name)
    secret = _value(state, "ao-client-secret")
    config: dict[str, Any] = {
        "provider_type": "oidc",
        "idp_type": "custom",
        "auto_discovery": True,
        "issuer_url": issuer,
        "client_id": "aap-demo-ao",
        "client_secret": secret,
        "redirect_uri": redirect,
        "scopes": "openid",
        "claim_mapping": {
            "subject": "sub",
            "email": "email",
            "username": "preferred_username",
            "first_name": "given_name",
            "last_name": "family_name",
        },
        "group_jmespath_expression": "groups[*]",
        "group_mapping_entries": [],
        "allow_all_authenticated": True,
        "enable_rp_initiated_logout": True,
        "disable_tls_verify": False,
    }
    enabled = True
    if provider:
        endpoint += "/" + quote(str(provider["id"]), safe="")
        existing = checked(ao.get(endpoint), "Reading AO identity provider")
        if (
            not isinstance(existing, dict)
            or not isinstance(existing.get("enabled"), bool)
            or not isinstance(existing.get("configuration"), dict)
        ):
            raise AddonError(
                "Invalid AO identity provider response: expected enabled and configuration."
            )
        enabled = existing["enabled"]
        config = dict(existing["configuration"], scopes="openid", client_secret=secret)
        if config.get("issuer_url") != issuer or config.get("client_id") != "aap-demo-ao":
            raise AddonError("Existing AO provider belongs to another OIDC client.")
        if not maps:
            return
    if maps:
        entries = [
            entry
            for entry in (config.get("group_mapping_entries") or [])
            if entry.get("idp_group_value") not in GROUPS
        ]
        for group in GROUPS:
            item = find("/groups", group) or checked(
                ao.call("POST", "/groups", {"name": group, "description": "Keycloak lab group"}),
                "Creating AO group",
            )
            entries.append({"idp_group_value": group, "mapped_group_id": item["id"]})
        config["group_mapping_entries"] = entries
        config["allow_all_authenticated"] = False
    checked(
        ao.call(
            "PATCH" if provider else "POST",
            endpoint,
            {"name": name, "enabled": enabled, "configuration": config},
        ),
        "Saving AO identity provider",
    )


def configure(ctx: AppContext, args: argparse.Namespace) -> int:
    ns = keycloak.NAMESPACE
    metadata = (kube.read_object(ctx, "namespace", ns) or {}).get("metadata", {})
    labels = metadata.get("labels", {})
    if (
        labels.get("app.kubernetes.io/managed-by") != keycloak.OWNER
        or labels.get("app.kubernetes.io/part-of") != keycloak.PART_OF
    ):
        raise AddonError(
            f"Missing or unowned Keycloak namespace {ns}.",
            hint="Run aap-demo enable keycloak first.",
        )
    state = ctx.paths.addon_dir("keycloak")
    host = _host(ctx, "keycloak", ns)
    issuer = f"https://{host}/realms/{keycloak.REALM}"
    local = keycloak_crc.local(ctx, host)
    configured = ctx.env.get("KEYCLOAK_CA_FILE")
    path = Path(configured) if configured else ctx.paths.ingress_ca
    try:
        if local and not configured:
            ca = keycloak_crc.router_ca(ctx)
        else:
            ca = path.read_text(encoding="utf-8") if configured or path.exists() else ""
        if configured and not ca:
            raise ValueError("empty CA file")
        tls = ssl.create_default_context()
        if ca:
            tls.load_verify_locations(cadata=ca)
    except (ValueError, OSError) as exc:
        raise AddonError("Could not load Keycloak CA bundle.") from exc
    http = Http(tls)
    key = checked(http.call("GET", issuer), "Reading Keycloak realm").get("public_key")
    if not key:
        raise AddonError("Keycloak realm public key unavailable.")
    aap = _host(ctx, "aap", ctx.namespace) if args.oidc != "ao" else ""
    ao = _host(ctx, "", "automation-orchestrator") if args.oidc != "aap" else ""
    redirect = ""
    if ao:
        _value(state, "ao-client-secret")
        redirect = (
            ctx.env.get("KEYCLOAK_AO_REDIRECT_URI")
            or _value(state, "ao-redirect-uri", required=False)
            or f"https://{ao}/api/v1/auth/oidc/callback"
        )
        keycloak._validate_redirect(redirect, ao, "", strict=False)
    if aap:
        _value(state, "aap-client-secret")
        _value(state, "admin-password")
    if args.apply:
        if local:
            # Record cleanup scope before the first write, including partial installs.
            markers = {keycloak_crc.OWNER: host}
            if ao:
                markers[keycloak_crc.OWNER_AO] = host
            existing = metadata.get("annotations", {})
            if any(existing.get(k) != v for k, v in markers.items()):
                kube.run_or_raise(
                    ctx,
                    [
                        "kubectl",
                        "annotate",
                        "namespace",
                        ns,
                        *(f"{k}={v}" for k, v in markers.items()),
                        "--overwrite",
                    ],
                    message="Could not record Keycloak cleanup scope",
                )
            keycloak_crc.dns(ctx, host)
            if ao:
                keycloak_crc.ao_trust(ctx, host, ca)
                keycloak_crc.verify(ctx, issuer, ao=True)
        if aap:
            if ca:
                _trust_gateway(ctx, ca)
            if local:
                keycloak_crc.verify(ctx, issuer, ao=False)
            _aap(ctx, http, state, issuer, aap, key, args.map_groups)
        if ao:
            _ao(ctx, http, state, issuer, ao, redirect, args.map_groups)
    report = {
        "mode": "applied" if args.apply else "dry-run",
        "issuer": issuer,
        "aap": aap,
        "ao": ao,
        "group_mapping": list(GROUPS) if args.map_groups else [],
        "gateway_superuser_group": "aap-admins" if aap and args.map_groups else "",
        "gateway_ca_bundle": str(path) if aap and ca and not local else "",
        "local_issuer_ca": (str(path) if configured else "CRC ingress CA") if local else "",
    }
    render(
        ctx.console,
        report,
        output=ctx.output,
        text=lambda: "\n".join(f"{k}: {v}" for k, v in report.items() if v != ""),
    )
    return 0
