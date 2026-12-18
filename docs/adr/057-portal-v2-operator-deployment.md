---
type: Decision
title: Native V2 Automation Portal Operator Deployment
description: How the Python add-on installs Automation Portal through OLM and scopes resource cleanup.
---

# ADR-057: Native V2 Automation Portal Operator Deployment

**Status**: Proposed

**Date**: 2026-12-16

**Authors**: aap-demo maintainers

## Context

The Automation Portal add-on was originally deployed by the v1 shell command and
Helm charts. That path split the x86 and ARM deployments, depended on local
workarounds for MicroShift route resolution, and could retain an outdated ingress
CA. It also made the portal deployment different from the operator-managed
resources used elsewhere in the demo.

The v2 add-on must support the Python CLI on both amd64 and arm64 while keeping
credentials out of the repository and preserving the existing `enable`,
`disable`, and `status` lifecycle. The public product name is Automation Portal;
new user-facing routes should not use Backstage as the product name.

## Decision

For v2, `aap-demo enable portal` is a native Python add-on that deploys the
Automation Portal exclusively through the Automation Portal Operator and its
`AutomationPortal` custom resource. It does not invoke the v1 shell installer or
Helm.

The add-on will:

- install the operator through OLM and wait for its CRD and CSV to become ready;
- run the CPU headroom preflight from ADR-025 before changing cluster state,
  warn when scheduling headroom is low, and continue so the operator can settle
  after capacity is freed;
- select the RHDH image by cluster architecture, using the community ARM image
  profile on arm64 and the Red Hat image profile on amd64. The stock Red Hat
  catalog remains pinned to RHDH 1.10 and `fast-1.10`; custom operator catalogs
  can select a compatible channel with `PORTAL_RHDH_CHANNEL` and an image with
  the existing `PORTAL_RHDH_*` overrides;
- configure the plugin bundle through the operator's native OCI bundle fields.
  amd64 keeps the Red Hat registry default. The ARM profile uses the pinned,
  public native bundle `quay.io/aapdemo/automation-portal-catalog` and its
  digest below; `PORTAL_PLUGIN_OCI_IMAGE` and `PORTAL_PLUGIN_TAG` remain
  available for replacing that temporary artifact. The add-on removes a stale
  `quay.io` credential from the portal's copy of the existing AAP pull secret
  when this exact public bundle is selected, while retaining Red Hat
  credentials for entitled images;
- use the public route `automation-portal.<apps-domain>` and configure the AAP
  OAuth callback for that exact host;
- fetch the live OpenShift ingress CA when SSL verification is enabled and
  provide it to the portal through `portal-ingress-ca`;
- apply the MicroShift router host alias required for portal-to-AAP traffic;
- wait for the initial RHDH rollout before adding the router host alias to the
  generated Backstage resource, set its deployment patch strategy to
  `Recreate`, then wait for the next rollout so two pods do not migrate the same
  PostgreSQL database concurrently;
- store generated OAuth credentials in the existing scoped secret store and
  apply only Kubernetes Secret references to the portal resource; and
- record exact resource identities, labels, and UIDs so `disable` removes only
  resources created by this add-on, refuses unowned resources, and keeps local
  credentials until AAP revocation succeeds.

The portal namespace uses `restricted` Pod Security Admission labels and never
grants `anyuid` or `privileged` to its entire ServiceAccount group. When a
catalog is copied into that namespace, a namespaced RoleBinding grants
`nonroot-v2` only to the catalog ServiceAccount; the default ServiceAccount
receives the same binding only for the OLM bundle-unpack window, and that
binding is removed on success or failure.

The current upstream operator hard-codes its RHDH Subscription to
`openshift-operators`. Until that dependency is configurable, v2 creates or
uses that shared namespace without changing its namespace-wide security policy.
When the catalog is copied there, the same named ServiceAccount RoleBinding
pattern is used. The add-on creates the RHDH Subscription before submitting the
Portal resource, records the UID returned by the create request, and refuses an
existing Subscription, even if one appears during operator installation.

Disable leaves the shared namespace, its OperatorGroup, and OLM-generated
resources in place.

