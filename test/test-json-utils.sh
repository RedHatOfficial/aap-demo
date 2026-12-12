#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../includes/json-utils.sh
source "${repo_root}/includes/json-utils.sh"

payload='{"crcStatus":"Running","openshiftStatus":"Unreachable","diskUse":25,"diskSize":100}'

if [ "$(aap_demo_json_value crcStatus "$payload")" != 'Running' ]; then
  echo '✗ JSON utility did not read a top-level value' >&2
  exit 1
fi
if [ "$(aap_demo_json_value openshiftStatus "$payload")" != 'Unreachable' ]; then
  echo '✗ JSON utility did not read the OpenShift status' >&2
  exit 1
fi
assert_disk_percent() {
  local payload="$1" expected="$2" actual
  actual=$(aap_demo_json_disk_percent "$payload")
  if [ "$actual" != "$expected" ]; then
    echo "✗ Expected disk usage of $expected%, got $actual% for $payload" >&2
    exit 1
  fi
}

assert_disk_percent "$payload" 25
assert_disk_percent '{"diskUsage": 29, "diskSize": 100}' 29
assert_disk_percent '{"diskUsage": 95, "diskUse": 25, "diskSize": 100}' 95
assert_disk_percent '{"diskUsage": 0, "diskUse": 25, "diskSize": 100}' 0
assert_disk_percent '{"diskUsage": null , "diskUse": 25, "diskSize": 100}' 25
assert_disk_percent '{"diskUsage": 25, "diskSize": 0}' 0
assert_disk_percent '{"diskUsage": 25, "diskSize": -1}' 0
assert_disk_percent '{"diskUsage": 25}' 0

echo 'JSON utility checks passed'
