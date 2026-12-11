# Portal Operator addon

Deploys the AAP 2.7 Automation Portal Operator and an `AutomationPortal`
custom resource. This is a separate deployment path from the existing Helm
`portal` addon, uses the namespace `automation-portal` by default, and supports
AMD64 clusters only.

The addon follows the Red Hat AAP 2.7 operator configuration reference:

- `secrets-rhaap-portal` contains the AAP host, OAuth client credentials, and
  a write-scoped catalog token.
- `secrets-scm` optionally contains GitHub App or PAT credentials. The addon
  reuses `GITHUB_*` environment variables and the existing
  `~/.aap-demo/apme-eap-github-creds.yml` credential names.
- AAP remains the portal’s OIDC/OAuth provider through the AAP authorization
  code application and `/api/auth/rhaap/handler/frame` callback.
- `portal-registry-auth` is created from the existing AAP pull secret when it
  is available.
- `portal-ingress-ca` mounts the aap-demo ingress CA into Backstage so AAP API
  and OAuth token requests keep TLS verification enabled on local clusters.
- On clusters where the Red Hat catalog is namespace-scoped instead of being
  in `openshift-marketplace`, the addon copies the catalog into each OLM
  consumer namespace so the portal and RHDH operators can resolve it.
- The operator-based addon currently supports AMD64 clusters only because its
  RHDH Operator dependency is AMD64-only. ARM64 users should use the existing
  Helm-based `portal` addon until ARM64 operator support is available.

## Usage

```bash
aap-demo-v1 enable portal-operator
aap-demo status
aap-demo-v1 disable portal-operator
```

GitHub is disabled by default. To enable a GitHub App-backed SCM and auth
provider, set `PORTAL_GITHUB_ENABLED=true` and provide the existing credentials:

```bash
export PORTAL_GITHUB_ENABLED=true
export PORTAL_GITHUB_AUTH_TYPE=app
export GITHUB_APP_ID=12345
export GITHUB_APP_CLIENT_ID=Iv1.example
export GITHUB_APP_CLIENT_SECRET=...
export GITHUB_APP_PRIVATE_KEY_PATH="$HOME/.aap-demo/github-app.pem"
aap-demo-v1 enable portal-operator
```

Inspect the operator-managed resource directly when troubleshooting:

```bash
kubectl get automationportal portal -n automation-portal
kubectl get automationportal portal -n automation-portal -o yaml
```

For a PAT-based integration use `PORTAL_GITHUB_AUTH_TYPE=token` and
`GITHUB_TOKEN`. The operator is a Red Hat Technology Preview feature in AAP
2.7; it is not recommended for production service-level workloads.

### SCC and PodSecurity configuration

On MicroShift, OLM catalog pods and the RHDH operator run with a fixed UID
that falls outside the default restricted PodSecurity Admission range. The
addon automatically:

- Sets `pod-security.kubernetes.io/enforce=privileged` on `automation-portal`
  and `openshift-operators`.
- Grants `anyuid` and `privileged` SCCs to all service accounts in both
  namespaces.

`disable` removes the SCC grants, strips the PSA labels, and revokes the AAP
OAuth application and catalog API tokens.

### CPU requirements

The portal operator requires significant CPU headroom on a single-node CRC/MicroShift
cluster because the Kubernetes scheduler uses declared CPU **requests**, not live
consumption, when placing pods.

| Component | CPU request |
|---|---:|
| portal-operator controller | 100m |
| PostgreSQL | 250m |
| Backstage | 1250m |
| Backstage (rollout duplicate) | 1250m (temporary) |
| **Minimum headroom** | **1600m** |
| **Recommended headroom (survives rollout)** | **2850m** |

When AAP and Automation Orchestrator are both running, reserved CPU requests can
leave little headroom on an 8-CPU node. Running `aap-demo-v1 enable portal-operator`
triggers a preflight check that reports available headroom before the install
proceeds. AO's Ollama runs on the host, not in the VM
([ADR-046](../../docs/adr/046-ao-host-ollama.md)); if the in-cluster Ollama from an
earlier release is still installed, the preflight suggests `aap-demo disable ollama`.

**Recommended CRC configuration** when running AAP + AO + portal together:

```bash
crc config set cpus 10
```

To skip the CPU check (e.g. in CI or when headroom has already been managed manually):

```bash
SKIP_CPU_PREFLIGHT=1 aap-demo-v1 enable portal-operator
```
