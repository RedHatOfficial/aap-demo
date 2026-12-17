# Product Demos Base Addon

This native Python add-on installs the foundation for Ansible Product Demos (APD) in your AAP environment.

## What it Creates

- **Organization**: "Ansible Product Demos (APD)" — created by the install job dispatch
- **Bootstrap project**: "APD Bootstrap Project" (Default org) — SCM source for `install-apd.yml`
  and domain `setup_demo.yml` runs
- **APD project**: "Ansible Product Demos" (APD org) — created inside the APD organization by the install job
- **Execution Environment**: Product Demos EE (`quay.io/ansible-product-demos/apd-ee-27:latest`)
- **Inventory**: "Ansible Product Demos Inventory"
- **Credentials**:
  - AAP Credential (for managing AAP itself)
  - Galaxy/Automation Hub credentials (requires configuration)
  - Machine credential (SSH/WinRM, requires configuration)
  - OpenShift credential (requires configuration)
  - AWS credential (requires configuration)
- **Job Templates**:
  - "APD | Single demo setup" - Configure one demo category at a time
  - "APD | Multi-demo setup" - Configure multiple demo categories

## Usage

### Installation

Install the five default domains together, with Satellite available as an opt-in.

```bash
aap-demo enable product-demos   # base + linux, windows, network, cloud, openshift (Satellite opt-in)
```

Or install the foundation only (required automatically by domain addons):

```bash
aap-demo enable product-demos-base
```

Or install a single domain:

```bash
aap-demo enable product-demo-linux
```

### Requirements

Use a running, licensed AAP deployment and `kubectl` with access to the cluster. AAP needs
network access to sync the Product Demos repository and pull the execution environment image
from quay.io.

### Configuration

After installation, you'll need to configure some credentials in the AAP UI:

1. **Galaxy/Automation Hub Tokens** (optional)
   - Set `GALAXY_TOKEN_FILE` to an existing offline token file or use the `galaxy-token` entry
     in the aap-demo credential store. The installer updates these credentials after the APD install job completes.
   - You can also update "Automation Hub Certified Content" and "Automation Hub Validated Content" in the AAP UI.

2. **Machine Credential** (for connecting to managed nodes):
   - Update "APD Machine Credential"
   - Add SSH keys and/or passwords for your target systems

3. **Cloud Credentials** (optional, for cloud demos):
   - Update "AWS" credential with your AWS access keys
   - **OpenShift Credential** is auto-configured for local MicroShift when Product Demos wiring runs.
   - **AAP Credential** is auto-configured to the in-cluster gateway when wiring runs.

### Custom Repository

To use a forked or customized version of product-demos:

```bash
PRODUCT_DEMOS_REPO=https://github.com/myorg/product-demos \
PRODUCT_DEMOS_BRANCH=custom \
  aap-demo enable product-demos-base
```

### Removal

Before disabling the base, disable the aggregate and any domains you enabled individually.

```bash
aap-demo disable product-demos
aap-demo disable product-demo-linux
aap-demo disable product-demo-windows
# ... disable all enabled domains
aap-demo disable product-demos-base
```

The command removes each add-on from local settings. Follow the command's guidance in the AAP UI
to remove the APD resources.

## Architecture

aap-demo targets **AAP 2.7 only**. The installer does not discover the AAP version at runtime.

1. Creates a **bootstrap project** in the Default organization, synced from ansible/product-demos
2. Overlays `install-apd-aap-demo.yml` on the controller task pod (no gateway version ping) and
   patches `install-apd.yml` for manual runs
3. Pins `_aap_version: "2.7"` and the Product Demos EE image in job template extra_vars
4. Runs the install job inside the Product Demos EE via AAP job template
5. The install job creates the **APD organization**, its own "Ansible Product Demos" project,
   inventory, credentials, and setup job templates

The bootstrap project and the APD org project both clone the same upstream repository but serve
different roles: bootstrap is the SCM source for installer and domain-setup jobs in Default org;
the APD org project is managed by APD dispatch for demo content.

**Ephemeral patch:** The `install-apd.yml` patch is written directly into the synced project
directory on the controller task pod. The bootstrap project uses AAP's `scm_clean` setting,
so every subsequent sync removes the previous overlay before fetching upstream content; the
installer then reapplies the patch. If a sync fails, the command reports the status and links to
the relevant project or project update record. Re-run `aap-demo enable product-demos-base` to
re-sync, re-patch, and reinstall.

Upstream `install-apd.yml` queries `/api/gateway/v1/ping/` to set `_aap_version` for generic
installs. aap-demo replaces that with a pinned version because the deployed platform is always
2.7 and the EE is registered explicitly (`PRODUCT_DEMOS_EE`). Setting `_aap_version` in job
extra_vars alone is not sufficient — the patched playbook file is required.

