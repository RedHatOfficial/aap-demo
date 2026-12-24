---
type: Guide
title: First deploy
description: Create a local cluster, install Ansible Automation Platform, and open it.
tags: [deploy, cluster, pull-secret]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# First deploy

Plan on a machine that can spare about 8 processors and 24 GB of memory for the virtual machine.
Those are the defaults. Smaller sizes are in [Settings](../reference/settings.md).

## What to install first

- [OpenShift Local](https://console.redhat.com/openshift/create/local) (the `crc` command)
- [`kubectl` or the OpenShift CLI (`oc`)](install.md#install-kubectl-if-it-is-missing)
- On Linux: `libvirt-daemon`, `libvirt-daemon-driver-storage`, and `qemu-kvm`

On Linux, if `create` says the CRC daemon socket is missing, start it:

```bash
crc daemon
```

## 1. Save your pull secret

A pull secret lets the cluster download Red Hat images. Download one from the
[Red Hat console](https://console.redhat.com/openshift/install/pull-secret), then:

```bash
mkdir -p ~/.config/aap-demo
cp ~/Downloads/pull-secret.txt ~/.config/aap-demo/pull-secret.txt
```

A file named `pull-secret.json` in that same folder also works, and so do `~/.local/state/aap-demo/` and
`~/.aap-demo/`, the older command's folder, so one file can serve both commands.

To point at a file somewhere else:

```bash
aap-demo config set pull-secret ~/secrets/pull-secret.txt
```

## 2. Create the cluster

```bash
aap-demo create
```

This builds the virtual machine only. It does not install AAP yet. If a cluster is already running,
`create` stops and tells you to deploy or destroy first.

If `crc setup` fails, run the setup command printed by `create` in a terminal.
Include the bundle path if one is shown. On Linux, CRC can use `sudo` to run
`setcap cap_net_bind_service=+ep` so it can bind low ports. On macOS, approve the
administrator helper when prompted. On Windows, use PowerShell to run the printed command.
Once setup succeeds, run `aap-demo create` again.

Before the cluster is created or started, `aap-demo` checks the host for the conflicts that
make CRC fail in confusing ways. It looks at the ports CRC needs on 127.0.0.1 (2222, 80, and
443), running Podman machines, and virtual machines that share a MAC address with the CRC VM.
If another program holds a required port, `aap-demo` identifies the process and explains how
to free the port. If the owner is unknown, it warns and continues. Running Podman machines
and duplicate MAC addresses also trigger warnings. An interactive session can offer to stop a
process or machine after confirmation. The `--yes` option never approves these actions.

`create` builds the newest OpenShift version aap-demo supports. To build another one, such as
OpenShift 5, see [Choose an OpenShift version](openshift-version.md).

## 3. Install AAP

```bash
aap-demo deploy
aap-demo status
```

`deploy` installs AAP 2.7 unless you [choose another version](choose-a-version.md). It creates a cluster
if there is none and starts one that was stopped. It does not add extra demo content.

`status` prints the web address and the admin password. Open that address in your browser.

AAP runs without a subscription, but it needs one before it can add hosts. See [Subscription](subscription.md).

On macOS, if the cluster certificate still needs approval after AAP is ready,
an interactive terminal offers to add it to the System Keychain for all users.
Approve only a cluster CA you recognize. Press Enter to skip. If you choose yes,
macOS may ask for an administrator password. You can run `aap-demo trust-ca`
later for the manual command. Quiet, unattended, JSON and YAML runs skip the prompt.

## Restart after a shutdown

Run `aap-demo start` to start an existing cluster. If CRC cannot reach its daemon or
`crc status` says CRC is not set up, run `aap-demo diagnose` for host checks. On macOS,
`crc setup` can restore the launch agent; then check `crc status` and try `aap-demo start`
again. Setup may ask for an administrator password. If a start is already in progress,
let it finish before attempting recovery.

The VM may still exist when CRC cannot report its status. Avoid `aap-demo destroy` or
creating a replacement if you need the existing cluster: destroying it removes its data.

## Your cluster login file

`create` saves a kubeconfig file at:

`~/.local/state/aap-demo/kubeconfig.microshift`

It also adds a context named `aap-demo` to `~/.kube/config` and selects it, so `kubectl` and `oc` see this
cluster. Your other clusters in that file stay. Run `aap-demo kubeconfig` later if you recreated the virtual
machine and need a fresh login.

```bash
aap-demo oc get nodes
```