Before reusing or revoking credentials, the add-on verifies the cluster and
AAP instance UIDs and checks the IDs in the scoped store against the ownership
record. It saves the application before requesting a token so a retry can
resume safely. Destroying the CRC VM clears local Portal state. Version 2
ownership files lack these UIDs. Disable an existing installation with its
original CLI before upgrading.

The v1 shell and Helm implementation remains historical reference material and
is feature-frozen under ADR-054. Existing Helm ADRs are not rewritten; this ADR
defines the v2 replacement path.

The add-on checks the catalog's architecture label before changing the cluster.
The tested Red Hat catalog marks the RHDH operator as amd64-only. Selecting a
community ARM application image alone cannot change the operator's scheduling
requirements.

The tested v4.22 Red Hat catalog exposes `automation-portal-operator` on the
`fast` channel, but its current package metadata marks only `amd64` as
supported. The stock operator bundle is therefore not treated as multi-arch;
ARM smoke tests require a catalog/operator build that explicitly supports
`arm64`. The tested ARM profile uses `PORTAL_OPERATOR_SOURCE` and
`PORTAL_OPERATOR_SOURCE_NAMESPACE` to select a custom catalog containing the
ARM Portal bundle and the ARM RHDH 2.1 bundle, and uses
`PORTAL_RHDH_CHANNEL=fast-2.1`.

The stock Portal Operator bundle previously generated a Backstage flavor entry
named `lightspeed`, including when that entry was disabled, so the stock path
continues to use RHDH 1.10. The tested ARM/community Portal bundle is built for
RHDH 2.1 and is paired with the community ARM runtime image
`quay.io/rhdh-community/rhdh:next-2.1` through explicit overrides. Keep that
profile opt-in until the upstream bundle publishes the same compatibility and
architecture support.

The architecture-specific tag expired. Before using the community profile,
check that the current image still reports `arm64`.

```bash
skopeo inspect --override-os linux --override-arch arm64 --no-tags \
  --format '{{.Architecture}}' docker://quay.io/rhdh-community/rhdh:next-2.1
```

MicroShift does not serve the OpenShift `config.openshift.io/v1` `APIServer`
resource. The upstream RHDH 2.1 operator otherwise detects OpenShift from the
Route API and unconditionally starts its TLS profile watcher, which causes the
operator to crash before it can reconcile a `Backstage` resource. The tested
ARM catalog uses a minimal downstream build of the upstream operator that
checks discovery for that API and skips only the watcher when it is absent.
Until that change is accepted upstream, the patched bundle is a local test
artifact rather than a supported product release.

The local ARM profile also uses a temporary portal-operator compatibility build.
The public community RHDH image does not contain the Red Hat-only
`dynamic-plugins.default.yaml` file, and its plugin set cannot resolve the
Red Hat catalog's disabled `ref://` entries. The temporary portal-operator
build omits those entries when the selected runtime is the community RHDH image.
The tested local catalog is
`quay.io/aapdemo/automation-portal-catalog:arm64-community-rhdh-09ae338-microshift-v3`;
its portal CSV is currently overridden to use
`quay.io/aapdemo/automation-portal-catalog:portal-operator-arm64-community-rhdh-catalog-fix`
and its RHDH CSV uses
`quay.io/aapdemo/automation-portal-catalog:rhdh-operator-2.1.0-arm64-microshift`.
The add-on selects this profile through explicit `PORTAL_*` overrides rather than
making the test catalog a default:

```text
PORTAL_OPERATOR_SOURCE=automation-portal-catalog
PORTAL_OPERATOR_SOURCE_NAMESPACE=automation-portal
PORTAL_RHDH_CHANNEL=fast-2.1
PORTAL_RHDH_REGISTRY=quay.io
PORTAL_RHDH_REPOSITORY=rhdh-community/rhdh
PORTAL_RHDH_TAG=next-2.1
PORTAL_PLUGIN_OCI_IMAGE=quay.io/aapdemo/automation-portal-catalog
PORTAL_PLUGIN_TAG=sha256:930fa5c791cf0ac4100ff6b0d86e751838f81b34ef5d3084890f9ea89d289e34
PORTAL_PLUGIN_REGISTRY=registry.redhat.io
PORTAL_PLUGIN_CATALOG_INDEX_IMAGE=quay.io/rhdh/plugin-catalog-index:2.1
```

