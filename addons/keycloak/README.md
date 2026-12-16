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

Configuration verifies TLS by default. Set `KEYCLOAK_CA_FILE` if the ingress CA
is not at the default aap-demo path. When applying AAP configuration with a CA
file available, the add-on merges it into the configured AAP CA bundle (or
`bundle-ca-secret` for a new bundle), links that
secret through `spec.bundle_cacert_secret`, and waits for the Gateway rollout.
This makes Gateway trust the local Keycloak route while keeping certificate
verification enabled. The AAP CA bundle is shared across AAP services, so an
existing bundle is preserved and extended. The command waits for the Gateway
Deployment to reference the CA Secret before checking the rollout.

Both consumers must be able to resolve the Keycloak route from inside their
pods. On local MicroShift, a route that resolves to `127.0.0.1` inside a pod
points back at that pod. Check the cluster DNS rewrite for the route domain
if sign-in fails. The AO backend also needs to trust the Keycloak issuer’s
CA. `KEYCLOAK_CA_FILE` configures the CLI and Gateway. It does not change
the AO backend’s trust store.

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

`aap-demo disable keycloak` deletes only the Kubernetes namespace. Local credentials
remain so a later reinstall can reproduce the same realm data. Remove that directory
only when its test credentials are no longer needed.

Disabling the lab leaves consumer settings and group mappings in place.
Remove them in Gateway and AO if you no longer need them.
