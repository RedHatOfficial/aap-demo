---
name: aap-demo
description: AAP Demo deployment knowledge - ADRs, API patterns, credentials, and troubleshooting
---

# AAP Demo Deployment Knowledge

## Architecture Decision Records (ADRs)

ADRs are located in `docs/adr/` and document key architectural decisions.
Each ADR follows the standard format:

- `000-template.md` - Template for new ADRs
- `001-` through `019+` - Numbered decision records

When making architectural changes or understanding design rationale, always check existing ADRs first:

```bash
ls docs/adr/
```

To create a new ADR, copy `docs/adr/000-template.md` and follow the numbering convention.

### Superpowers plans and specs

`docs/superpowers/` is a local working area for generated or in-progress plans and
specifications, so it is ignored by Git. Treat those documents as inputs to the
architecture process, not as a replacement for an ADR.

Before implementing or opening a pull request for work that changes architecture,
review the relevant superpowers plan or spec and the existing ADRs. Create a new
ADR or update the applicable ADR so it records the plan's context, decision, and
consequences, and link the ADR from the implementation or pull request when useful.
The ADR is the durable source of truth after the plan has been integrated.

## API Access Patterns

### Always use the Gateway API, not direct controller access

**CORRECT:**

```bash
# Use the AAP gateway API endpoint
curl -k -u admin:password https://{{ aap_host }}/api/v2/ping/
```

**INCORRECT:**

```bash
# Do NOT access controller API directly
curl -k https://{{ controller_host }}/api/v2/ping/  # ❌ WRONG
```

**Why:** The AAP gateway (introduced in AAP 2.5+) provides:

- Single entry point for all AAP services (controller, hub, EDA)
- Unified authentication and authorization
- Service discovery and routing
- Consistent API versioning

The controller API endpoint is an internal implementation detail and may change or be deprecated.

## Credentials

### Always use aap-admin-password secret

**CORRECT:**

```bash
# Get AAP admin password from the correct secret
kubectl get secret aap-admin-password -n aap-operator -o jsonpath='{.data.password}' | base64 -d

# Or use aap-demo status (recommended)
aap-demo status | grep "AAP Admin"
```

**INCORRECT:**

```bash
# Do NOT use controller-specific credentials
kubectl get secret aap-controller-admin-password  # ❌ WRONG
kubectl get secret controller-admin-password      # ❌ WRONG
```

**Why:**

- `aap-admin-password` is the gateway admin credential (AAP 2.5+)
- AAP gateway uses its own RBAC system that may differ from controller's
- Controller credentials are service-internal and not guaranteed to work via gateway
- Using AAP admin credentials ensures consistent behavior across all services (controller, hub, EDA)

### Credential retrieval

#### Method 1: Using aap-demo (recommended)

```bash
# Get all credentials (AAP admin, hub admin, etc.)
aap-demo status

# AAP admin username is always: admin
# Password is displayed in status output
```

#### Method 2: Direct kubectl access

```bash
# Get AAP admin password from Kubernetes secret
AAP_PASSWORD=$(kubectl get secret aap-admin-password -n aap-operator -o jsonpath='{.data.password}' | base64 -d)
echo $AAP_PASSWORD

# Use in API calls
curl -k -u admin:${AAP_PASSWORD} https://{{ aap_host }}/api/v2/ping/
```

#### Method 3: One-liner for scripts

```bash
# Get password inline
kubectl get secret aap-admin-password -n aap-operator -o jsonpath='{.data.password}' | base64 -d && echo
```

### Login to AAP web UI

```bash
# 1. Get the AAP gateway URL
AAP_URL=$(aap-demo status | grep "AAP Gateway" | awk '{print $3}')

# 2. Get the admin password
AAP_PASSWORD=$(kubectl get secret aap-admin-password -n aap-operator -o jsonpath='{.data.password}' | base64 -d)

# 3. Navigate to $AAP_URL in browser and login with:
#    Username: admin
#    Password: $AAP_PASSWORD
```

## MCP credentials and RBAC

The MCP server is intended for local aap-demo development. Using the generated
admin credential is acceptable for that isolated sandbox, but it must not be
treated as the default for shared or production environments.

- **Local demo:** the AAP admin credential is acceptable when the cluster and
  MCP client are controlled by one developer.
- **Shared environments:** use a named account with only the organization,
  team, inventory, and job permissions required for the demo.
- **CI/CD:** use a dedicated service account or token with least-privilege
  access, and rotate it through the CI secret store.
- **Production:** never configure MCP with the AAP admin credential; use
  scoped RBAC and review the allowed operations before connecting a client.

Treat credentials printed by `aap-demo status` as local development secrets.
Do not copy them into source control, issue reports, or reusable MCP
configuration.

## Deprecated Tools

### NEVER use awx-cli

**❌ DO NOT USE:**

```bash
awx-cli login  # WRONG - deprecated tool
awx ping       # WRONG - deprecated tool
```

**✅ USE INSTEAD:**

```bash
# Direct API calls via curl
curl -k -u admin:password https://{{ aap_host }}/api/v2/ping/

# Or ansible.controller collection modules
ansible-playbook -i inventory playbook.yml
```

**Why:**

