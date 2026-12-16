#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
BRIDGE="$ROOT_DIR/addons/ao-pr-testing/playbooks/plaibook-review-bridge.yml"

# A review without target results still publishes a structured blocked payload.
# For completed reviews, the verdict describes actionable findings in this PR.
grep -Fq 'review_effective_verdict:' "$BRIDGE"
grep -Fq '## Plaibook review: {{ publication_payload.verdict' "$ROOT_DIR/addons/ao-pr-testing/playbooks/publish-plaibook-result.yml"
grep -Fq "'status': plaibook_result.status | default('failed')" "$BRIDGE"
grep -Fq "'verdict': review_effective_verdict | default('BLOCKED')" "$BRIDGE"
grep -Fq "'target_verdict': plaibook_primary_target.verdict" "$BRIDGE"

echo 'plaibook publication verdict is scoped to current PR findings'
