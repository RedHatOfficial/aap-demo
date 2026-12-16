"""Native installation of the AO pull-request validation workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

from aap_demo.addons.ao import wiring
from aap_demo.addons.ao.api import AoClient, Http, tls_context
from aap_demo.cluster import ingress_ca
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError

NAME = "ao-pr-testing"
MANAGER = "Managed by the ao-pr-testing addon"
OWNER = "app.kubernetes.io/managed-by"
HERE = Path(__file__).parent


class Session:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.namespace = self.option("MCP_NAMESPACE", "openshift-mcp-server")
        self.release = self.option("MCP_RELEASE", "ao-pr-testing-openshift-mcp")
        self.state = Path(self.option("STATE_DIR", str(ctx.paths.legacy_dir / NAME)))
        self.routes = wiring.Routes.read(ctx, ctx.namespace)
        self.routes.ca = ingress_ca.fetch_cluster_ca(ctx) or ""
        self.http = Http(tls_context(ctx, self.routes.ca))
        self.ao = AoClient(self.http, self.routes.ao)
        self.project = ""
        self.workflow = self.option("WORKFLOW_NAME", "aap-demo PR Validation")
        self.repository = self.option("GITHUB_REPOSITORY", "RedHatOfficial/aap-demo")

    def option(self, key: str, default: str) -> str:
        return self.ctx.env.get("AO_PR_TESTING_" + key) or default

    def run(self, argv: list, *, data: str = "") -> str:
        out = self.ctx.runner.run(argv, input=data or None)
        if not out.ok:
            # Payloads include credentials. Never echo a failed apply body.
            raise AddonError(
                f"{argv[0]} {argv[1]} failed.", hint=out.stderr.strip() if not data else None
            )
        return str(out.stdout).strip()

    def ao_request(self, method: str, path: str, body: Any = None) -> dict:
        response = self.ao.call(method, path, body)
        if not response.ok:
            raise AddonError(f"AO {method} {path} failed (HTTP {response.status}).")
        return response.body if isinstance(response.body, dict) else {}

    def find(self, path: str, name: str) -> Optional[dict]:
        """A failed lookup must never look like permission to create another object."""
        matches: list[dict] = []
        page = path + "?limit=100"
        for _ in range(50):
            data = self.ao_request("GET", page)
            items = data.get("resources", data.get("results"))
            if not isinstance(items, list):
                raise AddonError(f"Invalid AO response for {path}.")
            matches.extend(item for item in items if item.get("name") == name)
            if not data.get("next"):
                if len(matches) > 1:
                    raise AddonError(f"Multiple AO objects named {name}.")
                return matches[0] if matches else None
            page = path + "?" + urlencode({"limit": 100, "cursor": data["next"]})
        raise AddonError(f"Too many pages for {path}.")
