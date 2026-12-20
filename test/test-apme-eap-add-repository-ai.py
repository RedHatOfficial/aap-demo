#!/usr/bin/env python3
"""Static checks for Add repository + AI defaults in the apme-eap addon.

Ported from the bash static-check harness. The v1 deploy.sh function greps
were dropped with the launcher itself: that behavior is v1-only, and the V2
Python addon lifecycle is covered by tests/unit/test_apme_eap_addon.py.
GitHub catalog org wizard behavior (one prompt, PAT/App, creds YAML): manual
TC-013 in addons/apme-eap/TEST_PLAN.md.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons" / "apme-eap"
PORTAL_OVERLAY = (
    ADDON
    / "playbooks"
    / "roles"
    / "apme_helm_values"
    / "files"
    / "portal-apme-overlay.yaml.template"
)
PORTAL_CHART_TASK = (
    ADDON / "playbooks" / "roles" / "apme_helm_values" / "tasks" / "fetch_portal_chart_values.yml"
)
PORTAL_INJECT = ADDON / "playbooks" / "roles" / "apme_helm_values" / "tasks" / "inject_dynamic_plugins.yml"
PORTAL_VALUES_TEMPLATE = (
    ADDON / "playbooks" / "roles" / "apme_helm_values" / "files" / "portal-apme-values.yaml.template"
)
PORTAL_INSTALL_TASKS = ADDON / "playbooks" / "roles" / "portal_helm_install" / "tasks" / "main.yml"
HELM_VALUES_TASKS = ADDON / "playbooks" / "roles" / "apme_helm_values" / "tasks" / "main.yml"
SCAFFOLD_TMPL = (
    ADDON
    / "playbooks"
    / "roles"
    / "openshift_apme_setup"
    / "files"
    / "apme-register-git-repository"
    / "template.yaml"
)
APME_VALUES = ADDON / "playbooks" / "roles" / "apme_gateway_helm" / "files" / "apme-values.yaml"
APME_GATEWAY_TASKS = ADDON / "playbooks" / "roles" / "apme_gateway_helm" / "tasks" / "main.yml"
ABBENAY_CONFIG_J2 = (
    ADDON / "playbooks" / "roles" / "apme_gateway_helm" / "templates" / "abbenay-config.yaml.j2"
)
DEFAULTS = ADDON / "defaults.yml"
PORTAL_DEPLOY = ROOT / "addons" / "portal" / "deploy.sh"
GALAXY_SEED = (
    ADDON / "playbooks" / "roles" / "apme_pah_integration" / "tasks" / "seed_apme_galaxy_servers.yml"
)
PAH_DEFAULTS = ADDON / "playbooks" / "roles" / "apme_pah_integration" / "defaults" / "main.yml"


def fail(message: str) -> None:
    print(f"FAIL: {message}", file=sys.stderr)
    sys.exit(1)


def read(path: Path) -> str:
    if not path.is_file():
        fail(f"missing file: {path}")
    return path.read_text(encoding="utf-8")


def must_grep(path: Path, needle: str, message: str) -> None:
    if needle not in read(path):
        fail(f"{message} (missing {needle!r} in {path})")


def must_not_grep(path: Path, needle: str, message: str) -> None:
    if needle in read(path):
        fail(message)


def must_not_regex(path: Path, pattern: str, message: str) -> None:
    if re.search(pattern, read(path)):
        fail(message)


must_grep(PORTAL_CHART_TASK, "show", "chart task must show values")
must_grep(PORTAL_CHART_TASK, "values", "chart task must handle values")
must_grep(PORTAL_INJECT, "ansible-plugin-backstage-apme", "dynamic plugin injection missing APME plugin")
must_grep(PORTAL_INSTALL_TASKS, "values_files:", "portal install must use values_files")
must_grep(PORTAL_INSTALL_TASKS, "apme_portal_chart_values_path", "portal install must take chart values path")
if PORTAL_VALUES_TEMPLATE.exists():
    fail("vendored portal-apme-values.yaml.template should be removed")

overlay = read(PORTAL_OVERLAY)
for needle in (
    "addRepositoryButton:",
    "enabled: true",
    "enableAi: true",
    "feedbackFormUrl: https://red.ht/amce-preview-feedback",
    "<github-catalog-org>",
    "github-catalog-scm",
    "<rhdh-hub-tag>",
):
    if needle not in overlay:
        fail(f"portal overlay missing {needle!r}")
if "forms.gle/VUvfyTjnVax83GPt6" in overlay:
    fail("portal overlay still references default Google feedback form")
if overlay.count("GitHubRepoUrlFieldExtension") < 1:
    fail("portal overlay missing GitHubRepoUrlFieldExtension")
if "name: acme-scm" in overlay:
    fail("portal overlay still hardcodes acme-scm org")

must_grep(DEFAULTS, "apme_github_catalog_org", "defaults must carry apme_github_catalog_org")
must_grep(DEFAULTS, "Automation-Portal-ACME", "defaults must carry the preview catalog org")
must_grep(DEFAULTS, 'rhdh_image_tag: "1.10"', "defaults must pin the 1.10 hub tag")
must_not_grep(HELM_VALUES_TASKS, 'rhdh_image_tag: "1.9"', "main.yml still hardcodes rhdh_image_tag 1.9")
must_not_regex(HELM_VALUES_TASKS, r"1\\.9", "main.yml still references hub tag regexp 1.9")
must_grep(PORTAL_DEPLOY, "apme-eap/defaults.yml", "portal addon must reference the APME defaults")

must_grep(SCAFFOLD_TMPL, "ui:field: GitHubRepoUrlField", "scaffold template must use the URL field")
must_grep(SCAFFOLD_TMPL, "ansible:register:git-repository", "scaffold template must register git-repository")
must_not_grep(SCAFFOLD_TMPL, "RepoUrlPicker", "scaffold template still uses RepoUrlPicker")

values_text = read(APME_VALUES)
must_grep(APME_VALUES, "abbenay:", "gateway values must configure abbenay")
must_grep(APME_VALUES, "bootstrap-placeholder:", "gateway values must carry the bootstrap placeholder")
persistence_seen = False
persistence_then_abbenay = False
for line in values_text.splitlines():
    if line.startswith("persistence:"):
        persistence_seen = True
    if persistence_seen and "abbenay:" in line:
        persistence_then_abbenay = True
        break
if not persistence_then_abbenay:
    fail("abbenay persistence must follow the persistence block in apme-values.yaml")

must_grep(ABBENAY_CONFIG_J2, "chat: true", "abbenay config must enable chat")
must_grep(APME_GATEWAY_TASKS, "abbenay-config.yaml.j2", "gateway tasks must render the abbenay config")
must_grep(APME_GATEWAY_TASKS, "Apply bundled Abbenay config", "gateway tasks must apply the abbenay config")

seed = read(GALAXY_SEED)
must_grep(GALAXY_SEED, "apme_pah_gateway_exec_target:", "galaxy seed must take the exec target")
must_grep(GALAXY_SEED, "apme_engine_deploy", "galaxy seed must deploy the engine")
must_not_regex(GALAXY_SEED, r"apme-engine-[0-9a-f]{5,}", "galaxy seed still references ephemeral pod name")
must_grep(PAH_DEFAULTS, "apme_helm_release_name | default('apme')", "PAH defaults must default the release name")

print("OK: apme-eap Add repository + AI static checks passed")
