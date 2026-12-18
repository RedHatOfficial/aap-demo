---
type: Decision
title: AMCE Rebrand
description: How the APME rename to AMCE lands in aap-demo as a user-facing rename with compatibility aliases, leaving cluster-facing and upstream identifiers unchanged.
---

# ADR-059: AMCE Rebrand

**Status**: Proposed

**Date**: 2026-12-18

**Authors**: aap-demo maintainers

**Relates to**: [ADR-019](019-apme-playbook-addon.md),
[ADR-054](054-v1-bash-feature-freeze.md),
[ADR-058](058-amce-operator-based-deployment.md)

## Context

The product formerly announced as APME rebranded to **AMCE**. Some artifacts already carry
the new name (for example the portal overlay's
`feedbackFormUrl: https://red.ht/amce-preview-feedback`), while the addon, commands,
documentation, and state all still say APME. Upstream repositories (`ansible/apme`,
`ansible/apme-operator`), the Quay organization, Helm chart names, and plugin names had not
announced the rename as of this writing.

A rename that touches cluster-facing identifiers orphans live installations: the namespace,
owner labels, Helm release names, and the state directory are recorded in clusters and in
`~/.aap-demo`, and existing enabled-addon lists refer to the old addon id.

## Decision

The rebrand is a **user-facing rename with compatibility aliases**, applied in layers:

| Layer | Action |
| --- | --- |
| User-facing prose (addon README, `aap-demo` help, status output, prompts, deployment report) | Renamed to AMCE, with "(formerly APME)" on first use per page. |
| CLI addon id | `amce` becomes the canonical id. `apme-eap` remains resolvable as a deprecated alias that prints a one-line deprecation warning. |
| Environment variables | `AMCE_*` accepted everywhere `APME_*` works; `APME_*` keeps working and warns when set. |
| Namespace (`apme`), owner label (`aap-demo-apme-eap`), Helm release names, CR names | Unchanged. |
| State directory and venv | Unchanged: the addon keeps its `apme-eap` state key so existing venvs, credentials, and namespace UID records stay valid. |
| Enabled-addon list | Migrated on the next `enable`: the legacy `apme-eap` entry is replaced by `amce`; `disable` and `status` accept both. |
| Upstream assets (Quay repos, `ansible/apme*`, chart and plugin names) | Unchanged until upstream renames; all references stay configurable values, not code. |
| Existing ADRs and CHANGELOG history | Not rewritten. This ADR is the mapping; the plan document tracks execution. |

The directory rename `addons/apme-eap` to `addons/amce` is deferred until the packaging and
`_addon_root()` lookup can move in one PR without breaking installed wheels.

Deprecation removal: the `apme-eap` alias and `APME_*` variables are removed no earlier than
one full release cycle after `amce` becomes canonical, and never while a published upgrade
path still records the old id.

## Consequences

### Positive

- Users see one name (AMCE) everywhere it matters; scripts and existing installs keep
working.
- No cluster surgery, no state migration risk, no orphaned namespaces or venvs.
- Upstream renames become values changes in `defaults.yml`, not code changes.

### Negative

- Two names coexist for at least one release cycle; documentation must say "formerly APME"
until the alias is removed.
- The addon directory and several internal identifiers keep the old name until a later,
packaging-safe PR.

### Neutral

- The official AMCE expansion must be confirmed with the product team before user-facing
strings ship; until then, pages spell out "AMCE" without expanding it.
