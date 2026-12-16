# ADR-024: Isolate AO pull-request testing in its own addon

- Status: Accepted
- Date: 2026-09-17
- Deciders: aap-demo maintainers

## Context

The core `ao` addon installs and wires Automation Orchestrator and its baseline
local integrations. Pull-request validation has a different lifecycle and
security boundary: it needs a PR webhook or manual PR input, a read-only view
of the local OpenShift deployment, and a governed checkout/review path.

The review itself should be delegated to the Ansible plaibook maintained in
AAP rather than reproduced in AO agent nodes. AO can launch AAP job templates,
and the local OpenShift MCP server can provide bounded deployment evidence.

## Decision

Create a separate `ao-pr-testing` addon that requires AO but is not installed
by the core `ao` addon.

The addon owns:

1. A read-only OpenShift MCP Helm release in the `openshift-mcp-server`
   namespace.
2. An AO integration for that MCP endpoint. The native installer binds a
   short-lived bearer credential minted from the read-only ServiceAccount.
   The route requires a token and passes it through to the Kubernetes API
   for authentication and authorization. Operators supply their own token
   for direct inspection.
3. An AAP Project and two Job Templates: one local plaibook-result bridge and
   one publication-only template, synchronized on launch and executed with the
   upstream `ghcr.io/aknochow/plaibook-ee:<release>` image. The bridge fetches the public
   `https://github.com/aknochow/ansible-plaibook.git` source at runtime at the
   matching `v<release>` tag,
   invokes its `review.yml`, reads the run-scoped JSON summary, and publishes
   the review and publication payload through Ansible `set_stats`. The review receives
   `review_type=pr`, `post_results=false`, and a runtime `review_targets_raw`
   value of `https://github.com/owner/repository/pull/pull_request_number`.
4. An AO workflow named `aap-demo PR Validation` with:
   - a webhook trigger at `aap-demo-pr-validation`;
   - a manual PR-input trigger;
   - one AAP Job Template node that launches the bridge and exposes
     deterministic `artifacts` for the review and live smoke test; and
   - a separate publication node that consumes the bridge's `artifacts` and
     retries GitHub delivery without rerunning the model review.
5. A public AAP execution environment registration for the upstream
   `ghcr.io/aknochow/plaibook-ee:<release>` image, managed idempotently by the
   addon. The upstream image supplies the OpenShell, Claude, Gemini, OpenAI,
   Cursor, Kubernetes, and supporting Ansible collections required by the
   review. The image name and EE name are overrideable through
   `AO_PR_TESTING_EE_IMAGE` and `AO_PR_TESTING_EE_NAME`.
6. An optional addon-owned AAP custom GitHub token credential. When present,
   Controller supplies `github_token` to the playbooks. The publication job
   creates or updates one marked review comment on the target PR. Findings whose files are not in the
   current PR changed-file list are excluded from that comment and are instead
   created or updated in one marked triage issue. The token is never sent as an
   AO workflow variable. When absent, external posting is skipped and the
   structured AAP result remains authoritative.

The native workflow passes the trigger object to the bridge. Both manual
input and GitHub pull request events must identify the configured repository,
a positive PR number and a full head SHA. The bridge checks the live head
before review and compares Plaibook’s reported commit with that SHA. The
publisher uses the configured repository and checks the saved SHA against
GitHub again before posting, including on retries.

The plaibook AAP Job Template deliberately runs sandboxless in this dev
profile. Each run uses the ephemeral AAP execution environment, and OpenShell
is not deployed, configured, or exposed as an addon option. A separate
production-oriented review deployment must provide the stronger per-review
sandbox boundary.

The optional plaibook exploration pass is disabled in this dev profile. The
deterministic checklist and model-backed review lenses remain enabled. The
bridge publishes both the run-scoped review JSON and a publication payload,
as well as route-level smoke checks for the live AAP and Automation
Orchestrator endpoints, through `set_stats`. AO passes that payload from the
review node's `artifacts` output to the separate publication node. The
publication node has bounded retries and fails on GitHub write errors, so it
can be retried without paying for another model review. The terminal AO node
therefore has a deterministic `artifacts` contract; it does not rely on an
agentic normalizer or verifier to reinterpret AAP output.
The read-only OpenShift MCP remains available for operator-led inspection and
diagnosis, but it is not used as a flaky model-mediated pass/fail gate.

