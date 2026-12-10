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

## Install kubectl if it is missing

The Python package installs the `aap-demo` command, but it does not install Kubernetes or OpenShift
client binaries. If a command reports `kubectl not found`, install it and run the command again.

On macOS with Homebrew:

```bash
brew install kubectl
```

On Windows with WinGet:

```powershell
winget install --id Kubernetes.kubectl -e
```

On Linux, the official download can be installed in your user bin directory:

```bash
KUBECTL_ARCH="$(uname -m)"
case "$KUBECTL_ARCH" in
  x86_64) KUBECTL_ARCH=amd64 ;;
  aarch64|arm64) KUBECTL_ARCH=arm64 ;;
  *) echo "Unsupported architecture: $KUBECTL_ARCH" >&2; KUBECTL_ARCH="" ;;
esac
if [ -n "$KUBECTL_ARCH" ]; then
  KUBECTL_VERSION="v1.35.9"
  KUBECTL_TMP="$(mktemp -d)"
  if curl --fail --location --silent --show-error \
    --output "$KUBECTL_TMP/kubectl" \
    "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${KUBECTL_ARCH}/kubectl" &&
    curl --fail --location --silent --show-error \
      --output "$KUBECTL_TMP/kubectl.sha256" \
      "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${KUBECTL_ARCH}/kubectl.sha256" &&
    KUBECTL_SHA256="$(cat "$KUBECTL_TMP/kubectl.sha256")" &&
    echo "$KUBECTL_SHA256  $KUBECTL_TMP/kubectl" | sha256sum --check --status - \
      && install -Dm755 "$KUBECTL_TMP/kubectl" "$HOME/.local/bin/kubectl"; then
    export PATH="$HOME/.local/bin:$PATH"
  else
    echo "kubectl download or checksum verification failed; not installed." >&2
  fi
  rm -rf "$KUBECTL_TMP"
fi
```

If you install it in `~/.local/bin`, add that directory to your shell startup file so it remains on
`PATH` in new terminals. See the [official Kubernetes installation options](https://kubernetes.io/docs/tasks/tools/)
for package-manager and other platform choices. On macOS and Windows, package managers may select
a newer client; keep `kubectl` within one minor version of the cluster. The v2 command currently
invokes `kubectl` directly; having only the OpenShift `oc` client is not sufficient.

Until 2.0.0 is out, every published version is a release candidate, and these commands install the
newest one. Once 2.0.0 is out, they install the newest finished release and skip later release candidates.
To try a release candidate after that, name it, as in `pipx install 'aap-demo==2.1.0rc1'`.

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

The older installer puts a bash script on your `PATH` at `~/.local/bin/aap-demo`. pipx wants that same spot.
Move the old command out of the way first:

```bash
mv ~/.local/bin/aap-demo ~/.local/bin/aap-demo-v1
pipx install aap-demo
```

Keep `aap-demo-v1` if you still need a feature the new command does not have.
See [The older command](older-command.md).

If both are installed and the bash one still runs, the new command will offer to rename it.
Set `AAP_DEMO_KEEP_BASH=1` if you want that prompt skipped.

## Remove the command

```bash
pipx uninstall aap-demo
```

Your cluster files stay on disk until you delete them with `aap-demo destroy` first, or remove the folders yourself.
