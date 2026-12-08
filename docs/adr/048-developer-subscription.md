---
type: Decision
title: Opt-in developer subscription attachment
description: How deploy can attach an individual developer entitlement with credentials in the native OS store.
---

# ADR-048: Opt-in Developer Subscription Attachment

**Status**: Proposed

**Date**: 2026-12-03

**Extends**: [ADR-036](036-subscription-manifest.md)

## Context

Developers rebuilding a personal AAP demo can use online subscription lookup to avoid exporting a manifest.
The older Bash addon saves a personal Red Hat login in a file and can select a different entitlement when it finds
no developer subscription. ADR-036 established explicit consent to spend subscription capacity in the Python CLI.

## Decision

Add a per-invocation `deploy --auto-attach-subscription` flag. Once AAP reports it is unlicensed, send the
login over HTTPS verified with the ingress CA. Resolve the route serving the operator-owned gateway pods
using the existing gateway helper. Use the controller configuration API and reject redirects.
A successful lookup lets AAP retain credentials for renewal.

Select a single distinct, valid AAP entitlement identified by the developer license type or the individual developer
subscription's full name. Skip ambiguous results. Keep the controller's subscription ID type when attaching and
check the returned license and ID before reporting success.

Keep the username and password together in one keyring entry. Use the existing lazy secret store and select the
native backend explicitly, including when keyring returns a chain containing file plugins. Read a new password
with echo disabled. Save the login after a successful eligible lookup. The new command takes credentials only at
the terminal and reads its saved login only for an explicit developer attachment or local credential management.

## Consequences

A later deploy with the flag can reuse the login without a terminal. The account is available to processes with
access to the user's unlocked credential store. AAP also retains a copy after lookup, even if attachment is skipped.
`config --clear-credentials` removes the local subscription login. Managing the controller copy is a separate
action in AAP. The Python flow neither imports nor creates the Bash plaintext credential file.

If the store is unavailable, lookup fails, or the entitlement is ambiguous, report the problem and finish deploying
AAP. Users can choose an entitlement in the web UI or use the manifest workflow from ADR-036.

The general Python support floor remains 3.9. For the opt-in macOS Keychain test, use a Python 3.13-or-earlier
virtual environment. The current `keyring` macOS backend can return Security error `-50` under Python 3.15;
the native credential-store test therefore stays on the known-good interpreter until that dependency boundary is
resolved. Python 3.15 may still run the unit suite as a compatibility check.

## Alternatives considered

- Reusing the Bash addon would bring its plaintext login and fallback to other subscriptions into the Python command.
- Accepting a backend selected by a keyring plugin could send the login to a plaintext file.
- Enabling attachment through a saved setting would allow a later ordinary deploy to transmit a personal login.

## References

- [Issue #349](https://github.com/RedHatOfficial/aap-demo/issues/349)
- [Original Bash addon](https://github.com/RedHatOfficial/aap-demo/pull/222)
- [Manifest implementation](https://github.com/RedHatOfficial/aap-demo/pull/307)
- [AAP online subscription lookup][lookup]

[lookup]: https://docs.redhat.com/en/documentation/red_hat_ansible_automation_platform/2.7/install-proc_aap_activate_with_credentials
