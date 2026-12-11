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

Use `aap-demo addon info NAME` to find the installer. Automation Orchestrator uses
`aap-demo enable ao`. Its separate PR-testing extension uses `aap-demo-v1 enable ao-pr-testing`.
The Helm portal, operator portal, and Private Automation Hub remote setup also use the older CLI.

## macOS and Linux

From a checkout, you can run the older CLI directly alongside the Python command:

```bash
git clone https://github.com/RedHatOfficial/aap-demo.git
cd aap-demo
./aap-demo.sh enable portal
```

To use the short name from any directory, create a link while in the checkout.
Keep the checkout in place and make sure `~/.local/bin` is on your PATH.

```bash
mkdir -p ~/.local/bin
ln -s "$PWD/aap-demo.sh" ~/.local/bin/aap-demo-v1
aap-demo-v1 help
```

If you previously installed the Bash CLI as `aap-demo`, follow the
[install guide](install.md#if-an-older-aap-demo-is-already-on-this-computer).

## Windows PowerShell

Install Git for Windows. From the repository root, run the Windows installer. Open a new
PowerShell window to pick up the launchers. The Python CLI is `aap-demo`. The
`aap-demo-v1.cmd` launcher runs the repository's PowerShell wrapper and Git Bash.

```powershell
.\powershell\install.ps1
```

```powershell
aap-demo addon info portal
aap-demo-v1 enable portal
```

You can also invoke `.\powershell\aap-demo.ps1 enable portal` directly from a checkout.
See [Windows setup](../../powershell/README.md) for prerequisites.

## Using both commands on the same cluster

The older command uses `~/.aap-demo` for its settings and looks there for
`pull-secret.txt` and `kubeconfig.microshift`. You can select an existing local
login explicitly, for example:

```bash
aap-demo-v1 --kubeconfig ~/.local/state/aap-demo/kubeconfig.microshift enable portal
```

Use the path shown by `aap-demo kubeconfig` if you configured a different location.
To remove a Helm portal installed with the older CLI, run `aap-demo-v1 disable portal`.
Use `aap-demo-v1 status` for its deployment report.

## Fleet

`aap-demo enable fleet` creates practice machines as pods. On macOS and Linux,
the older CLI also supports host QEMU machines through `aap-demo-v1 enable fleet`.
