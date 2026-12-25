# Changelog

## Unreleased

- `enable amce` reads the Galaxy token from the credential store (#699). The setup-pah
  integration only looked for `~/.aap-demo/galaxy-token`, so users who saved the token the
  documented way (`aap-demo config secrets set galaxy-token`) - and upgrades whose migration
  moved the file into the store and deleted it - silently skipped setup-pah and kept the
  portal's catalog sync off. `enable` now resolves the token like Product Demos does
  (`GALAXY_TOKEN_FILE`, then the store) and hands it to the playbook as a 0600 file inside
  the Ansible temp directory, which is removed when the run ends: it is never written to a
  vars file and never printed. `~/.aap-demo/galaxy-token` still wins when present, a store
  read error warns and continues, and the skip message now names the credential-store command.
- `create` and `diagnose` now report the OpenShift Local disk (#287). `diagnose` gained a disk
  section: what `~/.crc` holds (cache, logs, the VM), the free space under it, and the cached
  bundles no installed CRC, VM, or requested version uses, with the exact `rm` command that
  frees them. `create` warns before it downloads another bundle when `~/.crc` grows over
  `CRC_DIR_SIZE_LIMIT_GB` (default 50 GiB) or free space drops under `CRC_MIN_FREE_DISK_GB`
  (default 10 GiB), then continues. Either setting accepts `0` to turn its warning off.
  aap-demo removes nothing from `~/.crc` on its own.
- AMCE no longer reads `~/.aap-demo/apme-eap-vars.yml` (#568). Before the next `enable amce`,
  merge any settings you still need into `~/.local/state/aap-demo/addons/apme-eap/vars.yml`.
  With `XDG_STATE_HOME`, use `$XDG_STATE_HOME/aap-demo/addons/apme-eap/vars.yml`. An explicit
  `AAP_DEMO_DIR` takes precedence and uses `$AAP_DEMO_DIR/addons/apme-eap/vars.yml`.
- `deploy` now waits for the CSV its own Subscription names, not the first `aap-operator.*`
  CSV in the namespace (#296). Switching `deploy.channel` and redeploying with `--force`
  previously continued on the previous channel's already-Succeeded CSV: the deploy reported
  and kept the wrong operator version. The wait follows the Subscription's
  `status.currentCSV` — the CSV OLM resolved for the channel that was applied. When the
  channel actually moved, the previous channel's CSV is never accepted: OLM can leave the old
  CSV named for minutes during a switch (observed live under load), so the wait resolves to
  the new CSV or fails. A same-channel redeploy confirms the unchanged CSV after a second
  poll. The summary's `CSV:` line and the deploy result report that version.
- PowerShell shell completion keeps skipping empty choices when newer argcomplete releases reshape
  the completion-file reader. The empty-line filter now matches argcomplete's `Get-Content` reader
  by the completion-file variable instead of the whole line, so upstream template changes
  (argcomplete 3.9 added `-Encoding UTF8` and a script block) no longer drop the filter silently.
  From #599.
- The Fleet guide explains how to reach the practice machines: a root shell with `kubectl exec`, SSH from your
  terminal through a port-forward using the key stored in the `aap-demo-fleet-ssh` secret, and the in-cluster
  `<machine>.fleet.svc` addresses that AAP registers hosts at. The secret survives `fleet destroy` so the next
  `enable fleet` reuses the key pair; the guide says how to rotate it. From #309.
- `amce`: the v1 bash launcher (`addons/apme-eap/deploy.sh` + `lib.sh`) is removed;
  `enable`/`disable`/`status` run natively in Python through the `aap-demo` CLI, and
  the v1 `aap-demo.sh` now points `apme-eap` users at `aap-demo enable amce`. The
  Windows gate no longer recommends WSL2: the Ansible control node in the deployment
  playbooks is macOS/Linux only, and the gate says so directly. The AMCE test
  harnesses (artifact resolver, plugin pack, delivery contract, Add repository + AI
  static checks, helm bootstrap platform, CRC OAuth URL) are Python now; the OAuth URL
  cases moved into the `tests/unit` suite.

- `aap-demo start` no longer dies with a raw `crc start` bind error when a stale
  `~/.crc/machines/crc/docker.sock` blocks the VM. Start checks for the stale
  socket before launching CRC, and a failed `crc start` re-checks after a bind
  error, so the message names the exact file to remove and says the VM and its
  data are intact. `aap-demo diagnose` grew the matching `Stale docker.sock`
  host check. Detection only fires with evidence — the VM is not running and no
  `crc start`, `crc stop`, or `vfkit` process owns the socket — so a competing
  start or a live VM keeps the generic hint and never suggests a removal.
  From #398.
- `amce`: `enable amce` reuses the stored 0600 Quay read-only auth file when no
  token is supplied, instead of prompting again. v1 persisted the credential
  path in its vars file; the stored read-only robot file is the durable record
  here. Set `AMCE_QUAY_PULL_TOKEN` (or delete the file) to rotate credentials.

- CRC installs and upgrades now stop a stale `crc daemon` on Windows too: the
  installer lists processes with the same per-OS command `diagnose` uses (PowerShell
  CIM on Windows, `ps` elsewhere) and stops only a daemon running from a different
  binary than the one just installed, instead of probing Unix socket files and
  blanket-`pkill`ing. (#454)
- `amce`: the preloaded-image Helm values replacement no longer requires the
  portal image block to be exactly six lines. Configuring the registry pull
  secret expands `pullSecrets: []` into a two-line list before the
  replacement runs, which broke the fixed-count regular expression and left
  the chart's default repository in place, failing the rendered-values
  assertion (found during local testing).

- `deploy` now applies a found subscription manifest without asking: auto-licensing is on by
  default (#495). Saving `manifest*.zip` in the config folder is the explicit act; applying it
  uses capacity from your subscription, and an AAP that is already licensed is left alone. Opt
  out with `--no-auto-license`, `AAP_DEMO_AUTO_LICENSE=false`, or
  `aap-demo config set auto-license false`. Configs that omit `deploy.auto_license` pick up the
  new default on their next deploy. With auto-licensing off, `deploy` still asks in a terminal,
  and the answer defaults to no.
- `amce`: the V2 launcher now fails before any cluster change when `skopeo`,
  `helm`, or `podman` is missing, with per-platform install guidance (macOS:
  `podman machine init && podman machine start` after `brew install`). The
  playbooks shell out to all three (portal image inspection, the isolated
  six-plugin validation, Helm chart values); v1's `deploy.sh` auto-installed
  skopeo/helm and the V2 port initially dropped the prerequisites, which
  surfaced as mid-playbook failures during local testing.

- `create` and `start` no longer delete an existing cluster when the installed CRC defaults to a
  newer MicroShift bundle (#534, #166). An existing VM now starts on the bundle its own config
  records, downloaded from mirror.openshift.com and checked against Red Hat's signed checksums
  when the installed CRC does not ship that version. Upgrading CRC re-runs `crc setup` instead of
  deleting the VM, and the deploy version gate lists the non-destructive fixes first.
- AMCE rebrand (ADR-059): the `apme-eap` addon is now `amce`. `aap-demo enable amce` is the
  canonical command; `apme-eap` keeps working as a deprecated alias that prints a rename
  notice, and an existing enabled list migrates in place on the next enable. Every `APME_*`
  environment variable keeps working alongside an `AMCE_*` alias that takes precedence
  (`AMCE_EAP_AAP_PASSWORD`, `AMCE_EAP_OPENSHIFT_API_URL`, ...). The namespace (`apme`),
  state directory, owner labels, and addon files keep their pre-rebrand names, so an
  upgraded installation reuses its venv, vars file, and namespace UID record. `aap-demo
  status`, `addon list`, and `addon info` report the new name.

- `apme-eap`: the native launcher resolves the portal image reference and Quay pull
  credentials itself, with the same values the v1 launcher used. `AMCE_PRELOADED_IMAGE_REF`
  (or the legacy `APME_PRELOADED_IMAGE_REF`) overrides the image, accepts a `@sha256:`
  digest or an architecture-pinned immutable tag, and an empty value selects the local
  build. `AMCE_QUAY_USERNAME` / `AMCE_QUAY_PULL_TOKEN` (or `APME_*`) configure the
  read-only pull credentials, `AMCE_PRELOADED_IMAGE_AUTH_FILE` reuses an existing
  auth.json, and `AMCE_PRELOADED_IMAGE_PULL_SECRET` names the pull secret. An
  architecture-suffixed tag that does not match the cluster nodes fails before any
  cluster change. A missing Quay token is prompted for at a terminal (or with
  `AAP_DEMO_INTERACTIVE=1`) and stored in the 0600 auth file, matching the v1
  launcher; non-interactive runs keep the explicit error. See
  [ADR-058](docs/adr/058-amce-operator-based-deployment.md).

- The package metadata and the docs now list the project's maintainers, the main reviewers of the
  project. They show on the PyPI project page and in
  [Maintainers](docs/reference/maintainers.md). From #540.
- `aap-demo doctor` reports, in one read-only pass, every tool `create` needs (`kubectl` or `oc`,
  `crc`, `podman`, and the `crc oc-env` PATH hand-off), with copy-pasteable install guidance for
  your OS, and exits non-zero when a blocking prerequisite is missing. From #513.
- `aap-demo doctor --install-tools` opt-in installer: provisions each missing blocking prerequisite
  from the best source for the OS (Homebrew or the OpenShift mirror on macOS, the pinned
  `dl.k8s.io` release on Linux, winget on Windows, `dnf`/`apt-get` for podman), verifies download
  checksums, delegates CRC to the pinned managed release, and falls back to printed manual steps
  when it cannot finish here. Nothing installs without the flag. From #514.

- CI: the host trust tests for the Fedora/RHEL import path run on `fedora:latest`, UBI 9 and UBI 10
  instead of Fedora 42, which reached end of life in May 2026.
- CI: an OpenSSF Scorecard workflow runs weekly and on every push to `main`, publishes the results
  for the README badge, and uploads them to code scanning.
- `aap-demo cancel` checks the creation time and command line of a tracked process before
  stopping it and its descendants. If cancellation fails, you can retry. Run `aap-demo status`
  after interrupting a deployment to check for unfinished work (#511).
- Command plugins (ADR-051): an installed Python package can add a top-level `aap-demo` command
  through the `aap_demo.commands` entry-point group. A plugin that can't load is skipped with one
  warning, `aap-demo version` lists loaded plugins, and `AAP_DEMO_NO_PLUGINS=1` turns them off.
  See [Writing a command plugin](docs/guides/plugins.md).
- `aap-demo status` lists the Grafana route and username under Credentials while the monitoring
  addon is enabled, so the Grafana login is discoverable from the overall status. The password
  still appears only with `AAP_MONITORING_SHOW_PASSWORD=1`. From #520.
- CI: every workflow declares read-only top-level `permissions:` (OpenSSF Scorecard
  Token-Permissions). The one job that needs write access, Retry Unplaced Jobs, gets it at the job
  level.
- CI: every GitHub Action is pinned to a commit SHA with its version in a comment, for the
  OpenSSF Scorecard Pinned-Dependencies check. Dependabot opens one weekly pull request to keep
  the pins current.
- CI: a PR Hygiene check for pull requests that are ready for review: a linked issue, a filled-in
  test plan, and signed-off commits with verified signatures. It fails only maintainers' pull
  requests; other contributors get warnings. The `no-issue` label skips the issue check.
- The PyPI publish workflow uses `pypa/gh-action-pypi-publish` v1.14.3, which fixes the critical
  advisory GHSA-5xjx-3w67-w9x9 (a revoked CA in Sigstore's trust chain for Trusted Publishing). From #419.
- `ao-pr-testing`: the plaibook review job failed on every run with "couldn't resolve module/action
  'aknochow.cursor.bridge'", because the source was pinned to a September commit while the
  `plaibook-ee:latest` image moved on. The addon now pins one plaibook release, `0.1.35` by default
  (`AO_PR_TESTING_PLAIBOOK_RELEASE`), and uses the `plaibook-ee:0.1.35` image with the `v0.1.35`
  source. The job checks that the image has every collection the source needs before it runs the
  review, and runs it with `review_runtime_from_image: true`, so it uses the image's provider SDKs
  instead of reinstalling them.
- `aap-demo create` waits for the node to take pods before it installs metrics-server and NFS. On a
  fresh VM the node stayed not-ready for about 10 minutes after the API answered, and create failed
  with "nfs-server did not become ready".
- `create`, `deploy`, `start`, `redeploy`, `redeploy-all`, `destroy`, `enable` and `disable` start
  with the aap-demo version, and errors end with it, including usage errors, so a pasted failure says
  which release hit it. The line goes to stderr and is skipped with `--quiet` and `--output json|yaml`.
- `aap-demo create --ocp-version` with a version CRC does not ship passes the downloaded bundle to
  `crc setup` too, so CRC no longer also downloads its own bundle (1.8 GB for 4.22.13).
- `aap-demo deploy` installs OLM 0.28.0 from manifests that ship with aap-demo, the same way on
  macOS, Linux and Windows (ADR-049). It no longer downloads operator-sdk. `aap-demo clean` removes
  the AAP operator's OLM objects with kubectl after the AAP instance, only those deploy labelled as
  aap-demo's. With a custom namespace, the Subscription now uses the catalog in that namespace.
- `aap-demo update` runs when the configuration file has an error, so a release that does not know a
  setting saved by a newer one can still update itself (#394). That error now suggests `aap-demo update`.
- AO's `ollama` provider now uses Ollama running on the host instead of an in-cluster pod (ADR-046).
  `enable ao` checks that Ollama runs and the cluster reaches it, and uses a model you have pulled.
  aap-demo no longer installs Ollama or downloads a default model (`qwen2.5:3b` is gone).
- `aap-demo create` turns on CRC `host-network-access` for a new VM on macOS and Windows.
  `AAP_DEMO_HOST_NETWORK_ACCESS=false` creates the VM without it.
- `aap-demo enable ollama` is removed; `aap-demo disable ollama` removes an in-cluster Ollama from an
  earlier release.
- The Bash (`aap-demo-v1`) and PowerShell paths also use the host's Ollama: `enable ao` runs the same
  checks and saves the model as `OLLAMA_MODEL`, their `create` sets `host-network-access`, and
  `ao-pr-testing` loads the model on the host. `portal-operator` no longer offers to scale Ollama down.
- `aap-demo destroy`, and `aap-demo create` on a new VM, clear the list of enabled addons, which
  described the old cluster. Addon settings are kept. `enable ao` also checks the cluster for MCP Server
  instead of trusting that list, and installs it when it is missing (#387).
- AO's `external` provider accepts `http://` URLs and hosts outside aap-demo's routes.
- Fix Keycloak OIDC configuration for Automation Orchestrator login and group mapping.
- Add audience, username, and email claims required by AAP Gateway and Automation Orchestrator.
- Ensure generated test users have complete profile fields for OIDC authentication.
- Reconcile claims and user profile fields when re-enabling an existing Keycloak realm.
- Add static and live regression coverage for generated claims and user configuration.
- Disabling `product-demos-base` revokes owned demo access with UID checks, preserves shared
  bindings and supports retry after failed cleanup (#516).
- `create` and `start` preflight the host before CRC comes up: the ports CRC needs on
  127.0.0.1 (2222, 80, 443), running Podman machines, and VMs sharing a MAC address with the
  CRC VM. A confirmed conflict stops the run and names the owner. Unknown owners trigger a warning,
  since CRC cannot move these ports. A running Podman machine or a duplicate MAC warns with
  the stop command; interactive runs offer to stop the conflict. From #381.
