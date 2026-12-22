---
type: Reference
title: Moving to the Python command
description: How to run the Python and legacy Bash commands side by side.
---

# v2 to main

The cutover is done. `main` is the Python command, published as `aap-demo` 2.0.0rc5.
New installs start at the [install guide](guides/install.md):

```bash
pipx install aap-demo
```

On macOS and Linux, `./install.sh` initially creates the Bash launcher as `~/.local/bin/aap-demo`.
If Python already owns that name, run `./aap-demo.sh` directly from a checkout for legacy work.
If Bash is already installed, follow the rename steps below before installing Python.
On Windows, [the PowerShell installer](../powershell/README.md) registers both names.

## Where the Python command keeps files

With the defaults (`XDG_*` unset):

| What | Path |
|---|---|
| Config | `~/.config/aap-demo/config.yaml` |
| Pull secret | `~/.local/state/aap-demo/pull-secret.txt` |
| Kubeconfig | `~/.local/state/aap-demo/kubeconfig.microshift`, also merged as the `aap-demo` context in `~/.kube/config` |
| Ingress CA | `~/.local/state/aap-demo/certs/crc-ingress-ca.crt` |
| Cache | `~/.cache/aap-demo` |

`XDG_STATE_HOME`, `XDG_CONFIG_HOME`, and `XDG_CACHE_HOME` move those roots.
`AAP_DEMO_DIR` collapses config, cache, and state under one directory.
That is the escape hatch for CI and for a migration overlap.
It is not the path for a normal install.
Python also finds a pull secret or manifest in `~/.aap-demo`, after the config and state directories,
so one file can serve both commands.

On Windows, that home is `%USERPROFILE%` when it is set.

`src/aap_demo/__init__.py` sets `__version__ = "2.0.0rc5"`.
The `VERSION` file is the frozen bash command, not this package.

## If a bash command is already named aap-demo

On macOS and Linux, first check that `~/.local/bin/aap-demo` points to `aap-demo.sh` and
that `~/.local/bin/aap-demo-v1` is free. Then run these commands.

```bash
mv ~/.local/bin/aap-demo ~/.local/bin/aap-demo-v1
pipx install aap-demo
aap-demo version
```

`aap-demo version` prints the published package, such as `2.0.0rc5`.
`aap-demo-v1 version` prints the frozen bash command.

Python `enable fleet` is Kubernetes-native: pods in namespace `fleet`.
`--no-import` skips AAP registration.
`aap-demo-v1 enable fleet` stays on the QEMU addon unless that command passes `--backend kube-native`.

## What stayed

- The version is `2.0.0rc5`. Do not publish `2.0.0` until that release is intended. PyPI keeps each version forever.
- `aap-demo.sh`, `includes/`, and the bash addon deployers stay. Removing them is separate from this cutover.
- Contributors branch from `main` and open pull requests against it.
