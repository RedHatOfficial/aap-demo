---
type: Decision
title: Ask before an install that needs administrator rights
description: create installs the pinned CRC per OS from a table; an install that needs admin (the Windows MSI) asks first.
---

# ADR-052: Ask Before a CRC Install That Needs Administrator Rights

**Status**: Proposed

**Date**: 2026-12-11

**Authors**: aap-demo maintainers

---

## Context

`create` installs the CRC release pinned in `data/crc-release` when the `crc` on PATH is missing or older
(ADR-041). On Linux and macOS it downloads the release, checks its SHA-256, and unpacks `crc` into aap-demo's
cache and `~/.local/bin`. That needs no administrator rights and changes nothing outside the user's home
directory.

Windows was assumed to work the same way, but it did not:

- CRC 2.64.0's `crc-windows-installer.zip` holds only `crc-windows-amd64.msi`, not a loose `crc.exe`. `create`
  failed with "CRC archive did not contain a crc binary" whenever CRC was missing or older than the pin. It
  was found in review of #445 on a machine with CRC 2.63.0. The test machine already had 2.64.0, so
  `create` there never took this path, and no unit test covered the Windows ZIP.
- Unpacking the MSI is not enough. `msiexec /a` extracts `crc.exe` without administrator rights, but
  `crc setup --check-only` with that copy checks for the `crc-users` group, the daemon task, and the
  `crcAdminHelper` service. Only the MSI creates these, and installing a Windows service needs administrator
  rights.
- A user-local `crc.exe` would also keep talking to the daemon of the older CRC still installed in Program
  Files. CRC 2.64's client rejects an older daemon, and stopping it uses `pkill`, which Windows lacks (#454).
- Installing the MSI needs administrator rights. Windows shows a UAC prompt, and a first install adds the
  user to `crc-users`, which applies only at the next sign-in.

Constraints:

- One `create` flow on every OS, with OS differences expressed as data (the cross-platform parity rule,
  ADR-010).
- No elevation prompt nobody asked for, and nothing that blocks scripts and CI. ADR-034 set the precedent:
  `create` asks only when it has a person to ask.
- Some people cannot or will not let a tool elevate: managed laptops, or a policy that software is installed
  by hand. They still need a way through `create` that does not mean starting over.

## Decision

### Install methods are data, per OS

`infra/crc_install.py` keeps one flow: choose the archive, download it, verify its SHA-256, install. The
install step comes from a table:

```python
INSTALL_METHODS = {
    "Windows": InstallMethod(
        install=_install_windows_msi,
        needs_admin=True,
        manual_steps=_windows_manual_steps,
        system_dir=windows_install_dir,
    ),
}
USER_INSTALL = InstallMethod(install=_install_from_archive)  # every other OS
```

- **Windows** installs the MSI from the release ZIP, as CRC's own installer does:
  `msiexec /i <msi> /passive /norestart /l*v <log>`, started through
  `Start-Process -Verb RunAs` so Windows shows its UAC prompt. Afterwards it requires `crc.exe` in
  `%ProgramW6432%\Red Hat OpenShift Local` and puts that directory first on PATH for the rest of the command.
- **Linux and macOS** keep the unprivileged install into the cache and `~/.local/bin`.

### Ask only when the install needs administrator rights

The prompt is gated on `needs_admin`, not on the OS name. Windows is the only method that sets it today.
If macOS ever moves to the official `.pkg`, which needs admin, it gets the same prompt by setting one field.

When a `needs_admin` install is needed and `create` can ask (terminals on both ends, or
`AAP_DEMO_INTERACTIVE=1`, as in ADR-034):

```text
CRC 2.64.0 is required (found 2.63.0). Installing it needs administrator rights.
  1) Install it now: download, verify, then run the installer
     (you will be asked for administrator permission)
  2) I'll install it myself
Choice [1]:
```

1. **Install it now** (Enter). `create` downloads and verifies the release, runs the installer elevated, and
   continues.
2. **I'll install it myself.** `create` prints numbered steps: the download URL, the SHA-256 to compare with
   `Get-FileHash`, and the step to run the MSI. Then it waits:

   ```text
   Press Enter to retry once CRC is installed, or q to quit:
   ```

   A retry puts the OS's install directory on PATH if `crc` is there, then re-runs `crc version`. A current
   CRC continues `create` where it stopped. An old or missing CRC prints "not installed yet" and asks again.
   `q`, or end of input, stops with the same steps and "run aap-demo create again", so the person can also
   start over later.

