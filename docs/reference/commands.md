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

Run `aap-demo --help` for commands and `aap-demo COMMAND --help` for options.
Use `aap-demo addon info NAME` to look up an add-on's installer without connecting to a cluster.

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
| `setup` | Reapply cluster storage and DNS setup. |
| `addon list` / `addon info NAME` | List installers or show one add-on's enable, removal, and status commands. |
| `enable NAME` / `disable NAME` | Run the registered add-on handler. See [Add-ons](../guides/addons.md) for native and bundled Bash installers. |
| `status monitoring` / `status apme-eap` | Show the add-on's own status report. Use `status` for the overall report. |
| `enable ao --refresh-catalog` | Refresh the AO catalog during installation. |
| `disable ao --purge-data` | Remove AO and delete its database storage and saved credentials. Plain `disable ao` retains them. |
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

## Commands provided by the older CLI

Use `aap-demo-v1` for `wire`, `storage`, `trust-ca`, and `keycloak configure`.
For example, `aap-demo enable keycloak` installs Keycloak and
`aap-demo-v1 keycloak configure --target all` previews its AAP and AO configuration.
See [The older command](../guides/older-command.md) for installation and examples.

## Reserved commands

`addon create`, `playbooks`, `gui`, and `completion` are reserved in the Python CLI.
They exit with an error. Use `aap-demo --help` for available operations.
