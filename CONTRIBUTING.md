# Contributing to aap-demo

Thanks for helping. This page is how to set up the project, check your change,
commit it, and open a pull request.

The current command is developed on `main`. The published package on that
branch is version `2.0.0rc5`. Open pull requests against `main`.

## Set up

You need Python 3.9 or newer, and git.

```bash
git clone https://github.com/RedHatOfficial/aap-demo.git
cd aap-demo
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

On Windows, activate the virtual environment with `.venv\Scripts\activate`.

That install uses the code in your checkout, and it includes pytest and Ruff.
After it finishes, `aap-demo version` should print `2.0.0rc5`.

Optional: install the git hooks so formatting and commit-message checks run
when you commit.

```bash
./scripts/setup-linting.sh
```

The script creates `.venv-lint`, installs the hook tools, and turns on the
pre-commit and commit-msg hooks. Markdown checks want Node.js 20 or newer.
ShellCheck and shfmt run when you change shell scripts. The longer list of
tools is in [Linting](docs/LINTING.md).

## Test

For a Python change, run the same checks the pull request workflow runs:

```bash
python -m pytest tests/unit -q
python -m ruff check src tests
python -m ruff format --check src tests
python -m aap_demo --help
```

The usual pytest run is the unit tests. Tests marked `integration` need a real
cluster, and the pull request workflow leaves them out.

On Windows, a few unit tests create symlinks. When the account cannot create
symlinks those tests skip with a clear reason; run from an elevated shell or
enable Developer Mode to execute them as well.

On macOS, run the opt-in native credential-store test from a Python 3.13-or-earlier
virtual environment. The current keyring backend can return Security error `-50`
under Python 3.15; this does not change the package's general Python 3.9+ floor.

For a documentation change, lint the Markdown files you edited:

```bash
markdownlint README.md CONTRIBUTING.md --config .markdownlint.json
```

Install the linter with `npm install -g markdownlint-cli` when you do not have
it yet. `make lint-markdown` checks every tracked Markdown file.

Keep secrets out of the commit. `detect-secrets` compares the tree with
`.secrets.baseline`.

## Workflow changes

Set `persist-credentials: false` on every `actions/checkout` step in
`.github/workflows/`. Changes to either `.yaml` or `.yml` workflows trigger
the Python unit tests. If a checkout omits the setting or enables persistence,
`tests/unit/test_workflow_checkouts.py` reports the file, job and step.

Do not filter `pull_request` triggers by base branch. Stacked pull requests
against a feature or integration branch run the same checks as pull requests
against `main`. If a trigger narrows itself with `branches`,
`tests/unit/test_workflow_triggers.py` reports the file and the filter.

## Commit

Use [Conventional Commits](https://www.conventionalcommits.org/). The subject
line is at most 72 characters and has no period at the end.

```text
<type>: <description>

<optional body>

Signed-off-by: Your Name <you@example.com>
```

Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`,
`ci`, `chore`, `revert`. A scope is optional, and lowercase:
`fix(deploy): honor the saved channel`.

`git commit -s` adds the `Signed-off-by` line. That line says the change is
your work and you can submit it under the project license (Apache-2.0).

Commit messages are checked with commitlint (`.commitlintrc.json`) and
Commitizen. Keep each body line within 100 characters.

## Open a pull request

Push your branch and open the pull request against `main`.

The title uses the same conventional format as the commit subject. Fill in the
pull request template. The test plan should list the commands you ran and what
you saw. A docs-only change can list markdownlint. Save a full cluster
lifecycle test for a machine you can throw away.

The PR Hygiene check looks for a linked issue (`Fixes #N`), a filled-in test
plan, and commits that are signed off and carry a verified signature. For
maintainers it is a failing check. For everyone else it only leaves warnings,
and a maintainer helps with anything missing before merging. Draft pull
requests are not checked until they are marked ready for review. A change with
no issue can get the `no-issue` label from a maintainer.

The hooks refuse a commit made directly on `main` or `master`. Use a branch.

## Release

A release is one pull request that changes `__version__` in
`src/aap_demo/__init__.py`. Only 2.0.0 pre-releases are allowed: `2.0.0.devN`,
`2.0.0aN`, `2.0.0bN`, or `2.0.0rcN`. When it merges, the Publish to PyPI
workflow (`.github/workflows/pypi-publish.yaml`) does the rest:

1. It checks the version and skips the upload if PyPI already has it.
2. It builds the wheel and sdist and uploads them to PyPI.
3. It tags the commit that set the version as `v<version>` and creates a GitHub
   prerelease with the files PyPI serves, checked against PyPI's sha256.

PyPI keeps each version forever, so a merged version bump cannot be taken back.
If a version is on PyPI but has no GitHub release, run the workflow by hand on
`main` (Actions, Publish to PyPI, Run workflow). It skips the upload and only
creates the release. A version that already has a release is left alone.

Questions are welcome as a GitHub issue.
