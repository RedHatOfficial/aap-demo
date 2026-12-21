# Automation Orchestrator Addon (`ao`)

Deploys **Automation Orchestrator (GA)** on aap-demo MicroShift clusters.

- **Command:** `aap-demo enable ao` (legacy alias: `ao-eap`)
- **Namespace:** `automation-orchestrator`
- **Requires:** `aap-demo deploy` (AAP + OLM + `redhat-operators` in `aap-operator`)
- **Requires:** `mcp-server` addon (`aap-demo enable ao` installs it automatically)
- **Does not require:** `aapctl`, Quay credentials, GitHub CLI, or a private operator index

The operator is installed with an OLM Subscription, the supported CLI method. The instance CR and a
one-pod PostgreSQL (`rhel9/postgresql-15`, ADR-043) are checked in under [`manifests/`](manifests/).

`aap-demo enable ao` runs the native installer in `src/aap_demo/addons/ao/`
([ADR-045](../../docs/adr/045-ao-on-python-command.md)). `deploy.sh` and `lib/` are frozen for
`aap-demo-v1 enable ao` and will be removed in a later release. Both use the same manifests. The
`./deploy.sh` examples below apply to `aap-demo-v1` only.

## Quick start

```bash
aap-demo deploy          # once: AAP + OLM + catalog
aap-demo enable ao       # prompts for Ollama on this machine, external LLM, or no LLM
aap-demo status          # route URL + admin password when ready
```

During an interactive `enable ao`, choose one of these LLM provider paths:

1. **Ollama on this machine** — uses an Ollama you installed and started on the
   host ([ADR-046](../../docs/adr/046-ao-host-ollama.md)). aap-demo does not
   install Ollama or pull models. `enable ao` checks that Ollama answers on
   `127.0.0.1:11434`, chooses one of the models you pulled (`OLLAMA_MODEL`, the
   saved choice, the only model, or a prompt), and checks from a pod that the
   cluster reaches `192.168.127.254:11434` before installing AO. Set
   `AO_LLM_PROVIDER=ollama` to select it explicitly.
2. **External provider** — skips Ollama and prompts for an API key for an
   OpenAI-compatible endpoint, then prompts for the model. The default model
   is `gpt-6-luna`; press Enter to accept it. If `OPENAI_API_KEY` is already
   exported in the environment, it is imported without another prompt. The
   default endpoint is `https://api.openai.com/v1`.
3. **None** — skips Ollama and LLM credential wiring. AO still installs, but
   agentic demos that require an LLM are unavailable until a provider is
   configured.

When no provider is configured, interactive runs show these choices with **None**
preselected. Non-interactive Python runs select and save **None** without
prompting, so they do not fail because a host Ollama is unavailable. The choice
is saved in `~/.config/aap-demo/config.yaml`; to change it, set
`AO_LLM_PROVIDER` for one run or edit/remove `addons.options.ao.llm_provider`
and run `aap-demo enable ao` again. A saved `ollama` choice remains intentional:
if the host Ollama is unavailable, the command stops and explains how to switch
providers instead of silently changing the saved configuration.

Override the external provider defaults when enabling AO:

```bash
AO_LLM_PROVIDER=external \
AO_LLM_BASE_URL=https://api.example.com/v1 \
AO_LLM_MODEL=my-model \
aap-demo enable ao
```

To reuse an OpenAI key from your shell profile, export it before enabling AO:

```bash
export OPENAI_API_KEY=...
aap-demo enable ao
```

The installer reads the already-exported variable only; it does not source or
parse shell profile files. Selecting **None** always skips the key, even when
`OPENAI_API_KEY` is present.

The API key is stored locally at `~/.aap-demo/ao/llm-api-key` with mode `600`
and is sent only to the AO encrypted credential store. It is not written to
`~/.aap-demo/config` or printed in command output. An in-cluster Ollama from an
earlier release is not used any more; `aap-demo disable ollama` removes it.

Force a clean reinstall (resets Postgres if secret names or passwords drifted):

```bash
FORCE=1 aap-demo enable ao
```

