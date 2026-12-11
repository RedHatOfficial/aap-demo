# AAP Demo Environment Comparison

The Python CLI creates a CRC MicroShift cluster on macOS, Linux, and Windows.
See [First deploy](guides/first-deploy.md) for the supported commands and [Add-ons](guides/addons.md)
for the installer catalog. The tables below compare infrastructure designs, including the proposed
Linux MINC backend. Only the CRC backend is implemented. See [ADR-003](adr/003-infrastructure-backend-selection.md).

## Executive Summary

| Backend | Platform | Best For | Startup | System Pods |
|---------|----------|----------|---------|-------------|
| **CRC MicroShift** | macOS, Linux, Windows | Recommended default | ~3 min | ~10 |
| **CRC OpenShift** | macOS, Linux, Windows | Full OpenShift fidelity | ~5-8 min | ~96 |
| **MINC** | Linux | Lightweight, no VM | ~2 min | ~10 |

## CRC MicroShift (Recommended)

Red Hat-maintained VM running MicroShift (single-node OpenShift API subset).

| Resource | Minimum | Recommended |
|----------|---------|-------------|
| Disk | 50 GB | 100 GB |
| Memory | 8 GB | 16 GB |
| CPUs | 4 | 8 |

**Key characteristics:**

- VM lifecycle managed by CRC (`crc start`, `crc stop`, `crc delete`)
- OpenShift API compatibility (Routes, SCCs, OLM)
- LVMS storage (topolvm-provisioner) with configurable PV reservation
- nip.io routes — no /etc/hosts or local DNS needed
- Shared Podman/CRI-O storage for local image builds
- Ingress CA auto-trusted on macOS keychain / Linux ca-trust
- ~10 system pods, fast boot

```bash
aap-demo create                       # Create a CRC MicroShift cluster
aap-demo deploy --channel stable-2.6  # Install AAP 2.6
aap-demo addon list                   # Show available add-ons
```

## CRC OpenShift (Full Platform)

Full OpenShift Container Platform running in a CRC VM. The Python create workflow targets MicroShift.

| Resource | Minimum | Recommended |
|----------|---------|-------------|
| Disk | 60 GB | 100 GB |
| Memory | 14 GB | 20 GB |
| CPUs | 4 | 8 |

**When to use CRC OpenShift instead of MicroShift:**

- Testing features that require specific OpenShift operators (e.g., DevSpaces)
- Validating against the full operator ecosystem and OperatorHub
- Testing Machine Config Operator (MCO) or cluster-level features
- Final validation before deploying to production OpenShift

**Trade-offs vs MicroShift:**

- ~96 system pods vs ~10
- 5-8 min startup vs 3 min
- Higher memory usage
- Built-in console, OAuth, monitoring

## MINC (Container)

MicroShift running directly in a Podman container. Linux only — no VM overhead.

### Prerequisites

**Podman 4.0+ is required** for the MINC backend. Install from:

- [Podman Desktop](https://podman-desktop.io/) (recommended)
- [podman.io](https://podman.io/docs/installation) (CLI-only install)

| Resource | Minimum | Recommended |
|----------|---------|-------------|
| Disk | 30 GB | 50 GB |
| Memory | 10 GB | 14 GB |
| CPUs | 2 | 4 |

**Key characteristics:**

- No VM — runs as a Podman container
- Same OpenShift API compatibility as CRC MicroShift
- Fastest startup (~2 min)
- Shared Podman storage with CRI-O (no registry networking issues)
- Linux only (macOS/Windows developers should use CRC)

MINC has no installer in this repository.

## Performance Comparison

| Phase | CRC MicroShift | CRC OpenShift | MINC |
|-------|----------------|---------------|------|
| Cluster start | ~3 min | ~5-8 min | ~2 min |
| OLM install | ~1 min | Built-in | ~1 min |
| AAP latest deploy | ~8-10 min | ~10-15 min | ~10 min |
| **Total (create + deploy)** | **~15 min** | **~20-30 min** | **~15 min** |

## Feature Comparison

| Feature | CRC MicroShift | CRC OpenShift | MINC |
|---------|----------------|---------------|------|
| OpenShift Routes | Yes | Yes | Yes |
| SCCs | Yes | Yes | Yes |
| OLM | Installed by aap-demo | Built-in | Installed by aap-demo |
| OpenShift Console | No console add-on | Built-in | Proposed |
| OperatorHub | No | Yes | No |
| DevSpaces | No | Yes | No |
| LVMS Storage | Yes | Yes | No (local-path) |
| macOS support | Yes | Yes | No |
| Windows support | Yes | Yes | No |

## Use Case Recommendations

| If you need... | Use |
|----------------|-----|
| Default local dev environment | CRC MicroShift |
| Fastest possible startup | MINC (Linux) |
| Full OpenShift operator ecosystem | CRC OpenShift |
| DevSpaces (browser-based IDE) | CRC OpenShift |
| Cross-platform (macOS + Linux) | CRC MicroShift |
| Lowest resource usage | MINC |
| aap-demo from source | CRC MicroShift or MINC |
| latest release testing | CRC MicroShift |

## Creating a local environment

Follow [First deploy](guides/first-deploy.md) for CRC MicroShift. Use
[Choose a version](guides/choose-a-version.md) to select the AAP version.