Public PR retrieval is performed by plaibook from the AAP Job Template, so the
addon does not provision a GitHub MCP integration or copy a local GitHub token
into AO. On an interactive enable, the addon prompts for a dedicated
fine-grained PAT when `AO_PR_TESTING_GITHUB_TOKEN` and
`~/.aap-demo/ao-pr-testing-github-creds.yml` are absent. The PAT must grant
`Issues: Read and write` and `Pull requests: Read and write` for the target
repository. The local file is mode 600; AAP receives the value only through
the addon-owned credential injector. Private-repository credentials remain an
explicit future configuration concern.

The OpenShift MCP server is configured with the core toolset, read-only
behavior, destructive-operation protection, denied Secret/ConfigMap/RBAC
resources, and the read-only view ClusterRole. Missing PR data, checkout,
sandbox, runner, or permission must be reported as `blocked` rather than
claiming a pass.

The existing AO addon remains unchanged apart from addon discovery and
documentation.

## Implementation and test notes

The implementation provisions the following AAP resources idempotently:

- execution environment `plaibook-ee`, using the public upstream
  `ghcr.io/aknochow/plaibook-ee:<release>` image;
- project `aap-demo Plaibook Review`, synchronized from the aap-demo bridge
  repository; and
- Job Template `aap-demo | Plaibook PR Review` running
  `addons/ao-pr-testing/playbooks/plaibook-review-bridge.yml`.

The native `aap_job_template` node must receive the
`ansible_automation_platform` integration (`aap-demo AAP`) and its credential.
There are no downstream agentic nodes in the critical path. AO's workflow
validator does not catch a missing or mistyped native-node binding, so the
addon publishes only after this binding is present in the generated
definition.

The first end-to-end PR 137 test reached AO but exposed these wiring issues in
sequence: the native node initially had no AAP binding, then it was given the
MCP integration type, and finally the agentic nodes were given the AAP
integration type. These were corrected before replacing the agentic stages
with the bridge's deterministic artifact handoff.
The first AAP job then reached `review.yml` and failed because the EE omitted
`aknochow.cursor`, which supplies `aknochow.cursor.bridge`. The upstream
published EE now includes that collection alongside the OpenAI, Claude,
OpenShell, Gemini, and Kubernetes collections, so this addon consumes the
upstream image instead of maintaining a duplicate local EE build.

The dev profile intentionally runs without an OpenShell sandbox. Missing
checkout, runner, permission, or run-scoped result remains blocked; the AAP EE
is the execution boundary for this local-only workflow.

The image and the source come from one plaibook release
(`AO_PR_TESTING_PLAIBOOK_RELEASE`, `0.1.35` by default): the
`plaibook-ee:<release>` image and the `v<release>` source tag, which plaibook's
release workflow builds from the same commit. They are bumped together. An
earlier default pinned the source to commit `b6cf163` while the image followed
`:latest`; when plaibook removed the Cursor provider, the old `review.yml`
named a collection the image no longer had and every run failed at parse time.
Before the nested run, the bridge checks that the image has every collection
the source's `collections-requirements.yml` lists. The bridge
Job Template defaults to a 1800-second timeout so a hung upstream review fails
boundedly instead of holding an AAP worker indefinitely.

### GitHub PAT bootstrap

GitHub posting is configured during `aap-demo enable ao-pr-testing`, not by the
AO workflow at review time. The credential resolution order is:

1. `AO_PR_TESTING_GITHUB_TOKEN`, for non-interactive or explicitly managed
   deployments.
2. `~/.aap-demo/ao-pr-testing-github-creds.yml`, if it already exists.
3. An interactive hidden prompt for a fine-grained PAT.

The prompt directs the operator to create a token scoped to
`RedHatOfficial/aap-demo` with `Issues: Read and write`, `Pull requests: Read
and write`, and `Metadata: Read-only`. Prompted tokens are written with file
mode 600. During enable, the addon validates the token against GitHub's issue
write endpoint using an intentionally invalid empty payload; GitHub returns
HTTP 422 before creating anything when the token has write authorization. A
401/403 rejects the stored token and causes an interactive enable to prompt
again. The existing APME GitHub credential file is deliberately not reused,
because repository read access alone does not grant permission to create or
update PR comments and issues. When the plaibook project points to a fork or
private repository, the same PAT is additionally stored in AAP's built-in
Source Control credential type as the checkout password and attached to the
project so the controller can clone the source branch.

