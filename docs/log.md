---
type: Reference
title: Documentation log
description: What changed in the user-facing documentation pages.
tags: [okf, log]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Documentation log

## 2026-12-22

- **Update**: The daily use guide and the command reference describe the OpenShift Local disk report:
  `diagnose` now covers what `~/.crc` holds, the free space under it, and cached bundles nothing uses, with
  the `rm` command that frees them; `create` warns before it downloads another bundle. The settings
  reference documents the `CRC_DIR_SIZE_LIMIT_GB` and `CRC_MIN_FREE_DISK_GB` thresholds (#682).
- **Update**: The version guide explains that redeploying on a different channel waits for that channel's
  operator, and the summary's `CSV:` line identifies the Subscription's selected CSV (#683).
- **Update**: The add-on guide explains how to reach the Fleet practice machines: a root shell with
  `kubectl exec`, SSH through a port-forward using a temporary key file that Bash removes on exit,
  and Service names for workloads inside the cluster (#684).
- **Update**: The daily use guide covers a stale `docker.sock` left by an interrupted start: how aap-demo
  detects it before the next `crc start`, and the single `rm` that recovers without losing the cluster (#685).

## 2026-10-28

- **Creation**: Added guides, concepts, reference pages, and examples for the Python beta, and pointed the
  project README at them.
- **Update**: The README no longer explains the rewrite. It shows how to install, deploy, and where to read next.
