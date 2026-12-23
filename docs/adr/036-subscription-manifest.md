# ADR-036: Apply a Subscription Manifest Unless the User Opts Out

**Status**: Accepted

**Date**: 2026-11-01 (Updated: 2026-11-02, 2026-12-23)

**Authors**: aap-demo maintainers

---

## Context

AAP refuses to add hosts without a subscription, which stops Fleet from registering its nodes.
The bash `subscription-attach` addon runs after every deploy, using a Red Hat username and
password. The Python command had no equivalent.

Applying a subscription uses its capacity, and some users have little to spare.

## Decision

`deploy` looks for a manifest, in this order: `--manifest`, `AAP_DEMO_MANIFEST`, or the
`deploy.manifest_path` setting, then the newest `manifest*.zip` in the config directory, then in
the state directory. The file is only read. It is not moved, copied, or linked.

If AAP has no subscription and a manifest is found:

- Auto-licensing is on by default: `deploy` applies the manifest without asking, because
  saving it was the user's explicit act. Applying uses capacity from the subscription.
- `--no-auto-license`, `AAP_DEMO_AUTO_LICENSE=false`, or `deploy.auto_license: false` opts out.
- When opted out, `deploy` asks in a terminal, and the answer defaults to no.
- When opted out, with no terminal, or with `--yes`, it does not apply it and says how to.

A missing or rejected manifest is a note or a warning, not a failed deploy, because AAP works
without one. The pull secret gets the same search folders.

Updated 2026-11-02: both searches also look in `~/.aap-demo`, after the state directory. Users who keep a
pull secret there for the older command no longer need a second copy.

Updated 2026-12-23: the default flipped to on (#495). A saved manifest is an explicit act, so
`deploy` now finishes the job instead of asking again. Config files that omit `deploy.auto_license`
pick up the new default on their next deploy; set it to `false` to keep the old ask-first
behavior. A manifest AAP cannot use is rejected by AAP and reported as a warning, so a wrong file
costs a deploy note, not a subscription.

## Consequences

### Positive

- No Red Hat password is stored or prompted for.
- A file can be dropped in `~/.config/aap-demo/`, which is easy to create.
- Saving the manifest is the only explicit step; the deploy then completes the job.

### Negative

- Reads a credential into the process, which the pull secret avoids.
- A second place to look for each file, which `deploy` reports for the manifest.
- A manifest saved long ago is applied on the next deploy without asking. AAP accepts any valid
  manifest, so a stale file can use capacity meant for another AAP. The opt-out exists for this.

### Neutral

- An AAP that already has a subscription is left alone.
- The bash addon is unchanged.

## Alternatives Considered

### Port the username and password flow

Requires storing Red Hat account credentials.

### Move the file into the state directory, or link it

Files that change location are confusing, and a move or link adds failure modes without a benefit,
because AAP stores the subscription once it is applied.

### Apply automatically by default

Could use up capacity the user meant for something else.

Adopted 2026-12-23; the opt-out flag and the warning on a rejected manifest cover the capacity concern.

## References

- [ADR-048: Opt-in Developer Subscription Attachment](048-developer-subscription.md) proposes a second opt-in method.

- [ADR-032: Fleet v2 Addon](032-fleet-v2-addon.md)