Without a prompt:

- `--yes` means option 1, as it means yes to other confirmations.
- With no terminal and no `--yes`, `create` prints the steps and stops with exit 3 (`PrerequisiteError`). It
  downloads only `sha256sum.txt` (to show the checksum), never the release, and never shows a UAC prompt.

After the installer:

- A declined UAC prompt (`Start-Process` fails, mapped to 1223) or a cancelled installer (1602) falls back to
  option 2, so the person can still install it by hand and retry.
- Any other non-zero exit stops with the exit code and the installer log path.
- A first install (no `crc` before), or MSI exit 3010 (restart required), stops and asks the person to sign
  out and back in so `crc-users` membership applies, then run `create` again. Continuing would fail later,
  inside `crc setup`.

## Consequences

### Positive

- `create` installs and upgrades CRC on Windows, so the advertised Windows flow works from a machine without
  CRC or with an older one.
- The installed CRC is the one Red Hat supports on Windows, with its group, service, and daemon task. aap-demo
  does not maintain a second, partial install.
- People who cannot elevate from a tool are not blocked: they install CRC their way and press Enter.
- Scripts and CI keep working. `--yes` installs and no terminal stops with instructions; neither waits on
  input.
- One flow and one prompt for every OS, with the difference in a table entry.

### Negative

- Windows `create` can now show a UAC prompt. Interactive runs ask first and `--yes` opts in, but `--yes`
  covers this along with the other confirmations.
- A first install still needs a sign-out, which `create` cannot avoid. It stops and says so.
- The elevated install was tested live only by reinstalling 2.64.0 over itself (one UAC prompt, exit 0, PATH
  updated, cluster unaffected). The 2.63 → 2.64 upgrade, including what happens to the running older daemon,
  still needs a run on a machine with 2.63.
- `create` now has a second interactive question, which `AAP_DEMO_INTERACTIVE=1` tests must account for.

### Neutral

- Linux and macOS behaviour is unchanged: no prompt, no admin rights.
- The CRC pin, the checksum check, and the upgrade's "delete the existing cluster" step (ADR-041) are
  unchanged.
- `extract_crc_zip` stays for releases whose ZIP holds a loose `crc.exe`. Windows no longer uses it for 2.64.
- `prompts.choose` is a new helper: Enter picks the default, an answer matches by its first letter, unknown
  answers ask again, and end of input returns None.

## Alternatives Considered

### Unpack the MSI without installing it (`msiexec /a`)

PR #380 does this. It needs no administrator rights and gets past "did not contain a crc binary". It was
rejected because the unpacked `crc.exe` lacks the `crc-users` group, the admin helper service, and the
daemon task, and would talk to the older CRC's daemon still running from Program Files. `create` would fail
later, in a less obvious place.

### Always stop with instructions on Windows

This is simpler and never elevates, but it makes everyone install CRC by hand and start `create` again,
including people happy to click one UAC prompt. Option 2 keeps this path for those who want it, with a retry
instead of a restart.

### Elevate without asking

This has the fewest steps, but a UAC prompt that appears unasked looks like something is wrong, and it fails
on machines where the person cannot elevate. Interactive runs ask; `--yes` is the explicit opt-in.

### Wait for the install by polling instead of a retry prompt

`create` could watch for `crc.exe` to appear. It was rejected because the person decides when the install is
finished (it can need a sign-out first), polling can't tell a half-finished install from a finished one, and
an explicit Enter costs nothing.

### Offer "I'll install it myself" on every OS

This is consistent, but Linux and macOS need no administrator rights, so there is nothing to ask permission
for, and the question would only slow down a flow that works. Because the prompt is keyed on `needs_admin`,
adding it elsewhere is a one-field change if a reason appears.

### Install CRC through a package manager (winget)

`winget search` finds no CRC (OpenShift Local) package, and one would still need elevation for the MSI.

## References

- #445: Windows create/deploy parity (this change)
- #454: `crc_install._stop_stale_daemon` uses `pkill`, which Windows lacks
- #380: Python-owned Windows setup (MSI extraction approach)
- #381: Preflight for CRC port conflicts (the port 2222 `portproxy` case seen in the same review)
- ADR-010: Cross-Platform CLI
- ADR-034: VM Size Prompt and Host Fit Check on Create (when `create` may ask)
- ADR-041: OpenShift 5 on CRC (the pinned CRC release and upgrade)
