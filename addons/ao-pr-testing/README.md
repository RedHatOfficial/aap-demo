# AO PR testing addon

ao-pr-testing is an optional addon for local pull-request validation. It
requires Automation Orchestrator, but it is deliberately not part of the core
ao addon.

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

The Python installer uses Helm and kubectl on macOS, Linux, and Windows. Enable AAP and AO before installing the workflow.

## Enable

    aap-demo enable ao
    aap-demo enable ao-pr-testing

The addon works with an already-running AO deployment and an available AI
provider/model. The provider defaults to Ollama running on this machine
([ADR-046](../../docs/adr/046-ao-host-ollama.md)), but the PR workflow does not
require a particular model: it uses the explicitly configured model, then the
provider's AO default, then the first model exposed by that provider. For Ollama,
the AO default is the model you chose during `aap-demo enable ao`. Public GitHub
PRs are retrieved by plaibook from the AAP Job Template,
so a GitHub MCP integration or shared GitHub token is not required. Private
repositories need explicit AAP credential and plaibook wiring; this addon does
not copy local GitHub secrets into the cluster.

AO deployment rollouts during post-install wiring share a 300-second deadline.
Set `AO_ROLLOUT_TIMEOUT` to a positive number of seconds to adjust it. Missing
optional AO deployments are skipped; a rollout failure for an existing
deployment is reported as an error.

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

To publish review findings back to the PR, the addon uses the dedicated
`~/.aap-demo/ao-pr-testing-github-creds.yml` file. On an interactive enable,
the addon prompts for a fine-grained PAT when that file and the environment
variable below are absent. Create the token for `RedHatOfficial/aap-demo` with
`Issues: Read and write`, `Pull requests: Read and write`, and `Metadata:
Read-only`. The token is stored with mode 600. A different token can be
supplied explicitly:

    AO_PR_TESTING_GITHUB_TOKEN='github_pat_...' aap-demo enable ao-pr-testing

The addon stores the prompted value only in the local mode-600 file and in an
addon-owned AAP custom credential, then passes it to the playbook as the
`github_token` extra variable. It is not injected into the runner environment,
and it is not passed through AO workflow variables. In
non-interactive runs, set `AO_PR_TESTING_GITHUB_TOKEN` or pre-create the
credential file. During enable, the addon performs a no-side-effect GitHub
write-permission check; a stored token that receives a permission failure is
rejected and the interactive prompt is shown again. Without a token, comments
and stale-finding issues are skipped while the AAP artifacts remain available.
Reruns update the marked comment and issue instead of creating duplicates.
When `AO_PR_TESTING_PLAIBOOK_PROJECT_URL` points to a private repository or a
fork, the same PAT is also stored in an AAP Source Control credential as the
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
to skip that, or `AO_PR_TESTING_WARM_TIMEOUT` (seconds, default 600) for a large
model. AO 2026.8 uses
its platform Task Agent timeout; a model that cannot produce MCP tool calls
within that limit is reported as a failed validation, not a successful PR
result.

From the local shell—or from an LLM session with access to the workspace—run:

    addons/ao-pr-testing/run-pr.sh owner/repository 123

The helper exchanges the addon-owned AO service-account client credentials for
a short-lived access token, then submits repository, pull request number, and
head SHA to the PR validation workflow. AO launches the deterministic AAP
bridge, and the publication node posts the structured result to GitHub.

## Make the OpenShift MCP available to Codex

The addon-owned OpenShift MCP route is local-only and read-only. To register it
with the local Codex client, run:

    addons/ao-pr-testing/register-codex.sh

The helper discovers the current route and updates the `openshift-aap-demo`
Codex MCP entry. Start a new Codex task/session after registration; an already
running task does not reload its MCP inventory. Do not expose this route through
a public tunnel without adding an explicit authentication boundary.

## Submit a PR

The webhook path is:

    /api/v1/webhooks/aap-demo-pr-validation

AO authorizes the webhook to the aap-demo webhook caller service account
created by the AO addon. The webhook body should contain the GitHub pull
request payload. For a local manual run, use the AO UI and provide
repository, pull_request_number, and head_sha; include changed_files and diff
when available.

This local deployment does not expose the route to GitHub-hosted webhooks by
itself. A reachable tunnel or a local relay must be added before configuring a
GitHub repository webhook. If plaibook cannot obtain the PR diff, checkout,
sandbox, or run-scoped summary, the workflow reports the validation as blocked.

## Disable

    aap-demo disable ao-pr-testing

This removes the addon-owned AO workflow, OpenShift MCP integration, any
legacy GitHub MCP resources from older addon versions, MCP Helm release,
namespace, and local addon state. It leaves the AAP execution environment,
plaibook Project, inventory, and Job Template in place so they can be shared
by other workflows.
