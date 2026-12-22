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
    resource: https://github.com/RedHatOfficial/aap-demo/blob/main/docs/v2-to-main.md
    title: v2 to main
    author: human:aknochow
    last_modified: 2026-10-28T00:00:00Z
---

# Two ways to run aap-demo

There are two commands, on purpose.

| | New command | Older command |
| --- | --- | --- |
| How you get it | `pipx install aap-demo` | Clone the repo and run `./install.sh` |
| What it is | The Python release candidate of 2.0.0 | The bash script `aap-demo.sh` |
| Where your files go | Config in `~/.config/aap-demo`, state in `~/.local/state/aap-demo`, cache in `~/.cache/aap-demo` | `~/.aap-demo` |
| What to use it for | Create the cluster, deploy AAP, day-to-day cluster care, and listed Python v2 addons | Commands and addons that Python v2 has not implemented |

On Windows, `powershell/install.ps1` installs Python v2 as `aap-demo` and
registers the checkout-based Bash command as `aap-demo-v1`. Git for Windows runs the older command.
Use `aap-demo addon list` to see which commands run on your platform. EDA Playground requires macOS or Linux.
The Windows-specific install, migration, rollback, and capability details are in
[Windows Python migration](../reference/windows-python-migration.md).

You can keep both. If the older command is installed as `aap-demo`, rename it to `aap-demo-v1` before you
install the new one, so the new command is the one that runs. The steps are in
[The older command](../guides/older-command.md).

## The older command is frozen

The bash command is not being removed. It is feature-frozen: new features and new platform requirements
land in the Python command and are not backported. When the new command cannot do something yet, the page
for that feature says to use `aap-demo-v1`. See [The older command](../guides/older-command.md) and
[ADR-054](../adr/054-v1-bash-feature-freeze.md).

The bash scripts stay in the repository. Removing them is later cleanup, separate from this release candidate.

## Where the engineering note lives

[v2 to main](../v2-to-main.md) is the record of the two install paths for people reviewing that move.
The guides in this folder are the pages to follow when you just want the product running.