### Operator updates

The AO subscription uses `installPlanApproval: Automatic` by default. OLM can
therefore apply new operator versions discovered in the selected channel while
the demo cluster is running. This is intentional for local development, where
keeping the operator current is more useful than requiring a separate approval
step.

The default applies to both the `stable` channel and an explicitly selected
`early-access` channel. The addon still waits for the operator CSV and AO
instance to become healthy before completing an install or reinstall.

For a review point before applying an operator update, use the supported escape
hatch below. With manual approval, inspect and approve the pending InstallPlan
yourself; the enable command will continue waiting until the CSV is available:

```bash
AO_INSTALL_PLAN_APPROVAL=Manual aap-demo enable ao
kubectl get installplan -n automation-orchestrator
kubectl patch installplan <name> -n automation-orchestrator \
  --type merge -p '{"spec":{"approved":true}}'
```

### Remove AO

Both commands below delete the `automation-orchestrator` namespace, including
its PostgreSQL claim. Back up any data you need first. Choose one command.

To keep the bootstrap admin password in the Python state directory, run

```bash
aap-demo disable ao
```

To explicitly reset storage and remove the Python copy of the saved password, run

```bash
AO_PURGE_DATA=1 aap-demo disable ao
```

The older Bash command keeps its own password file.

### Auto-wiring (AAP + MCP)

After the instance is ready, `aap-demo enable ao` automatically configures cluster-local
integrations (no separate wiring step):

- **Integration URL allow-list** — patches AO deployments with
  `APP_INTEGRATION_URL_ALLOWED_HOSTS` and `APP_OIDC_ALLOW_PRIVATE_NETWORKS` (same intent as
  upstream APD `infrastructure/ao/network-access.yml`) so co-located AAP/MCP base URLs that
  resolve to private addresses on MicroShift pass AO SSRF validation
- **Route hostAliases** — maps AAP/AO/MCP route hostnames to the ingress router ClusterIP
  inside AO backend/worker pods. MicroShift's DNS operator overwrites the CoreDNS rewrite;
  without `/etc/hosts` entries AO reports `base_url is not permitted by SSRF policy` whenever
  the AAP route hostname fails to resolve
- **AAP integration** (`aap-demo AAP`) → AAP route URL (fallback: in-cluster service) with a
  write-scoped gateway token stored as an AO credential
- **MCP integration** (`aap-demo MCP Server`) — **required**; `mcp-server` is enabled automatically
  and wired to AO (route or in-cluster `/mcp` URL with tools enabled)

The addon also imports the 10 AO workflow exports from [`demos/`](demos/). Their
`aap_job_template` nodes launch job templates in AAP, so automation remains
implemented by the upstream Ansible playbooks running under AAP governance. The
importer supplies the local AAP credential and upgrades older export formats. Set
`AO_IMPORT_DEMOS=0` to deploy AO without importing the demos.

As part of the same step, AAP is configured with an `AAP Orchestrator Demos`
project pointing at the upstream demo repository and 17 idempotent job templates
for its certificate, disk, CVE, ServiceNow, and ticket-enrichment playbooks. The
templates use SCM update-on-launch, so the playbooks are synchronized and executed
by AAP. The multi-OS cloud workflow continues to use the existing `ansible/product-demos`
cloud templates when the product-demos addon is enabled.

Wiring also runs automatically when AAP deploy finishes (`aap-demo deploy` / `watch`).
All agentic nodes in synchronized workflows receive the selected provider
integration, credential, and model; external mode uses `gpt-6-luna` by default. Re-running
`aap-demo wire` reapplies that binding to existing `aap-demo` workflows.
Use `aap-demo wire` to re-run wiring after manual cluster changes; it also restores
the CoreDNS route rewrite if MicroShift's DNS operator has dropped it, and reapplies
AO pod `hostAliases` for AAP/AO/MCP route hostnames.

**Workflow builder note:** Configuration → Integrations may show **Available** while the workflow
UI still reports “AAP credential not configured” until you select **aap-demo AAP** and
**aap-demo AAP Token** on an AAP job-template node. AO proxy APIs require both `integration_id`
and `credential_id`; that message is expected before both are chosen on the node.

