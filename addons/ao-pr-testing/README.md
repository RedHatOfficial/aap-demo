# AO PR testing addon

Use this developer add-on to validate pull requests in a local lab.
The Python CLI installs it separately from Automation Orchestrator (AO).
Run `aap-demo addon info ao-pr-testing` for the installer and removal commands.
It stays out of the default `aap-demo enable` list.

The addon:

- registers the public `ghcr.io/aknochow/plaibook-ee:<release>` execution
  environment in AAP as `plaibook-ee` so PR checks can use the shared image
  without a local build or registry credential;
- creates or updates an AAP Project and Job Template for the local
  plaibook-result bridge;
- creates a separate AAP publication Job Template so GitHub delivery can be
  retried without rerunning the model review;
- installs the official OpenShift MCP server in its own
  openshift-mcp-server namespace;
- binds the MCP server to the read-only view ClusterRole and disables
  destructive access;
- registers the MCP endpoint as a separate AO integration;
- creates or updates the aap-demo PR Validation workflow;
- provides both a GitHub webhook trigger and a manual PR-input trigger;
- runs the public `aknochow/ansible-plaibook` source inside that bridge,
  keeping GitHub access and review logic out of the AO agent; and
- publishes the run-scoped review JSON and publication payload through AAP
  `set_stats`; and
- updates one marked GitHub PR comment with the review report in the separate
  publication step when an AAP GitHub Personal Access Token credential is
  configured; and
- quarantines findings whose files are absent from the current PR diff in one
  marked GitHub issue; and
- binds the read-only OpenShift MCP with a separate short-lived AO bearer
  credential backed by its service account.

The workflow is intentionally PR-shaped: it analyzes the changed and directly
affected components, selects the complete set of relevant checks, and reports
missing source, diff, runner, or permissions as blocked. It does not run the
old disk-percentage workflow or any unrelated AO demo workflow.

## Enable

Start with a running AAP deployment. Install Helm and make sure
`kubectl` points at the local cluster. If you already enabled AO, run only
the second command.

    aap-demo enable ao
    aap-demo enable ao-pr-testing

The installer registers and publishes the workflow in AO. It leaves the
first review for you to launch. To try it without posting to GitHub, leave
`AO_PR_TESTING_GITHUB_TOKEN` unset, point `AO_PR_TESTING_GITHUB_CREDENTIALS_FILE`
at an unused path if you already saved a token, and press Enter at the prompt.
Repeat `aap-demo enable ao-pr-testing` to retry a failed setup. The installer
updates the existing templates and workflow and reuses a valid webhook credential.

Select a provider when enabling AO to run model-based reviews. For Ollama,
the add-on uses the model you chose during `aap-demo enable ao`.
Plaibook retrieves public PRs from the AAP job without a GitHub token.
Use a dedicated token for optional publication. The installer never reads
the GitHub CLI login or the APME credential file.

The selected AO provider is honored by the PR workflow. Set
`AO_LLM_PROVIDER=external`, `AO_LLM_BASE_URL`, and the normal AO API-key file
to use another OpenAI-compatible provider; set `AO_LLM_MODEL` when you want a
specific model instead of that provider's default. The explicit
`AO_PR_TESTING_PLAIBOOK_MODEL`, `AO_PR_TESTING_PLAIBOOK_OPENAI_BASE_URL`, and
`AO_PR_TESTING_PLAIBOOK_OPENAI_API_KEY` variables override those values for a
dedicated PR workflow.

The execution environment defaults can be overridden for a fork or custom
build:

    AO_PR_TESTING_EE_NAME=my-plaibook-ee \\
    AO_PR_TESTING_EE_IMAGE=quay.io/example/plaibook-ee:latest \\
    aap-demo enable ao-pr-testing

The addon pins one plaibook release, `0.1.35` by default, and uses both halves
of it: the upstream `ghcr.io/aknochow/plaibook-ee:0.1.35` image and the plaibook
source at tag `v0.1.35`. plaibook's release workflow builds both from the same
commit, after its tests, image smoke test and vulnerability gate pass. The image
includes the Ansible collections the review calls. The local repository does
not build or publish a replacement EE.

