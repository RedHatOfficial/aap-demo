#!/usr/bin/env bash
# Trigger the AO PR validation workflow from a local shell or an LLM session.

set -euo pipefail

if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
  echo "Usage: $0 <owner/repository> <pull-request-number> [head-sha]" >&2
  exit 2
fi

REPO=$1
PR_NUMBER=$2
if [[ ! "$REPO" =~ ^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$ || ! "$PR_NUMBER" =~ ^[1-9][0-9]*$ ]]; then
  echo "Expected owner/repository and a positive pull request number" >&2
  exit 2
fi
HEAD_SHA=${3:-}
if [ -z "$HEAD_SHA" ]; then
  HEAD_SHA=$(git ls-remote --exit-code "https://github.com/$REPO.git" "refs/pull/$PR_NUMBER/head" | cut -f1)
fi
if [[ ! "$HEAD_SHA" =~ ^[[:xdigit:]]{40}$ ]]; then
  echo "Expected the full pull request head SHA" >&2
  exit 2
fi
STATE_DIR=$(printenv AO_PR_TESTING_STATE_DIR 2>/dev/null || true)
[ -n "$STATE_DIR" ] || STATE_DIR="$HOME/.aap-demo/ao-pr-testing"
WEBHOOK_PATH=$(jq -er '.webhook_path | select(type == "string" and test("^[A-Za-z0-9_-]+$"))' "$STATE_DIR/state.json")
[[ "$WEBHOOK_PATH" =~ ^[A-Za-z0-9_-]+$ ]] && [ -s "$STATE_DIR/webhook-account-id" ] || {
  echo "Re-enable ao-pr-testing to configure the dedicated webhook account" >&2
  exit 1
}
CLIENT_ID_FILE=$STATE_DIR/webhook-client-id
CLIENT_SECRET_FILE=$STATE_DIR/webhook-client-secret

[ -s "$CLIENT_ID_FILE" ] && [ -s "$CLIENT_SECRET_FILE" ] \
  || {
    echo "Enable the addon first: aap-demo enable ao-pr-testing" >&2
    exit 1
  }

AO_ROUTE=$(jq -er '.webhook_host' "$STATE_DIR/state.json")
[[ "$AO_ROUTE" =~ ^[A-Za-z0-9.-]+$ ]] || exit 1
CURL=(curl -fsS)
if [ -s "$STATE_DIR/webhook-ca.crt" ]; then
  CURL+=(--cacert "$STATE_DIR/webhook-ca.crt")
fi

TOKEN_RESPONSE=$("${CURL[@]}" -X POST "https://$AO_ROUTE/api/v1/auth/token" \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-urlencode grant_type=client_credentials \
  --data-urlencode "client_id@$CLIENT_ID_FILE" \
  --data-urlencode "client_secret@$CLIENT_SECRET_FILE") || {
  echo "Re-enable ao-pr-testing to refresh the webhook credential" >&2
  exit 1
}
ACCESS_TOKEN=$(printf '%s' "$TOKEN_RESPONSE" | jq -er '.access_token | select(length > 0)')
payload=$(jq -n \
  --arg repository "$REPO" \
  --arg number "$PR_NUMBER" \
  --arg sha "$HEAD_SHA" \
  '{repository:$repository,pull_request_number:($number|tonumber),head_sha:$sha}')

printf 'Authorization: Bearer %s\n' "$ACCESS_TOKEN" | "${CURL[@]}" -X POST "https://$AO_ROUTE/api/v1/webhooks/$WEBHOOK_PATH" \
  -H @- \
  -H 'Content-Type: application/json' \
  -d "$payload"
printf '\n'
