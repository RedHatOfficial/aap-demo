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

Some jobs still belong to the original bash command: the legacy self-service portal
and add-on scaffolding. That command keeps working. Use it for those jobs, and use the new command for
create, deploy, day-to-day cluster care, and product demos (`aap-demo enable product-demos`).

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
aap-demo-v1 enable portal
```

If you would rather call the script directly, `./aap-demo.sh` in a checkout is the same program.

## Choosing a Fleet backend

The Python command defaults to pods on the cluster. For the same host virtual
machines as `aap-demo-v1 enable fleet`, use `aap-demo enable fleet --backend qemu`.
Select `--backend qemu` on subsequent Fleet commands to manage those VMs.

Keycloak consumer configuration, AO PR testing, `wire`, `storage`, and
`trust-ca` also run from Python. See the [command reference](../reference/commands.md).
