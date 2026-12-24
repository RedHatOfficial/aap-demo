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
| `create` | Build the local MicroShift cluster. Warns, then continues, when `~/.crc` grows over `CRC_DIR_SIZE_LIMIT_GB` or free disk drops under `CRC_MIN_FREE_DISK_GB`. See [Settings](settings.md#openshift-local-disk). |
| `doctor` | Check that this computer can run `create`. `--install-tools` installs the tools `create` requires. The prerequisite list is in the [install guide](../guides/install.md#check-host-prerequisites). |
| `deploy` | Install AAP. Default channel is `stable-2.7`. See [Choose a version](../guides/choose-a-version.md) and [Subscription](../guides/subscription.md). |
| `status` | Show the web address, the admin password, and whether things are up, including the current ingress CA trust state. It reports trust; it does not change the trust store. |
| `start` / `stop` | Turn the cluster on or off. |
| `idle true` / `idle false` | Pause or wake AAP. No word after `idle` prints the current state. |
| `watch` | Follow an install or a wake-up until it settles. |
| `cancel` | Stop the `aap-demo` command running in another terminal. Records left by a command that already exited are cleaned up. |
| `ssh` | Open a shell on the cluster machine. |
| `oc …` | Run `oc` against this cluster. Everything after `oc` is passed through. |
| `kubeconfig` | Refresh the login file and the `aap-demo` context in `~/.kube/config`. |
| `diagnose` | Print a health report: CRC on the host (the `crc` binary, its daemon, the VM's SSH forward), the OpenShift Local disk (`~/.crc` size, free space, unused bundles), then the cluster. |
| `diagnose --ai` | Analyze that report with Cursor Agent, Cursor CLI, or Claude CLI (`AAP_DIAGNOSE_AI_BACKEND`). |
| `repair` | Fix the usual breakage after the laptop sleeps. |
| `must-gather` | Collect logs into a folder. An optional path picks the folder. |
| `clean` | Remove AAP and keep the cluster. |
| `redeploy` | `clean`, then `deploy`. |
| `redeploy-all` | Delete the cluster, create it again, and install AAP. |
| `destroy` | Delete the cluster. `--reset` also clears saved settings. |
| `update` | Upgrade the pipx install of the command. |
| `completion [SHELL]` | Print the completion script for Bash, Zsh, Fish, or PowerShell. Use `--install` to load it in new shells or `--uninstall` to remove it. |
| `version` | Print the installed version, such as `2.0.0rc5`, and how this copy was installed. A git install adds the commit, as in `2.0.0rc5+g27b505d`, and the `git+...@ref` it came from. |
| `ocp-version-list` | List the MicroShift versions `create --ocp-version` can build on this host, newest first: the stable version for each OpenShift release, which one is the default, and whether CRC ships it or `create` downloads it. `--all` adds versions aap-demo doesn't support. Needs no cluster. |
| `addon list` | List add-ons and their installer commands. Use `--output json` or `--output yaml` for structured output. |
| `addon info NAME` | Show how to enable or remove an add-on and where to check its status. |
| `enable NAME` / `disable NAME` | Run a native Python handler or a bundled Bash installer. The Automation Portal is a native Python/operator addon. Bundled Bash installers run on macOS and Linux only. |
| `status monitoring` / `status amce` (formerly `apme-eap`) | Show the add-on's own status report. Use `status` for the overall report. |
| `enable ao-pr-testing` | Install the [developer PR validation workflow](../../addons/ao-pr-testing/README.md) on an existing AO deployment. Requires Helm. |
| `disable ao-pr-testing` | Remove the workflow and its OpenShift MCP resources. Shared Controller templates remain available. |
| `enable fleet` | Add the practice machines. `--no-import` skips registering them in AAP. |
| `disable fleet` | Turn those machines off. Leaves their AAP registration. |
| `enable product-demos` | Install Linux, Windows, Network, Cloud, and OpenShift demos in AAP with native Python and `kubectl`. Use `PRODUCT_DEMOS_DOMAINS` to select domains or opt in to Satellite. |
| `enable product-demo-satellite` | Install Satellite demos separately. All six domains have native Python handlers. See [Product demos](../guides/addons.md#product-demos). |
| `disable product-demos` | Remove the add-on from local settings and show how to clean up templates in AAP. |
| `fleet list` | Show the practice machines. |
| `fleet add --os ubi9` | Add one machine. `--name` picks the name. `ubi10` is the other choice. |
| `fleet remove NAME` | Remove that one machine. |
| `fleet destroy` | Remove the machines and the AAP records this add-on created. |
| `deploy --auto-attach-subscription` | Attach your individual developer subscription using the OS credential store. See [Subscription](../guides/subscription.md). |
| `config --clear-credentials` | Remove the Red Hat subscription login from this computer. |
| `config …` | Read and write settings. See [Settings](settings.md). |
| `trust-ca` | Retry importing the current cluster's ingress CA into the local trust store without deploying AAP. JSON/YAML output has `status` (`disabled`, `unavailable`, `already_trusted`, `imported`, or `needs_user_action`), `trusted`, and `messages` fields. |
| `redhat-status` | Show public Red Hat service incidents. `rh-status` is the short name. |

## Keycloak sign-in

Run `aap-demo enable keycloak` to deploy the lab. Preview sign-in settings
for the installed lab with `aap-demo enable keycloak --oidc all`. Choose
`aap` or `ao` in place of `all` to select one consumer. Add `--apply` to
save the changes. Review the [lab group mappings](../../addons/keycloak/README.md)
before adding `--map-groups`. This grants AAP superuser access to
`aap-admins` when Gateway is selected. On local CRC, apply also configures
[issuer DNS and CA trust](../../addons/keycloak/README.md#sign-in-on-local-crc)
and verifies discovery from each selected consumer.

## Commands provided by the older CLI

Use `aap-demo-v1` for `wire`, `storage`, and `keycloak configure`.
See [The older command](../guides/older-command.md) for installation and examples.

See [ADR-053](../adr/053-addon-command-catalog.md) for how the catalog follows
the add-on registry.

## Reserved commands

`addon create`, `playbooks`, and `gui` are reserved in the Python CLI.
They exit with an error. Use `aap-demo --help` for available operations.
