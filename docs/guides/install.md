---
type: Guide
title: Install
description: Install the aap-demo command with pipx, and update it later.
tags: [install, pipx]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Install

You need Python 3.9 or newer.

On Windows, follow the [Windows install and migration guide](../../powershell/README.md)
for the Python 3.11+ bootstrap, existing-state migration, Bash v1 fallback, and
rollback instructions. The application supports Python 3.9+, while current
pipx releases require Python 3.11+.

## New install

[pipx](https://pipx.pypa.io/) keeps aap-demo in its own corner, away from your other Python tools.

```bash
pipx install aap-demo
aap-demo version
```

It prints the version you installed. The [PyPI page](https://pypi.org/project/aap-demo/) lists the newest one.

These install the same release:

```bash
pip install aap-demo
uv tool install aap-demo
```

Until 2.0.0 is out, every published version is a release candidate, and these commands install the
newest one. Once 2.0.0 is out, they install the newest finished release and skip later release candidates.
To try a release candidate after that, name it, as in `pipx install 'aap-demo==2.1.0rc1'`.

## Check host prerequisites

`aap-demo doctor` reports, in one read-only pass, every tool `create` needs on this host:
`kubectl` (or `oc`), `crc`, `podman`, and the `oc` PATH hand-off from `crc oc-env`. Each
prerequisite is shown as present (with its version) or missing, with copy-pasteable install
commands for your OS, and the command exits non-zero when a blocking prerequisite is missing.
It never contacts a cluster, so it is safe to run on any machine.

```text
$ aap-demo doctor
✓ kubectl or oc: present (Client Version: v1.35.12)
✓ crc: present (crc version 2.64.0)
✓ podman: present (podman version 4.9.4)
✓ oc PATH hand-off (crc oc-env): present (/home/you/.crc/bin/oc/oc)
```

### Install the missing tools for me

`aap-demo doctor --install-tools` is the opt-in installer: it provisions every missing blocking
prerequisite first, then re-checks. Nothing is ever installed unless you pass the flag —
`pipx install` and `create` never run it. Each tool comes from the best source for your OS:
Homebrew or the OpenShift client mirror on macOS (checksum-verified, installed to
`~/.local/bin`), the pinned `dl.k8s.io` release on Linux (checksum mandatory), winget on
Windows, and `dnf`/`apt-get` for podman on Linux. CRC is the pinned release from
`console.redhat.com`, verified before use. When a step needs something the installer cannot do
here — a Red Hat sign-in, a package manager that is not installed — it prints the manual steps
instead of guessing, and exits non-zero only if a blocking prerequisite is still missing.

```text
$ aap-demo doctor --install-tools
install kubectl or oc: installed (oc, kubectl to /home/you/.local/bin)
install crc: installed (the pinned release, verified and installed)
✓ kubectl or oc: present (...)
```

## Install kubectl if it is missing

If you already have the OpenShift CLI (`oc`), you can skip this step for core v2 cluster commands.
Both the Python and Bash CLIs prefer `kubectl` and can use `oc` on macOS, Linux, and Windows.
Some add-ons call `kubectl` directly. Install it on `PATH` for AMCE (formerly APME) or EDA Playground.

When `kubectl` is missing, v2 looks for `oc` the same way as `aap-demo oc`. On macOS and Linux
it checks `PATH` first, then the client bundled with OpenShift Local. On Windows it checks the
bundled client first, then absolute directories on `PATH`. You can use the bundled client
without running `crc oc-env` in your shell.

Bash tests `kubectl version --client` before choosing a client. Python checks for an executable
so it can avoid an extra process on each command. If `kubectl` is installed but broken, repair
it or remove it from `PATH` to use `oc`.

These commands install a client for the default MicroShift 4.22 cluster, which runs Kubernetes 1.35.
For other clusters, choose a client within one minor version of the API server. See the
[official Kubernetes installation options](https://kubernetes.io/docs/tasks/tools/) for other versions
or if your package manager no longer offers the version below.

On macOS with Homebrew:

```bash
brew install kubernetes-cli@1.35 &&
  export PATH="$(brew --prefix kubernetes-cli@1.35)/bin:$PATH"
```

On Windows, use PowerShell to select the newest WinGet patch for the cluster’s Kubernetes minor.

```powershell
$minor = "1.35"
$versions = winget show --id Kubernetes.kubectl --exact --versions --source winget
$match = $versions | ForEach-Object { $_.Trim() } |
  Where-Object { $_ -like "$minor.*" -and $_ -match '^\d+\.\d+\.\d+$' } |
  Sort-Object { [version]$_ } -Descending | Select-Object -First 1
if ($match) {
  winget install --id Kubernetes.kubectl --exact --source winget --version $match
} else {
  Write-Warning "No matching kubectl $minor package. See https://kubernetes.io/docs/tasks/tools/install-kubectl-windows/"
}
```

Open a new terminal after using WinGet so it picks up the updated `PATH`.

On Linux, run the following in Bash to install the official download in your user bin directory:

```bash
KUBECTL_ARCH="$(uname -m)"
case "$KUBECTL_ARCH" in
  x86_64) KUBECTL_ARCH=amd64 ;;
  aarch64|arm64) KUBECTL_ARCH=arm64 ;;
  *) echo "Unsupported architecture: $KUBECTL_ARCH" >&2; KUBECTL_ARCH="" ;;
esac
if [ -z "$KUBECTL_ARCH" ]; then
  echo "See the official kubectl installation options." >&2
elif KUBECTL_TMP="$(mktemp -d)"; then
  KUBECTL_URL="https://dl.k8s.io/release/v1.35.12/bin/linux/$KUBECTL_ARCH/kubectl"
  if curl -fLsS -o "$KUBECTL_TMP/kubectl" "$KUBECTL_URL" &&
    curl -fLsS -o "$KUBECTL_TMP/kubectl.sha256" "$KUBECTL_URL.sha256" &&
    KUBECTL_SHA256="$(cat "$KUBECTL_TMP/kubectl.sha256")" &&
    KUBECTL_ACTUAL="$(sha256sum < "$KUBECTL_TMP/kubectl")" &&
    [ "${KUBECTL_ACTUAL%% *}" = "$KUBECTL_SHA256" ] &&
    install -Dm755 "$KUBECTL_TMP/kubectl" "$HOME/.local/bin/kubectl"; then
    export PATH="$HOME/.local/bin:$PATH"
  else
    echo "Could not download, verify, or install kubectl." >&2
  fi
  rm -rf -- "$KUBECTL_TMP"
else
  echo "Could not create a temporary directory for kubectl." >&2
fi
```

On macOS and Linux, add the corresponding `export PATH=...` line to your shell startup file so
`kubectl` stays available in new terminals. Run `kubectl version --client` to verify the installation.

## Update

```bash
aap-demo update
aap-demo version
```

That upgrades the pipx install. It does not rebuild your cluster.

`aap-demo update` runs even when the configuration file has an error. The usual cause is a setting saved
by a newer aap-demo that this release does not know, and updating fixes it.
Releases up to 2.0.0rc3 refuse `update` in that case. Run this instead:

```bash
pipx upgrade aap-demo
```

## If an older aap-demo is already on this computer

On macOS or Linux, check which command your shell runs. Pulling the latest checkout
does not switch the Bash command to Python.

```bash
type -a aap-demo
aap-demo version
```

If the active command is Bash v1 at `~/.local/bin/aap-demo`, rename it before installing
v2 with [pipx](https://pipx.pypa.io/). If you use a shell alias or a different path,
update that alias or path instead of moving an unrelated file.

```bash
mv -i ~/.local/bin/aap-demo ~/.local/bin/aap-demo-v1
pipx install aap-demo
```

Open a new terminal and check that `aap-demo version` reports v2. If you already have
a running cluster, confirm that `aap-demo status` shows the expected environment before
enabling add-ons. You do not need to recreate the cluster.

Keep `aap-demo-v1` if you still need a feature the new command does not have.
See [The older command](older-command.md).

If both are installed and the bash one still runs, the new command will offer to rename it.
Set `AAP_DEMO_KEEP_BASH=1` if you want that prompt skipped.

## Remove the command

```bash
pipx uninstall aap-demo
```

Your cluster files stay on disk until you delete them with `aap-demo destroy` first, or remove the folders yourself.
