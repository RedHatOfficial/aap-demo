#!/usr/bin/env python3
"""Regression tests for apme_helm_bootstrap platform-aware Helm download.

Ported from the bash static checks; same assertions, no shell required.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROLE_DIR = ROOT / "addons" / "apme-eap" / "playbooks" / "roles" / "apme_helm_bootstrap"
DEFAULTS = ROLE_DIR / "defaults" / "main.yml"
TASKS = ROLE_DIR / "tasks" / "main.yml"

CHECKS = [
    (DEFAULTS, "{{ apme_helm_platform }}", True, "defaults use apme_helm_platform in archive path"),
    (DEFAULTS, "linux-amd64.tar.gz", False, "defaults do not hardcode linux-amd64 archive name"),
    (TASKS, "darwin-arm64", True, "tasks map Darwin arm64 to darwin-arm64"),
    (TASKS, "linux-arm64", True, "tasks map Linux arm64 to linux-arm64"),
    (TASKS, "apme_helm_precheck", True, "tasks verify existing helm before download"),
    (
        TASKS,
        "Remove stale Helm install directory",
        True,
        "tasks remove wrong-arch helm install dir",
    ),
]

failed = False
for path, needle, expected, description in CHECKS:
    text = path.read_text(encoding="utf-8")
    if (needle in text) != expected:
        verb = "missing" if expected else "found forbidden"
        print(f"\u2717 {description}: {verb} {needle} in {path}", file=sys.stderr)
        failed = True
    else:
        print(f"\u2713 {description}")

sys.exit(1 if failed else 0)
