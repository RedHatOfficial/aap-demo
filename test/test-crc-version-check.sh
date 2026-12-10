#!/usr/bin/env bash
# Integration test: CRC version check prevents deploy with wrong version
# Simulates the real issue: deploying with CRC 4.20 should fail BEFORE catalog pull

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AAP_DEMO_SH="${SCRIPT_DIR}/../aap-demo.sh"

# Test counters
PASSED=0
FAILED=0
SKIPPED=0

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

_pass() {
  echo -e "${GREEN}✓${NC} $1"
  ((PASSED++))
}

_fail() {
  echo -e "${RED}✗${NC} $1"
  ((FAILED++))
}

_skip() {
  echo -e "${YELLOW}⊘${NC} $1"
  ((SKIPPED++))
}

echo "========================================================================="
echo "aap-demo CRC Version Check Integration Test"
echo "========================================================================="
echo ""
echo "This test simulates the real issue: deploying AAP with wrong CRC version"
echo "should fail immediately with a clear error, NOT 10 minutes into catalog pull."
echo ""

# Record the local runtime used for this test. CRC is not installed on every
# CI runner, so absence is informational rather than a test failure.
HOST_OS=$(uname -srm 2>/dev/null || echo "unknown")
echo "Host OS: $HOST_OS"
if command -v crc >/dev/null 2>&1; then
  INSTALLED_CRC_OUTPUT=$(crc version 2>&1 || true)
  echo "Installed CRC:"
  echo "$INSTALLED_CRC_OUTPUT"
else
  echo "Installed CRC: not available (mock CRC is used below)"
fi
echo ""

# Extract the required CRC version from aap-demo.sh
REQUIRED_CRC_VERSION=$(grep '^CRC_VERSION=' "$AAP_DEMO_SH" | head -1 | sed 's/.*:-\([0-9.]*\).*/\1/')
if [ -z "$REQUIRED_CRC_VERSION" ]; then
  echo "ERROR: Could not detect CRC_VERSION from aap-demo.sh"
  exit 1
fi

if [[ ! "$REQUIRED_CRC_VERSION" =~ ^[0-9]+\.[0-9]+$ ]]; then
  _fail "required_crc_version_is_valid"
else
  _pass "required_crc_version_is_valid"
fi
echo "Required CRC version (from aap-demo.sh): $REQUIRED_CRC_VERSION"

# Use a version that's definitely wrong (one minor version back)
if [ "$REQUIRED_CRC_VERSION" = "5.0" ]; then
  WRONG_VERSION="4.22"
else
  WRONG_VERSION=$(echo "$REQUIRED_CRC_VERSION" | awk -F. '{print $1"."($2-2)}')
fi
echo "Testing with wrong version: $WRONG_VERSION"
echo ""

# Create a mock crc command that returns wrong version
MOCK_CRC_DIR=$(mktemp -d)
cat >"$MOCK_CRC_DIR/crc" <<EOF
#!/bin/bash
# Mock crc command for testing
# Handle both -o json and --output json forms
if [ "\$1" = "status" ]; then
  if { [ "\$2" = "-o" ] && [ "\$3" = "json" ]; } || { [ "\$2" = "--output" ] && [ "\$3" = "json" ]; }; then
    cat <<JSON
{
  "openshiftVersion": "${WRONG_VERSION}.0",
  "crcStatus": "Running",
  "success": true
}
JSON
    exit 0
  fi
fi
# Don't fall through to real CRC - mock should be self-contained
echo "ERROR: Unexpected crc command: \$*" >&2
exit 1
EOF
chmod +x "$MOCK_CRC_DIR/crc"

# Also create a mock for kubectl to simulate cluster running
cat >"$MOCK_CRC_DIR/kubectl" <<'EOF'
#!/bin/bash
case "$1" in
  cluster-info)
    echo "Kubernetes control plane is running"
    exit 0
    ;;
  config)
    if [ "$2" = "current-context" ]; then
      echo "crc"
      exit 0
    fi
    ;;
  get)
    # Simulate no AAP instance exists
    exit 1
    ;;
esac
exit 0
EOF
chmod +x "$MOCK_CRC_DIR/kubectl"

# Test 1: Deploy with wrong CRC version should fail EARLY with version check
echo "Test 1: aap-demo deploy with CRC $WRONG_VERSION fails immediately (not after catalog pull)"
echo "  Mocking crc to return version $WRONG_VERSION..."