## Prerequisites

| Requirement | Notes |
|-------------|-------|
| `aap-demo deploy` | Installs OLM and `redhat-operators` CatalogSource in `aap-operator` |
| `mcp-server` addon | Installed automatically by `aap-demo enable ao`; required for AO MCP integration wiring |
| Pull secret | `registry.redhat.io` access (`~/.aap-demo/pull-secret.txt`) |
| Operator in index | `automation-orchestrator-operator` in `redhat-operator-index` v4.18+; automatic fallback index if missing |
| StorageClass | Auto-detected: `nfs-local-rwx` or `topolvm-provisioner` |

## How it works

```
aap-demo deploy                    aap-demo enable ao
     │                                    │
     ▼                                    ▼
 redhat-operators                  automation-orchestrator ns
 in aap-operator          ──►      + local CatalogSource copy
 (AAP subscription)                + Postgres secrets + StatefulSet
                                   + OLM Subscription (AO operator)
                                   + AutomationOrchestrator CR
```

### MicroShift OLM constraints

The documented install assumes full OpenShift (`openshift-marketplace`). On MicroShift:

| Topic | Full OpenShift default | aap-demo |
|-------|----------------------------------|----------|
| AO catalog | `sourceNamespace: openshift-marketplace` | Local `redhat-operators` CatalogSource in `automation-orchestrator` |
| AO subscription | Same namespace as catalog | `automation-orchestrator` (not `aap-operator`) |
| OperatorGroup | Varies | Empty spec (`AllNamespaces`) — **cannot** share `aap-operator` with AAP's OperatorGroup |
| PostgreSQL | An external or operator-managed database | One `rhel9/postgresql-15` StatefulSet, TLS from service-ca |
| Database secrets | Supplied by the administrator | Created once at install; password reused on re-run |

See [`manifests/README.md`](manifests/README.md) for file-level detail and apply order.

## Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `AO_STORAGE_CLASS` | auto-detected | StorageClass for AO's shared volumes |
| `AO_POSTGRES_STORAGE_CLASS` | `topolvm-provisioner`, else the cluster default unless it is NFS | StorageClass for the PostgreSQL volume |
| `AO_STORAGE_SIZE` | `3Gi` | PostgreSQL volume size for new installs; existing claim template or retained PVC size is preserved |
| `AO_POSTGRES_IMAGE` | AAP's PostgreSQL image | PostgreSQL image; falls back to `registry.redhat.io/rhel9/postgresql-15` |
| `AAP_DEMO_NAMESPACE` | `aap-operator` | Used to derive cluster ingress domain for the AO route |
| `AO_LOW_RESOURCE` | unset | Unset/`1`/`true` selects one backend, UI, and worker replica; set to `0`/`false` for two replicas |
| `FORCE` | unset | Set to `1` or use `--force` to reinstall |
| `AO_REFRESH_CATALOG` | unset | Set to `1` to restart the AO catalog pod before install |
| `AO_INDEX_IMAGE` | auto | Pin operator index image explicitly |
| `AO_FALLBACK_INDEX_IMAGE` | `registry.redhat.io/redhat/redhat-operator-index:v4.22` | GA Red Hat catalog used when the default catalog image is unavailable or lacks AO |
| `AO_OPERATOR_CHANNEL` | `stable` | OLM subscription channel (`early-access` also available in the index) |
| `AO_INSTALL_PLAN_APPROVAL` | `Automatic` | OLM InstallPlan policy; use `Manual` for an explicit review point |
| `AO_PULL_SECRET_NAME` | `automation-orchestrator-pull-secret` | Registry pull secret in AO namespace |
| `AO_CATALOG_TIMEOUT` | `600` | Seconds to wait for AO CatalogSource READY (index pull can be slow) |
| `AO_DISABLE_INDEX_FALLBACK` | unset | Set to `1` to disable automatic fallback index |
| `AAP_OCP_VERSION` | auto-detected | OCP version for default index tag |
| `AO_IMPORT_DEMOS` | `1` | Download and synchronize upstream AO workflow exports after wiring |
| `AO_DEMOS_REPOSITORY` | `https://github.com/ansible-tmm/aap-orchestrator-demos` | Upstream AO workflow repository |
| `AO_DEMOS_REF` | `abcc1a1482a` | Pinned upstream demo commit |
| `AO_LLM_PROVIDER` | `none` (Python); `ollama` (`aap-demo-v1`) | `ollama` (Ollama on this machine), `external`, or `none` |
| `AO_LLM_BASE_URL` | `https://api.openai.com/v1` for external, `http://192.168.127.254:11434/v1` for ollama | OpenAI-compatible endpoint AO calls |
| `AO_LLM_MODEL` | `gpt-6-luna` | External model selected as AO's default after discovery |
| `OLLAMA_MODEL` | the model chosen during `enable ao` | A model already pulled on the host Ollama; saved for later runs. `AO_LLM_MODEL` does not apply to Ollama |
| `AO_SYNC_REPOSITORY` | `https://github.com/RedHatOfficial/aap-demo.git` | Git repository containing the AAP control-plane playbook |
| `AO_SYNC_BRANCH` | `main` | Branch used by the AAP control-plane project |
| `AO_SYNC_API_URL` | internal OpenShift router URL | AO API URL passed to the AAP sync job |