- `awx-cli` is deprecated and no longer maintained
- `awx-cli` was designed for AWX (upstream), not AAP (downstream product)
- `awx-cli` does not support AAP gateway authentication
- `awx-cli` bypasses the gateway and tries to connect directly to controller
- Modern AAP integrations use the `ansible.controller` collection or direct API calls

**Alternatives:**

1. **For automation**: Use `ansible.controller` collection modules
2. **For testing**: Use `curl` with gateway API endpoints
3. **For CLI workflows**: Use `aap-demo` commands or write shell scripts around the API

## Ansible modules and configuration as code

For AAP configuration-as-code workflows, prefer the Red Hat Community of
Practice `infra.aap_configuration` collection and its `dispatch` role. Use
certified collections such as `ansible.controller`, `ansible.eda`, or
`ansible.hub` when a dispatch operation does not cover the required resource or
when a module-specific API is the supported interface.

Before running a playbook, verify the required collections are installed:

```bash
ansible-galaxy collection list \
  | grep -E 'infra.aap_configuration|ansible.platform|ansible.controller|ansible.eda|ansible.hub'
```

Declare dependencies in `collections/requirements.yml` (or the repository's
equivalent requirements file) instead of relying on a developer's global
collection cache:

```yaml
collections:
  - name: infra.aap_configuration
  - name: ansible.platform
  - name: ansible.controller
  - name: ansible.eda
  - name: ansible.hub
```

Install them before running the playbook:

```bash
ansible-galaxy collection install -r collections/requirements.yml
```

If installation fails, check the configured Galaxy/Private Automation Hub or
console.redhat.com credentials in `docs/collection-authentication.md`, confirm
the collection source is reachable, and report the exact collection and
version. Do not silently replace `infra.aap_configuration` with an unrelated
collection; choose a certified fallback only when the dispatch role is
insufficient for the operation.

## Common Integration Patterns

### Playbook execution via API

```bash
# 1. Get AAP credentials
AAP_PASS=$(aap-demo status | grep "AAP Admin Password" | awk '{print $4}')
AAP_HOST=$(aap-demo status | grep "AAP Gateway" | awk '{print $3}')

# 2. Use gateway API
curl -k -u admin:${AAP_PASS} \
  -H "Content-Type: application/json" \
  -X POST \
  https://${AAP_HOST}/api/v2/job_templates/1/launch/
```

### Ansible collection authentication

See `docs/collection-authentication.md` for detailed guidance on:

- Using `ansible.controller` collection with gateway API
- Token-based authentication
- Certificate verification options

## AO pull-request testing

When the user asks to validate an aap-demo pull request from the local LLM
session, use the standalone ao-pr-testing addon. It requires AO but is not
part of the core AO addon:

```bash
aap-demo enable ao-pr-testing
addons/ao-pr-testing/run-pr.sh owner/repository <pull-request-number> [head-sha]
addons/ao-pr-testing/register-codex.sh
```

The addon-owned workflow uses the official GitHub MCP read-only endpoint to
fetch the requested PR metadata and changed files when the portal/APME GitHub
credentials file at ~/.aap-demo/ao-pr-testing-github-creds.yml is available. The
workflow uses MCP tools directly and contains no direct GitHub REST/HTTP nodes;
enable fails if MCP authentication or discovery is unavailable. It also
supports a latest-open-PR manual trigger and a signed
GitHub webhook at
/api/v1/webhooks/aap-demo-pr-validation.

When the local LLM session needs direct read-only deployment inspection, register
the addon-owned OpenShift MCP endpoint with Codex using
`addons/ao-pr-testing/register-codex.sh`, then start a new Codex task/session so
the MCP server is loaded. Keep the route local-only; do not expose it through a
public tunnel without authentication.

The workflow must account for every changed or directly affected component. It
uses AAP MCP and read-only OpenShift MCP evidence, and reports missing diff,
checkout, test runner, or permissions as blocked; do not substitute the
unrelated disk-percentage workflow or invoke kubectl from the workflow.

For architecture and lifecycle decisions, see
docs/adr/024-ao-pr-testing-addon.md.

## Troubleshooting

### Quick diagnostics

```bash
# Run automated health checks
aap-demo diagnose

# Full diagnostic bundle for complex issues
aap-demo must-gather
```

### Common issues

1. **API authentication failures**
   - Verify you're using AAP admin credentials, not controller credentials
   - Ensure you're hitting `{{ aap_host }}/api` not `{{ controller_host }}/api`

2. **Route resolution**
   - Routes use nip.io DNS (e.g., `aap-gateway.192.168.64.2.nip.io`)
   - Check routes: `aap-demo status`

3. **Pod failures**
   - SCC permissions: `oc adm policy add-scc-to-group anyuid system:serviceaccounts:aap-operator`
   - See CLAUDE.md for detailed troubleshooting

## Key Technical Details

- **Infrastructure**: OpenShift Local (MicroShift) via CRC
- **Storage**: LVMS (RWO), in-cluster NFS (RWX)
- **Namespace**: `aap-operator` (default)
- **Gateway**: Primary API entry point (AAP 2.5+)
- **DNS**: nip.io for route resolution

## References

- Architecture decisions: `docs/adr/`
- Full documentation: `docs/FULL-README.md`
- Collection auth: `docs/collection-authentication.md`
- Contributing: `docs/CONTRIBUTING.md`
- Project CLAUDE.md: `.claude/CLAUDE.md` (if present in working directory)