If no token is available in a non-interactive run, the addon removes its stale
AAP GitHub credential and leaves PR posting disabled. This prevents a previous
read-only token from being silently reused after a 403 response. The review
continues and its structured AAP artifacts remain available.

## Architecture

```mermaid
flowchart LR
    PR[GitHub pull request]
    WEBHOOK[GitHub webhook<br/>or local helper]
    MANUAL[AO manual trigger<br/>repository + PR number + head SHA]

    AO[Automation Orchestrator<br/>aap-demo PR Validation]
    PLAIBOOK[AAP Job Template<br/>plaibook bridge]
    BRIDGE[Run plaibook bridge<br/>publish set_stats]
    PUBLISH[AAP Job Template<br/>publication retry]
    GITHUB[GitHub API<br/>PR comment + stale issue]
    AAP[AAP controller<br/>native AAP integration]
    OCP[OpenShift MCP<br/>mcp_server read-only]
    CLUSTER[Local aap-demo deployment]
    LLM[Local Ollama model]

    PR --> WEBHOOK
    WEBHOOK --> AO
    MANUAL --> AO
    AO --> PLAIBOOK --> BRIDGE
    BRIDGE -- review_publication_payload --> PUBLISH --> GITHUB
    BRIDGE --> AAP
    BRIDGE --> LLM
    OCP --> CLUSTER
    BRIDGE -. operator diagnosis .-> OCP
    OCP --> CLUSTER
```

The expensive and source-sensitive work is owned by the AAP plaibook bridge
Job Template. It keeps the local model context and GitHub checkout inside the
governed AAP EE, then exposes a small structured result to AO through
`artifacts`. The original portal/APME credential file is not mounted into the
cluster. The OpenShift MCP remains a separate, read-only diagnostic surface.

## Consequences

### Positive

- AO installation stays focused and has no PR-testing-specific dependencies.
- The review implementation, checkout, and diff handling are owned by
  plaibook and run under AAP governance.
- Public PRs do not require an additional GitHub MCP integration or copied
  local token.
- OpenShift access is least-privilege and read-only by default.
- Webhook and manual execution support the same workflow definition.

### Trade-offs

- The addon requires AO, Ollama, Helm, AAP, and a reachable local OpenShift
  route.
- A GitHub-hosted webhook needs a tunnel or relay to reach a local deployment.
- The dev workflow uses the ephemeral AAP EE instead of a per-review sandbox;
  this is suitable for local testing but not for a shared or production review
  service.
- The addon warms the configured Ollama model before execution. AO controls
  the Task Agent timeout at the platform level, so a larger or faster local
  model may still be required for reliable tool calling.
- The dev profile skips plaibook exploration because the small local model can
  emit malformed search tool calls; plaibook correctly fails closed when that
  happens. The deterministic checklist, review lenses, and live route smoke
  checks remain in the workflow.
- The bridge smoke test is intentionally route-level: it proves that the live
  AAP and AO entry points respond from the review EE, while deeper cluster
  inspection remains an explicit OpenShift MCP operation.
- The OpenShift MCP server is a preview technology and adds another image and
  namespace to the local cluster.

## Alternatives considered

### Run plaibook sandboxless in the dev EE

Accepted for this addon’s local development profile. AAP gives each run an
ephemeral execution environment, so the workflow can be tested without adding
the Agent Sandbox/OpenShell stack. OpenShell is intentionally outside this
addon rather than an optional branch. This mode is not a substitute for
OpenShell in a shared or production review service because the EE boundary is
not a per-review sandbox.

### Add PR testing to `ao`

Rejected. It couples optional testing behavior to the AO installation path and
makes the core addon responsible for PR-specific concerns.

### Keep using kubectl from the workflow

Rejected. The workflow should interact with the deployment through an
OpenShift MCP integration so tool use is visible to AO, constrained by RBAC,
and available to the agent without embedding shell access.

### Reuse the APME/portal Kubernetes secret directly

Rejected. Public PRs do not need the local GitHub token, and private-repository
credential wiring should be explicit rather than copied implicitly by this
addon.

## References

- [OpenShift MCP server documentation](https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html/ai_applications/mcp-server)
- [ansible-plaibook](https://github.com/aknochow/ansible-plaibook)
