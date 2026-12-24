---
type: Guide
title: Daily use
description: Start, stop, pause, and check a cluster you already created.
tags: [operations, status]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Daily use

After the first deploy, most days look like this.

```bash
aap-demo start       # turn the cluster on
aap-demo stop        # turn the cluster off
aap-demo status      # web address, password, and health
aap-demo ssh         # a shell on the cluster machine
```

## Pause AAP without shutting down

Idle leaves the virtual machine running and asks AAP to scale down, which frees memory inside the cluster.

```bash
aap-demo idle          # say whether it is paused
aap-demo idle true     # pause
aap-demo idle false    # wake it up
aap-demo watch         # follow the wake-up
```

`stop` is the one that returns the memory to your computer. Idle does not.

## When something looks wrong

```bash
aap-demo diagnose
aap-demo diagnose --ai
aap-demo repair
aap-demo must-gather
```

`diagnose` prints a health report: the CRC checks on the host, the OpenShift Local disk (what `~/.crc`
holds, the free space under it, and any cached bundle no installed CRC, VM, or requested version uses,
with the `rm` command that frees it), then the cluster. It exits with an error only when it cannot reach
the cluster at all. `create` gives the same disk warning before it downloads another bundle, and then
continues; run the `rm` command if you want the space back. aap-demo removes nothing from `~/.crc` on
its own.
`diagnose --ai` sends that report (plus pod logs and events) to Cursor Agent, the Cursor CLI, or the Claude CLI.
`repair` is the one to try after the laptop sleeps and the site will not load. `must-gather` collects a folder
of logs you can hand to someone else.

### Start fails with a socket error

If a previous CRC session crashed or the laptop was shut down unexpectedly, a
leftover `docker.sock` file can block the next `aap-demo start` with an
"address already in use" error. `aap-demo start` checks for this before it
launches the VM, and `aap-demo diagnose` reports it too. When the socket is
stale — the VM is stopped and nothing is holding it — the error names the exact
file to remove:

```bash
rm ~/.crc/machines/crc/docker.sock
aap-demo start
```

The VM and its data are intact; remove only the socket. Do not run
`crc cleanup`, `crc delete`, or `aap-demo destroy` for this symptom. If a
`crc start` is genuinely running, the check stays quiet and you should wait for
it to finish instead. This was the failure reported in
[issue #398](https://github.com/RedHatOfficial/aap-demo/issues/398).

### Could the router's DNS be the problem?

If the host cannot resolve the AAP route or connect to an add-on, first get the
actual public `*.nip.io` route from `aap-demo status` and compare the default
resolver with Cloudflare's resolver:

```bash
nslookup <route>
nslookup <route> 1.1.1.1
```

Use this comparison for the hostname-resolution failure. It does not apply to
an operation that connects to a literal IP, or to `api.crc.testing`, which uses
CRC's local DNS setup. If the default resolver fails but `1.1.1.1` returns the
expected `127.0.0.1` address, and you administer that home or office network,
save the existing router settings before testing a change to `1.1.1.1`. Renew
the computer's network connection and retry the operation. This is a network
troubleshooting step, not a required `aap-demo` setting; it was the workaround
reported in [issue #413](https://github.com/RedHatOfficial/aap-demo/issues/413).

If the host resolves the route but the affected workload cannot resolve the
failing name, check the cluster next. `aap-demo diagnose` includes a CoreDNS
pod health check that counts Running pods in `openshift-dns`; it does not prove
that a particular workload can resolve a name. Run a lookup from that workload
to test its DNS path:

```bash
kubectl exec -n <namespace> <pod> -- getent hosts <failing-name>
```

If the image does not include `getent`, use its available DNS lookup tool, such
as `nslookup`, instead.

## Remove AAP, or remove everything

```bash
aap-demo clean      # remove AAP, keep the cluster
aap-demo destroy    # delete the cluster
```

`destroy`, and `create` on a new VM, forget which addons were enabled, since they went with the old
cluster; their settings stay, so enable them again after `deploy`. `destroy --reset` also clears your saved
settings file. `aap-demo redeploy` removes AAP and installs it again.
`aap-demo redeploy-all` deletes the cluster, creates it again, and installs AAP.
