# aap-demo on Windows (PowerShell)

The Windows installer sets up two commands. Use `aap-demo` in PowerShell for the Python CLI.
Use `aap-demo-v1` for commands that need the legacy Git Bash launcher. To look up an add-on,
run `aap-demo addon info NAME`. See the [add-on guide](../docs/guides/addons.md) for Windows prerequisites.

## Requirements

| Requirement                 | Notes                                                                           |
| --------------------------- | ------------------------------------------------------------------------------- |
| **PowerShell 5.1+**         | Built into Windows 10/11. PowerShell 7 (`pwsh`) also works.                     |
| **OpenShift Local (`crc`)** | [Download](https://console.redhat.com/openshift/create/local). Hyper-V enabled. |
| **OpenShift CLI (`oc`)**    | Installed by `install.ps1` via winget when missing.                             |
| **Red Hat pull secret**     | [Download](https://console.redhat.com/openshift/install/pull-secret)            |
| **Git for Windows**         | Required; the wrapper runs `aap-demo.sh` through Git Bash.                    |
| **OpenSSH client**          | Used during `create` to configure the cluster VM (`ssh` on PATH).               |

`jq` and Python are required for Windows deploys because the Git Bash deployment
and demo provisioning paths use them. Python provisions AAP demo content and
imports AO demo workflows.

## Install

### 1. Clone the repository

```powershell
git clone https://github.com/RedHatOfficial/aap-demo.git
cd aap-demo
```

### 2. Copy pull secret

Download from the [Red Hat console](https://console.redhat.com/openshift/install/pull-secret),
then copy it into place for the legacy launcher:

```powershell
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.aap-demo" | Out-Null
Copy-Item "$env:USERPROFILE\Downloads\pull-secret.txt" "$env:USERPROFILE\.aap-demo\pull-secret.txt"
```

Adjust the source path if your browser saved the file elsewhere or under a different name.

### 3. Run installer

```powershell
.\powershell\install.ps1
```

Open a new PowerShell window and check both launchers:

```powershell
aap-demo --help
aap-demo-v1 help
```

The installer installs the Python CLI with pipx and puts the `aap-demo-v1.cmd` shim
in `%USERPROFILE%\.local\bin`. The shim runs the legacy repository wrapper through Git Bash.

## Quick start

Follow the [installation guide](../docs/guides/install.md) to install the Python CLI
and the [quick start](../README.md) for the Python pull-secret path and deployment settings.

```powershell
aap-demo create
aap-demo deploy
aap-demo status
aap-demo addon list
```

## Commands

| Task | PowerShell command |
| --- | --- |
| Install Automation Orchestrator using Python | `aap-demo enable ao` |
| Install Product Demos using the bundled Git Bash script | `aap-demo enable product-demos` |
| Install or remove the Helm portal using the legacy launcher | `aap-demo-v1 enable portal` or `aap-demo-v1 disable portal` |
| Repair certificate trust with the legacy launcher | `aap-demo-v1 trust-ca` |
| Learn how to run the APME installer inside WSL2 | `aap-demo addon info apme-eap` |

See the [command reference](../docs/reference/commands.md) for the Python CLI.
The remaining sections cover the legacy Windows wrapper.

## Environment variables

Set in PowerShell before running commands, or add non-secret settings to
`%USERPROFILE%\.aap-demo\config` as `KEY=value` lines. Credential values must
not be stored in this shared config file; use the dedicated files below or a
one-shot process environment variable.

| Variable            | Default                                      | Description                                        |
| ------------------- | -------------------------------------------- | -------------------------------------------------- |
| `CRC_CPUS`          | `8`                                          | VM CPU count                                       |
| `CRC_MEMORY`        | `16384`                                      | VM memory (MiB)                                    |
| `CRC_DISK`          | `120`                                        | VM disk (GiB). Minimum 31. Prompted on create      |
| `CRC_PV_SIZE`       | `70`                                         | Persistent-volume pool (GiB). Minimum 15 and `< CRC_DISK` |
| `NFS_BACKING_STORAGE_SIZE` | `5Gi`                                  | LVMS-backed storage reserved for the NFS server      |
| `NAMESPACE`         | `aap-operator`                               | Kubernetes namespace                               |
| `QUIET`             | `false`                                      | Suppress interactive prompts                       |
| `KUBECONFIG`        | `%USERPROFILE%\.crc\machines\crc\kubeconfig` | Cluster kubeconfig                                 |
| `AAP_DEMO_TRUST_CA` | `true` (implicit)                            | Set to `false` to skip automatic ingress CA import |
| `AO_LLM_PROVIDER`    | `ollama` when unset                           | AO provider: `ollama` (Ollama on this machine), `external`, or `none` |
| `OLLAMA_MODEL`       | the model chosen during `enable ao`           | Host Ollama model for AO; aap-demo never pulls one |
| `AAP_DEMO_HOST_NETWORK_ACCESS` | `true`                              | `false` creates the VM without CRC host network access, so pods cannot reach this host |
| `AO_LLM_BASE_URL`    | `https://api.openai.com/v1` for `external`     | External LLM API base URL                         |
| `AO_LLM_MODEL`       | `gpt-5.6-luna` for `external`                 | External LLM model; `luna` is an alias            |
| `AO_LLM_API_KEY_FILE` | `%USERPROFILE%\.aap-demo\ao\llm-api-key`  | File used to save/reuse the external API key      |
| `OPENAI_API_KEY`     | unset                                         | One-shot external provider key; never in config or a CLI arg |
| `GALAXY_TOKEN_FILE`  | `%USERPROFILE%\.aap-demo\galaxy-token`      | Red Hat Galaxy/Automation Hub offline token file  |
| `PAH_CONFIG_FILE`    | `%USERPROFILE%\.aap-demo\pah-config.yml`    | Private Automation Hub URL and credentials        |

Example:

```powershell
$env:CRC_MEMORY = 20480
$env:NAMESPACE = 'aap-operator'
aap-demo-v1 create
```

### AO and credential ownership

The Windows wrapper forwards the documented runtime settings and explicit addon
values to the Git Bash CLI; unrelated caller environment variables are not
inherited. Values are not appended to command arguments. AO provider settings
are read with environment precedence, then from the saved
`%USERPROFILE%\.aap-demo\config` file. `includes/ao-llm.sh` owns the external
provider key file and defaults it to `%USERPROFILE%\.aap-demo\ao\llm-api-key`;
`OPENAI_API_KEY` can seed that file but is never printed or added to a command
line. The Bash writer uses a temporary file and restrictive permissions before
replacement.

The public Windows launcher delegates `setup-pah` to Git Bash; Git Bash prints
help showing the supported `aap-demo-v1 enable setup-pah` command. That workflow
reads an existing `GALAXY_TOKEN_FILE` and `PAH_CONFIG_FILE`; it does not write
a PAH config file but applies restrictive file permissions before reading either
credential file. The module-level native PowerShell collection helper protects
token and PAH files with a user-only Windows DACL and fails closed if that
protection cannot be applied. Set
`GALAXY_TOKEN_FILE` or `PAH_CONFIG_FILE` to use an existing supported location;
the path must support Windows ACLs.

`aap-demo-v1 start` restores the CRC kubeconfig, refreshes the MicroShift DNS
configuration, and restores the saved ingress CA environment. `aap-demo-v1 trust-ca`
runs the targeted ingress trust repair without invoking cluster repair; after the
Git Bash command succeeds, the Windows wrapper imports the CA into the browser
trust store and reports a warning if that import cannot be completed.

For `aap-demo-v1 enable portal`, `REGISTRY_USERNAME` and `REGISTRY_PASSWORD` may
be supplied as process environment variables; the wrapper forwards them only to
that portal deployment.

## File locations

| Path                                         | Purpose                                     |
| -------------------------------------------- | ------------------------------------------- |
| `%USERPROFILE%\.aap-demo\config`             | Saved preset, addons, preferences           |
| `%USERPROFILE%\.aap-demo\pull-secret.txt`    | Red Hat pull secret                         |
| `%USERPROFILE%\.aap-demo\crc-ingress-ca.crt` | MicroShift ingress CA (saved for TLS trust) |
| `%USERPROFILE%\.crc\`                        | OpenShift Local VM data                     |

## Uninstall

Removes the launcher and PATH entry only — does **not** delete cluster data:

```powershell
cd path\to\aap-demo
.\powershell\install.ps1 -Uninstall
```

To remove the cluster: `aap-demo-v1 destroy`

## Troubleshooting

### `aap-demo` is not recognized

Re-run the installer and open a **new** PowerShell window:

```powershell
.\powershell\install.ps1
```

### `aap-demo is not installed` / repo path error

Re-run from the repo directory:

```powershell
.\powershell\install.ps1
```

Do not move or delete the cloned repo after install — the launcher points at it.

### Git Bash addon delegation

The PowerShell launcher discovers Git for Windows and forwards the original
command, arguments, environment, exit code, and output to `aap-demo.sh`. Install
Git for Windows or run the Bash CLI directly if the wrapper reports that Git Bash
is unavailable.

### `oc` or `crc` not found

Re-run the installer from the repo directory (it installs `oc` via winget when
possible and reports any missing prerequisites):

```powershell
.\powershell\install.ps1
```

### `crc start` or Hyper-V errors

- Enable Hyper-V (Windows Pro/Enterprise) or use WSL2 backend per OpenShift Local docs
- Run OpenShift Local setup from the Red Hat console installer first

### Ingress CA and browser TLS

MicroShift routes (for example `https://aap-aap-operator.apps.127.0.0.1.nip.io`)
use a cluster-local CA. Browsers and CLI tools will warn or fail until that CA
is trusted on Windows.

#### To trust the CA for Chrome/Edge

1. Right-click PowerShell → **Run as administrator**
2. Run `aap-demo-v1 deploy`

`deploy` fetches the ingress CA from the CRC VM, saves a copy to
`%USERPROFILE%\.aap-demo\crc-ingress-ca.crt`, and imports it into **Local
Machine → Trusted Root Certification Authorities** (required for Chrome and
Edge). When the CA is already trusted, `deploy` stays silent.

If you are not running as Administrator, `deploy` warns and skips the system
store import. `status` does not import certificates — it only uses a previously
saved CA for `CURL_CA_BUNDLE` / `SSL_CERT_FILE` when one exists.

Skip automatic import:

```powershell
$env:AAP_DEMO_TRUST_CA = 'false'
aap-demo-v1 deploy
```

#### Chrome or Edge still shows a red certificate banner

1. Confirm you ran `aap-demo-v1 deploy` from an **elevated** PowerShell. You should
   see: `Ingress CA trusted (Windows system certificate store)`.
2. **Fully quit** the browser (taskbar icon → Exit, or close every window).
   Reloading a tab is not enough — the trust store is read at startup.
3. Open the AAP URL from `aap-demo-v1 status` again.

If you opened the route **before** the CA was trusted, clear cached security
state for the nip.io domain:

1. Open `chrome://net-internals/#hsts` (or the Edge equivalent).
2. Under **Delete domain security policies**, enter `127.0.0.1.nip.io`.
3. Click **Delete**, then reload the AAP URL.

#### curl and PowerShell on Windows

PowerShell (`Invoke-WebRequest`) and .NET use the Windows certificate stores and
should work once the CA is imported.

Windows `curl.exe` uses Schannel and may fail with a revocation-check error even
when the CA is trusted:

```text
CRYPT_E_NO_REVOCATION_CHECK — The revocation function was unable to check revocation
```

Use `--ssl-no-revoke` for local CRC routes:

```powershell
curl.exe --ssl-no-revoke -I https://aap-aap-operator.apps.127.0.0.1.nip.io
```

During `deploy`, the saved CA path is also exported as `CURL_CA_BUNDLE` and
`SSL_CERT_FILE` for tools that read those variables.

#### Manual import

If automatic trust fails (for example corporate policy blocks store writes):

```powershell
certutil -addstore Root "$env:USERPROFILE\.aap-demo\crc-ingress-ca.crt"
```

Run that from an elevated PowerShell. Or import via **certmgr.msc** → Trusted
Root Certification Authorities.

#### After cluster recreate

Destroying and recreating the cluster issues a new ingress CA. Run
`aap-demo-v1 deploy` from an elevated PowerShell again to replace the saved cert and
refresh the system certificate store.

### PowerShell vs PowerShell 7

Scripts require **PowerShell 5.1+**. If `deploy` fails on encoding errors under
Windows PowerShell 5.1, install PowerShell 7:

```powershell
winget install Microsoft.PowerShell
```

Then run commands with `pwsh` instead of `powershell`.

## How it works

```
aap-demo-v1 (launcher in ~/.local/bin)
  └── aap-demo-v1.cmd (policy-safe command shim)
        └── powershell/aap-demo.ps1
              └── powershell/native/AapDemo.psm1
              └── Git Bash → aap-demo.sh
```

## Updating

```powershell
aap-demo-v1 update
```

Or manually:

```powershell
cd path\to\aap-demo
git pull
```

Re-run `.\powershell\install.ps1` if `install.ps1` changed or you moved the repo.