The ARM bundle was built from the upstream `ansible/ansible-backstage-plugins`
source and published to the existing public Quay repository as a temporary
compatibility artifact. It uses the operator's `schema-1`/`package-name-v1`
release inventory and contains 18 plugin artifacts with their embedded package
dependencies materialized. No new pull secret is required.

## Validation

The ARM profile has been exercised on MicroShift with the custom catalog and
the RHDH operator CSV reaching `Succeeded`. The community RHDH runtime,
temporary operator catalog, and public plugin bundle are fetched from Quay;
the existing AAP pull secret remains available for Red Hat-entitled images.

The latest live reconciliation verified the native plugin preflight, generated
the dynamic-plugin ConfigMap, reached `AllReady`, and served the Automation
Portal route with HTTP 200. The OAuth sign-in/token-exchange path still needs a
separate browser check.

This is a temporary ARM test profile. When an upstream ARM-capable
Automation Portal/RHDH operator combination supports the community runtime,
remove the custom catalog and CSV image overrides and return the profile to the
upstream operator channel.

## Consequences

### Positive

- One Python lifecycle owns the portal deployment on amd64 and arm64.
- OLM and the operator own portal reconciliation instead of a second Helm
  deployment model.
- CPU pressure is reported before installation, which makes single-node
  MicroShift scheduling failures diagnosable.
- A refreshed ingress CA avoids the stale local-CA failure during AAP token
  exchange.
- The route and OAuth callback use the Automation Portal product name.
- Native unit tests can exercise rendering, ownership, and lifecycle behavior
  without starting a shell.

### Negative

- The operator and RHDH image must be available and compatible for each target
  architecture.
- The ARM plugin bundle is a temporary public Quay artifact pinned by digest;
  rotate it when an upstream ARM-compatible bundle is available.
- Existing Kubernetes resources and AAP OAuth objects without the v2 ownership
  record are refused rather than adopted or deleted; an operator upgrade may
  leave its cluster-scoped CRDs and roles for later reuse.
- The MicroShift host-alias patch remains a platform-specific post-reconcile
  step until the operator exposes an equivalent supported configuration.
- The v1 path remains in the repository for existing users, so documentation
  must distinguish historical v1 behavior from the v2 command.

### Neutral

- AAP OAuth application and catalog-token provisioning remain part of portal
  enablement.
- The add-on continues to use the repository's shared `AppContext`, Kubernetes,
  TLS, output, and state-store seams.

## Alternatives Considered

### Keep Helm as the v2 deployment path

Rejected. It preserves the architecture split and the ARM-specific deployment
logic that motivated this migration.

### Continue extending the v1 shell installer

Rejected. New portal behavior belongs in the native Python CLI; v1 is
feature-frozen by ADR-054.

### Deploy a standalone portal Deployment from aap-demo

Rejected. It would duplicate operator reconciliation and bypass the supported
Automation Portal custom resource.

### Use the entitlement-gated Red Hat plugin image on ARM

Rejected for the current profile. The tested entitlement did not provide a
usable ARM-compatible native bundle, while the public pinned OCI bundle passed
the operator's package-layout validation.

## References

- [ADR-002: Portal Helm Deployment Architecture](002-portal-helm-deployment.md)
- [ADR-004: Portal Helm Addon Architecture](004-portal-helm-addon.md)
- [ADR-025: Portal Operator CPU Preflight](025-portal-operator-cpu-preflight.md)
- [ADR-046: Native V2 Migration of Non-AO Bash Addons](046-native-v2-addon-migrations.md)
- [ADR-054: v1 Bash Addon Feature Freeze](054-v1-bash-feature-freeze.md)
- Issue #479: Port the portal add-on installer to native Python (`feature/portal-v2`)
- [Automation Portal Operator configuration reference](https://docs.redhat.com/en/documentation/red_hat_ansible_automation_platform/2.7/install-automation_portal_operator_configuration_reference)
