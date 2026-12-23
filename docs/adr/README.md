# Architecture Decision Records (ADR)

This directory contains Architecture Decision Records for the aap-demo project.

## What is an ADR?

An Architecture Decision Record (ADR) captures an important architectural decision made along with its
context and consequences. ADRs help us understand why certain decisions were made and provide a
historical record of the project's evolution.

## ADR Format

We use a simplified ADR format based on [Michael Nygard's template](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions):

- **Title**: Short noun phrase
- **Status**: Proposed | Accepted | Deprecated | Superseded
- **Context**: What is the issue we're seeing that motivates this decision?
- **Decision**: What is the change we're proposing/doing?
- **Consequences**: What becomes easier or more difficult because of this change?

## Architecture Overview

```text
┌─────────────────────────────────────────────────────────────────────────┐
│  aap-demo CLI (bash / PowerShell)                                       │
│    create │ deploy │ status │ diagnose │ enable <addon> │ destroy       │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │
        ┌───────────────────────┼───────────────────────┐
        ▼                       ▼                       ▼
  CRC / MicroShift          OLM + Operator           Addons
  (ADR-003)                 (ADR-005, 009)          (ADR-008)
        │                       │                       │
        ├─ NFS RWX (006)        ├─ AAP CR              ├─ portal (002, 004)
        ├─ CoreDNS (007)        └─ SCC/PSA (012)       ├─ mcp-server (011)
        └─ Registry (013)                              ├─ fleet (016)
                                                       └─ registry (013)
```

## Index

| ADR | Title | Status |
|-----|-------|--------|
| [001](001-project-cli-architecture.md) | Project Purpose and CLI Architecture | Accepted |
| [002](002-portal-helm-deployment.md) | Portal Helm Deployment Architecture (x86 and ARM) | Accepted |
| [003](003-infrastructure-backend-selection.md) | Infrastructure Backend Selection | Accepted |
| [004](004-portal-helm-addon.md) | Portal Helm Addon Architecture | Accepted |
| [005](005-olm-on-microshift.md) | OLM Installation on MicroShift | Accepted |
| [006](006-storage-architecture.md) | Storage Architecture | Accepted |
| [007](007-coredns-route-resolution.md) | CoreDNS Route Resolution for nip.io | Accepted |
| [008](008-addon-system.md) | Addon System Architecture | Accepted |
| [009](009-aap-operator-olm-deployment.md) | AAP Operator Deployment via OLM | Accepted |
| [010](010-cross-platform-cli.md) | Cross-Platform CLI (Bash and PowerShell) | Superseded by [050](050-python-cli-windows-default.md) |
| [011](011-mcp-server-addon.md) | MCP Server Addon | Accepted |
| [012](012-scc-and-pod-security.md) | Security Context Constraints and Pod Security | Accepted |
| [013](013-in-cluster-registry.md) | In-Cluster Container Registry | Accepted |
| [014](014-testing-strategy.md) | CLI Testing Strategy | Accepted |
| [015](015-ingress-ca-user-store-trust.md) | Ingress CA Trust via User Certificate Stores | Accepted |
| [016](016-console-pah-authentication.md) | Console and PAH Authentication | Accepted |
| [017](017-ao-addon.md) | Automation Orchestrator Addon | Accepted |
| [018](018-product-demos-addon.md) | Ansible Product Demos Addon Integration | Accepted |
| [019](019-apme-playbook-addon.md) | APME Playbook Addon | Accepted |
| [019b](019b-apme-aap-native-execution.md) | APME AAP-Native Execution (rejected) | Rejected |
| [020](020-full-openshift-support.md) | Full OpenShift Support and Resource-Aware Provisioning | Accepted |
| [021](021-local-cache-addon.md) | Local Cache Addon | Accepted |
| [022](022-apme-prebuilt-portal-hub.md) | APME Pre-Built Portal Hub Deployment | Accepted |
| [023](023-addon-auto-wiring.md) | Addon Auto-Wiring | Accepted |
| [024](024-ollama-addon.md) | Ollama Addon | Accepted |
| [025](025-portal-operator-cpu-preflight.md) | Portal Operator CPU Preflight | Accepted |
| [026](026-fleet-addon.md) | Fleet Addon — Local QEMU VMs as Managed Nodes | Accepted |
| [027](027-low-resource-ao-replicas.md) | Low-Resource Automation Orchestrator Replicas | Proposed |
| [028](028-ao-agentic-model-binding.md) | AO Agentic Task Model Binding | Accepted |
| [029](029-windows-feature-parity.md) | Windows Feature Parity Strategy | Proposed |
| [030](030-windows-native-addon-execution.md) | Native PowerShell Addon Execution | Superseded |
| [031](031-windows-git-bash-wrapper.md) | Windows Git Bash Command Wrapper | Superseded by [050](050-python-cli-windows-default.md) |
| [032](032-fleet-v2-addon.md) | Fleet v2 Addon | Accepted |
| [032](032-open-issues-remediation-strategy.md) | Open Issue Remediation Strategy | Proposed |
| [033](033-apme-local-oci-plugin-publishing.md) | APME Local OCI Plugin Publishing | Accepted |
| [034](034-create-vm-size-prompt.md) | VM Size Prompt and Host Fit Check on Create | Accepted |
| [035](035-remove-diagnose-ai.md) | Remove `diagnose --ai` from the Python CLI | Superseded by [044](044-diagnose-ai-multi-backend.md) |
| [044](044-diagnose-ai-multi-backend.md) | Restore `diagnose --ai` with Cursor/Claude backends | Accepted |
| [036](036-subscription-manifest.md) | Apply a Subscription Manifest Only When Asked | Accepted |
| [048](048-developer-subscription.md) | Opt-in Developer Subscription Attachment | Proposed |
| [037](037-fleet-systemd-nodes.md) | Fleet Nodes Run systemd as PID 1 | Accepted |
| [039](039-product-demos-on-v2-enable.md) | Product Demos Run from the New Enable Command | Accepted |
| [040](040-addon-framework-and-bash-fallback.md) | Shared Addon Framework and Bash Fallback for the Python Command | Accepted |
| [041](041-openshift-5-on-crc.md) | OpenShift 5 on CRC | Accepted |
| [042](042-eda-playground-on-python-command.md) | EDA Playground on the Python Command | Accepted |
| [038](038-fleet-cloud-image-download.md) | Fleet Cloud Image Download | Accepted |
| [045](045-monitoring-addon.md) | AAP-Focused Monitoring Addon | Proposed |
| [046](046-native-v2-addon-migrations.md) | Native V2 Migration of Non-AO Bash Addons | Proposed |
| [060](060-native-python-addon-execution.md) | Native Python Addon Execution | Proposed |
| [043](043-ao-postgres-statefulset.md) | One PostgreSQL StatefulSet for Automation Orchestrator | Accepted |
| [045](045-ao-on-python-command.md) | Automation Orchestrator on the Python Command | Accepted |
| [046](046-ao-host-ollama.md) | AO Uses the Host's Ollama | Accepted |
| [047](047-apme-abbenay-bundled-config.md) | APME Abbenay Bundled Config on Redeploy | Accepted |
| [050](050-python-cli-windows-default.md) | Python CLI as the Windows Default | Accepted |
| [049](049-olm-from-packaged-manifests.md) | OLM from Packaged Manifests on Every Platform | Proposed |
| [051](051-cli-command-plugins.md) | CLI Command Plugins | Proposed |
| [052](052-crc-install-needs-admin-prompt.md) | Ask Before a CRC Install That Needs Administrator Rights | Proposed |
| [053](053-addon-command-catalog.md) | Add-on Command Catalog | Proposed |
| [054](054-v1-bash-feature-freeze.md) | v1 Bash Addon Feature Freeze | Proposed |
| [055](055-macos-crc-startup.md) | Keep CRC Running After a Noninteractive macOS Launch | Proposed |
| [056](056-product-demos-native-python.md) | Product Demos on the Native Python CLI | Proposed |
| [057](057-portal-v2-operator-deployment.md) | Native V2 Automation Portal Operator Deployment | Proposed |
| [058](058-amce-operator-based-deployment.md) | AMCE Operator-Based Deployment | Proposed |
| [059](059-amce-rebrand.md) | AMCE Rebrand | Proposed |
| [061](061-minimal-deploy-flag.md) | A --minimal Flag for the Smallest Deploy Footprint | Proposed |

## Creating a New ADR

1. Copy the template: `cp docs/adr/000-template.md docs/adr/XXX-title.md`
2. Increment the number (XXX)
3. Fill in the sections
4. Update this index
5. Commit with message: `docs(adr): Add ADR-XXX: Title`

Note: Numbers may not be sequential; gaps indicate removed or consolidated drafts.

## Reading Order

For new contributors, read ADRs in this order:

1. **001** — what aap-demo is and how the CLI is structured
2. **003** — why CRC MicroShift is the default backend
3. **005** + **009** — how AAP gets installed
4. **006** + **007** + **012** — common deploy failure areas
5. **008** — how optional components plug in
6. **002** + **004** — portal (if using Self-Service Portal)
7. **019** + **022** — APME addon and pre-built portal hub (if using Ansible Quality)
8. **010** + **014** — Windows and testing
