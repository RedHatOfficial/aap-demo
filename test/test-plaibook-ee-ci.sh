#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
EXPECTED_IMAGE='ghcr.io/aknochow/plaibook-ee'
WORKFLOW="$ROOT_DIR/.github/workflows/plaibook-ee.yaml"

grep -Fq "$EXPECTED_IMAGE" "$ROOT_DIR/addons/ao-pr-testing/deploy.sh"
grep -Fq "$EXPECTED_IMAGE" "$ROOT_DIR/addons/ao-pr-testing/README.md"
grep -Fq "$EXPECTED_IMAGE" "$ROOT_DIR/docs/adr/024-ao-pr-testing-addon.md"

# The image and the source come from one plaibook release, never :latest or main.
grep -Fq 'ghcr.io/aknochow/plaibook-ee:${PLAIBOOK_RELEASE}' "$ROOT_DIR/addons/ao-pr-testing/deploy.sh"
grep -Fq 'AO_PR_TESTING_PLAIBOOK_SOURCE_BRANCH "v${PLAIBOOK_RELEASE}"' "$ROOT_DIR/addons/ao-pr-testing/deploy.sh"
if grep -Fq 'plaibook-ee:latest' "$ROOT_DIR/addons/ao-pr-testing/deploy.sh"; then
  echo 'ao-pr-testing should pin a plaibook release, not :latest' >&2
  exit 1
fi

if [ -e "$WORKFLOW" ]; then
  echo 'local plaibook EE publishing workflow should not be needed' >&2
  exit 1
fi

if grep -R -E 'quay.io/(aapdemo|aknochow|cferman)/plaibook-ee' \
  "$ROOT_DIR/addons/ao-pr-testing" "$ROOT_DIR/docs/adr/024-ao-pr-testing-addon.md"; then
  echo 'stale plaibook EE image reference found' >&2
  exit 1
fi

echo 'plaibook EE CI configuration is valid'
