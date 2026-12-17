---
type: Decision
title: Product Demos on the Native Python CLI
description: Port the Product Demos base, aggregate, and domain add-ons to native Python handlers.
---

# ADR-056: Product Demos on the Native Python CLI

**Status**: Proposed

**Date**: 2026-12-15

**Extends**: [ADR-039](039-product-demos-on-v2-enable.md),
[ADR-040](040-addon-framework-and-bash-fallback.md), and
[ADR-046](046-native-v2-addon-migrations.md)

This supersedes ADR-039's Bash dispatch for the Product Demos family. ADR-040 remains in effect
for add-ons that still use `ShellAddon`.

## Context

The Python CLI currently dispatches `product-demos-base`, `product-demos`, and the six
`product-demo-*` domain add-ons through `ShellAddon`. The path requires Bash, curl, and jq, so
these add-ons do not run on Windows without those tools. The base installer and its shared
`lib.sh` also contain most of the AAP API behavior used by the aggregate and domain installers.

Issue [#489](https://github.com/RedHatOfficial/aap-demo/issues/489) requests a native first slice
for the base and aggregate add-ons. The parent issue
[#442](https://github.com/RedHatOfficial/aap-demo/issues/442) covers the six domain add-ons and
requires adoption of existing Bash-created AAP resources. This decision covers the full family:
`product-demos-base`, `product-demos`, and `product-demo-linux`, `product-demo-windows`,
`product-demo-network`, `product-demo-cloud`, `product-demo-openshift`, and
`product-demo-satellite`.

## Decision

Register all eight add-ons as native Python V2 handlers. The Python command must not invoke their
`deploy.sh` scripts or require Bash, curl, jq, or `oc`. It continues to use `kubectl` through the
existing command runner and the standard library for local HTTP and JSON work.

Use a Product Demos API client for the AAP Controller and Gateway APIs. It reuses the existing
standard-library HTTP/TLS transport pattern from `aap_demo.addons.ao.api`, verifies the cluster
ingress CA, and refuses to forward credentials across redirects. Kubernetes reads and controller
pod operations use `AppContext.runner`; controller playbook overlays are sent through `kubectl`
stdin and `awx-manage shell`.

The implementation has three lifecycle paths:

- **Base** creates or adopts the APD installer credential type and credential, bootstrap project,
  execution environment, and `APD | Install Base Resources` job template. It explicitly syncs the
  project, applies the AAP 2.7 playbook overlay, launches the install job, and waits for its result.
  Re-enable updates or adopts resources by name and organization, including the legacy bootstrap
  project name.
- **Domain** uses one domain table for Linux, Windows, Network, Cloud, OpenShift, and Satellite.
  Each handler ensures the base, adopts or updates its `APD | Install <Domain> Demos` job template,
  launches it, and reports job progress and domain-specific next steps. The OpenShift domain keeps
  its credential setup behavior.
- **Aggregate** ensures the base and installs the selected domains in order. Its default selection
  remains Linux, Windows, Network, Cloud, and OpenShift; Satellite stays opt-in through
  `PRODUCT_DEMOS_DOMAINS`.

Keep the existing AAP object names, repository and branch settings, execution-environment defaults,
API and project wait settings, and supported environment variables. This includes `PRODUCT_DEMOS_REPO`,
`PRODUCT_DEMOS_BRANCH`, `PRODUCT_DEMOS_EE`, `PRODUCT_DEMOS_EE_NAME`, `APD_AAP_VERSION`,
`APD_INSTALL_PLAYBOOK`, `PRODUCT_DEMOS_DOMAINS`, `APD_API_WAIT_ATTEMPTS`, `APD_API_WAIT_DELAY`,
`APD_PROJECT_SYNC_ATTEMPTS`, `APD_PROJECT_SYNC_DELAY`, `OPENSHIFT_API_HOST`,
`OPENSHIFT_BEARER_TOKEN`, and `GALAXY_TOKEN_FILE`. Preserve API readiness and subscription checks,
project-sync diagnostics, legacy-template and duplicate-project cleanup, job monitoring, APD
AAP/OpenShift/Galaxy credential wiring, and the optional Fleet/AO integration. Credential payloads
and tokens must not appear in command arguments, logs, or API error messages.

The base job can pull a cold execution environment image before creating the demo resources.
Give it the same polling budget as domain jobs. Both use `APD_JOB_WAIT_ATTEMPTS` (160) and
`APD_JOB_WAIT_DELAY` (3 seconds). Validate these before launching a job. On timeout the CLI
links to the existing job so users can check it before launching another install.

For OpenShift credentials, first use the configured bearer token, then the active
`kubectl` context token, then create the existing `apd-openshift-demo` service account and
`cluster-admin` binding if needed. The generated token remains in memory and is sent only in the
credential API payload. Request eight hours for a single demo day and refresh it on re-enable.
This limits the lifetime of newly generated administrator tokens while preserving local-only
disable and existing credentials supplied by the user. Existing tokens retain their original
expiry. If Gateway token discovery fails during AAP credential setup, warn that obsolete
tokens could not be retired and skip deletion.

The native handlers use the existing `addons.enabled` state. A successful single-domain install
records that domain and the base. A successful aggregate install records `product-demos` and the
base. If some aggregate domains fail after others succeed, it records the aggregate and base,
reports the failed domains, and keeps a retry path. Re-enabling adopts existing resources instead
of creating duplicates.

Disable keeps the existing cleanup boundary: it prints the AAP UI cleanup guidance and removes the
requested add-on from local state; it does not delete demo resources from AAP. Disabling the base
is refused while the aggregate or any domain add-on is recorded as enabled. Existing public-list
visibility stays the same: the aggregate and Satellite remain listed, while the base and other
domain add-ons remain directly callable.

Keep the Bash installers as legacy-command compatibility artifacts and behavioral references.
Remove all eight names from the Python `ShellAddon` bundle registry. Other Bash-backed add-ons,
including EDA Playground, keep using `ShellAddon`.

## Consequences

### Positive

- Product Demos enable and disable no longer depend on Bash, curl, or jq on the machine running
  the Python CLI.
- One API implementation and one domain table replace the shared Bash API layer and six similar
  domain wrappers in the native command.
- Existing installations remain adoptable, and the older command retains its scripts.

### Negative

- The native API lifecycle must continue to match the retained Bash behavior until the older
  command is retired.
- AAP object creation is not transactional. A failed run may leave resources that the next run
  must adopt; local state is written only after success or a recognized partial aggregate result.
- Full end-to-end verification still needs a disposable AAP cluster, especially for project
  overlays, OpenShift credential setup, and job completion.

## Testing

Unit tests use a fake HTTP opener and `FakeRunner` to cover API payloads, existing-resource
adoption, repeated enable, base dependency protection, partial aggregate results, cleanup guidance,
credential redaction, and domain-specific behavior. Registry and CLI catalog tests verify that all
eight handlers report as native and do not require shell tools. The Python unit suite, Ruff, format
checks, and `git diff --check` run before review. A disposable-cluster smoke test enables, re-enables,
and disables the add-ons before merge.

## Alternatives Considered

### Keep the bundled Bash implementations in the Python CLI

Rejected because the new CLI would keep the Windows failure and host-tool requirements reported in
[#489](https://github.com/RedHatOfficial/aap-demo/issues/489).

### Move and refactor the HTTP transport for every native add-on

Rejected for this migration. The existing standard-library HTTP/TLS helper already serves AO and
monitoring; a broader common-client refactor would add unrelated changes without improving the
Product Demos lifecycle.

### Implement each domain as a separate API client

Rejected because the six domain scripts share the same AAP setup and job-launch flow. A domain
table keeps their differences explicit without copying that lifecycle six times.

## References

- [Issue #489: Port core Product Demos add-ons to native Python](https://github.com/RedHatOfficial/aap-demo/issues/489)
- [Issue #442: Port Product Demos add-ons to native Python](https://github.com/RedHatOfficial/aap-demo/issues/442)
- [ADR-018: Ansible Product Demos Addon Integration](018-product-demos-addon.md)
