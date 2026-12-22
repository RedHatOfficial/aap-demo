---
type: Decision
title: Native Python Addon Execution
description: Every add-on enabled through the V2 CLI runs as native Python; the bundled Bash bridge that executes legacy deploy.sh installers is retired, and Windows no longer needs Git Bash to enable add-ons.
---

# ADR-060: Native Python Addon Execution

**Status**: Proposed

## Context

The V1 Bash CLI is feature-frozen (ADR-054) and the V2 Python CLI is the
implementation of record. Add-ons that were never ported still work through
`src/aap_demo/addons/shell.py` (`ShellAddon`), which executes bundled copies of
the legacy `addons/*/deploy.sh` installers (bundled per ADR-040 under
`aap_demo/bundled/`). On Windows that path requires Git for Windows:
`core/platform_tools.py` searches for `bash.exe`, and the docs tell Windows
users to run `enable` inside WSL2.

Native Python `Addon` implementations (`kind = "native"`) already exist for
most families: `ao`, `apme-eap` (AMCE), `keycloak`, `local-cache`,
`mcp-server`, `monitoring`, `ollama`, `opa`, `portal`, and `product-demos`
(ADR-056 and ADR-057 track the Product Demos and portal-operator ports).
The registry excludes `ao` and `mcp-server` from shell registration, so
their entries in `BUNDLED_ADDON_DIRS` are redundant. Only `eda-playground`
still runs through the bundled shell installer.
`setup-pah` is deliberately routed to the frozen V1 CLI (`_LEGACY_CLI`) and
`registry` is a standalone Bash script route.

Issue #441 tracks the ports. Two unindexed plan documents predate this
ADR: `docs/plans/2026-11-17-bash-addons-v2-migration.md` (per-add-on
migration gates) and `docs/plans/windows-native-addon-port.md` (a
PowerShell-native direction). This repository records decisions in ADRs, not
plan documents; this ADR supersedes both.

## Decision

1. Every add-on enabled through the V2 CLI runs as native Python. No add-on
   operation may invoke `bash`, `sh`, WSL, or a bundled `deploy.sh` script.
2. `ao` and `mcp-server` come out of `BUNDLED_ADDON_DIRS` immediately: their
   native implementations already exist and the Bash entries are stale.
3. `eda-playground` is ported to a native Python `Addon` in one PR with the
   repository's usual offline test gate.
4. Move `scripts_root` to a shared resource module before removing
   `ShellAddon` and `BUNDLED_ADDON_DIRS`. Keep the wheel data that native
   add-ons read, including AO manifests, Product Demos playbooks and EDA
   Playground manifests. Retire Bash discovery after its last test user is
   gone (#567).
5. Windows `enable` works from native Python with no Git Bash. The WSL2 note
   remains only where cluster tooling genuinely requires it; the AMCE
   playbook runtime on Windows is tracked separately. Addon-internal
   Ansible playbooks are out of scope and stay as they are: this ADR
   retires the bash/sh *invocation paths* (the bundled-installer bridge,
   `deploy.sh` execution, and Git Bash discovery), not playbook internals
   or their host-binary prerequisites (`skopeo`, `podman`, `helm`).
6. `setup-pah` stays on the frozen V1 CLI per ADR-054 until an explicit port
   decision. The `registry` standalone Bash route is inventoried and ported
   or explicitly deferred in a follow-up ADR.

## Consequences

### Positive

- One implementation language for the V2 CLI; no dual maintenance of a
  `deploy.sh` and its Python equivalent.
- Windows loses the Git for Windows dependency for add-on enable.
- The "macOS/Linux only until ported" caveat disappears from `addon info`.

### Negative

- Porting `eda-playground` and unwiring Product Demos cost PR cycles.
- V1 `deploy.sh` scripts stay in the tree as the `setup-pah` source until
  ADR-054 is revisited.

### Neutral

- The wheel retains native resources as unused shell installers are removed.
- The two superseded plan documents can be deleted in a separate cleanup.

## Alternatives Considered

- Keep the Bash bridge and port add-ons opportunistically — rejected: it
  perpetuates the Windows Git Bash dependency and dual maintenance.
- PowerShell-native add-on execution on Windows (`windows-native-addon-port`
  plan) — rejected: contradicts the Python-owned direction of #380 and #445
  and ADR-056.
- Route remaining add-ons through the V1 CLI — rejected: ADR-054 froze V1.

## References

- Issue #441 (native addon ports)
- ADR-040 (bundled addon scripts), ADR-054 (V1 freeze), ADR-056 (Product
  Demos native), ADR-057 (portal operator native)
- PRs #380 (Windows setup Python-owned), #445 (first-class Windows create/deploy)
