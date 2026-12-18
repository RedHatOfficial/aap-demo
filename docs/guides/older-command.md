---
type: Guide
title: The older command
description: How to keep the bash aap-demo command for features the new one does not have yet.
tags: [bash, install, compatibility]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
sources:
  - id: v2-to-main
    resource: https://github.com/RedHatOfficial/aap-demo/blob/main/docs/v2-to-main.md
    title: v2 to main
    author: human:aknochow
    last_modified: 2026-10-28T00:00:00Z
---

# The older command

Some jobs still belong to the original bash command: Automation Orchestrator and a handful of other
legacy operations. That command keeps working. Use it for those jobs, and use the new command for
create, deploy, day-to-day cluster care, the Automation Portal, and product demos (`aap-demo enable product-demos`).

## Install it from a checkout

```bash
git clone https://github.com/RedHatOfficial/aap-demo.git
cd aap-demo
./install.sh
```

`./install.sh` links `~/.local/bin/aap-demo` to `aap-demo.sh`.

The pull secret for this command goes here:

```bash
mkdir -p ~/.aap-demo
cp ~/Downloads/pull-secret.txt ~/.aap-demo/pull-secret.txt
```

Its kubeconfig is `~/.aap-demo/kubeconfig.microshift`. Unlike the new command, that file is not copied into
`~/.kube/config`. Updating this command is `git pull` and `./install.sh` again.

## Use both commands

Rename the bash command so the new one can have the `aap-demo` name:

```bash
mv ~/.local/bin/aap-demo ~/.local/bin/aap-demo-v1
pipx install aap-demo
```

Then:

```bash
aap-demo deploy
aap-demo enable portal
```

If you would rather call the script directly, `./aap-demo.sh` in a checkout is the same program.

## Fleet on the older command

`aap-demo-v1 enable fleet` still builds virtual machines with QEMU. The new command's Fleet is different:
those machines are pods inside the cluster. Pass `--backend kube-native` on the bash command only when you
mean the new kind.

## What we are not doing

We are not turning the older command off. It is feature-frozen, though: new features and new platform
support land only in the new command. When a platform change needs new installer work — for example
the Automation Orchestrator 2026.8 execution-plane database — the support ships in the v2
installers (the Python native path, and the PowerShell native path on Windows), and the affected
addon's page says the new way to run it. Fixing something the older command itself broke is
different; report it as an issue. See [ADR-054](../adr/054-v1-bash-feature-freeze.md).