`AO_STORAGE_SIZE` applies to a new PostgreSQL volume. Re-enabling AO does not resize an
existing volume: the StatefulSet claim template is immutable, and an expanded PVC can be
larger than that template. If the StatefulSet is absent but its PVC remains, the retained
PVC's requested size is used. `--force` replaces the database and deletes its data.

When AO and AAP are wired, the addon creates the `AAP Demo Control Plane` AAP project
and `Sync AO Workflows from TMM` job template. The job downloads the pinned workflow
exports from the TMM repository and updates AO through its API. The addon launches this
job through AAP; the local importer remains only as a bootstrap fallback when the AAP
job cannot be launched yet.

The sync processes exports sequentially on `localhost`. Earlier versions added
a local inventory alias for each export, which Controller counted as a separate
automated host. Updating the playbook leaves historical usage records intact.
Check the job host summary for `localhost` after syncing.

### Replica profile

The local development default uses one replica each for the AO backend, UI, and
worker to reduce reserved CPU and memory on CRC/MicroShift:

```bash
aap-demo enable ao                    # default: 1 backend, 1 UI, 1 worker; non-HA
AO_LOW_RESOURCE=1 aap-demo enable ao  # explicit one-replica local mode
AO_LOW_RESOURCE=0 aap-demo enable ao  # opt out to 2 replicas each
```

The setting is applied through the `AutomationOrchestrator` custom resource,
preserves the existing database, and waits for the resource to become healthy.
Changing profiles does not require `FORCE=1`; that flag remains the reinstall
and database-reset path. One-replica mode is intended for local development and
demos, not production or high-availability validation.

### Operator channel

Default channel is **`stable`**. Override if you need the early-access build:

```bash
AO_OPERATOR_CHANNEL=early-access aap-demo enable ao
```

### Catalog fallback

If the default catalog has no usable image or does not expose AO, the script uses the supported GA
`redhat-operators` catalog index for OpenShift 4.22 in the AO namespace. The default subscription
uses the `stable` channel. Override the fallback image when needed:

```bash
AO_FALLBACK_INDEX_IMAGE=registry.redhat.io/redhat/redhat-operator-index:v4.22 aap-demo enable ao
```

Refresh the AO catalog pod:

```bash
AO_REFRESH_CATALOG=1 aap-demo enable ao
# or
./deploy.sh --refresh-catalog
```

## Access

After the instance reconciles:

```bash
kubectl get routes -n automation-orchestrator
kubectl get secret -n automation-orchestrator automation-orchestrator-initial-admin-password \
  -o jsonpath='{.data.password}' | base64 -d; echo
```

Username: **admin**

