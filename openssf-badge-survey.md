# OpenSSF Best Practices Badge — survey answers for aap-demo

Prepared 2026-12-21 from evidence in `RedHatOfficial/aap-demo` (branch `main`)
plus live checks of GitHub, PyPI, and bestpractices.dev.

**Status:** aap-demo is **not yet registered** on bestpractices.dev (both
`/en/projects/aap-demo` and `/en/projects/RedHatOfficial/aap-demo` return 404).
Registration requires a GitHub login, so this sheet is ready to paste into the
form once you register the project.

Badge rules reminder: to pass a level you must meet **all MUST** criteria for that
level; SHOULD/SUGGESTED criteria are optional and do not block the badge.

---

## 1. Project registration details

| Form field | Value |
| --- | --- |
| Project name | aap-demo |
| Project URL | https://github.com/RedHatOfficial/aap-demo |
| Repository URL | https://github.com/RedHatOfficial/aap-demo |
| License | Apache-2.0 |
| Tags/keywords | ansible, aap, openshift, crc, microshift, demo, deployment |
| Application notes | Local development/demo tool that deploys Ansible Automation Platform to OpenShift Local (MicroShift). Not for production use. |

---

## 2. Passing level — answers (67 criteria)

Justification text below is written to paste directly into the form's
"justification" field. Evidence URLs point at `main`.

### Basics

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| description_good | **Met** | README opens with a one-sentence plain-language description: "Ansible Automation Platform, on your own computer, for demos and trying things out." https://github.com/RedHatOfficial/aap-demo#readme |
| interact | **Met** | README links to install guide, first-deploy guide, PyPI page, and issue tracker; CONTRIBUTING.md explains feedback and contribution. https://github.com/RedHatOfficial/aap-demo/blob/main/CONTRIBUTING.md |
| contribution | **Met** | CONTRIBUTING.md documents the full process: fork/branch, conventional commits, sign-off, PR against `main`, PR template with test plan. https://github.com/RedHatOfficial/aap-demo/blob/main/CONTRIBUTING.md#open-a-pull-request |
| contribution_requirements | **Met** (SHOULD) | CONTRIBUTING.md + docs/LINTING.md define required checks: pytest, ruff check/format, mypy, markdownlint, yamllint, shellcheck, ansible-lint, detect-secrets, commitlint. |
| floss_license | **Met** | Apache-2.0. https://github.com/RedHatOfficial/aap-demo/blob/main/LICENSE |
| floss_license_osi | **Met** (SUGGESTED) | Apache-2.0 is OSI-approved. |
| license_location | **Met** | Top-level `LICENSE` file (Apache-2.0 full text). https://github.com/RedHatOfficial/aap-demo/blob/main/LICENSE |
| documentation_basics | **Met** | README quick start + docs/guides/ (install, first-deploy, daily-use, subscription) cover install, configure, use. https://github.com/RedHatOfficial/aap-demo/tree/main/docs/guides |
| documentation_interface | **Met** | docs/reference/commands.md documents every command; `aap-demo --help` and per-command `--help` are generated from the same parser. https://github.com/RedHatOfficial/aap-demo/blob/main/docs/reference/commands.md |
| sites_https | **Met** | github.com and pypi.org URLs are all https:// and serve HSTS (verified 2026-12-21). |
| discussion | **Met** | GitHub issues + pull requests: searchable, each addressed by URL, open to new participants. https://github.com/RedHatOfficial/aap-demo/issues |
| english | **Met** (SHOULD) | All documentation, issues, and UI strings are English. |
| maintained | **Met** | Active: 100+ commits in the last 12 months, 5 releases (2.0.0rc1–rc5, Nov–Dec 2026), 85% of issues created in the last 12 months are closed. |
| repo_public | **Met** | Publicly readable git repository. https://github.com/RedHatOfficial/aap-demo |
| repo_track | **Met** | git tracks change, author, and date for every commit. |
| repo_interim | **Met** | Frequent interim commits on `main` between releases; pre-releases (dev/rc) published to PyPI. |
| repo_distributed | **Met** (SUGGESTED) | git. |

