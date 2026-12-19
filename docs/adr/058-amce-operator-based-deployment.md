---
type: Decision
title: AMCE Operator-Based Deployment
description: How the AMCE (formerly APME) addon deploys its portal through the Automation Portal Operator and its gateway stack through ansible/apme-operator, on the verified Quay container.
---

# ADR-058: AMCE Operator-Based Deployment

**Status**: Proposed

**Date**: 2026-12-18

**Authors**: aap-demo maintainers

**Relates to**: [ADR-019](019-apme-playbook-addon.md),
[ADR-019b](019b-apme-aap-native-execution.md),
[ADR-022](022-apme-prebuilt-portal-hub.md),
[ADR-033](033-apme-local-oci-plugin-publishing.md),
[ADR-047](047-apme-abbenay-bundled-config.md),
[ADR-054](054-v1-bash-feature-freeze.md),
[ADR-057](057-portal-v2-operator-deployment.md)

## Context

The `apme-eap` addon (AMCE after the rebrand in [ADR-059](059-amce-rebrand.md)) deploys its
portal with the RHDH Helm chart `redhat-rhaap-portal` and its gateway/engine stack with the
`apme` Helm chart. Meanwhile three things changed upstream and in this repository:

1. CI now bakes the six verified plugins from `ansible/ansible-rhdh-plugins` into a portal
   container from `rhdh-hub-rhel9:1.10` and publishes it to
   `quay.io/ansible-automation-platform-dev-preview/automation-portal` with immutable
   `apme-<source-sha>-<pack>-<build-input>` tags per architecture and a gated multi-arch
   `latest` ([PR #248](https://github.com/RedHatOfficial/aap-demo/pull/248)).
2. The repository landed the native V2 `portal` addon that deploys the Automation Portal
   exclusively through the Automation Portal Operator and its `AutomationPortal` custom
   resource, including native OCI plugin-bundle fields (ADR-057, PR #505).
3. Upstream published `ansible/apme-operator`, which reconciles a namespaced `Apme` custom
   resource into the Simple all-in-one topology (Gateway and UI share the engine
   Deployment), with managed or external Postgres, OpenShift Routes, NetworkPolicies by
   default, and multi-arch release images installed from a pinned `install.yaml`.

The Helm portal path and the operator portal path are now two separate deployments, and the
`latest` Quay tag is mutable, so an enable can pull a different image than the one that was
verified.

## Decision

For the AMCE addon (`amce`, formerly `apme-eap`):

### Portal: Automation Portal Operator

- The portal is deployed through the Automation Portal Operator and an `AutomationPortal`
  custom resource, extending ADR-057 rather than forking it: OLM install, CPU headroom
  preflight (ADR-025), AAP OAuth callback for the portal route, ingress CA mount, ownership
  and UID tracking for `disable`.
- The six AMCE plugins are delivered through the operator's native OCI plugin-bundle fields
  (`PORTAL_PLUGIN_OCI_IMAGE` / `PORTAL_PLUGIN_TAG` pattern). CI publishes the same verified,
  normalized plugin pack that it bakes into the portal image as an OCI dynamic-plugin bundle
  image, so one verified artifact feeds both delivery mechanisms.
- The RHDH hub stays pinned to 1.10 on amd64, because the plugins are built and validated
  against `rhdh-hub-rhel9:1.10`. arm64 follows the ADR-057 community profile until upstream
  publishes an arm64 operator bundle.
- The baked portal container remains the default artifact for the Helm path until the
  operator path passes cluster smoke tests; the Helm roles are then feature-frozen (ADR-054)
  and removed in a later release.

### Gateway and engine: ansible/apme-operator

- The gateway/engine stack is deployed by applying the pinned `ansible/apme-operator`
  release `install.yaml` and creating an `Apme` custom resource in the `apme` namespace,
  replacing the `apme` Helm chart. The operator install is version-pinned; release images are
  multi-arch.
- Topology: Simple (the only v1 topology), `replicas: 1`, OpenShift Route exposure with the
  discovered host, managed single-replica Postgres with operator-generated TLS.
- `spec.version` is an APME calendar release tag published under `quay.io/ansible/apme-*`,
  not an operator release tag; the default is recorded in `addons/apme-eap/defaults.yml` and
  overridable with one environment variable.
- Galaxy seeding keeps its current target semantics: the operator creates the owned
  `{name}-proxy-admin` token Secret that authenticates Gateway configuration pushes, and
  `APME_PROXY_REQUIRE_GATEWAY_CONFIG=1` makes the proxy wait for Gateway configuration, so
  the existing `apme_pah_seed_apme_galaxy_servers` step retargets at the operator-managed
  Gateway without changing what it seeds.
- Abbenay: the operator's `spec.abbenay.configMapRef` seeds the persistent configuration
  **only when `config.yaml` does not exist**, which does not reproduce the ADR-047
  overwrite-on-every-enable semantics. Until PR 3b lands, the addon keeps the ADR-047 PVC
  patch step for the bundled `chat: true` config and records the deviation here; if the CR
  surface grows a full config field, the patch step is removed in favour of the CR.

### Images: one verified source, pinned references

- The verified plugin artifact from `ansible/ansible-rhdh-plugins` resolved by
  `ci/fetch-plugin-artifact.py` is the single source for both the baked portal image and the
  OCI plugin bundle. Nothing else may feed a deployed AMCE portal.
- Deployments prefer a digest or immutable tag reference. The mutable `latest` alias stays
  the documented default only until the first verified immutable tag is pinned in
  `defaults.yml`; the CI promotion gate (PR #248) remains the only writer of `latest`.
- The local `Containerfile.ci` build (`APME_PRELOADED_IMAGE_REF=""`) is demoted to a
  developer escape hatch and is documented as such.

### Naming

User-facing naming follows [ADR-059](059-amce-rebrand.md); cluster-facing identifiers
(namespace `apme`, owner label `aap-demo-apme-eap`, CR names) are unchanged by this ADR.

## Consequences

### Positive

- One deployment mechanism per component, reconciled by operators, matching the rest of the
demo (AAP operator, portal v2).
- The verified pack feeds both the baked image and the OCI bundle, so plugin drift between
  the two paths is impossible.
- `apme-operator` release images are multi-arch, removing the Helm path's architecture
  split for the gateway stack.
- Gateway lifecycle, RBAC, NetworkPolicies, and Postgres TLS become operator-managed
  instead of hand-rolled chart behaviour.

### Negative

- Two new operator installs (portal operator, apme-operator) increase CPU requests on
  single-node CRC; the ADR-025 preflight numbers must be re-measured for the combined
  profile.
- `apme-operator` v1 excludes split topology, multi-replica, and backup/restore; the addon
  must not promise them.
- The Abbenay seed-only semantics diverge from ADR-047 until the PVC patch step is removed.
- The v1 `portal-operator` shell addon and the Helm roles linger until smoke-tested
  replacement lands.

### Neutral

- Upstream repositories (`ansible/apme`, `ansible/apme-operator`) and the Quay organization
  still use APME names; this ADR governs aap-demo only.
