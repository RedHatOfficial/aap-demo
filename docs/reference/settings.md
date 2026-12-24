---
type: Reference
title: Settings
description: Default cluster size, the AAP channel, the disk thresholds, and the folders aap-demo uses.
tags: [config, paths, channel, disk]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Settings

Change a setting for one run with a flag, or save it:

```bash
aap-demo config set deploy.channel stable-2.6
aap-demo config list
aap-demo config path
```

The file is `~/.config/aap-demo/config.yaml`.

## Cluster size

Defaults when you `create`:

| | Default | Minimum | Flag | Environment variable | Saved key |
| --- | --- | --- | --- | --- | --- |
| Processors | 8 | 2 | `--cpus` | `CRC_CPUS` | `crc.cpus` |
| Memory | 24576 MB (24 GB) | 8192 MB | `--memory` | `CRC_MEMORY` | `crc.memory_mb` |
| Disk | 120 GB | 60 GB | `--disk` | `CRC_DISK` | `crc.disk_gb` |
| Space for volumes | 100 GiB | 15 GiB | `--pv-size` | `CRC_PV_SIZE` | `crc.pv_size_gb` |

A later source overrides an earlier one:

1. The default in this table
2. The saved key in `~/.config/aap-demo/config.yaml`
3. The environment variable
4. The flag

A value below the minimum stops the command before it changes anything. The error names the flag, the
environment variable, and the saved key. Correct the one that holds the bad value. The saved key and the
environment variable are checked before flags are read, so a flag does not get past a bad value from either.

`create` asks for processors and memory when it is about to make a new virtual machine in a terminal. Press
Enter to keep the value shown. Your answers are saved as `crc.cpus` and `crc.memory_mb`. It does not ask when
`--cpus`, `--memory`, `CRC_CPUS` or `CRC_MEMORY` is set, with `--quiet`, with structured output, or without a
terminal. `AAP_DEMO_INTERACTIVE=1` makes it ask without a terminal.

`create` and `deploy` both print the size they resolved. `create` stops before starting the virtual machine if
the size is more than the computer has. Linux swap counts toward memory. It also warns if the computer has fewer
than 4 processors or 10 GB of memory. Set the size before the virtual machine exists. Changing it later
means `destroy` and `create` again, so `deploy` on an existing machine does not resize it.

```bash
aap-demo create --cpus 6 --memory 16384 --disk 80 --pv-size 60
```

## AAP version

| | |
| --- | --- |
| Default channel | `stable-2.7` |
| Flag | `--channel` on `deploy` |
| Saved key | `deploy.channel` |

See [Choose a version](../guides/choose-a-version.md).

## Ingress CA trust

| Setting | Default | Environment variable | Meaning |
| --- | --- | --- | --- |
| `trust.install_ca` | `true` | `AAP_DEMO_TRUST_CA` | Import the cluster ingress CA into the local trust store during `create` and `deploy`, and when `trust-ca` is run. Set it to `false` to opt out. |

`status` only reports whether the saved ingress CA is trusted. It does not retry an import. Run
`aap-demo trust-ca` after changing the setting or when a browser or command-line tool still rejects the
cluster certificate. The command keeps the platform-specific approval behavior: it may print a command
for sudo or another user action instead of claiming trust prematurely.

## OpenShift version

| | |
| --- | --- |
| Default | The newest supported stable version (4.22.13) |
| Flag | `--ocp-version` on `create` |
| Environment variable | `CRC_OCP_VERSION` |
| Saved key | `crc.ocp_version` |

It takes a major (`5`), a minor (`4.22`), or an exact version (`4.22.13`). List the choices with
`aap-demo ocp-version-list`. See [Choose an OpenShift version](../guides/openshift-version.md).

## OpenShift Local disk

`diagnose` reports what the OpenShift Local directory (`~/.crc`) holds, and `create` warns before it
downloads another bundle when that directory grows large or the disk under it runs low. Neither command
deletes anything: the report names the cached bundles no installed CRC, VM, or requested version uses,
with the `rm` command that frees them, and you run it.

| | Default | Environment variable |
| --- | --- | --- |
| Warn when all of `~/.crc` is over | 50 GiB | `CRC_DIR_SIZE_LIMIT_GB` |
| Warn when the disk under it has less free | 10 GiB | `CRC_MIN_FREE_DISK_GB` |

A value of `0` turns that warning off. A blank or unparseable value keeps the default.

## Where files go

| What | Where |
| --- | --- |
| Settings | `~/.config/aap-demo/config.yaml` |
| Pull secret | `~/.config/aap-demo/pull-secret.txt`, or the same name in `~/.local/state/aap-demo/` or `~/.aap-demo/`. `pull-secret.json` and a bare `pull-secret` are also accepted |
| Subscription manifest | Newest `manifest*.zip` in `~/.config/aap-demo/`, then `~/.local/state/aap-demo/`, then `~/.aap-demo/` |
| Kubeconfig | `~/.local/state/aap-demo/kubeconfig.microshift` |
| Cluster certificate | `~/.local/state/aap-demo/certs/` |
| Cache | `~/.cache/aap-demo` |

`deploy` applies a found subscription manifest automatically: saving it is the explicit act, and
attaching uses capacity from your subscription. Opt out with `--no-auto-license`,
`AAP_DEMO_AUTO_LICENSE=false`, or `aap-demo config set auto-license false`; with auto-licensing
off, `deploy` asks first and the answer defaults to no. See
[Subscription](../guides/subscription.md).

Cluster commands stop if the kubeconfig points at a remote API server, which `oc login` can cause. Set
`AAP_DEMO_ALLOW_REMOTE_KUBECONFIG=true` to target that server on purpose.

`AAP_DEMO_DIR` puts settings, state, and cache under one folder you choose. That is for CI and for unusual
layouts, not for a normal install.

The older bash command keeps its own files in `~/.aap-demo`.
The new command still looks there, after the config directory and the state directory,
when it is searching for a pull secret or a subscription manifest.