See [`patches/install-apd.yml`](patches/install-apd.yml) for the upstream PR candidate that adds
`when: _aap_version is not defined` to the ping task.

All six domain add-ons use native Python to launch their AAP job templates. The Product Demos
execution environment provides `infra.aap_configuration` when AAP runs `setup_demo.yml`.

## Troubleshooting

### AAP Controller API is still starting

On a fresh deployment, the Controller API may still be starting even after the pods look healthy.
The installer waits for the API to return the Default organization. Adjust the wait with
`APD_API_WAIT_ATTEMPTS` and `APD_API_WAIT_DELAY`. If the wait times out, check the deployment.

```bash
aap-demo status
aap-demo diagnose
```

Wait until AAP finishes reconciling, then re-run `aap-demo enable product-demos`.

### Bootstrap project sync does not complete

The addon explicitly starts an SCM update for the bootstrap project, then waits
up to five minutes for AAP to report `successful`. If the sync fails, the
command reports the status and links to the relevant AAP record. Check that the
controller can reach the configured repository and that the branch exists.

For slower or constrained environments, adjust the polling window:

```bash
APD_PROJECT_SYNC_ATTEMPTS=120 APD_PROJECT_SYNC_DELAY=5 \
  aap-demo enable product-demos
```

### License is missing / cannot launch installer jobs

AAP will not launch jobs until a subscription is attached. A destroy/redeploy clears the previous
license. Log into the AAP UI (`aap-demo status` prints the URL and admin password), open
**Settings → Subscription**, and register a developer/trial subscription or upload a manifest.
Then re-run:

```bash
aap-demo enable product-demos
```

After the subscription check passes, the installer can reuse bootstrap resources from previous runs.

### Job template creation fails (`Playbook not found for project`)

AAP 2.7 validates job template playbooks against the project's SCM playbook index
(`playbook_files`). The installer copies the aap-demo overlay `install-apd-aap-demo.yml` onto
the controller task pod, then registers it in the project catalog.

Rerun the base install to apply and register the overlay.

```bash
aap-demo enable product-demos-base
```

Or use the upstream playbook name (patched on disk, version ping skipped via extra vars):

```bash
APD_INSTALL_PLAYBOOK=install-apd.yml aap-demo enable product-demos-base
```

### Version ping timeout (`Query AAP version from the API`)

If a job fails pinging `https://…nip.io/api/gateway/v1/ping/` from inside a job pod, the
bootstrap project is still using upstream `install-apd.yml` (no skip) or the job template
playbook is not `install-apd-aap-demo.yml`.

The installer applies `install-apd-aap-demo.yml` on the **controller task pod** before it
launches the job with `_aap_version: "2.7"` in extra vars.

If an install job still hits this task:

1. Confirm **APD | Install Base Resources** uses playbook `install-apd-aap-demo.yml` (not
   `install-apd.yml`).
2. Re-run `aap-demo enable product-demos-base` on the latest branch (do not manually sync the
   bootstrap project in the UI first).
3. Confirm installer credential **APD Installer - AAP Admin** uses `http://` route hostname on
   CRC/MicroShift (`…nip.io`), not `https://`.

### Cannot clone repository

- Check network connectivity
- Verify the repository URL and branch exist
- For private forks, ensure git credentials are configured

### Image pull failures

Check that your cluster can reach the public APD execution environment image at
`quay.io/ansible-product-demos/apd-ee-27:latest`.

### Playbook execution fails

- Open the failed job in AAP and inspect its output
- Verify AAP is fully deployed and accessible
- Check AAP admin credentials are correct

### Duplicate Ansible Product Demos project / domain setup fails

If `setup_demo.yml` fails with `projects/?name=Ansible+Product+Demos returned 2 items,
expected 1`, the Default org has a stray project with the same name as the APD org project.

Rerun `aap-demo enable product-demos` or a single domain add-on. The base setup removes duplicate
projects in the Default organization. The bootstrap SCM project is named
**APD Bootstrap Project** to avoid colliding with the APD org project.

### Satellite domain fails after bulk install

The Satellite domain creates demo templates but **SETUP | Satellite** calls your Satellite API
using placeholder credentials until you update them. That failure is expected without a real
Satellite server.

Update credentials and re-run setup — see [`../product-demo-satellite/README.md`](../product-demo-satellite/README.md).

## Related Addons

Domain-specific addons that depend on this base:

- `product-demo-linux` - RHEL and Linux automation demos
- `product-demo-windows` - Windows Server automation demos
- `product-demo-network` - Network automation demos
- `product-demo-cloud` - Cloud provisioning demos
- `product-demo-openshift` - OpenShift automation demos
- `product-demo-satellite` - Red Hat Satellite demos

## Resources

- [Ansible Product Demos Repository](https://github.com/ansible/product-demos)
- [APD Documentation](https://ansible.github.io/product-demos/)