To use another release, set `AO_PR_TESTING_PLAIBOOK_RELEASE`:

    AO_PR_TESTING_PLAIBOOK_RELEASE=0.1.36 aap-demo enable ao-pr-testing

The bridge project and Job Template can also be overridden. The bridge project
contains the playbook that fetches plaibook; the source variables select the
plaibook repository and branch:

    AO_PR_TESTING_PLAIBOOK_PROJECT_URL=https://github.com/example/review.git \\
    AO_PR_TESTING_PLAIBOOK_PROJECT_BRANCH=main \\
    AO_PR_TESTING_PLAIBOOK_PLAYBOOK=addons/ao-pr-testing/playbooks/plaibook-review-bridge.yml \\
    AO_PR_TESTING_PLAIBOOK_SOURCE_URL=https://github.com/aknochow/ansible-plaibook.git \\
    AO_PR_TESTING_PLAIBOOK_SOURCE_BRANCH=v0.1.35 \\
    AO_PR_TESTING_PLAIBOOK_JOB_TEMPLATE_NAME='example | PR Review' \\
    aap-demo enable ao-pr-testing

Change the release, not the image or the source alone. `review.yml` calls
modules from the collections in the image, so a source that does not match the
image can fail before the review starts. If you override
`AO_PR_TESTING_EE_IMAGE` or `AO_PR_TESTING_PLAIBOOK_SOURCE_BRANCH`, for a fork or
an unreleased change, set both to the same commit.

The bridge runs the review with `review_runtime_from_image: true`, plaibook's
setting for running inside `plaibook-ee` (what `plai review --ee` sets). The
collections and provider SDKs come from the image, and nothing is installed at
run time.

