#!/usr/bin/env python3
"""Refuse to publish over an existing immutable image.

Usage: require-unpublished.py <qualified-image:tag> [skopeo inspect options...]

Only an explicit registry MANIFEST_UNKNOWN/NAME_UNKNOWN permits publication.
Authentication, transport and unrecognized errors fail closed.
"""
from __future__ import annotations

import re
import subprocess
import sys

# grep -Eiq '(^|[^a-z_])(manifest unknown|name unknown)(:|[[:space:]]|$)'
UNKNOWN_RE = re.compile(r"(^|[^a-z_])(manifest unknown|name unknown)(:|\s|$)", re.IGNORECASE)


def main(argv: list[str]) -> int:
    if len(argv) < 1 or not argv[0]:
        print("Image reference required", file=sys.stderr)
        return 1
    image = argv[0]
    options = argv[1:]
    proc = subprocess.run(
        ["skopeo", "inspect", "--raw", *options, f"docker://{image}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    if proc.returncode == 0:
        print(
            f"Immutable image already exists: {image}; refusing to overwrite. "
            "Reuse its digest or publish new plugin inputs.",
            file=sys.stderr,
        )
        return 1
    error_text = proc.stderr.decode("utf-8", "replace")
    if not UNKNOWN_RE.search(error_text):
        # Do not echo an arbitrary registry error: it may contain credential material.
        print(
            f"Cannot confirm immutable image is absent: {image}; "
            "check registry connectivity and pull permission before retrying.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
