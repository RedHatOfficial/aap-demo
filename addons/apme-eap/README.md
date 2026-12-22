# AMCE Playbook Addon

Deploy AMCE (formerly APME) on OpenShift Local (MicroShift) using
**official APME EAP welcome pack Ansible playbooks** executed locally in an isolated Python
virtual environment.

> **Preview:** AMCE is prototype software for the Early Access Program.
> Confidential — Red Hat associate and NDA partner use only.

## Overview

This addon uses the **official APME EAP welcome pack playbooks** executed
locally via `ansible-playbook`. This implementation:

- **Local execution**: Playbooks run in isolated Python venv (no AAP API dependency)
- **KUBECONFIG authentication**: Uses standard kubeconfig for cluster access
- Uses structured Ansible roles from the official APME welcome pack
- Auto-discovers aap-demo environment (no manual configuration)
- Maintains alignment with upstream APME deployment patterns

**Architecture:** The Python launcher (`aap-demo enable amce`) handles environment discovery
and generates the vars file, then invokes official APME playbooks via `ansible-playbook`
in a private Python venv with KUBECONFIG-based authentication.

## Quick Start

### Prerequisites

**System requirements:**

- `kubectl` or `oc`
- `python3` (3.8+)
- AAP execution environment with network access to `get.helm.sh` (the playbook bootstraps a pinned Helm client)
- AAP deployed (`aap-demo deploy`)

The addon builds a portal container from the portal Helm chart's standard RHDH image. It
resolves and validates the APME artifact from the external plugin repository, bakes the six
plugins into that container, and runs `install-dynamic-plugins` against local image paths in the
chart-provided init container.

**Ansible installation** (auto-installed in venv):

- A venv is created at `~/.aap-demo/apme-eap-venv` with full Ansible suite + collections
- Includes kubernetes.core, community.okd, and other required collections
- The playbooks run locally using KUBECONFIG authentication (~150 MB venv)

### No Manual Configuration Required! 🎉

The addon **automatically discovers** your aap-demo environment (KUBECONFIG, cluster domain,
AAP credentials). No manual setup needed!

### Automation Hub

For certified collection access and the repositories **catalog** view, configure hub credentials
**before** or **alongside** the AMCE deploy:

```bash
# console.redhat.com offline token → ~/.aap-demo/galaxy-token
(
  umask 077
  mkdir -p ~/.aap-demo
  read -rs -p "Automation Hub offline token: " hub_token && printf '\n'
  if [[ -n "$hub_token" ]]; then
    touch ~/.aap-demo/galaxy-token && chmod 600 ~/.aap-demo/galaxy-token &&
      printf '%s\n' "$hub_token" > ~/.aap-demo/galaxy-token
  fi
)

# optional external PAH → ~/.aap-demo/pah-config.yml
aap-demo enable amce
```

When credential files exist, amce automatically:

- Configures the rh-certified / validated remotes on AAP natively (no `setup-pah` involved)
- Enables portal `pahCollections` catalog sync
- Seeds APME `/settings/galaxy-servers` with AAP Automation Hub (`{AAP}/api/galaxy/`) + community Galaxy
- Writes literal AAP URLs into portal app-config (fixes `/undefined` navigation from unset `${AAP_HOST_URL}`)

See [collection authentication](../../docs/collection-authentication.md).

### Deploy

The supported launcher for this addon is the v1 command:

```bash
aap-demo-v1 enable apme-eap
```

The default uses the verified preloaded portal image from Quay and requires
read-only pull credentials. The native launcher (`aap-demo enable amce`) reads
`AMCE_QUAY_USERNAME` and `AMCE_QUAY_PULL_TOKEN` (preferred) or the legacy `APME_QUAY_*`
names; the v1 launcher reads the `APME_QUAY_*` / `QUAY_*` names as before. Both honor an
auth file: `AMCE_PRELOADED_IMAGE_AUTH_FILE` / `APME_PRELOADED_IMAGE_AUTH_FILE`. With
credentials, the installer creates `automation-portal-pull-secret` for the cluster; set
`AMCE_PRELOADED_IMAGE_PULL_SECRET` (or `APME_PRELOADED_IMAGE_PULL_SECRET`) to choose its
name.