Before it runs the review, the bridge compares the collections the fetched
source lists in `collections-requirements.yml` with the ones installed in the
image. If any are missing, the job fails with one line naming them, which means
the image and source were overridden to different commits. A planned follow-up
in aap-demo (#417) opens a pull request to bump `AO_PR_TESTING_PLAIBOOK_RELEASE` when
plaibook cuts a release.

The AAP Job Template has a 1800-second timeout by default;
override it with `AO_PR_TESTING_JOB_TIMEOUT` when testing a slower model or
source revision.

Both job templates accept PRs only from `RedHatOfficial/aap-demo` by default.
To review another repository, set `AO_PR_TESTING_GITHUB_REPOSITORY=owner/repo`
when enabling the add-on and scope the token to that repository. The workflow
checks the requested head against GitHub before review, compares the commit
Plaibook reports with the requested SHA, and rechecks the full SHA before
publishing or retrying publication. If the PR advances, start a fresh review.

To publish review findings back to the PR, the addon uses the dedicated
`~/.aap-demo/ao-pr-testing-github-creds.yml` file. On an interactive enable,
the addon prompts for a fine-grained PAT when that file and the environment
variable below are absent. Create the token for `RedHatOfficial/aap-demo` with
`Issues: Read and write`, `Pull requests: Read and write`, and `Metadata:
Read-only`. The token is stored with mode 600. A different token can be
supplied explicitly:

    AO_PR_TESTING_GITHUB_TOKEN='github_pat_...' aap-demo enable ao-pr-testing

The addon saves the prompted value in the private file and an AAP custom
credential. Controller passes the token to the playbook as the
`github_token` extra variable. It is not injected into the runner environment,
and it is not passed through AO workflow variables. In
non-interactive runs, set `AO_PR_TESTING_GITHUB_TOKEN` or pre-create the
credential file. During enable, the addon performs a no-side-effect GitHub
write-permission check; a stored token that receives a permission failure is
rejected and the interactive prompt is shown again. Without a token, comments
and stale-finding issues are skipped while the AAP artifacts remain available.
Reruns update the marked comment and issue instead of creating duplicates.
When `AO_PR_TESTING_PLAIBOOK_PROJECT_URL` points at a different GitHub HTTPS
repository, the same PAT is also stored in an AAP Source Control credential as the
checkout password and attached to the plaibook project.

`ao-pr-testing` discovers the selected model rather than requiring a name.
If no provider or model is configured, setup completes with a warning telling
you to set up an AI provider; the review workflow remains unavailable until
then. The discovered PR model is the model checked, warmed for Ollama, and
passed to Plaibook; it is not silently replaced with a different model.
This dev addon deliberately runs plaibook sandboxless inside the ephemeral AAP
execution environment. OpenShell is not deployed or configured by this addon;
use a separate production-oriented review deployment when per-review sandbox
isolation is required.

The optional plaibook exploration pass is disabled in this dev profile. The
deterministic checklist and model-backed review lenses still run. The bridge
reads the run-scoped JSON that plaibook writes inside the ephemeral runner and
publishes a compact structured review payload with Ansible `set_stats`, which
AO exposes as the AAP node's `artifacts` output. A separate publication node
consumes that payload and has its own retry policy, so a GitHub permission or
transient API failure does not rerun the model review. There is no agentic
normalizer or agentic verifier in the critical path. If the bridge produces no
target result, it still emits a blocked publication payload with its redacted
diagnostic, so AO can publish a clear failure instead of failing to resolve the
artifact.

The addon warms the configured Ollama model on the host before publishing, and
asks Ollama to keep it loaded for 30 minutes. Set `AO_PR_TESTING_WARM_MODEL=false`
to skip that. If the model takes longer to load, the first review may need
to wait for it.

From the local shell—or from an LLM session with access to the workspace—run:

    addons/ao-pr-testing/run-pr.sh RedHatOfficial/aap-demo 123

The helper looks up the current PR head with Git. To request a specific
commit, pass its full 40-character SHA as the third argument.
The helper exchanges the addon-owned AO service-account client credentials for
a short-lived access token, then submits repository, pull request number, and
head SHA to the PR validation workflow. AO launches the deterministic AAP
bridge, and the publication node posts the structured result to GitHub.

## Make the OpenShift MCP available to Codex

The read-only MCP route requires a bearer token. The server passes the token
to the Kubernetes API, which authenticates the caller and applies the caller’s
permissions. AO uses the dedicated service account. Enable requests a 24-hour
token for AO. Run `aap-demo enable ao-pr-testing` again to renew it.

For Codex, request a separate token. With the default release and namespace,
run the following in the shell where you start Codex.

    MCP_SA=$(kubectl -n openshift-mcp-server get deployment \
      -l app.kubernetes.io/instance=ao-pr-testing-openshift-mcp \
      -o jsonpath='{.items[0].spec.template.spec.serviceAccountName}')
    export AO_PR_TESTING_MCP_TOKEN="$(kubectl -n openshift-mcp-server create token "$MCP_SA" --duration=1h)"
    addons/ao-pr-testing/register-codex.sh

The helper registers the route and environment variable name with Codex.
Start a new Codex session to load the entry. When the token expires, request
another one and restart Codex from the updated shell.

## Submit a PR

Use the AO manual trigger with `repository` (owner/repo), `pull_request_number`
and `head_sha` (the full commit SHA). The shell helper sends these same fields
to `/api/v1/webhooks/aap-demo-pr-validation`.

For a GitHub pull request event, have a relay authenticate to AO as the
`aap-demo webhook caller` service account and forward the JSON body to that
endpoint. The workflow reads `repository.full_name`, `number` or
`pull_request.number`, and `pull_request.head.sha`. The local AO route
requires a bearer token and is not directly reachable from GitHub.

## Disable

    aap-demo disable ao-pr-testing

Disable looks up the workflow by its saved ID even if the workflow name has
changed. It removes the add-on’s AO workflow, MCP integration, short-lived
credential and local webhook state. It revokes the saved webhook credential
and removes the Helm release and the namespace it created. An existing
namespace from a legacy install stays in place.

Controller keeps the execution environment, project, inventory, job templates
and their credentials for reuse. To stop publishing from those templates,
enable again without a token before disabling. The saved GitHub token file
stays on your machine.
