# Keycloak OIDC addon

Local OIDC provider for testing AAP 2.6 and Automation Orchestrator authentication.

```bash
aap-demo enable keycloak
aap-demo enable keycloak --oidc all
aap-demo enable keycloak --oidc all --apply
aap-demo enable keycloak --oidc all --map-groups --apply
```

Addon creates namespace `aap-demo-keycloak`, Route `keycloak.<cluster-domain>`, realm
`aap-lab`, groups `aap-admins`, `aap-operators`, `aap-auditors`, and `aap-developers`,
and separate confidential clients:

| Client | Target | Secret file |
|---|---|---|
| `aap-demo-aap` | AAP 2.6 Gateway | `~/.local/state/aap-demo/addons/keycloak/aap-client-secret` |
| `aap-demo-ao` | Automation Orchestrator | `~/.local/state/aap-demo/addons/keycloak/ao-client-secret` |

Generated admin and user passwords stay under `~/.local/state/aap-demo/addons/keycloak` with mode `0600`.
They are never printed by the addon.

Users and groups:

| User | Group | Password file |
|---|---|---|
| `aap-oidc-admin` | `aap-admins` | `aap-oidc-admin-password` |
| `aap-oidc-operator` | `aap-operators` | `aap-oidc-operator-password` |
| `aap-oidc-auditor` | `aap-auditors` | `aap-oidc-auditor-password` |
| `aap-oidc-developer` | `aap-developers` | `aap-oidc-developer-password` |

When upgrading from an earlier version, the addon renames the old user-password
files to these username-based filenames and preserves their contents. If both a
legacy and username-based file exist for the same user, deployment stops so you
can resolve which password is active without overwriting either file.

Map these groups to AAP organizations, teams, and roles, and to AO roles when
configuring each OIDC client. Keycloak emits membership in the `groups` claim.

## Configure consumers

Use the issuer printed by `aap-demo enable keycloak`:

```text
https://keycloak.<cluster-domain>/realms/aap-lab
```

AAP 2.6: open `Access Management → Authentication Methods`, create a Keycloak
authentication provider, and use the realm token endpoint, provider URL, client ID
`aap-demo-aap`, and its secret file. Set the callback URL shown by the AAP Gateway
configuration. Red Hat documents the AAP 2.6 Keycloak fields in the
[AAP authentication guide](https://docs.redhat.com/en/documentation/red_hat_ansible_automation_platform/2.6/html-single/access_management_and_authentication/index).

AO: create an OIDC identity provider using the realm issuer, client ID
`aap-demo-ao`, and its secret file. Set the callback URL shown by the AO instance.
For local MicroShift, AO may require its private-network OIDC allowance; keep this
setting limited to the local lab.

The generated clients use exact callback URLs. Override the defaults when AAP or AO
provides its generated callback URL:

```bash
KEYCLOAK_AAP_REDIRECT_URI=https://aap.example.test/generated-callback \\
KEYCLOAK_AO_REDIRECT_URI=https://ao.example.test/generated-callback \\
aap-demo enable keycloak
```

The addon marks its namespace with
`app.kubernetes.io/managed-by=aap-demo-keycloak` and refuses to deploy to or delete
an unowned namespace.

Run `aap-demo enable keycloak` once to deploy the lab. Then use
`--oidc aap` for Gateway, `--oidc ao` for Automation Orchestrator, or
`--oidc all` for both. The preview checks the existing realm, routes and
local credential files. It skips deployment and leaves both consumers unchanged.
Add `--apply` to write the settings. If one step fails, correct the problem
and repeat the command. Gateway runs first when you select both.

The add-on derives the Gateway callback URL from the authenticator slug and
saves it as the Keycloak AAP client redirect URI. To override that URL, set
`KEYCLOAK_AAP_REDIRECT_URI` during deployment or the OIDC step.
AO reads groups from `groups[*]`. A new provider allows all authenticated
users unless you select `--map-groups`, which restricts access to mapped groups.
AO-to-AAP job execution must continue using a separate AAP API key/PAT.

### Sign in on local CRC

With AAP and AO running, deploy the lab and preview the changes before applying.
The example enables group mappings, including the Gateway superuser grant.

```bash
aap-demo enable keycloak
aap-demo enable keycloak --oidc all --map-groups
aap-demo enable keycloak --oidc all --map-groups --apply
```

For the default Keycloak route on local CRC, the CLI reads the cluster
ingress CA automatically. Use `KEYCLOAK_CA_FILE` to supply a different PEM
bundle. Preview shows the CA source and leaves the cluster unchanged.

On apply, the command adds a CoreDNS rule for the exact Keycloak hostname
if the cluster route rewrite is missing. This directs pods to the ingress
router instead of their own loopback address. It then configures the
selected consumers.

- **Gateway** uses the AAP operator’s shared CA bundle. The command appends
  missing certificates, links the Secret through `spec.bundle_cacert_secret`
  and waits for Gateway to mount it and finish rolling out. This can restart
  other AAP services that use the same bundle.
- **AO** uses an init container with the backend image. It combines the
  image’s system and Python roots with the issuer CA in a pod-local volume.
  The backend mounts the bundle read-only. Conflicting custom trust
  settings stop the operation.

The command checks the issuer’s HTTPS discovery document from each selected
pod. It needs permission to update the relevant resources and run
`kubectl exec`. If the DNS operator replaces the rule, the CA rotates, or an
operator resets the AO deployment, repeat the apply command. For other
clusters and custom routes, configure DNS and AO trust separately.

On a repeat `--map-groups --apply`, the command sends the saved
`ao-client-secret` again because AO omits it when reading the provider.
Keep the local credential files with the lab they belong to.

The Python command always verifies TLS. The legacy
`KEYCLOAK_INSECURE_TLS` switch applies only to the Bash workflow.
The AO redirect URI used by `enable keycloak` is retained under
`~/.local/state/aap-demo/addons/keycloak/` so a later configure run continues to match the registered
Keycloak client.

`--map-groups` creates matching AO groups and explicit mappings, then creates
local AAP authenticator maps: `aap-admins` becomes AAP superuser,
`aap-auditors` becomes Platform Auditor, and operators/developers receive
Organization Admin/Member in `AAP Demo`. This role profile is for local testing.

## Cleanup

`aap-demo disable keycloak` removes the lab namespace and the local DNS rule
and AO trust mount that this add-on installed. It keeps the shared AAP CA
bundle and local credentials. Keep the credential directory if you plan to
reinstall the same realm.

Disabling the lab leaves consumer settings and group mappings in place.
Remove them in Gateway and AO if you no longer need them.
