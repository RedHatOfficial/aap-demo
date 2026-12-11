# Host-QEMU Fleet

Use host VMs when you need a full Linux guest with its own kernel. The Python
command uses pods by default. Select `--backend qemu` to manage host VMs.

## Prepare the host

Install QEMU for your CPU architecture, `qemu-img`, and OpenSSH (including
`ssh-keygen`). On macOS, Homebrew provides QEMU. On Fedora install `qemu-kvm`
and `qemu-img`. On Windows install QEMU and the OpenSSH Client and add QEMU's
installation directory to PATH. Install the Python dependencies in your
aap-demo environment. For a pipx installation, run:

```text
pipx inject aap-demo filelock psutil pycdlib
```

Choose a QCOW2 cloud image for the host architecture with cloud-init and SSH
enabled. The default accelerators are HVF on macOS, KVM on Linux, and WHPX
on Windows. Set `FLEET_QEMU_ACCEL=tcg` to use software emulation.

## Start and manage guests

```text
aap-demo enable fleet --backend qemu --image PATH
aap-demo fleet --backend qemu list
aap-demo fleet --backend qemu add 1
aap-demo fleet --backend qemu remove aap-fleet-node-2
aap-demo disable fleet --backend qemu
```

Replace `PATH` with the local cloud image or an HTTPS URL. In PowerShell, set
environment variables using `$env:NAME = 'value'`. On macOS and Linux use
`export NAME=value`. Set `FLEET_DOWNLOAD_IMAGE=true` to download the
checksummed CentOS Stream 9 cloud image, or supply `FLEET_IMAGE_SHA256`
for a custom image. Downloads use the Fleet add-on cache.

The default starts two guests. Set `FLEET_NODE_COUNT` to choose another
count. Node 1 forwards host port 2201 to guest SSH. To choose another range,
set `FLEET_NODE_PORT_BASE` before creating the nodes. Each guest keeps its
assigned port. Connect as `ansible` using the generated Fleet key.
Check the node's `console.log` under `~/.aap-demo/fleet/` if SSH times out.

The default registers the VMs in the Fleet inventory of a licensed AAP.
Set `FLEET_HOST_GATEWAY_IP` if AAP needs a particular host address to reach
the forwarded ports. Add `--no-import` to enable or add guests offline.
Both `disable fleet --backend qemu` and `fleet --backend qemu destroy` remove
the host guests, their writable disks and owned Controller registrations.
