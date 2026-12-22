---
type: Reference
title: AAP Demo environment
description: MicroShift VM defaults, minimum sizes and Kubernetes configuration.
---

# AAP Demo environment

The Python command runs one local environment: a CRC virtual machine with the MicroShift preset.
`create` refuses any other preset. There is no MINC backend and no console add-on.

## Defaults

The defaults come from `src/aap_demo/data/schema/crc.yaml`. CRC 2.64.0 requires at least 15 GiB for the volume pool.

| Resource | Default | Floor |
| --- | --- | --- |
| CPUs | 8 | 2 |
| Memory | 24 GB (24576 MB) | 8 GB |
| Disk | 120 GB | 60 GB |
| Persistent-volume pool | 100 GiB | 15 GiB, and less than the disk |

`create` asks for CPUs and memory. Disk and the persistent-volume pool come from these settings.
Pass `--cpus`, `--memory`, `--disk`, or `--pv-size` to change them, or set them in
`~/.config/aap-demo/config.yaml`.

```bash
aap-demo create
aap-demo deploy --channel stable-2.7
```

`deploy` uses `--channel`. The default channel is `stable-2.7`. A version is not a positional argument.

## Kubeconfig

`create` writes `~/.local/state/aap-demo/kubeconfig.microshift` and merges an `aap-demo` context into
`~/.kube/config`. `aap-demo kubeconfig` refreshes that login and the merged context.
The context name is `aap-demo`.

## What this command does not do

- It does not start a container-only MicroShift (MINC).
- It does not offer `aap-demo enable console`.
- It does not keep a separate OpenShift preset. The saved preset is MicroShift.
