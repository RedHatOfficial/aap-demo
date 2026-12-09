---
type: Decision
title: OLM from packaged manifests on every platform
description: The Python command installs upstream OLM 0.28.0 from checksummed manifests in the package instead of operator-sdk.
---

# ADR-049: OLM from Packaged Manifests on Every Platform

**Status**: Proposed

**Date**: 2026-12-08

**Authors**: aap-demo maintainers

## Context

MicroShift ships no OLM, and AAP installs through OLM ([ADR-005](005-olm-on-microshift.md)). The
Python command ported ADR-005 as it was: download operator-sdk v1.38.0, then run
`operator-sdk olm install`.

That has three problems:

- **No Windows build.** operator-sdk publishes darwin and linux binaries only. The Windows work in
  #380 added a second path that applied OLM's manifests from `releases/latest/download`. Windows
  would then get OLM 0.46.0 today, and whatever upstream releases next, while macOS and Linux get
  0.28.0.
- **One job.** aap-demo uses operator-sdk only to install OLM and print its status. It downloads a
  96 MB binary on first deploy for that.
- **It reads OLM's manifests at deploy time.** `operator-sdk olm install` fetches `crds.yaml` and
  `olm.yaml` from GitHub on every install, with no checksum. Its own timeout often reports failure
  for an install that worked, which is why the bash script checked the CRDs after a failure.

What the supported options are:

- **Red Hat's way on MicroShift** is the `microshift-olm` RPM. The CRC bundles (4.22.13 and 5.0.0)
  don't include it, and the VM has no package repositories (checked on both). See
  [ADR-041](041-openshift-5-on-crc.md).
- **OpenShift** ships OLM. aap-demo already leaves an existing OLM alone.
- **Upstream OLM** documents installing a release from its `crds.yaml` and `olm.yaml`. That is all
  `operator-sdk olm install` does: it applies those two files for its default version, 0.28.0 in
  operator-sdk v1.38.0, and waits.
- **OLM v1** (operator-controller) does not install the AAP operator bundle, which needs an
  OperatorGroup and OLM v0's install modes.

## Decision

The Python command installs upstream OLM **0.28.0** itself, the same way on macOS, Linux and
Windows:

1. The release's `crds.yaml` and `olm.yaml` ship in the package, gzipped, under
   `src/aap_demo/data/olm/upstream/`. `cluster/olm.py` pins their SHA-256 values
   (`OLM_MANIFEST_SHA256`) and refuses a file that does not match.
2. `kubectl apply --server-side` applies the `olm` and `operators` namespaces, labelled
   `app.kubernetes.io/managed-by=aap-demo`, then the CRDs. It waits up to 2 minutes for all eight
   CRDs to be established, and stops with kubectl's error if one is not, then applies the
   controllers. Server-side apply is needed because the CRDs are too large for the client-side
   annotation.
3. catalog-operator's `--configmapServerImage`, which OLM 0.28.0 names by the mutable
   `configmap-operator-registry:latest` tag, is pinned to the digest that tag has had since
   2023-09-05. Every other OLM image in the release is already pinned by digest.
   The `operatorhubio-catalog` CatalogSource is left out of the applied manifest. It pulls
   `catalog:latest` and cannot start on MicroShift. The old delete stays, with `--ignore-not-found`,
   for clusters set up by earlier releases.
4. Install finishes when `olm-operator` and `catalog-operator` are Available and the `packageserver`
   CSV has Succeeded, within about 20 minutes.
5. A cluster with the Subscription CRD is left alone, unless the `olm` namespace carries our label
   and `packageserver` never succeeded. That is an earlier install of ours that stopped part way,
   and it is applied again. The namespaces go first so the label is there even when the install
   stopped after the CRDs. An OLM without the label is never overwritten.
6. Deploy labels the AAP CatalogSource, OperatorGroup and Subscription
   `app.kubernetes.io/managed-by=aap-demo`, and the Subscription's `sourceNamespace` is the namespace
   the CatalogSource is in. Bash left it at `aap-operator`, so a custom namespace pointed at another
   namespace's catalog. `clean` deletes only objects with the label, plus the CSV their Subscription
   installed. InstallPlans are owned by the Subscription and go with it. Another operator in the
   namespace is not touched, and objects from releases before the label go with the namespace. This
   runs after the AAP instance, so the operator still runs to act on the owner-reference patch and its
   finalizers. The operator's CRDs stay.
7. `src/aap_demo/exec/operator_sdk.py` is removed. The Python command no longer downloads or calls
   operator-sdk.

0.28.0 is the version every macOS and Linux deploy has used with AAP. A newer OLM is a separate
change: replace the two files and their checksums, and run it live first.

The bash command keeps `operator-sdk olm install` (ADR-005).

## Consequences

### Positive

- **One method and one OLM version on every platform.** Windows needs no special case.
- **Reproducible.** The installed OLM changes only when aap-demo's pinned files change.
- **Fewer downloads.** No operator-sdk binary, and no GitHub request during deploy.
- **Clearer failures.** kubectl's own error is shown, not operator-sdk's timeout.

### Negative

- **The package carries 109 KB of OLM manifests**, gzipped (1.1 MB unpacked).
- **OLM's own permissions are broad.** `olm-operator-serviceaccount` is bound to a ClusterRole with
  every verb, including `escalate` and `bind`, on every resource and non-resource URL. That is
  upstream OLM's design: it creates the RBAC each operator asks for. The file is the one
  `operator-sdk olm install` applied, so this is not new. Trimming it would break operator installs.
- **We own the install steps** operator-sdk did for us: the apply order, the readiness check and
  the version bump.
- **OLM 0.28.0 is from May 2024.** It stays until a newer one is tested with AAP.

### Neutral

- Clusters installed by earlier releases keep their OLM. The version is the same.
- OpenShift clusters, which have OLM, are unaffected.
- The AAP CatalogSource, OperatorGroup and Subscription are unchanged ([ADR-009](009-aap-operator-olm-deployment.md)).

## Alternatives Considered

### 1. Keep operator-sdk on macOS and Linux, manifests on Windows

**Why not chosen**: two methods to test and support, and different OLM versions on different
hosts unless both are pinned by hand.

### 2. Apply the manifests from GitHub at a pinned version

Download `releases/download/v0.28.0/crds.yaml` and `olm.yaml` at deploy time and check the
checksums.

**Why not chosen**: a network dependency on GitHub during every first deploy, for 1.1 MB that
never changes for a pinned version.

### 3. The `microshift-olm` RPM

**Why not chosen**: not in the CRC bundles, and the VM has no repositories to install it from.
It would mean a subscription inside the VM.

### 4. OLM's `install.sh`

**Why not chosen**: a bash script; it does not run on Windows without Git Bash.

## References

- [ADR-005: OLM Installation on MicroShift](005-olm-on-microshift.md)
- [ADR-009: AAP Operator OLM Deployment](009-aap-operator-olm-deployment.md)
- [ADR-041: OpenShift 5 on CRC](041-openshift-5-on-crc.md)
- [PR #380](https://github.com/RedHatOfficial/aap-demo/pull/380) — Windows setup on the Python command
- [OLM v0.28.0 release](https://github.com/operator-framework/operator-lifecycle-manager/releases/tag/v0.28.0)
- [operator-sdk `olm install`](https://sdk.operatorframework.io/docs/cli/operator-sdk_olm_install/)
