---
type: Guide
title: Daily use
description: Start, stop, pause, and check a cluster you already created.
tags: [operations, status]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Daily use

After the first deploy, most days look like this.

```bash
aap-demo start       # turn the cluster on
aap-demo stop        # turn the cluster off
aap-demo status      # web address, password, and health
aap-demo ssh         # a shell on the cluster machine
```

## Pause AAP without shutting down

Idle leaves the virtual machine running and asks AAP to scale down, which frees memory inside the cluster.

```bash
aap-demo idle          # say whether it is paused
aap-demo idle true     # pause
aap-demo idle false    # wake it up
aap-demo watch         # follow the wake-up
```

`stop` is the one that returns the memory to your computer. Idle does not.

## When something looks wrong

```bash
aap-demo diagnose
aap-demo diagnose --ai
aap-demo repair
aap-demo must-gather
```

`diagnose` prints a health report. It exits with an error only when it cannot reach the cluster at all.
`diagnose --ai` sends that report (plus pod logs and events) to Cursor Agent, the Cursor CLI, or the Claude CLI.
`repair` is the one to try after the laptop sleeps and the site will not load. `must-gather` collects a folder
of logs you can hand to someone else.

### Could the router's DNS be the problem?

If the host cannot resolve the AAP route or connect to an add-on, check the DNS
servers configured on the home or office router. A router-provided resolver can
occasionally be unreliable or filter a lookup in a way that looks like an
`aap-demo` or CRC connectivity problem.

As a diagnostic test, change the router's DNS resolver to a known-good service,
such as Cloudflare DNS at `1.1.1.1`, then renew the computer's network
connection and retry the operation. Changing the router DNS to `1.1.1.1`
resolved the customer problem reported in [issue #411](https://github.com/RedHatOfficial/aap-demo/issues/411).

This is a network troubleshooting step, not a required `aap-demo` setting. If
the host resolves the route but workloads inside the cluster cannot resolve
cluster names, continue with the cluster DNS checks from `aap-demo diagnose`
instead.

## Remove AAP, or remove everything

```bash
aap-demo clean      # remove AAP, keep the cluster
aap-demo destroy    # delete the cluster
```

`destroy`, and `create` on a new VM, forget which addons were enabled, since they went with the old
cluster; their settings stay, so enable them again after `deploy`. `destroy --reset` also clears your saved
settings file. `aap-demo redeploy` removes AAP and installs it again.
`aap-demo redeploy-all` deletes the cluster, creates it again, and installs AAP.