The native launcher resolves the image reference environment first:
`AMCE_PRELOADED_IMAGE_REF` (or `APME_PRELOADED_IMAGE_REF`), then the saved vars file,
then `defaults.yml`. A `@sha256:` digest or a verified immutable tag
(`apme-<source-sha>-<pack-sha>-<build-input>[-arch]`, published by the image workflow)
pins an exact image; an architecture-suffixed tag that does not match the cluster nodes
fails before any cluster change.

To build the portal image locally from the verified artifact instead, clear the
image reference before running the launcher:

```bash
AMCE_PRELOADED_IMAGE_REF="" aap-demo enable amce
# v1 launcher:
APME_PRELOADED_IMAGE_REF="" aap-demo-v1 enable apme-eap
```

This will:

1. Check system prerequisites (kubectl, skopeo, helm, podman) — fails with install
   guidance when one is missing instead of auto-installing it
2. Create venv with full Ansible + collections (if not exists)
3. Auto-discover your aap-demo environment (KUBECONFIG, cluster domain, AAP route/credentials)
4. Configure the AAP hub remotes when `~/.aap-demo/galaxy-token` or `pah-config.yml` exists
5. Generate playbook variables from `~/.local/state/aap-demo/addons/apme-eap/vars.yml` and the discovered environment
6. Validate the selected portal image, or build it locally with the verified APME plugins, and run the portal Helm chart
7. Seed AMCE galaxy servers from AAP (+ external PAH when configured) and enable PAH catalog sync

**Authentication:** The playbooks use KUBECONFIG (client certificate auth) to interact with
the cluster. The `K8S_AUTH_KUBECONFIG` environment variable is set automatically by the
launcher.

**First run** takes longer (~2-3 minutes) to set up the virtual environment and install
Ansible collections. Subsequent runs reuse the existing venv and are faster.

### Check Status

```bash
aap-demo status        # Shows AMCE in addons section
kubectl get pods -n apme
kubectl get route -n apme
```

### Undeploy

```bash
aap-demo disable amce
```

This removes the AMCE namespace and generated vars file but preserves GitHub credentials
and the virtual environment for future use.

**Clean re-test cycle** (remove saved GitHub creds and private key):

```bash
aap-demo disable amce --purge-creds
# or non-interactive:
AMCE_PURGE_CREDS=true aap-demo disable amce
```

When run interactively, disable also prompts to remove saved credentials.

**To completely remove everything** (including venv):

```bash
aap-demo disable amce --purge-creds
rm -rf ~/.aap-demo/apme-eap-venv
```

## Architecture

### Welcome Pack Roles

The addon uses these roles from the official APME welcome pack:

1. **openshift_apme_setup** - Creates namespace and scaffolder ConfigMap
2. **apme_pah_integration** - native PAH remotes, PAH catalog sync flags, APME galaxy seeding
3. **aap_apme_prerequisites** - Creates AAP OAuth app, generates API token
4. **apme_image_build** - Resolves the verified upstream plugin artifact and bakes all six
   plugins into the portal container image
5. **apme_helm_values** - Fetches pinned portal chart defaults (`helm show values`), injects
   local baked-plugin entries, renders a small overlay, and writes
   `.rendered/portal-chart-values.yaml` plus `.rendered/portal-apme-overlay.yaml` (no vendored
   monolith values file)
6. **apme_scm_secrets** - Creates GitHub OAuth/App secrets (optional)
7. **portal_helm_install** - Installs Red Hat Developer Hub Helm chart
8. **apme_gateway_helm** - Installs APME gateway Helm chart

### Deployment Flow

```
aap-demo enable amce (Python launcher)
    ↓
Environment auto-discovery:
  - KUBECONFIG from CRC
  - OpenShift API URL
  - AAP route and credentials
  - Cluster architecture (x86/ARM)
    ↓
Generate per-run vars, merged from:
  ~/.aap-demo/apme-eap/vars.yml + discovered environment
    ↓
ansible-playbook playbooks/deploy_apme_portal.yml
    ↓
Roles execute in sequence:
  1. openshift_apme_setup
  2. apme_pah_integration (native PAH remotes + galaxy facts)
  3. aap_apme_prerequisites
  4. apme_image_build (resolve artifact + bake portal image)
  5. apme_helm_values (`helm show values` + inject + overlay; substitutions on overlay only)
  6. apme_scm_secrets (if enabled)
  7. portal_helm_install
  8. apme_gateway_helm
  8. post_tasks: seed AMCE galaxy servers + portal rollout
```

