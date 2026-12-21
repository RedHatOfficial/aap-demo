# ADR-054: v1 Bash Addon Feature Freeze

**Status**: Proposed

**Date**: 2026-12-15

**Authors**: Adam Knochowski

## Context

The v2 Python CLI is the mainline. [ADR-046](046-native-v2-addon-migrations.md) is porting every
non-AO bash addon to a native Python implementation one addon per branch, and several have already
landed (`apme-eap`, `keycloak`, `mcp-server`, `opa`, `local-cache`, `eda-playground`,
`product-demos`). Windows runs the v2-native PowerShell path ([ADR-029](029-windows-feature-parity.md),
[ADR-030](030-windows-native-addon-execution.md)).

The v1 bash command stays available through `aap-demo-v1`, and today's docs promise open-ended
support: [ADR-046](046-native-v2-addon-migrations.md) says the legacy directories "remain available
to the older command", and [the older-command guide](../guides/older-command.md) says "We are not
turning the older command off, and we are not listing features as deprecated."

That promise no longer matches reality. Platform requirements now arrive from outside aap-demo and
land faster than v1 can absorb them. Automation Orchestrator 2026.8 (released 2026-12-11) requires
a fourth PostgreSQL database for its execution plane; the v2 native installer was fixed for it
within hours (#482, #484), but the same change would have to be re-implemented in the bash
installer to keep v1 current. Every platform change that only some installers receive makes them
drift apart — a review of #484 found exactly that gap between the Python and PowerShell paths.

Maintaining three parallel implementations of each addon (v1 bash, v2 Python, PowerShell native)
triples the surface for every platform change and slows the porting series that is supposed to
replace v1 in the first place.

## Decision

The v1 bash addon installers are **feature-frozen**:

- **No new features** are added to v1.
- **No new platform-requirement support is backported.** When a platform change needs new
  installer work (new operator requirements, new databases, new AAP versions' features), that work
  lands in the v2 installers only — the Python native path and the PowerShell native path on
  Windows. AO 2026.8+ support is the model case: the execution-plane database is provisioned only
  by the v2 installer, and the recovery path is to upgrade to v2.
- **Regressions are different.** Fixes for things that v2-era changes broke in v1 remain welcome at
  maintainer discretion. Freeze means "no new things", not "no fixes".
- The freeze is a **stated policy, not silent rot**. The older-command guide is updated to say so,
  and addon pages point users to v2 when new platform support is required.
- The PowerShell native path is v2 and is **not** frozen; it receives new platform support
  (#486).

The v1 bash installers remain working, retained as behavioral references per
[ADR-046](046-native-v2-addon-migrations.md), until each addon's v2 port is verified and the v1
path is retired in its own change.

## Consequences

### Positive

- One mainline: effort concentrates on the v2 porting series instead of parallel maintenance,
  which accelerates the remaining ports (including `portal`, #479).
- The installers stop drifting: each new platform requirement has exactly one implementation
  surface per supported platform.
- A clear, honest upgrade story: new platform requirements are the reason to move to v2, and the
  docs say so instead of users discovering it as unexplained breakage.
- Issue triage gets a consistent answer for v1 reports about new platform features: upgrade to v2.

### Negative

- v1 users on newer platform versions hit unsupported states (AO 2026.8 on v1 stalls with
  `SecretNotFound`; the documented recovery is to upgrade to v2 and re-run `enable ao`).
- If communicated poorly, the freeze reads as neglect rather than policy — the docs must carry it.
- Some users will perceive lost support, and maintainers must hold the line consistently.

### Neutral

- v1 keeps working for everything it already supports; the freeze itself breaks no existing
  install.
- Unported addons (notably `portal`) still run through v1 until their v2 port lands.

## Alternatives Considered

### Keep v1 fully supported (backport everything)

Rejected: triples the work for every platform change, delays the v2 porting series, and removes
any reason to migrate.

### Hard-remove v1 now

Rejected: too abrupt. The ADR-046 porting series is incomplete (`portal` and others still require
v1), and existing users need a working command while the ports land.

### Silent freeze (just stop fixing v1)

Rejected: users experience the freeze as a bug being ignored, which erodes trust instead of
driving migration. Writing the policy down is the deliverable.

## References

- [#482](https://github.com/RedHatOfficial/aap-demo/issues/482) — AO execution-plane stall
- [#484](https://github.com/RedHatOfficial/aap-demo/pull/484) — the v2 fix that motivated this
  decision
- [#486](https://github.com/RedHatOfficial/aap-demo/issues/486) — the PowerShell follow-up
- [#479](https://github.com/RedHatOfficial/aap-demo/issues/479) — `portal` v2 port, next in the
  series
- [ADR-040](040-addon-framework-and-bash-fallback.md) — the bash fallback this policy narrows
- [ADR-046](046-native-v2-addon-migrations.md) — the porting series this policy prioritizes
- [The older-command guide](../guides/older-command.md) — updated by this decision

## Addendum (2026-12-21): frozen scripts gain no new native callers

The AMCE playbook track (`addons/apme-eap`) used to bridge into the frozen v1
`setup-pah` addon: its `apme_pah_integration` role executed
`setup-pah/deploy.sh` (and through it `includes/galaxy-auth.sh`) to configure
the rh-certified / rh-validated Pulp remotes on AAP. That made a natively
executed track depend on a frozen bash script — the drift this freeze policy
exists to prevent.

Decision recorded with [#566](https://github.com/RedHatOfficial/aap-demo/issues/566):
the AMCE track keeps Ansible as its execution engine (the native Python ADR
scopes out playbook internals), but the bridge is gone — the role now
configures the remotes with native `kubernetes.core` and `ansible.builtin.uri`
tasks. Frozen v1 addons stay frozen and available through the v1 command;
native tracks must not invoke their scripts. When a native track needs a
capability that only exists in a frozen addon, port the capability natively
(as done here) rather than calling the script.
