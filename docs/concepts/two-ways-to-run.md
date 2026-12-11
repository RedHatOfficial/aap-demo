---
type: Concept
title: Two ways to run aap-demo
description: The new command is the one to install. The older command still covers what has not moved yet.
tags: [compatibility, bash, release-candidate]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
sources:
  - id: v2-to-main
    resource: https://github.com/RedHatOfficial/aap-demo/blob/v2/docs/v2-to-main.md
    title: v2 to main
    author: human:aknochow
    last_modified: 2026-10-28T00:00:00Z
---

# Two ways to run aap-demo

There are two commands, on purpose.

| | New command | Older command |
| --- | --- | --- |
| How you get it | `pipx install aap-demo` | Run the script from a checkout or install the v1 launcher |
| What it is | The Python release candidate of 2.0.0 | The bash script `aap-demo.sh` |
| Where your files go | `~/.local/state/aap-demo` | `~/.aap-demo` |
| What to use it for | Create the cluster, deploy AAP, day-to-day start and stop, Fleet, product demos | Standalone portal, AO PR testing, PAH remote setup |

Run `aap-demo addon list` for the current installer map. For example, Automation Orchestrator
uses the Python CLI and Product Demos uses a Bash installer bundled with that same CLI.
The standalone portal uses `aap-demo-v1 enable portal`. See [The older command](../guides/older-command.md)
for macOS, Linux, and PowerShell instructions.

## Where the engineering note lives

[v2 to main](../v2-to-main.md) is the record of the two install paths for people reviewing that move.
The guides in this folder are the pages to follow when you just want the product running.