## Configuration

### Auto-Discovered Values

The Python launcher automatically discovers:

- **openshift_api_url** - From kubeconfig
- **openshift_cluster_domain** - From console route or AAP route
- **aap_host** - From AAP route in aap-operator namespace
- **aap_username** - Fixed: `admin`
- **aap_password** - From AAP secret
- **openshift_project_name** - Fixed: `apme`

The discovered values merge with your user-editable `~/.aap-demo/apme-eap/vars.yml`
into a per-run vars file that is removed after the deploy.

### GitHub Integration (Manual Configuration)

To enable repository quality scanning, edit your user vars file:

```bash
vim ~/.aap-demo/apme-eap/vars.yml
```

Uncomment and fill in the GitHub section:

```yaml
configure_github_secrets: true
github_oauth_client_id: "YOUR_OAUTH_CLIENT_ID"
github_oauth_client_secret: "YOUR_OAUTH_CLIENT_SECRET"
github_app_id: "YOUR_APP_ID"
github_app_client_id: "YOUR_APP_CLIENT_ID"
github_app_client_secret: "YOUR_APP_CLIENT_SECRET"
github_app_private_key_path: "/path/to/private-key.pem"
github_token: "YOUR_PERSONAL_ACCESS_TOKEN"
```

Then re-run:

```bash
aap-demo enable amce
```

### GitHub catalog org (Sync Now)

When GitHub integration is enabled, the portal crawls one GitHub **organization** for **Git Repositories → Sync Now**.

The org is **not** prompted for: the v1 interactive GitHub wizard was removed together with
the bash launcher. `apme_github_catalog_org` comes from `addons/apme-eap/defaults.yml`
(default `Automation-Portal-ACME`) and can be overridden in `~/.aap-demo/apme-eap/vars.yml`.
Legacy wizard state in `~/.aap-demo/apme-eap-github-creds.yml` is only touched by
`aap-demo disable amce --purge-creds`, which removes it.

**No sync without credentials:** If you skip GitHub setup, `configure_github_secrets: false` and
the portal Helm values omit the GitHub catalog provider (`github: []`). The default org in
`defaults.yml` is a prompt/template example only—not an active crawl target.

GitHub **App** or **Personal access token** settings follow the same path: configure them in
`addons/apme-eap/defaults.yml` or `~/.aap-demo/apme-eap/vars.yml` before enabling. The
launcher itself only prompts for the Quay read-only token when it must resolve or build
the portal image.

### RHDH hub image tag

The RHDH hub container tag defaults to **`1.10`** in `addons/apme-eap/defaults.yml`
(`rhdh_image_tag`). Override in `~/.aap-demo/apme-eap/vars.yml` and re-run
`aap-demo enable amce`. The standalone portal addon reads the same default for its ARM
profile (`DEFAULT_RHDH_TAG` env still overrides). Policy and architecture split (registry vs tag)
are documented in [ADR-019](../../docs/adr/019-apme-playbook-addon.md) (**Supported RHDH hub
version**).

### Add repository and AI (defaults)

By default the portal enables **Add repository** (`apme_add_repository_button_enabled: true`),
**AI remediation UI** (`apme_enable_ai: true`), and the gateway runs **Abbenay** with a bootstrap
Helm provider (configure real LLM providers in **Git Repositories → Modernization settings → AI
providers** after deploy). The register-git scaffolder uses a single **GitHub repository URL**
field (`GitHubRepoUrlField`).

To disable the Add repository button or AI UI without editing templates, set in `~/.aap-demo/apme-eap/vars.yml`:

```yaml
apme_add_repository_button_enabled: false
apme_enable_ai: false
```

Then run `aap-demo enable amce` again.

