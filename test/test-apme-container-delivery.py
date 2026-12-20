#!/usr/bin/env python3
"""Verify that APME plugin delivery is container-based and sourced externally.

Ported from the bash contract test; same checks, no shell required.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons" / "apme-eap"
PLAYBOOK = ADDON / "playbooks" / "deploy_apme_portal.yml"
IMAGE_BUILD = ADDON / "playbooks" / "roles" / "apme_image_build" / "tasks" / "main.yml"
ARTIFACT_RESOLVER = (
    ADDON / "playbooks" / "roles" / "apme_image_build" / "tasks" / "resolve_external_artifact.yml"
)
DEFAULTS = ADDON / "defaults.yml"


def fail(message: str) -> None:
    print(f"FAIL: {message}", file=sys.stderr)
    sys.exit(1)


def contains(path: Path, needle: str) -> bool:
    return needle in path.read_text(encoding="utf-8")


packs = ADDON / "plugin_packs"
if packs.is_dir() and any(
    item.name.endswith(".tar.gz") for item in packs.rglob("*") if item.is_file()
):
    fail("plugin tarballs must not be checked into aap-demo")

if contains(PLAYBOOK, "apme_oci_push"):
    fail("deploy playbook must not push a plugin archive to the cluster")

if (ADDON / "scripts" / "push_oci_archive.py").exists():
    fail("runtime OCI archive publisher must be removed")

if not contains(DEFAULTS, "ansible/ansible-rhdh-plugins"):
    fail("external plugin source repository must be configurable")
if not contains(IMAGE_BUILD, "resolve_external_artifact.yml"):
    fail("local image builds must resolve the external artifact")
if not contains(ARTIFACT_RESOLVER, "fetch-plugin-artifact.py"):
    fail("local image builds must resolve the external artifact")
if not contains(ARTIFACT_RESOLVER, "APME_ARTIFACT_NAME"):
    fail("local image builds must support an exact upstream artifact name")
if not contains(IMAGE_BUILD, "Containerfile.ci"):
    fail("local image builds must bake the normalized artifact into a container")

print("OK: APME container delivery contract")
