---
type: Reference
title: Commands
description: What each aap-demo command does in the 2.0.0 release candidate.
tags: [cli, reference]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Commands

These are the commands in the new `aap-demo` (the 2.0.0 release candidate). Jobs that are not listed as working here
still run with [the older command](../guides/older-command.md).

## You will use these

| Command | What it does |
| --- | --- |
| `create` | Build the local MicroShift cluster. |
| `deploy` | Install AAP. Default channel is `stable-2.7`. See [Choose a version](../guides/choose-a-version.md) and [Subscription](../guides/subscription.md). |
| `status` | Show the web address, the admin password, and whether things are up. |
| `start` / `stop` | Turn the cluster on or off. |
| `idle true` / `idle false` | Pause or wake AAP. No word after `idle` prints the current state. |
| `watch` | Follow an install or a wake-up until it settles. |
| `ssh` | Open a shell on the cluster machine. |
| `oc …` | Run `oc` against this cluster. Everything after `oc` is passed through. |
| `kubeconfig` | Refresh the login file and the `aap-demo` context in `~/.kube/config`. |
| `diagnose` | Print a health report: CRC on the host (the `crc` binary, its daemon, the VM's SSH forward), then the cluster. |
| `diagnose --ai` | Analyze that report with Cursor Agent, Cursor CLI, or Claude CLI (`AAP_DIAGNOSE_AI_BACKEND`). |
| `repair` | Fix the usual breakage after the laptop sleeps. |
| `must-gather` | Collect logs into a folder. An optional path picks the folder. |
| `clean` | Remove AAP and keep the cluster. |
| `redeploy` | `clean`, then `deploy`. |
| `redeploy-all` | Delete the cluster, create it again, and install AAP. |
| `destroy` | Delete the cluster. `--reset` also clears saved settings. |
| `update` | Upgrade the pipx install of the command. |
| `version` | Print the installed version, such as `2.0.0rc3`, and how this copy was installed. A git install adds the commit, as in `2.0.0rc3+g27b505d`, and the `git+...@ref` it came from. |
| `ocp-version-list` | List the MicroShift versions `create --ocp-version` can build on this host, newest first: the stable version for each OpenShift release, which one is the default, and whether CRC ships it or `create` downloads it. `--all` adds versions aap-demo doesn't support. Needs no cluster. |
| `storage 120 80` | Save a 120 GB disk and an 80 GB persistent volume pool for the next CRC create. Use `storage --output json` to read the sizes. |
| `trust-ca` | Fetch the current ingress CA and repair host trust. Follow any OS approval prompt, then rerun to verify trust. |
| `wire` | Repair route DNS and reconnect installed AAP and AO integrations. |
| `keycloak configure --target aap` | Preview Gateway OIDC settings. Add `--apply` to save them and `--map-groups` to configure lab roles. Targets are `aap`, `ao`, and `all`. |
| `enable ao-pr-testing` | Install the PR validation workflow after enabling AO. Requires Helm and kubectl. Use `disable ao-pr-testing` to remove it. |
| `enable fleet --backend qemu --image PATH` | Start host VMs using a QCOW2 cloud image. Add `--no-import` to use them without AAP. [Host Fleet](../../addons/fleet/README.md) |
| `enable fleet` | Add the practice machines. `--no-import` skips registering them in AAP. |
| `disable fleet` | Turn those machines off. Leaves their AAP registration. |
| `enable product-demos` | Install the Ansible product demos into AAP. Needs `bash`, `curl`, and `jq`. |
| `disable product-demos` | Drop that addon from settings. The templates stay in AAP. |
| `fleet list` | Show the practice machines. |
| `fleet add --os ubi9` | Add one machine. `--name` picks the name. `ubi10` is the other choice. |
| `fleet remove NAME` | Remove that one machine. |
| `fleet destroy` | Remove the machines and the AAP records this add-on created. |
| `deploy --auto-attach-subscription` | Attach your individual developer subscription using the OS credential store. See [Subscription](../guides/subscription.md). |
| `config --clear-credentials` | Remove the Red Hat subscription login from this computer. |
| `config …` | Read and write settings. See [Settings](settings.md). |
| `redhat-status` | Show public Red Hat service incidents. `rh-status` is the short name. |

## Accepted, then refused

These names exist so old habits are not a mystery, and they stop with "not implemented" rather than doing the old work:

`addon`, `playbooks`, `gui`, `completion`

Run `aap-demo enable` for the installed command's add-on list. See the
[add-on guide](../guides/addons.md) for prerequisites and the
[older command guide](../guides/older-command.md) for Bash-only installers.