**Note:** Chart 0.1.10 requires at least one `abbenay.providers` entry at install; the bundled
`bootstrap-placeholder` Ollama stub satisfies validation only. On each enable,
`apme_gateway_helm` applies the flat template
[`abbenay-config.yaml.j2`](playbooks/roles/apme_gateway_helm/templates/abbenay-config.yaml.j2)
(includes `chat: true` for [apme#755](https://github.com/ansible/apme/issues/755)).
**Re-enable resets Ansible Modernization Content Engine AI settings** (portal-configured providers
are cleared); see [ADR-047](../../docs/adr/047-apme-abbenay-bundled-config.md).

For detailed GitHub setup instructions, see the
[APME EAP welcome pack documentation](https://drive.google.com/drive/folders/146Yc3TDKgX0l7k1etdJVXZ2NqhBvPuqr).

### Advanced Configuration

Edit `~/.aap-demo/apme-eap/vars.yml` to customize:

- **apme_source_repo** - External GitHub repository for the verified plugin artifact (default: `ansible/ansible-rhdh-plugins`)
- **apme_source_ref** - `latest`, a packaging workflow SHA, `run:<id>`, or `plugin:<full-sha>`; empty uses `latest`
- **apme_source_artifact_name** - Optional exact GitHub Actions artifact name
- **apme_pack_format** - Artifact format, `oci` or `npm` (default: `oci`)
- **apme_pah_run_setup_pah** - Configure the rh-certified/validated remotes when
  `~/.aap-demo/galaxy-token` exists (default: `true`)
- **apme_pah_seed_apme_galaxy_servers** - POST AAP/community galaxy servers to AMCE gateway (default: `true`)
- **apme_pah_collections_enabled** - `auto` | `true` | `false` for portal PAH catalog sync (default: `auto`)
- **portal_helm_chart_version** - Override RHDH chart version (default in `defaults.yml`: `2.2.10`)
- **rhdh_image_tag** - RHDH hub image tag (default in `defaults.yml`: `1.10`)
- **apme_helm_chart_version** - Override APME gateway chart version
- **devspaces_base_url** - Enable "Open in DevSpaces" actions

### Container image and external plugin artifacts

The addon resolves the verified six-plugin artifact from
`ansible/ansible-rhdh-plugins` and builds a portal container with `Containerfile.ci`. The
archive exists only in a transient build directory; it is not checked into this repository and
is never pushed to the cluster as a separate runtime plugin image. The finished portal image is
the only image deployed by the portal chart.

For an exact replay, set `apme_source_ref` to `run:<id>` from the published build summary.
Use `plugin:<full-sha>` to select an early-access plugin revision when exactly one run matches.
A bare SHA selects the most recent successful dispatch at that packaging commit. To select a
specific successful artifact from the latest run, set `apme_source_artifact_name`.

When troubleshooting a failed enablement, check the APME deployment report for the first
registry or portal error, then verify the archive and portal rollout:

```bash
kubectl get pods -n apme
kubectl rollout status deployment/redhat-rhaap-portal -n apme
```

The addon also uses explicit boolean comparisons for standalone Ansible `when` expressions and
`kubectl exec` for gateway seeding. These choices keep the playbooks compatible with the strict
conditional handling in newer Ansible releases and avoid the unavailable `kubernetes.core.k8s_exec`
client path in the AMCE execution environment.

If image build fails, verify Podman connectivity to the local image registry and that `GH_TOKEN`
or `GITHUB_TOKEN` can read Actions artifacts from the configured source repository.

## Differences from the v1 Bash Addon

The v1 bash launcher (`deploy.sh` + `lib.sh`) was removed in the AMCE rebrand work;
enable/disable now runs natively in Python. What the migration changed:

| Feature | v1 Bash Addon (removed) | Current addon |
|---------|-------------------------|---------------|
| Implementation | Pure bash (~1,180 lines) | Python launcher + Ansible playbooks |
| Upstream alignment | Custom logic | Official APME welcome pack roles |
| Configuration | Hardcoded in script | `defaults.yml` + user vars (editable) |
| Maintainability | Single script | Structured roles |
| Prerequisites | kubectl, helm, gh (auto-installed) | kubectl, skopeo, helm, podman (checked, not installed) |
| Plugin delivery | Pre-built portal hub image | CI-built images resolved from GitHub Actions |
| Windows | WSL2 guidance | Not supported: the Ansible control node is macOS/Linux only |

## File Structure

```
addons/apme-eap/
├── defaults.yml                  # Default configuration
├── requirements.yml              # Ansible collection dependencies
├── README.md                     # This file
├── playbooks/
│   ├── deploy_apme_portal.yml    # Main deployment playbook
│   ├── tasks/
│   └── templates/
├── roles/
│   ├── openshift_apme_setup/
│   ├── aap_apme_prerequisites/
│   ├── apme_helm_values/         # fetch chart values, inject plugins, portal-apme-overlay.yaml.j2
│   ├── apme_scm_secrets/
│   ├── portal_helm_install/
│   └── apme_gateway_helm/
└── plugin_packs/                 # Documentation for transient external artifact staging
```

## Container plugin architecture

The standard portal chart runs `install-dynamic-plugins` against local plugin paths already
present in the finished portal image. The chart overlay keeps `dynamic.includes` empty so the
init container does not fetch unrelated plugin bundles from an external registry.

### Portal Helm values (dynamic)

At install time, **portal_helm_install** passes two values files to Helm (later files win on
conflicts):

1. `.rendered/portal-chart-values.yaml` — output of `helm show values` for
   `portal_helm_chart_version`, plus Ansible injection of local APME plugin entries after each
   `backstage-community-plugin-rbac` line in that file (Quay disable remains in chart defaults 2.2.10+ and in the overlay).
2. `.rendered/portal-apme-overlay.yaml` — copied from
   `roles/apme_helm_values/files/portal-apme-overlay.yaml.template` with placeholder substitution

Playbook substitutions (GitHub catalog org, SSL bypass, hostAliases, and so on) target the
overlay only. Override `portal_helm_chart_version` in `defaults.yml` or
`~/.aap-demo/apme-eap/vars.yml`, then redeploy; re-run the parity check after major chart bumps.

## Troubleshooting

Quick fixes below; root causes and anti-patterns are documented in the deployment history.

### Git Repositories catalog: blank page or `scrollWidth` TypeError

**Symptom**: `/self-service/repositories/catalog` shows
`Cannot read properties of null (reading 'scrollWidth')` or a blank table.

**Cause**: Two issues can affect Git Repositories:

1. **Init copied `/pre-installed/` then ran `install-dynamic-plugins`**, which removed APME
   plugins during cleanup (GitHub sign-in fallback). Init must only run
   `install-dynamic-plugins` — do not copy `/pre-installed/dynamic-plugins-root/` first.
2. **Catalog table (`@material-table/core` + React 18)**: `scrollWidth` TypeError on
   `/self-service/repositories/catalog`. Init patches served `dist-scalprum` bundles after
   install (not the full plugin source tree).

**Runtime plugin locations**:

| Path | Role |
| ---- | ---- |
| `registry.aap-demo-registry.svc.cluster.local:5000/apme` | In-cluster OCI registry |
| `/opt/app-root/src/dynamic-plugins-root/` | Writable volume populated by the chart init container |

**Solution**: Redeploy with current `apme-eap` playbooks so the chart init container reruns
`install-dynamic-plugins`. Hard-refresh the browser after redeploy so cached chunks are not reused.

### Git Repositories: `NotImplementedError: apiRef{plugin.apme.api}`

**Symptom**: Git Repositories or Self Service pages throw `No implementation available for apiRef{plugin.apme.api}`.

**Cause**: `ansible.plugin-backstage-apme` exports two API factories. Config must register both
`apmeApiFactory` (core APME client API) and `gitRepositoriesExtensionsApiFactory` (catalog UI
extensions). Registering only the extensions factory leaves `plugin.apme.api` unbound.

**Solution**: Redeploy with current `apme-eap` playbooks (overlay registers both
factories). Hard-refresh the browser after redeploy.

### Python venv creation fails

**Symptom**: `python3 not found` or venv module errors

**Solution**:

```bash
# macOS
brew install python3

# Verify
python3 --version  # Should be 3.8 or later
```

### Ansible collection missing

**Symptom**: `ERROR! couldn't resolve module/action 'kubernetes.core.k8s'`

**Cause**: Virtual environment was corrupted or collections install failed

**Solution**:

```bash
# Remove and recreate venv
rm -rf ~/.aap-demo/apme-eap-venv
aap-demo enable amce  # Will recreate venv
```

### Playbook fails with "AAP route not found"

**Symptom**: `AAP route not found. Deploy AAP first`

**Solution**: Deploy AAP before enabling this addon:

```bash
aap-demo deploy
aap-demo status  # Verify AAP is running
aap-demo enable amce
```

### OAuth app creation fails

**Symptom**: Playbook fails during `aap_apme_prerequisites` role

**Solution**: Check AAP credentials:

```bash
kubectl get secret -n aap-operator <aap-cr-name> -o jsonpath='{.data.admin_password}' | base64 -d
# Verify password works by logging into AAP web UI
```

### OAuth login fails on CRC or MicroShift

The portal uses the external HTTPS AAP route for browser access. On CRC, its
backend uses `http://<aap-route>` for the in-cluster token exchange and
receives a `hostAliases` entry for the AAP Service. On MicroShift, `nip.io`
routes continue to use HTTPS through the router and receive router aliases for
the AAP and registry routes. This applies to the default `apps.crc.testing`
domain and `nip.io` routes respectively.

If login still fails, check the generated values and portal environment:

```bash
kubectl exec deploy/redhat-rhaap-portal -n apme -- \
  printenv AAP_HOST_URL
kubectl get deploy redhat-rhaap-portal -n apme \
  -o jsonpath='{.spec.template.spec.hostAliases}'
```

### Portal image pull or plugin initialization fails

**Symptom**: Portal pod stays in `ImagePullBackOff`

**Solution**:

1. Verify the finished portal image is present in the configured image registry.
2. Check that the image build used the intended external source and artifact name.
3. Re-deploy: `aap-demo enable amce`

### Helm bootstrap

**Symptom**: Playbook fails with `Failed to find required executable 'helm'` or `helm: command not found`

**Solution**: Re-run enable. The AAP job downloads the pinned Helm client
into its writable `/tmp` area; no Windows or host Helm installation is
required.

```bash
aap-demo enable amce
```

The selected AAP execution environment must be able to reach `https://get.helm.sh`.

### Helm timeout

**Symptom**: Helm install times out waiting for pods

**Solution**:

```bash
# Check pod status
kubectl get pods -n apme

# Check events
kubectl get events -n apme --sort-by='.lastTimestamp'

# Common fix: resource constraints
kubectl describe pod -n apme <pod-name>
```

### GitHub secrets not working

**Symptom**: Repository registration fails or Quality tab missing

**Solution**:

1. Verify secrets-scm exists: `kubectl get secret secrets-scm -n apme`
2. Check secret keys: `kubectl get secret secrets-scm -n apme -o jsonpath='{.data}' | jq 'keys'`
3. Re-enable with `configure_github_secrets: true` in vars file
4. Redeploy: `aap-demo enable amce`

## Post-Deployment Steps

### 1. Verify Deployment

**ARM (RHDH portal)**:

```bash
kubectl get route -n apme
# Open the route URL in browser
```

**x86 (AMCE gateway)**:

```bash
kubectl port-forward -n apme deploy/apme-gateway 8080:8080
# Open http://localhost:8080
```

### 2. Sign In

Use AAP admin credentials (same as AAP web UI).

### 3. Register Repository

1. Navigate to **Self-service** → **Register Git repository**
2. Select owner/org and repository
3. Confirm default branch
4. Verify repository appears in catalog

### 4. Run Quality Scan

1. Open registered repository
2. Select **Quality** tab
3. Start scan → Generate fixes → Push branch → Create PR

## Advanced Topics

### Using a Different Plugin Build

Set `apme_source_ref` to `run:<id>` for exact replay, or set `apme_source_artifact_name` to an
exact artifact from the selected successful GitHub Actions run, then re-enable the addon.

### Debugging Playbook Execution

Run the playbook with verbose output:

```bash
cd addons/apme-eap
ansible-playbook playbooks/deploy_apme_portal.yml \
  -e @~/.aap-demo/apme-eap/vars.yml \
  -vvv
```

### Manual Playbook Execution

You can run the playbook directly without the launcher:

```bash
cd addons/apme-eap

# Edit your user vars file manually
vim ~/.aap-demo/apme-eap/vars.yml

# Run playbook
ansible-playbook playbooks/deploy_apme_portal.yml \
  -e @~/.aap-demo/apme-eap/vars.yml \
  -e @defaults.yml
```

## References

- [APME EAP Welcome Pack](https://drive.google.com/drive/folders/146Yc3TDKgX0l7k1etdJVXZ2NqhBvPuqr) -
  Official APME deployment documentation
- [aap-demo Documentation](../../docs/FULL-README.md) - Main aap-demo documentation
- [APME GitHub Repository](https://github.com/ansible/apme) - APME source code
- [APME Plugins Repository](https://github.com/ansible/ansible-rhdh-plugins) - RHDH plugins for APME
<!-- markdownlint-disable MD013 -->