Connecting AAP (Settings → Automation Orchestrator credential) uses the gateway
route hostname. On CRC/MicroShift that hostname is private; wiring allowlists it
(see [Auto-wiring](#auto-wiring-aap--mcp)), pins it in AO pod `hostAliases`, and
restores the CoreDNS route rewrite when possible.

## Troubleshooting

### `base_url is not permitted by SSRF policy`

AO SSRF re-resolves the AAP integration hostname at request time. On CRC/MicroShift
the gateway host (`aap-<ns>.apps.crc.testing` or `*.nip.io`) is private, and
MicroShift's DNS operator often wipes the CoreDNS rewrite so the name does not
resolve inside AO pods. A failed lookup is reported as SSRF even when the host is
already on `APP_INTEGRATION_URL_ALLOWED_HOSTS`. Using `*.svc.cluster.local` as
`base_url` is separately blocked as Kubernetes internal DNS.

Older AO builds may say `base_url must not resolve to a private, reserved, or
cloud metadata address` for the same class of failure.

Re-run wiring (does not reinstall AO):

```bash
aap-demo wire
```

Or `aap-demo enable ao` on the skip path. That pins route hostnames on AO
backend/worker `hostAliases` (ingress router ClusterIP), restores the CoreDNS
rewrite if missing, and reapplies the allow-list. Then retry the AAP integration
or Launch AAP node. `hostAliases` survive the next DNS-operator reconcile;
re-run `aap-demo wire` after CRC stop/start if the router ClusterIP changed.

### Catalog not READY / `TRANSIENT_FAILURE`

MicroShift requires a **copy** of `redhat-operators` in `automation-orchestrator`. While the
catalog pod pulls the operator index (multi-GB), OLM reports `TRANSIENT_FAILURE` and the pod
may stay `Pending` — this is normal and can take **10+ minutes** on slow networks.

**Prerequisite:** the AAP catalog in `aap-operator` must be `READY` first:

```bash
kubectl get catalogsource redhat-operators -n aap-operator \
  -o jsonpath='{.status.connectionState.lastObservedState}{"\n"}'
aap-demo deploy   # if not READY
```

Check the **AO-local** catalog:

```bash
kubectl get catalogsource redhat-operators -n automation-orchestrator
kubectl get pods -n automation-orchestrator -l olm.catalogSource=redhat-operators
kubectl describe pod -n automation-orchestrator -l olm.catalogSource=redhat-operators
kubectl get events -n automation-orchestrator --sort-by=.lastTimestamp | tail -15
```

Retry with a longer wait:

```bash
AO_CATALOG_TIMEOUT=900 AO_REFRESH_CATALOG=1 aap-demo enable ao
```

### SignatureValidationFailed (MicroShift 4.22+)

MicroShift 4.22+ rejects unsigned `registry.redhat.io` images. **`aap-demo enable ao` does not
SSH to the CRC VM** — run **`aap-demo deploy` first** on the same machine; deploy relaxes
signature policy and waits for the AAP catalog to become `READY`.

**Do not interrupt** a catalog pull that shows `Pulling catalog image...` — the index is
multi-GB and can take several minutes. Only retry after fixing policy or increasing timeout.

```bash
aap-demo deploy
AO_CATALOG_TIMEOUT=900 AO_REFRESH_CATALOG=1 aap-demo enable ao
```

If the catalog pod was restarted mid-pull, force a clean retry:

```bash
AO_REFRESH_CATALOG=1 FORCE=1 aap-demo enable ao
```

### Instance not ready / `SecretTypeInvalid`

The AO operator requires `spec.imagePullSecrets` to be type `kubernetes.io/dockerconfigjson`.
Copying `redhat-operators-pull-secret` can yield an OLM `Opaque` placeholder (`operator: aap`),
which leaves the CR on `ConfigurationValid=False` and no UI/backend pods:

```text
Image pull secret "automation-orchestrator-pull-secret" must be of type
kubernetes.io/dockerconfigjson, got Opaque
```

`aap-demo enable ao` now creates `automation-orchestrator-pull-secret` from
`~/.aap-demo/pull-secret.txt`. To repair a stuck instance without a full reinstall:

```bash
kubectl delete secret automation-orchestrator-pull-secret -n automation-orchestrator
aap-demo enable ao
```

### `constraints not satisfiable` / operator not in catalog

Check packagemanifest in the **AO namespace**:

```bash
kubectl get packagemanifest automation-orchestrator-operator -n automation-orchestrator
kubectl get catalogsource redhat-operators -n automation-orchestrator \
  -o jsonpath='{.spec.image}{"\n"}'
```

Retry with fallback or force:

```bash
aap-demo disable ao
FORCE=1 aap-demo enable ao
```

### `MultipleOperatorGroupsFound` in `aap-operator`

Do **not** install the AO subscription in `aap-operator` (AAP already has an OperatorGroup there).
The addon installs OLM resources in `automation-orchestrator` only. Clean up stray resources:

```bash
kubectl delete subscription,operatorgroup automation-orchestrator-operator -n aap-operator --ignore-not-found
FORCE=1 aap-demo enable ao
```

### Backend migration / `InvalidPasswordError`

Usually a **password drift** between the PostgreSQL user and the connection secrets (e.g. after
upgrading from older `orchestrator-pg-credentials` names). Force reinstall recreates Postgres with
matching secrets:

```bash
FORCE=1 aap-demo enable ao
```

### Backend migration / `database "orchestrator" does not exist`

For AO 2026.8 and later, use the Python CLI (2.0.0rc5 or later). It creates
`orchestrator`, `temporal`, `temporal_visibility` and `execution_plane`.
The older Bash installer creates only the first three. Check `aap-demo version`
and [switch to Python](../../docs/guides/install.md#if-an-older-aap-demo-is-already-on-this-computer)
if it reports 1.x.

If a fresh installation stalled with `SecretNotFound` for
`automation-orchestrator-execution-plane-database`, retry with the existing credentials.
Leave off `--force` to keep the database contents.

```bash
aap-demo enable ao
```

Verify databases:

```bash
kubectl exec -n automation-orchestrator orchestrator-postgres-0 -- psql -U postgres -c '\l'
```

Check migration job logs:

```bash
kubectl logs -n automation-orchestrator -l job-name --tail=50
kubectl get automationorchestrator -n automation-orchestrator -o yaml
```

### Upgrading from a CloudNativePG install

Installs from before ADR-043 keep AO's database in a CloudNativePG cluster. A running one is left as
it is, and `enable ao` prints a note. If AO is not running, `enable ao` stops and says so.
`aap-demo enable ao --force` replaces the database with the new PostgreSQL, which deletes AO's data.
CloudNativePG itself (`cnpg-system`) is left installed.

### PostgreSQL certificate rotation

service-ca renews the PostgreSQL certificate and its CA in place. The liveness probe of
`orchestrator-postgres-0` reloads a renewed certificate soon after the kubelet updates the mounted
Secret. A renewed CA reaches AO the next time you run `aap-demo enable ao`, which copies it and
restarts AO's pods.

service-ca refreshes its CA when less than 13 months of its 26 months remain, and the old CA keeps
working until it expires, so AO keeps connecting in the meantime. Any `aap-demo enable ao` in that
year picks up the new CA. If you rotate the service CA by hand, run `aap-demo enable ao` right after:
a manual rotation stops trusting the old CA at once.

## Related documentation

- ADR: [`docs/adr/017-ao-addon.md`](../../docs/adr/017-ao-addon.md)
- ADR: [`docs/adr/023-addon-auto-wiring.md`](../../docs/adr/023-addon-auto-wiring.md)
- ADR: [`docs/adr/043-ao-postgres-statefulset.md`](../../docs/adr/043-ao-postgres-statefulset.md)
- Manifest index: [`manifests/README.md`](manifests/README.md)
- [Install the operator from the OpenShift CLI](https://docs.redhat.com/en/documentation/automation_orchestrator/2026.8/install-install_the_operator_from_the_openshift_cli)
