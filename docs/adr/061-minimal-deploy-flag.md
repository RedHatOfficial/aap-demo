---
type: Decision
title: A --minimal Flag for the Smallest Deploy Footprint
description: aap-demo deploy --minimal selects the controller CR (gateway and controller only); --minimal together with --cr is an error; deploy.minimal exposes the choice via config and env; add-ons that declare a reduced-footprint profile accept enable --minimal.
---

# ADR-061: A --minimal Flag for the Smallest Deploy Footprint

**Status**: Proposed

**Date**: 2026-12-23

**Authors**: aap-demo maintainers

## Context

The default CRC VM is 4 CPUs / 12 GB. `aap-demo deploy` applies the `minimal`
CR template, which deploys gateway, controller, hub, EDA, and metrics-server.
On that VM, adding heavier add-ons such as `mcp-server` plus `ao` can leave
the AO `execution-plane-worker` pod `Pending` with `Insufficient cpu`
(issue [#492](https://github.com/RedHatOfficial/aap-demo/issues/492)).

A smaller option already exists but is not discoverable: `--cr controller`
applies the controller-only CR (gateway and controller, with hub and EDA
disabled). The template name is misleading, though. `minimal` is the
bash-era default (`${CR:-minimal}`) and is the full-stack CR, not the
smallest one. Users have to know that trivia to right-size a small VM, and
users can already save `deploy.cr: controller` or set `CR=controller`.
The proposed flag makes that choice easier to find.

The issue author also asked for the choice to be exposed via configuration
(`minimal: true`), so the option persists across redeploys and behaves like
every other `deploy.*` setting (config, environment variable, and flag with
one precedence order).

Numbering: the issue asks for "ADR-055", but that number was taken the day
after the issue was filed by
[055-macos-crc-startup](055-macos-crc-startup.md) (PR #483). This record
takes the next available number, 061.

## Decision

1. **Flag.** `aap-demo deploy --minimal` selects the `controller` CR — the
   gateway-and-controller-only template in `src/aap_demo/data/crs/`. It is an
   alias for `--cr controller`, not a new CR template; the bundled template
   set is unchanged.

2. **Naming.** `--cr minimal` keeps its current meaning (the full-stack
   template, the bash legacy default). `--minimal` (the flag) means the
   smallest footprint. Help text and the deploy guide state the difference
   explicitly. The templates are not renamed: a rename would break saved
   configs, scripts, and docs that reference `cr: minimal`.

3. **Conflict rule.** Passing `--minimal` together with `--cr` is an error
   before anything is applied, with a message naming both selectors (exit
   code 2, the argparse usage-error convention). The same rule applies to
   resolved configuration: `deploy.minimal: true` (or `AAP_DEMO_MINIMAL=true`)
   combined with an explicit `deploy.cr` / `--cr` that is not `controller` is
   an error. Check the source of `deploy.cr` before applying the schema
   default. The implicit `minimal` template and an empty `CR` value both
   count as unset, so `--minimal` alone selects `controller`.

4. **Config and env exposure.** A new boolean setting `deploy.minimal`
   (default `false`), settable via environment variable `AAP_DEMO_MINIMAL`
   and the `--minimal` flag, with precedence flag > env > config > default —
   the pattern established by `deploy.auto_license` (ADR-036 update, PR
   #692). It is implemented as a schema key in `data/schema/deploy.yaml`, so
   the schema-driven argument builder (`cli/_schema_args.py`) generates the
   flag and the parity test stays green without touching
   `CLI_ONLY_OPTIONS`. Like `--cr`, the flag selects the CR for that deploy;
   `deploy.minimal: true` in the config is the persistent path so redeploys
   stay minimal.

5. **Add-on opt-in contract.** `aap-demo enable <addon> --minimal`:
   - An add-on that declares a reduced-footprint profile in its schema
     accepts the flag and applies that profile. The framework passes
     `args.minimal` to `enable()`; add-ons that do not declare the
     capability ignore it.
   - First consumer: the `ao` add-on maps `--minimal` to its existing
     low-resource profile (`AO_LOW_RESOURCE`, ADR-027). The Python
     implementation in `src/aap_demo/addons/ao/instance.py` already
     defaults to one replica. The flag requests that profile explicitly.
   - An add-on without a reduced profile accepts the flag but is unaffected.
     The CLI prints an explicit note (`<addon> has no reduced-footprint
     profile; enabling its full footprint`) and the enable/deploy summary
     keeps reporting the add-on's resource requests, so the footprint
     pressure stays visible. This is not an error: blocking `enable` would
     prevent legitimate use on hosts with headroom.

6. **Scope.** `deploy` and `enable` only. `--minimal` does not resize the VM
   (that stays with `create`, ADR-034) and does not change `status` or
   `diagnose` output beyond their existing resource reporting. The v1 bash
   CLI is unaffected (feature-frozen per ADR-054); the flag is Python-CLI
   only.

## Consequences

### Positive

- The smallest footprint is discoverable from `--help` instead of tribal
  knowledge, and it fits the small-VM story the `ao` and `mcp-server` add-ons
  already tell.
- No template renames: saved configs, scripts, and docs keep working.
- Config, env, and flag parity makes headless and GUI-driven deploys minimal
  the same way, and the choice persists across redeploys.
- The add-on contract generalizes ADR-027's one-off `AO_LOW_RESOURCE` switch
  into a pattern future add-ons can adopt.

### Negative

- Two ways to express the CR choice (`--minimal` vs `--cr`) need the conflict
  rule and help-text discipline to stay honest.
- `--cr minimal` remains a confusingly named template; this ADR and the docs
  carry the explanation until a future rename decision.
- Add-ons adopt reduced profiles incrementally; until they do,
  `enable --minimal` on them is a documented no-op.

### Neutral

- The bundled CR templates and the `--cr` flow are unchanged.
- `diagnose` and `status` keep their current resource reporting.

## Alternatives Considered

1. **Rename the `minimal` template** (for example to `standard`) and make
   `minimal` mean controller-only. Rejected: breaks saved configs, scripts,
   docs, and the bash-era `${CR:-minimal}` default; churn without a
   user-visible benefit over a new flag.

2. **Auto-select the controller CR on small VMs** (detect 4 CPUs / 12 GB and
   trim). Rejected: surprising and hard to debug, it fights explicit
   configuration, and VM sizing is already handled at `create` time
   (ADR-034).

3. **Make `--minimal` a boolean that trims the selected CR in place**
   (disable hub/EDA on whatever CR is chosen). Rejected: two sources of
   truth for CR shape, and the curated `controller` template already encodes
   the exact subset — a controller-only deploy renders the unmodified CR.

4. **Error on `enable --minimal` for add-ons without a reduced profile.**
   Rejected: blocks legitimate use on hosts with headroom; the explicit note
   plus resource reporting keeps the trade-off honest.

## References

- Issue [#492](https://github.com/RedHatOfficial/aap-demo/issues/492) —
  proposal, plus the config-exposure note from the issue author
- [ADR-027](027-low-resource-ao-replicas.md) — Low-Resource Automation
  Orchestrator Replicas (the `AO_LOW_RESOURCE` precedent)
- [ADR-008](008-addon-system.md) — Addon System;
  [ADR-060](060-native-python-addon-execution.md) — Native Python Addon
  Execution (where `enable --minimal` lands)
- [ADR-001](001-project-cli-architecture.md) — Project CLI Architecture;
  [ADR-054](054-v1-bash-feature-freeze.md) — v1 Bash Feature Freeze
- [ADR-034](034-create-vm-size-prompt.md) — Create VM Size Prompt (sizing
  stays with `create`)
- [ADR-036](036-subscription-manifest.md) and PR #692 — the
  `deploy.auto_license` flag/env/config precedence pattern
- [ADR-055](055-macos-crc-startup.md) — the record that took the number this
  issue originally requested
