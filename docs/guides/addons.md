---
type: Guide
title: Add-ons
description: Fleet machines, product demos and Automation Orchestrator in the new command, and where the other extras still live.
tags: [addons, fleet, eda, ao]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Add-ons

Add-ons are optional extras on top of AAP: monitoring, a self-service portal, demo job
templates, a local model, and practice machines.

In an interactive terminal, `aap-demo enable` shows the current installation
stage and elapsed time. Stages appear as the installer reaches them. For
example, Product Demos shows each selected domain and Fleet shows the import
step only when you request an import. A dependency can report progress under
its parent step. Use `--output basic` for a plain log. Quiet and structured
output omit the checklist.

## Check capacity before installing several add-ons

The [default cluster size](../reference/settings.md#cluster-size) is a starting
point. A rolling update can temporarily need both the old and new pods.
Check that your context points to the local cluster before inspecting the node.

```bash
kubectl config current-context
kubectl describe node
kubectl get pods -A --field-selector=status.phase=Pending
kubectl get events -A --field-selector=reason=FailedScheduling
crc status
```

If events show `Insufficient cpu`, check CPU requests under **Allocated resources**.
Wait for active jobs to finish before resizing. On one ARM64 MicroShift lab
with AAP 2.7, AO, Portal and other add-ons, requests reached 98% of eight CPUs.
Twelve CPUs and 24 GiB of RAM allowed the updates to finish. Check that your
host can spare the extra CPUs. To apply that example to an existing local VM,
finish active jobs first. The restart interrupts all services.

```bash
crc config set cpus 12
aap-demo config set crc.cpus 12
aap-demo stop
aap-demo start
kubectl get nodes -o custom-columns=NAME:.metadata.name,CPU:.status.capacity.cpu
kubectl get deployments,statefulsets -A
aap-demo status
```

Wait for the application replicas to become ready before signing in.
For image pull or disk pressure problems, check the filesystem that holds
the images. On the MicroShift VM, run `df -h /var/lib/containers` and
`sudo vgs` from the VM shell. The example lab had a 120 GB virtual disk
but only 40 GiB on the root filesystem. Growing that filesystem to 56 GiB
used free space in the existing volume group. Leave room for persistent
volumes when planning storage.

## AMCE portal (formerly APME)

Run the following commands on macOS or Linux with the CLI, kubectl, and access to
the same cluster.

```bash
aap-demo enable amce
aap-demo status amce
aap-demo disable amce
```

Enable installs Ansible in a private environment and deploys the portal and gateway
to the `apme` namespace. Disable removes the owned namespace and leaves the shared
registry available. Use `disable amce --purge-creds` to remove the saved GitHub
credentials and private key. See the [AMCE guide](../../addons/apme-eap/README.md)
for registry, pull-secret, and portal configuration.

## Monitoring

The Python command can install a small, AAP-focused Prometheus and Grafana stack:

```bash
aap-demo enable monitoring
aap-demo status monitoring
aap-demo disable monitoring
```

See the [monitoring guide](../monitoring.md) for dashboards, resource cost, and the
credential-file location. `prometheus` is accepted as an alias for `monitoring` by the
Python command.

## OPA Policy as Code

The Python v2 command can install Open Policy Agent and configure AAP Policy as Code:

```bash
aap-demo enable opa
aap-demo disable opa
```

Enable creates the OPA Deployment, Service, and Route, configures AAP's policy settings, and creates these job
templates: **OPA | Load Example Policies**, **OPA | Test Policies**, **OPA | Clear Policies**, and
**OPA | Demo Policy**. Launch **OPA | Load Example Policies** in AAP to load the upstream example policies.

The native command continues to accept `OPA_VERSION`, `OPA_REPO`, and `OPA_MANIFEST_REF`. It records the addon in
the Python `addons.enabled` setting only after enable finishes. To use the older shell implementation explicitly,
run `aap-demo-v1 enable opa`.

`aap-demo status` reports MCP Server as enabled when it is recorded in settings or when
its custom resource or deployment is detected in the AAP namespace. The label identifies
the source; it does not indicate readiness. Check the namespace's pod counts or run
`kubectl get deployment aap-mcp-server -n aap-operator` to check the deployment. If the
resource check fails, status reports MCP as unknown rather than disabled.
When enabling AO, the command reuses an existing MCP Server and records it in settings.
If it cannot check for an existing server, it stops and asks you to resolve access first.

## Practice machines (Fleet)

The new command can add small Linux machines that show up as hosts in AAP. They run inside the same local cluster.

```bash
aap-demo enable fleet
aap-demo fleet list
aap-demo fleet add --os ubi9
aap-demo fleet remove fleet-ubi9
aap-demo disable fleet
aap-demo fleet destroy
```

`enable fleet` creates two machines by default, `fleet-ubi9` and `fleet-ubi10`, and registers them in AAP.
Registering needs a [subscription](subscription.md) in AAP. Without one, use `aap-demo enable fleet --no-import`.
Add `--no-import` if you want the machines without that registration.

`disable fleet` turns the machines off and leaves the registration in place. `fleet destroy` removes both.

### Accessing the machines

Every machine is a pod that runs `sshd` ([ADR-037](../adr/037-fleet-systemd-nodes.md)), fronted by a Service in
the `fleet` namespace. There are three ways in, depending on where you are.

**Root shell from your terminal.** `aap-demo fleet list` names the machines, and the pods carry those names.
Pod names change whenever the machines are recreated, so copy the current one:

```bash
kubectl get pods -n fleet
kubectl exec -it fleet-ubi9-6757d5bd66-96wg9 -n fleet -- /bin/bash
```

`kubectl` defaults to the `node` container and drops you in as `root`; `oc` works the same way. Right after
`enable fleet`, pods finish a short setup before `sshd` answers — if `exec` reports the container is not found
yet, wait for `READY 1/1`.

**SSH from your terminal.** The machines publish no port outside the cluster, so forward one to the pod and log
in as the `ansible` user. Replace the example pod name with the one you found above. Leave this command running
until you finish the SSH session.

```bash
kubectl port-forward pod/fleet-ubi9-6757d5bd66-96wg9 2222:22 -n fleet
```

The SSH key pair lives in the `aap-demo-fleet-ssh` secret in the AAP namespace (default `aap-operator`).
In a second terminal, run this Bash example. It creates a private temporary file and removes it when the
subshell exits. If you use a different AAP namespace, replace `aap-operator` below.

```bash
(
  set -euo pipefail
  key=$(mktemp)
  trap 'rm -f "$key"' EXIT
  kubectl get secret aap-demo-fleet-ssh -n aap-operator \
    -o jsonpath='{.data.ssh-privatekey}' | base64 -d > "$key"
  ssh -o IdentitiesOnly=yes -i "$key" -p 2222 ansible@localhost
)
```

`ansible` has passwordless sudo, so the steps under [Reboots and services](#reboots-and-services) work over
SSH as well. After you log out, press Ctrl+C in the first terminal to stop forwarding the port.
`fleet destroy` keeps the secret for reuse. To generate a new key pair, delete the secret after destroying
the fleet and before running `enable fleet` again.

**From inside the cluster.** Each machine has a Service, and AAP registers the hosts at `<machine>.fleet.svc`
on port 22 as `ansible`. Workloads that run in the cluster reach the machines the same way:

```bash
kubectl get svc -n fleet
```

Use the Service name rather than a pod IP: pod IPs change when a machine restarts, the Service name does not.
The machine images carry `sshd` but no SSH client, so connections start from the cluster side, never from one
machine to another.

These steps are the same on OpenShift Local and MicroShift; only the kubeconfig differs, and `aap-demo
kubeconfig` extracts and merges it for you. The older command builds QEMU virtual machines instead — see
[Fleet on the older command](older-command.md#fleet-on-the-older-command).

### Reboots and services

Each machine runs systemd, so `sudo reboot`, `systemctl`, and the `service` and `systemd_service` modules work.
A reboot restarts the machine's container, usually within two minutes. Installed packages, `/etc`, and enabled
services are still there afterward.

`ansible.builtin.reboot` needs one extra option. The machines share the cluster's kernel, so the boot ID the module
checks by default never changes, and the module waits until it times out:

```yaml
- name: Reboot a Fleet machine
  ansible.builtin.reboot:
    boot_time_command: cut -d' ' -f22 /proc/1/stat
```

Packages that set file capabilities, such as `httpd`, do not install on these machines.

## Product demos

`aap-demo enable product-demos` uses native Python to install Ansible Product Demos into a running,
licensed AAP deployment. It uses `kubectl` for cluster access.

The command syncs the demo project in AAP and launches jobs for five domains by default.
It installs Linux, Windows, Network, Cloud, and OpenShift. Enable Satellite separately when you
have a reachable Satellite server.

```bash
aap-demo enable product-demo-satellite
```

Use `PRODUCT_DEMOS_DOMAINS` to choose a subset or opt in to Satellite.

```bash
PRODUCT_DEMOS_DOMAINS="linux cloud" aap-demo enable product-demos
```

All six domains also have native Python commands of their own, such as
`aap-demo enable product-demo-linux`. Run `aap-demo addon list` to find every domain command.

`aap-demo disable product-demos` drops the addon from this computer's settings. The job templates stay
in AAP until you delete them in the UI.

The CLI checks each base and domain job up to 160 times, three seconds apart. On a slow cluster,
increase `APD_JOB_WAIT_ATTEMPTS` or set `APD_JOB_WAIT_DELAY` in seconds. A timeout stops local
monitoring. Check the job link before retrying because Controller may still be running the job.

For OpenShift demos, the CLI first checks `OPENSHIFT_BEARER_TOKEN` and then the active
`kubectl` context for a token. If neither supplies one, the CLI requests an eight-hour token
for the demo service account, which has cluster administrator access. Re-enable
`product-demos-base` to refresh a generated token before a later session. Disabling the add-on
removes only resources it created and can still identify by namespace and UID.
It preserves pre-existing resources and shared bindings. Deleting the owned service account
invalidates its tokens. For older installations without ownership records, inspect
`apd-openshift-demo` and `apd-openshift-demo-admin` manually. If cleanup fails, tokens may
remain valid. Retry `aap-demo disable product-demos-base` after checking the warning.

The cluster still wants about 8 processors and 24 GB of memory. Demo jobs add work on top of AAP.

Fleet and Satellite are the least-tested paths in this add-on. Enabling `product-demos` looks for
a ready Fleet host and wires Automation Orchestrator into the demo workflows through it, and the
Satellite domain needs a reachable Satellite server. Both paths are covered by unit tests, but
neither has been validated against a live Fleet or Satellite environment. If you run them for
real, share the result in issue #517.

## EDA Playground (experimental)

Use macOS or Linux for this add-on. The Windows CLI refuses the Bash installer.

`aap-demo enable eda-playground` runs the existing Bash deployment backend
through the Python addon framework. It needs `bash`, `curl`, `jq`, `kubectl`,
and a running AAP demo cluster with Gateway and OpenShift Routes.

```bash
aap-demo enable eda-playground
kubectl get route eda-playground -n eda-playground
```

Open the Route and finish AAP OAuth login manually. The Python command supplies
a pinned immutable image by default; set `EDA_PLAYGROUND_IMAGE` to another
reviewed immutable digest to override it. `aap-demo-v1` and direct Bash script
calls still require the variable explicitly. Mutable tags require the explicit
`EDA_PLAYGROUND_ALLOW_UNPINNED_IMAGE=true` override for disposable testing. This
addon is not supported for production use.

When the manual check is complete, remove the addon:

```bash
aap-demo disable eda-playground
```

The add-on creates a Gateway OAuth application and removes its own application and namespace on disable.
If cleanup reports an error, retry the disable command.

### Check a disposable cluster

The [live smoke test](../../test/test-eda-playground-live.sh) uses the checkout's Bash CLI by default.
It checks `EDA_PLAYGROUND_IMAGE` before launching the CLI. Set that variable to a reviewed image
with a SHA-256 digest even if the Python command normally supplies the image for you.

```bash
AAP_DEMO_RUN_LIVE_TESTS=true bash test/test-eda-playground-live.sh
```

The test pauses for browser login. Set `AAP_DEMO_LIVE_NONINTERACTIVE=true` to skip that pause.
The result then reports OAuth as unverified. See the [add-on README](../../addons/eda-playground/README.md)
for configuration and limitations.

## Automation Orchestrator

`aap-demo enable ao` installs Automation Orchestrator next to AAP and wires the two together. It is part
of the new command and needs only `kubectl`, so it does not need Bash ([ADR-045](../adr/045-ao-on-python-command.md)).
AO is not in the OpenShift 5 catalog yet, so it needs the default OpenShift 4 cluster.

For AO 2026.8 and later, use the Python CLI **2.0.0rc5 or later** on macOS and Linux.
Run `aap-demo version` to check. If it reports 1.x,
[switch from Bash to Python](install.md#if-an-older-aap-demo-is-already-on-this-computer).
Both commands accept `aap-demo enable ao`, but Bash creates only three of the four databases.

The new command keeps an existing AO installation, including its database and admin password. If its
database is still in CloudNativePG, AO keeps running on it. Moving it to the new PostgreSQL needs
`aap-demo enable ao --force`, which deletes AO's data.

```bash
aap-demo enable product-demos   # optional, before AO
aap-demo enable ao
```

AO needs the `mcp-server` add-on, the MCP server for AAP, and `enable ao` installs it first when it is
missing.

If a fresh install stalled with `SecretNotFound` for
`automation-orchestrator-execution-plane-database`, retry with the version above.
If pipx installed an earlier v2 release, run `pipx upgrade aap-demo` first.

```bash
aap-demo enable ao
```

The installer creates the missing `execution_plane` database and Secret using the existing
PostgreSQL credentials. **Leave off `--force`** to keep your data. If AO is already running
successfully, you can skip this retry.

AO links its workflows to the product demos' job templates when it installs. When no product demos are
enabled, `enable ao` says so and carries on. Enable them and run `aap-demo enable ao` again to link them later.

Set `AO_LLM_PROVIDER` to choose the model AO's agentic demos use:

| `AO_LLM_PROVIDER` | Model |
|---|---|
| `ollama` | Ollama running on this machine (see below) |
| `external` | An OpenAI-compatible service (see below) |
| `none` | No model. The agentic demos are unavailable |

Python `enable ao` prompts for a provider when run interactively and defaults to
`none`. When prompting is unavailable, it selects and saves `none` instead of
checking for a host Ollama. The selection is saved in
`~/.config/aap-demo/config.yaml`; set `AO_LLM_PROVIDER` for one run, or edit or
remove `addons.options.ao.llm_provider` to change it. A saved `ollama` choice
still checks the host and fails if Ollama is unavailable; it does not silently
fall back to another provider.

When no LLM is selected, the command prints the environment-variable form of
the change and can be rerun immediately after setting it.

For `external`, set `AO_LLM_BASE_URL` and `AO_LLM_MODEL`, and set `AO_LLM_API_KEY` once. The key is kept in
the new command's state directory for later runs. A key or settings the older command saved are picked up.
An `http://` URL is allowed, and the URL's host is added to AO's integration allow-list.

### Ollama on this machine

AO uses Ollama running on the host, not in the cluster, so it can use the Mac's GPU and keep the VM small
([ADR-046](../adr/046-ao-host-ollama.md)). aap-demo does not install Ollama or download models. You choose
a model and accept its license.

1. Install Ollama from [ollama.com](https://ollama.com/download), or `brew install ollama` on macOS, and
   start it.
2. Pull a model that supports tools, which AO's agents call. Some choices:

   | Model | License |
   |---|---|
   | `granite3.3:8b` | Apache 2.0 |
   | `qwen3:8b` | Apache 2.0 |
   | `llama3.1:8b` | Llama 3.1 Community License |

   ```bash
   ollama pull granite3.3:8b
   ```

3. Run `aap-demo enable ao`.

`enable ao` checks that Ollama answers on `127.0.0.1:11434` and that the cluster reaches it before it
installs anything. With one model pulled, it uses that one. With several, it asks in a terminal, or set
`OLLAMA_MODEL`. The choice is saved for later runs; set `OLLAMA_MODEL` again to change it. It warns when the
model does not list tool support.

Pods reach the host through CRC's `host-network-access`, which `aap-demo create` turns on for a new VM on
macOS and Windows. A VM created before this needs `aap-demo destroy`, then `aap-demo create`. With it on,
pods in the VM can reach any service that listens on the host's `127.0.0.1`, not only Ollama. To create
the VM without it, run `AAP_DEMO_HOST_NETWORK_ACCESS=false aap-demo create`; the `ollama` provider then
cannot reach the host, so use `external`. On Linux, CRC
has no such setting: make Ollama listen on the libvirt bridge (`OLLAMA_HOST`) and set `AO_LLM_BASE_URL` to
that address with `/v1`, or use `external`.

Earlier releases ran Ollama in the cluster. `aap-demo disable ollama` removes that install.

A forced reinstall with `aap-demo enable ao --force` deletes AO data.
Both removal commands below delete the AO namespace and its PostgreSQL claim.
Back up any data you need before choosing one. Keeping the admin password
does not guarantee database recovery.

```bash
aap-demo disable ao
AO_PURGE_DATA=1 aap-demo disable ao   # explicitly reset storage and forget the v2 admin password
```

`disable ao` leaves `mcp-server` installed. Disable it by name.

## Local image cache

The native command can save and reload CRC's OCI image cache. Save and load need a running cluster;
`validate`, `clear`, and `disable` are host-only and still work after the cluster is removed.

```bash
aap-demo enable local-cache          # save images from the running cluster
aap-demo enable local-cache load     # load the cache into a fresh cluster
aap-demo enable local-cache validate
aap-demo enable local-cache clear   # one-shot clear; keeps the enabled setting
aap-demo disable local-cache        # clear and remove the enabled setting
```

If an image fails to save, the command reports its reference and returns a nonzero
exit code. Check that reference in CRC and retry the save. A successful `validate`
checks the archives on disk. It cannot detect images absent from the cache.

The cache is stored per configured CRC preset under `~/.aap-demo/local-cache/`. See the
[local-cache README](../../addons/local-cache/README.md) and [ADR-021](../adr/021-local-cache-addon.md)
for the cache format, catalog pinning, and rewrite behavior.

## Everything else

The Automation Portal is now a native Python/operator add-on:

```bash
aap-demo enable portal
aap-demo status portal
aap-demo disable portal
```

The portal add-on defaults to RHDH 1.10 to match the Automation Portal Operator's
generated Backstage configuration. The tested Red Hat catalog marks its RHDH
operator as amd64-only. On ARM, choosing a different Portal image alone cannot
make that operator run.

The [temporary ARM profile](../adr/057-portal-v2-operator-deployment.md)
requires a custom catalog, community RHDH 2.1 and a Portal Operator whose
AutomationPortal CRD supports `spec.plugins.ociPluginImage`, `tag` and
`catalogIndexImage`. Enable checks these fields before creating AAP credentials.
When retrying, keep the same RHDH channel and catalog. To switch profiles,
disable Portal first.

### Private Automation Hub setup

Use [the older command](older-command.md) for `setup-pah`.

```bash
aap-demo-v1 enable setup-pah
```