# Set PATH to use our mock crc
export PATH="$MOCK_CRC_DIR:$PATH"
export QUIET=true
export NAMESPACE=test-version-check

# Run deploy and capture output
deploy_exit_code=0
(cd "$SCRIPT_DIR/.." && ./aap-demo.sh deploy >/tmp/deploy-test.log 2>&1) || deploy_exit_code=$?
deploy_output=$(cat /tmp/deploy-test.log 2>/dev/null || echo "")

# Check that deploy failed (non-zero exit)
if [ "$deploy_exit_code" -ne 0 ]; then
  _pass "deploy_exits_with_error"
else
  _fail "deploy_exits_with_error - should have failed but got exit code 0"
  echo "  Output: $deploy_output"
fi

# Check that it failed with version error (not catalog pull timeout)
if echo "$deploy_output" | grep -q "ERROR: CRC version"; then
  _pass "shows_version_error"
else
  _fail "shows_version_error - missing version error message"
  echo "  Output: $deploy_output"
fi

# Check that error message shows correct versions
if echo "$deploy_output" | grep -q "Required: $REQUIRED_CRC_VERSION" && echo "$deploy_output" | grep -q "Installed: $WRONG_VERSION"; then
  _pass "error_shows_required_and_installed_versions"
else
  _fail "error_shows_required_and_installed_versions"
  echo "  Expected Required: $REQUIRED_CRC_VERSION, Installed: $WRONG_VERSION"
  echo "  Output: $deploy_output"
fi

# Check that it failed BEFORE trying to create CatalogSource
if echo "$deploy_output" | grep -q "Creating CatalogSource"; then
  _fail "fails_before_catalog_creation - should not reach catalog creation step"
  echo "  The whole point is to fail EARLY, not after 10 minutes of catalog pull!"
else
  _pass "fails_before_catalog_creation"
fi

# Check that error includes helpful fix instructions
if echo "$deploy_output" | grep -q "aap-demo destroy"; then
  _pass "error_includes_fix_instructions"
else
  _fail "error_includes_fix_instructions"
fi

# Test 2: Deploy with CRC_VERSION override should bypass check
echo ""
echo "Test 2: Deploy with CRC_VERSION=$WRONG_VERSION override allows proceeding"

# Run deploy with override and capture output
override_exit_code=0
(cd "$SCRIPT_DIR/.." && CRC_VERSION=$WRONG_VERSION ./aap-demo.sh deploy >/tmp/deploy-override-test.log 2>&1) || override_exit_code=$?
override_output=$(cat /tmp/deploy-override-test.log 2>/dev/null || echo "")

# The version check should be bypassed - look for signs we got past it
# We expect it to fail later (no real cluster), but NOT on version check
if echo "$override_output" | grep -q "ERROR: CRC version"; then
  _fail "env_var_override_works - version check still ran despite override"
  echo "  Output: $override_output"
else
  # Should get past version check and proceed to next steps
  # (will fail later due to no real cluster, but that's expected)
  _pass "env_var_override_works"
fi

# Even when the advanced override allows deployment, warn about the unsupported
# installed version and point the user to the latest CRC download.
if echo "$override_output" | grep -q "WARNING: CRC/MicroShift version" \
  && echo "$override_output" | grep -q "may encounter deployment or VM stability issues" \
  && echo "$override_output" | grep -q "https://console.redhat.com/openshift/create/local"; then
  _pass "override_shows_old_crc_warning_and_download_link"
else
  _fail "override_shows_old_crc_warning_and_download_link"
  echo "  Output: $override_output"
fi

# Cleanup
rm -rf "$MOCK_CRC_DIR"

echo ""
echo "========================================================================="
echo "Test Results:"
echo "  Passed:  $PASSED"
echo "  Failed:  $FAILED"
echo "  Skipped: $SKIPPED"
echo "========================================================================="
echo ""
if [ "$PASSED" -ge 5 ]; then
  echo "✓ Version check will catch wrong CRC version ($WRONG_VERSION != $REQUIRED_CRC_VERSION)"
  echo "  and fail IMMEDIATELY with clear error"
  echo "✓ No more waiting 10 minutes for signature validation failures!"
fi

if [ "$FAILED" -gt 0 ]; then
  exit 1
fi