### Versioning and releases

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| version_unique | **Met** | Every release has a unique identifier: `2.0.0rc1`…`2.0.0rc5` on PyPI and matching `v*` git tags. https://pypi.org/project/aap-demo/ |
| version_semver | **Met** (SUGGESTED) | SemVer-style `2.0.0rcN`; commitizen configured with `version_scheme = "semver"`. |
| version_tags | **Met** (SUGGESTED) | Each release tagged `v2.0.0rc1`…`v2.0.0rc5`. |
| release_notes | **Met** | Each GitHub release has a human-readable "What's Changed" summary with PR links and a full-changelog compare link; CHANGELOG.md tracks unreleased changes. https://github.com/RedHatOfficial/aap-demo/releases |
| release_notes_vulns | **N/A** | No CVE-assigned (or similar) run-time vulnerabilities have ever been fixed in a release; the project has no known CVE history. Criterion allows N/A in this case. |

### Bug reporting and responses

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| report_process | **Met** | Bug reports via GitHub issues; SECURITY.md defines the security-report path. https://github.com/RedHatOfficial/aap-demo/blob/main/SECURITY.md |
| report_tracker | **Met** (SHOULD) | GitHub issues track individual issues. |
| report_responses | **Met** | Of 233 issues created in the last 12 months, 199 (85%) are closed; most are resolved via a linked PR (PR Hygiene check requires `Fixes #N`). |
| enhancement_responses | **Met** (SHOULD) | Enhancement requests are triaged and implemented (e.g., #601–#606 → PRs #604–#606) or closed with explanation. |
| report_archive | **Met** | All issues and responses are publicly archived and searchable on GitHub. |

### Vulnerability reporting

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| vulnerability_report_process | **Met** | SECURITY.md publishes the process: email secalert@redhat.com, do not open public issues, 7-day response commitment, coordinated disclosure. https://github.com/RedHatOfficial/aap-demo/blob/main/SECURITY.md |
| vulnerability_report_private | **Met** | SECURITY.md directs reports to a private security email (secalert@redhat.com) and explicitly says not to use public issues. |
| vulnerability_report_response | **Met** *(or N/A — see note)* | SECURITY.md commits to an initial response within 7 days (criterion allows ≤ 14 days). If no vulnerability reports were received in the last 6 months, you may instead select N/A with justification "No vulnerability reports received in the last 6 months." **Confirm with Chad which applies.** |

### Build

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| build | **Met** | Working build system: hatchling (pyproject.toml) builds wheel+sdist automatically; `pip install -e ".[dev]"` builds from source; Makefile/lint.mk wrap checks. https://github.com/RedHatOfficial/aap-demo/blob/main/pyproject.toml |
| build_common_tools | **Met** (SUGGESTED) | Common tools: pip/hatchling, make, pytest, ruff. |
| build_floss_tools | **Met** | All build tooling is FLOSS (Python, hatchling, pip, make, coreutils). |

### Test

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| test | **Met** | Automated FLOSS test suites: `tests/unit` (pytest, ~2,470 tests) and `test/*.sh` (shell/integration); invocation documented in CONTRIBUTING.md ("Test" section) and run by CI. |
| test_invocation | **Met** (SHOULD) | Standard invocation: `python -m pytest tests/unit -q`; `make` targets for lint/CI. |
| test_most | **Met** (SUGGESTED) | Measured 2026-12-21: 84% statement coverage of `src/aap_demo` (18,550 statements, 2,952 missed) via pytest-cov; unit + system + shell suites. |
| test_continuous_integration | **Met** (SUGGESTED) | GitHub Actions runs unit tests, shell tests, lint, and mypy on every PR and push (test.yaml, python-tests.yaml, lint.yaml, pr-checks.yaml). |
| test_policy | **Met** | PR template requires a Test Plan; PR Hygiene workflow fails maintainer PRs without one; CONTRIBUTING.md tells contributors to run the same checks CI runs. Tests accompany new functionality (e.g., test_workflow_checkouts.py added with the CI enforcement in #529). |
| tests_are_added | **Met** | Recent major changes shipped with tests: add-on progress (#606), command plugins (#453), cancel (#511→#533), doctor (#513→#524), workflow checkout enforcement (#529). |
| tests_documented_added | **Met** (SUGGESTED) | Policy documented in CONTRIBUTING.md and enforced by the PR template / PR Hygiene check. |

### Warnings and quality tools

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| warnings | **Met** | Linters applied to all proposed code: ruff (E,F,I,UP,B), mypy, ansible-lint, yamllint, markdownlint, ShellCheck, shfmt, detect-secrets, commitlint (.pre-commit-config.yaml + lint.mk). |
| warnings_fixed | **Met** | CI lint jobs are required checks; violations block merge. Pre-commit hooks fix/flag locally. |
| warnings_strict | **Met** (SUGGESTED, partial) | ruff selects E,F,I,UP,B with line-length 100; mypy with warn_unused_ignores. Could be stricter (e.g., ruff `S` security rules) — optional. |

### Secure knowledge (needs lead developers' attestation)

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| know_secure_design | **Met — DRAFT, needs attestation** | Draft: "Lead developers (Chad Ferman, @chadmf, and Adam Knochowski, @aknochow) design secure software: least-privilege CI (read-only top-level `permissions:` in every workflow), `persist-credentials: false` enforced by test, SHA-pinned actions, secret scanning with detect-secrets baseline, threat-aware add-on wiring (SSRF allow-lists, hostAliases, route CA trust documented in ADR-017/023)." **@chadmf and @aknochow must confirm this is accurate and acceptable to state.** |
| know_common_errors | **Met — DRAFT, needs attestation** | Draft: "Lead developers (Chad Ferman, @chadmf, and Adam Knochowski, @aknochow) know common error classes for deployment tooling and mitigate each: command injection (shellcheck, explicit quoting, no eval of user input), secret leakage (detect-secrets + .secrets.baseline, OS keyring instead of files), path traversal (explicit tar extraction filter, #475), SSRF/allow-list bypass (AO SSRF allow-list + hostAliases, ADR-017/023), token persistence (persist-credentials: false enforced in CI, #419/#529)." **@chadmf and @aknochow to confirm.** |

### Cryptography (mostly N/A — the tool does not implement crypto)

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| crypto_published | **N/A** | The project does not implement or choose cryptographic protocols; it relies on platform TLS (HTTPS to PyPI/GitHub/OpenShift APIs) and OS-provided mechanisms. N/A allowed. |
| crypto_call | **N/A** *(or Met)* | No cryptographic functions implemented; credential storage delegates to the OS keyring via `keyring`. |
| crypto_floss | **N/A** | No project-specific crypto functionality. |
| crypto_keylength | **N/A** | The project does not generate or choose keys; TLS key exchange is handled by the platform (OpenShift routes, PyPI/GitHub over HTTPS). |
| crypto_working | **N/A** | No project-implemented crypto algorithms. |
| crypto_weaknesses | **N/A** (SHOULD) | Same as above; all TLS is platform-default and current. |
| crypto_pfs | **N/A** (SHOULD) | Key agreement is delegated to platform TLS stacks. |
| crypto_password_storage | **N/A** | The project does not store passwords for authentication of external users. It retrieves the locally-generated AAP admin password for display and stores user-supplied credentials (pull secret, tokens) in the OS-native credential store via `keyring` (a standard system component), never in project files. |
| crypto_random | **N/A** | The project does not generate cryptographic keys or nonces. |

### Delivery

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| delivery_mitm | **Met** | Distribution is PyPI + GitHub releases, both HTTPS with HSTS (verified 2026-12-21); the release workflow checks GitHub release files against PyPI's sha256. |
| delivery_unsigned | **Met** | All hashes/indices are fetched over https:// from PyPI; no http-only hash retrieval. |

### Vulnerability management

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| vulnerabilities_fixed_60_days | **Met** | No known unpatched medium-or-higher severity vulnerabilities publicly known for >60 days. Dependabot watches actions weekly; detect-secrets and Scorecard run continuously. |
| vulnerabilities_critical_fixed | **Met** (SHOULD) | SECURITY.md + Red Hat secalert process commits to rapid coordinated fixes. |
| no_leaked_credentials | **Met** | detect-secrets with a committed `.secrets.baseline` runs in CI and pre-commit; no valid private credentials in the public repo; CI tokens are not persisted (enforced by tests). |

### Static / dynamic analysis

| ID | Answer | Justification / evidence |
| --- | --- | --- |
| static_analysis | **Met** | Applied to every proposed change before merge/release: ruff, mypy, ansible-lint, yamllint, markdownlint, ShellCheck, shfmt, detect-secrets, commitlint (lint.yaml + python-tests.yaml run on all PRs). |
| static_analysis_common_vulnerabilities | **Met** (SUGGESTED, partial) | ansible-lint (security-related rules for playbooks/tasks), detect-secrets (leaked-credential rules), ruff bugbear (B) for common bug classes. Optional strengthening: enable ruff `S` (bandit-style) rules or add pip-audit — see gaps. |
| static_analysis_fixed | **Met** | Confirmed findings are fixed before merge (CI is a required check); e.g., tar-extraction filter (#475), token persistence (#419). |
| static_analysis_often | **Met** (SUGGESTED) | Runs on every commit/PR, far more than daily. |
| dynamic_analysis | **Not met** (SUGGESTED — does not block) | No dedicated dynamic-analysis tool (fuzzer/scanner) is run against releases. The pytest suites execute the code, but that is not counted as dynamic analysis per the criteria. Optional: add a smoke-fuzz of config parsing or a container scan (trivy/grype) of built images. |
| dynamic_analysis_unsafe | **N/A** (SUGGESTED) | No memory-unsafe language (C/C++) in the project; Python and shell only. |
| dynamic_analysis_enable_assertions | **N/A** (SUGGESTED) | No dynamic-analysis configuration exists (see dynamic_analysis). |
| dynamic_analysis_fixed | **N/A** | No dynamic analysis is run, so no findings to fix. |

### Passing-level summary

- **Met:** 55 | **N/A (allowed):** 11 | **Not met:** 1 (dynamic_analysis — SUGGESTED, non-blocking)
- **Needs your input:** know_secure_design + know_common_errors attestations; vulnerability_report_response (Met vs N/A
  depending on report history).
- **Conclusion: the Passing-level badge is achievable now**, once the two attestations are confirmed.

---

## 3. Silver level — assessment (55 criteria)

Silver requires **all** Silver MUSTs (plus everything at Passing). Current state:

### Met at Silver (evidence as above unless noted)

- achieve_passing — once Passing is awarded.
- contribution_requirements — documented (CONTRIBUTING + LINTING).
- dco (SHOULD) — `Signed-off-by` required on every commit; enforced by PR Hygiene for maintainers.
- roles_responsibilities — docs/reference/maintainers.md lists the five maintainers and what they do (review/merge,
  publish to PyPI); pyproject.toml `maintainers`.
- access_continuity — five maintainers across Red Hat; any one can be replaced without losing the project.
- bus_factor (SHOULD) — 5 maintainers, 10+ recent committers.
- documentation_architecture — 60+ ADRs in docs/adr/ with an architecture overview; docs/concepts/.
- documentation_quick_start — README "Start" section: install → create → deploy → status in four commands.
- documentation_current — docs updated with each release; OKF front matter with `stale_after` dates; docs/log.md tracks
  changes.
- documentation_achievements — README already carries the OpenSSF Scorecard badge; add the Best Practices badge within
  48h of recognition (process exists).
- report_tracker — GitHub issues.
- vulnerability_response_process — SECURITY.md documents intake → 7d response → fix → coordinated disclosure.
- coding_standards — style guides identified per language: ruff config (Python), .yamllint, .markdownlint.json,
  .shellcheckrc, .ansible-lint, .editorconfig, conventional commits.
- coding_standards_enforced — pre-commit + CI enforce all of the above automatically.
- build_standard_variables / build_preserve_debug / build_non_recursive — **N/A**: no native binary build; Python
  wheel/sdist only.
- build_repeatable — **N/A** per criterion text for interpreted delivery? *(Review: a wheel is built; if you claim Met,
  note hatchling builds are deterministic given pinned inputs — `hatchling==1.27.0` is pinned. Safer: answer N/A "no
  compiled build step for end users; source is used directly via pip." Decide before submitting.)*
- installation_common — `pipx install aap-demo` / `pip install`; uninstall via pipx/pip (standard convention).
  install.sh for the legacy command.
- installation_standard_variables — pip/pipx conventions honored (venv, user site); config in XDG paths
  (~/.config/aap-demo).
- installation_development_quick — CONTRIBUTING "Set up": venv + `pip install -e ".[dev]"` gives tests and tooling
  quickly.
- external_dependencies — all dependencies listed machine-readably in pyproject.toml (`dependencies`,
  optional-dependencies) and requirements.yml for collections.
- updateable_reused_components — uses standard components (stdlib argparse, OS keyring via `keyring`, pip); dependencies
  easy to identify/update (Dependabot for actions; see gap below for pip).
- interfaces_current (SHOULD) — ruff `UP` rules flag obsolete syntax; project tracks current AAP 2.7 / OCP 5.
- automated_integration_testing — CI runs the test suite on every check-in to `main` and every PR, with pass/fail
  reports (required checks).
- regression_tests_added50 — bug-fix PRs in the last six months generally add/extend regression tests (e.g., #525 Python
  3.14 survival, #527 tmp dir, #590 completion reader). **Spot-check the last 6 months of `fix:` PRs to confirm ≥50%
  before claiming Met.**
- test_statement_coverage80 — **Met: 84% statement coverage measured 2026-12-21** (pytest-cov, FLOSS tool).
- test_policy_mandated — formal written policy: CONTRIBUTING.md + PR template Test Plan requirement + PR Hygiene
  enforcement.
- tests_documented_added — included in change-proposal instructions (CONTRIBUTING.md, PR template).
- warnings_strict — ruff/mypy strict-ish settings; same caveat as Passing (optional strengthening).
- implement_secure_design — see know_secure_design attestation; concrete measures listed above (least-privilege CI,
  pinned actions, secret scanning, SSRF handling).
- crypto_weaknesses — no project crypto; platform TLS defaults only.
- crypto_credential_agility — credentials (pull secret, tokens, AAP admin password) are stored in the OS credential
  store via `keyring`, separate from project files/config.
- crypto_used_network (SHOULD) — all network communication is HTTPS/TLS or SSH-based tooling (crc/oc/ssh).
- crypto_tls12 (SHOULD) — platform TLS ≥1.2 everywhere (OpenShift routes, PyPI, GitHub).
- crypto_certificate_verification — clients verify TLS certificates by default (Python `ssl`/`requests` defaults,
  `oc`/`kubectl` verification); the local-cluster CA is explicitly installed into the trust store by design for the demo
  cluster (documented, ADR-015) — verification still occurs against that CA.
- crypto_verification_private — no private HTTP headers are sent before certificate verification; all HTTPS clients
  verify first.
- input_validation — configuration and manifests are validated against JSON Schema (`jsonschema` dependency; config
  validation in core); add-on inputs checked before use.
- hardening (SHOULD) — **N/A or partial**: no daemon/network service is shipped; hardening applies to the deployed local
  cluster (SCC guidance in .claude/CLAUDE.md, read-only CI). Decide N/A justification vs. partial Met.
- sites_password_security — **N/A**: project sites (GitHub) do not store project-specific user passwords; authentication
  is GitHub's, with 2FA available.
- maintenance_or_update — upgrade path documented (choose-a-version, older-command, v2-to-main migration guide); older
  1.x command remains supported during transition.
- documentation_security — README states security expectations explicitly ("local tool, do not use for a real production
  system", self-signed certs, stale-route caveats) + SECURITY.md. **Consider a dedicated docs page on security
  expectations to make this unambiguous.**
- governance — **PARTIAL/GAP**: maintainers + ADR process are documented, but there is no formal governance model
  (decision-making, roles, how conflicts are resolved). Recommend a short GOVERNANCE.md.
- code_of_conduct — **GAP: missing.** No CODE_OF_CONDUCT.md exists. Required MUST for Silver. Easy fix: adopt
  Contributor Covenant 2.x or Red Hat's code of conduct.
- documentation_roadmap — **GAP: missing.** No documented roadmap. docs/plans/ has feature plans but no project roadmap
  stating what is/won't be done for the next year. Recommend ROADMAP.md (could point at the 2.0.0 GA plan + Windows
  parity + addon catalog).
- dependency_monitoring — **GAP:** Dependabot is configured for `github-actions` only; Python dependencies are not
  monitored. Required MUST for Silver. Fix: add a `pip` ecosystem to .github/dependabot.yml (or pip-audit in CI).
- static_analysis_common_vulnerabilities — **PARTIAL**: ansible-lint + detect-secrets + ruff-B cover some vulnerability
  classes, but there is no Python-specific vulnerability rule set (bandit/`S` rules) or dependency CVE scanning.
  Strengthen before claiming: enable ruff `S` rules and/or add pip-audit.
- assurance_case — **GAP: missing.** No threat model / assurance case document. Required MUST for Silver. Recommend a
  short SECURITY-ASSURANCE.md: threat model (local dev tool, untrusted inputs = config files, pull secrets, cluster
  state), boundaries, and how each security requirement is met.
- signed_releases — **PARTIAL:** PyPI publishing uses trusted publishing (OIDC) with build attestations (`attestations:
  write` in pypi-publish.yaml), which is cryptographic provenance — but the criterion also requires a **documented
  process for users to obtain/verify** the signatures. Git tags are lightweight and unsigned. Fix: document attestation
  verification (GitHub's `gh attestation verify` / PyPI integrity) in CONTRIBUTING or a RELEASING.md, and/or sign tags
  with GPG (you already have GPG signing set up for commits).
- version_tags_signed (SUGGESTED) — **Not met**: tags are lightweight/unsigned. Optional.
- accessibility_best_practices (SHOULD) — partial: plain Markdown docs, no images-without-alt issues known; CLI is
  text-based. Probably fine to claim Met with a note, or skip (SHOULD).
- internationalization (SHOULD) — **Not met / N-A-ish**: English-only UI. SHOULD, so optional; document as "English-only
  tool for a US-based demo audience" if asked.
- vulnerability_report_credit (MUST) — **N/A if** no vulnerability reports were resolved in the last 12 months (likely —
  confirm). If any were, credit must appear in release notes.
- two_person_review is **Gold**, not Silver.

### Silver gaps to fix (all MUSTs)

1. **CODE_OF_CONDUCT.md** — add one (Contributor Covenant 2.1 is the common default).
2. **ROADMAP.md** — document next-year intent (2.0.0 GA, Windows native, addon catalog, monitoring).
3. **GOVERNANCE.md** (or extend maintainers.md) — decision-making model and key roles.
4. **Dependabot for pip** — add `package-ecosystem: pip` to .github/dependabot.yml (or pip-audit job).
5. **Assurance case / threat model** — short document; can reuse ADR-012 (SCC/pod security), ADR-015 (CA trust),
   ADR-017/023 (SSRF), SECURITY.md.
6. **Signed-release verification docs** — document how users verify PyPI attestations/HASHES; optionally GPG-sign tags.
7. **Static analysis vulnerability rules** — enable ruff `S` rules and/or pip-audit to make
   static_analysis_common_vulnerabilities unambiguous.
8. Decide **build_repeatable**, **hardening**, **vulnerability_report_credit** N/A vs Met wording.

With those ~7 fixes, Silver is realistic. Gold is not (see below).

---

## 4. Gold level — quick assessment (not recommended now)

Gold MUSTs that currently fail or are missing:

- achieve_silver (prerequisite).
- contributors_unassociated — **fails**: all significant contributors are Red Hat employees (associated). Gold requires
  ≥2 unassociated significant contributors.
- copyright_per_file / license_per_file — **fail**: no SPDX/copyright headers in source files (0 of 135 Python files
  carry `SPDX-License-Identifier`). Adding headers repo-wide is a large but mechanical change.
- small_tasks — partially OK (`good first issue` + `help wanted` labels exist).
- two_person_review — likely OK (maintainer review on PRs) but needs the ≥50% evidence.
- build_reproducible — not demonstrated.
- test_statement_coverage90 / test_branch_coverage80 — currently 84% statement; branch coverage not measured; 90%
  statement is a stretch.
- hardened_site — GitHub provides HSTS/X-Frame-Options/CSP (verified), so this may pass via the hosting platform.
- security_review (within 5 years) — **gap**: no documented security review. The Scorecard + ADRs help but are not a
  review artifact.
- dynamic_analysis (MUST at Gold, N/A allowed) — same gap as Passing.

**Recommendation:** target Passing now, Silver next; revisit Gold if the project
grows external (unassociated) contributors and per-file licensing is adopted.

---

## 5. Open questions for you before submitting

1. **know_secure_design / know_common_errors** — confirm (or edit) the drafted
   attestations in §2. These name @chadmf and @aknochow as the lead
   developers; the form requires a real statement from each.
2. **vulnerability_report_response** — have any vulnerability reports been received
   in the last 6 months? If not, answer N/A instead of Met.
3. **vulnerability_report_credit (Silver)** — any vulnerability reports resolved in
   the last 12 months? If none, N/A.
4. **build_repeatable (Silver)** — claim N/A ("no compiled build for end users") or
   Met with the pinned-hatchling determinism argument?
5. **hardening (Silver)** — N/A justification or partial Met?
6. Registration on bestpractices.dev needs your GitHub login; the project slug
   will likely be `aap-demo` or `RedHatOfficial/aap-demo` (both currently 404).

## 6. Note: the newer "OpenSSF Baseline" (OSPS Baseline)

bestpractices.dev now also supports the **OpenSSF Baseline** criteria set (64
controls, baseline.openssf.org, synced into the badge app as of 2026). If the
registration form you see offers "OpenSSF Baseline" instead of the classic
Passing/Silver/Gold metal badges, tell me and I will map these same answers onto
the 64 baseline controls (most map 1:1; the baseline adds MFA/branch-protection
and CI-permission controls that aap-demo already satisfies via GitHub settings
and read-only workflow permissions).
