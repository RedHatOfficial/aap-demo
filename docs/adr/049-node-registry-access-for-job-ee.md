# ADR-049: Node Access to the AAP Registry Route for Job EE Images

**Status**: Proposed

**Date**: 2026-12-10

**Authors**: aap-demo contributors

## Context

Automation job pods (`automation-job-*`) can use an execution environment (EE)
hosted in Private Automation Hub. Hub's container registry is served on the
AAP gateway route, `aap-<namespace>.apps.127.0.0.1.nip.io`.

The image pull for a job pod is done by CRI-O on the OpenShift Local VM, not by
a pod. The existing route-resolution work does not reach it:

- The CoreDNS rewrite ([ADR-007](007-coredns-route-resolution.md)) and the AO
  `hostAliases` only apply to pod DNS. On the node, `*.nip.io` resolves to
  `127.0.0.1`, which is the node itself. Nothing listens there, so the pull
  fails with `dial tcp 127.0.0.1:443: connect: connection refused`.
- The route is served with the MicroShift ingress CA. aap-demo trusts that CA
  on the user's workstation ([ADR-015](015-ingress-ca-user-store-trust.md)),
  but not inside the VM, so CRI-O fails with
  `x509: certificate signed by unknown authority`.

Both failures were reproduced and fixed by hand on a running cluster. Doing it
by hand does not survive `aap-demo create` or a restart, so it has to be
automated.

Constraints:

- The fix must not weaken image verification for any other registry.
- It must be idempotent and safe to run on every create, start and deploy.
- A node that is not reachable over SSH must not fail create or deploy.

## Decision

aap-demo configures the CRC VM so CRI-O can pull from the AAP registry route:

1. **Host pin**: `/etc/hosts` on the VM maps the route host to the
   `router-internal-default` ClusterIP (the same address used for the AO
   `hostAliases`). Any older line for that host is replaced, because the
   ClusterIP changes when the cluster is recreated.
2. **CA trust, scoped to the host**: the ingress CA is installed at
   `/etc/containers/certs.d/<route host>/ca.crt`. CRI-O reads this directory
   per registry, so TLS verification stays on and the trust applies to that
   one registry only. The CA is the one already saved by
   `includes/ingress-ca-trust.sh`.

The logic lives in `src/aap_demo/cluster/node_registry.py`, in the Python
command, and runs in one SSH call. `create` calls it after the ingress CA is
trusted, `start` after CoreDNS is re-applied, and `deploy` before the catalog
is created. It compares the current state first and changes nothing when the
VM is already configured, so CRI-O is never reloaded or restarted. The bash
script is not changed.

A VM that cannot be reached, or an ingress that does not exist yet, produces a
warning and never fails create, start or deploy.

## Consequences

### Positive

- Job pods can pull Hub-hosted EEs on a fresh cluster with no manual steps.
- TLS verification stays enabled; only the ingress CA is added, for one host.
- Re-running create, start or deploy is safe.

### Negative

- Another piece of VM state to keep correct after a restart or recreate.
- The configuration is specific to CRC/MicroShift and the nip.io route
  domain. Full OpenShift ([ADR-020](020-full-openshift-support.md)) is not
  affected, because its nodes resolve routes through real DNS.
- A rotated ingress CA must be re-installed by re-running deploy or start.

### Neutral

- Hub content is unchanged. An EE image that is not pushed to Hub still fails
  with `manifest unknown`, which is a content problem and not a cluster one.
- No change to the CoreDNS rewrite or the AO `hostAliases`.

## Alternatives Considered

### 1. `insecure = true` in `registries.conf.d`

Mark the route host as an insecure registry.

**Why not chosen**: It turns off TLS verification for the host, and it needs a
CRI-O reload. Trusting the CA reaches the same result without weakening
verification. This option was tried by hand and worked.

### 2. Point EEs at `registry.redhat.io` or another reachable registry

Avoid the Hub route entirely.

**Why not chosen**: It does not help users who host their own EEs in Hub, and
the node would then need Red Hat registry credentials.

### 3. Rely on the pull secret's "Verify SSL" setting

Set `Verify SSL: No` on the Hub registry credential in the controller.

**Why not chosen**: The setting only affects the controller. The pull secret
built for the job pod has no TLS option, and CRI-O ignores it.

## References

- [ADR-007: CoreDNS Route Resolution](007-coredns-route-resolution.md)
- [ADR-015: Ingress CA User-Store Trust](015-ingress-ca-user-store-trust.md)
- [ADR-020: Full OpenShift Support](020-full-openshift-support.md)
