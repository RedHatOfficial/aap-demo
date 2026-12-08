#!/usr/bin/env bash
# APME Playbook Addon - Deploy Ansible Portal with Ansible Quality (APME)
# Uses official APME EAP welcome pack playbooks executed locally in isolated venv
#
# ADDON_REQUIRES_AAP=true

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../includes/aap-demo-paths.sh
source "${SCRIPT_DIR}/../../includes/aap-demo-paths.sh"
# shellcheck source=lib.sh
source "${SCRIPT_DIR}/lib.sh"
ACTION="${1:-deploy}"
NAMESPACE="apme"
VARS_FILE="$HOME/.aap-demo/apme-eap-vars.yml"
GITHUB_CREDS_FILE="$HOME/.aap-demo/apme-eap-github-creds.yml"
QUAY_AUTH_FILE="${APME_QUAY_AUTH_FILE:-$HOME/.aap-demo/apme-eap-quay-auth.json}"
VENV_DIR="$HOME/.aap-demo/apme-eap-venv"
APME_PYTHON_BIN="${APME_PYTHON_BIN:-$(command -v python3 2>/dev/null || printf '%s' python3)}"
_LEGACY_GITHUB_CATALOG_ORG="acme-scm"
_CATALOG_ORG_FROM_ENV=""
_GITHUB_CATALOG_ORG_CONFIRMED=false

_load_apme_github_catalog_org_default() {
  APME_GITHUB_CATALOG_ORG_DEFAULT="$(
    sed -n 's/^apme_github_catalog_org:[[:space:]]*//p' "${SCRIPT_DIR}/defaults.yml" | head -1 | tr -d '"'
  )"
  APME_GITHUB_CATALOG_ORG_DEFAULT="${APME_GITHUB_CATALOG_ORG_DEFAULT:-Automation-Portal-ACME}"
}
_load_apme_github_catalog_org_default

# Color output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

info() { echo -e "${GREEN}INFO:${NC} $*"; }
warn() { echo -e "${YELLOW}WARN:${NC} $*"; }
error() { echo -e "${RED}ERROR:${NC} $*" >&2; }
die() {
  error "$*"
  exit 1
}

_apme_python() {
  if [ -x "$VENV_DIR/bin/python3" ]; then
    env -u PYTHONPATH "$VENV_DIR/bin/python3" "$@"
  else
    env -u PYTHONPATH "$APME_PYTHON_BIN" "$@"
  fi
}

_apme_eap_can_prompt() {
  [ "${QUIET:-false}" = "true" ] && return 1
  [ -t 0 ] && return 0
  [ -r /dev/tty ] && return 0
  return 1
}

_apme_eap_read_tty() {
  # Sets REPLY from stdin or /dev/tty when Cursor/aap-demo runs with a piped stdin.
  local prompt_text="$1" silent="${2:-false}"
  REPLY=""
  if [ -t 0 ]; then
    if [ "$silent" = true ]; then
      read -r -s -p "$prompt_text" REPLY
      printf '\n'
    else
      read -r -p "$prompt_text" REPLY
    fi
    return 0
  fi
  if [ -r /dev/tty ]; then
    if [ "$silent" = true ]; then
      read -r -s -p "$prompt_text" REPLY </dev/tty
      printf '\n'
    else
      read -r -p "$prompt_text" REPLY </dev/tty
    fi
    return 0
  fi
  return 1
}

_load_github_creds_from_file() {
  local creds_file="$1"
  [ -f "$creds_file" ] || return 1

  if ! _apme_python -c "import yaml" 2>/dev/null; then
    return 2
  fi

  while IFS='=' read -r key value; do
    [ -z "$key" ] && continue
    case "$key" in
      GITHUB_TOKEN) GITHUB_TOKEN="$value" ;;
      GITHUB_APP_ID) GITHUB_APP_ID="$value" ;;
      GITHUB_APP_CLIENT_ID) GITHUB_APP_CLIENT_ID="$value" ;;
      GITHUB_APP_CLIENT_SECRET) GITHUB_APP_CLIENT_SECRET="$value" ;;
      GITHUB_APP_PRIVATE_KEY_PATH) GITHUB_APP_PRIVATE_KEY_PATH="$value" ;;
      GITHUB_OAUTH_CLIENT_ID) GITHUB_OAUTH_CLIENT_ID="$value" ;;
      GITHUB_OAUTH_CLIENT_SECRET) GITHUB_OAUTH_CLIENT_SECRET="$value" ;;
      GITHUB_SAVED_CATALOG_ORG) GITHUB_SAVED_CATALOG_ORG="$value" ;;
    esac
  done < <(
    _apme_python - "$creds_file" <<'PY'
import sys
import yaml

with open(sys.argv[1]) as handle:
    data = yaml.safe_load(handle) or {}

# Field names only — values loaded at runtime from user creds file
mapping = {
    "github_token": "GITHUB_TOKEN",  # pragma: allowlist secret
    "github_app_id": "GITHUB_APP_ID",
    "github_app_client_id": "GITHUB_APP_CLIENT_ID",
    "github_app_client_secret": "GITHUB_APP_CLIENT_SECRET",  # pragma: allowlist secret
    "github_app_private_key_path": "GITHUB_APP_PRIVATE_KEY_PATH",  # pragma: allowlist secret
    "github_oauth_client_id": "GITHUB_OAUTH_CLIENT_ID",
    "github_oauth_client_secret": "GITHUB_OAUTH_CLIENT_SECRET",  # pragma: allowlist secret
    "github_catalog_org": "GITHUB_SAVED_CATALOG_ORG",
}

legacy_org = "acme-scm"

for yaml_key, env_key in mapping.items():
    value = data.get(yaml_key)
    if value is not None and str(value).strip():
        # Accept credentials files written with an extra layer of quoting.
        # Backstage expects the GitHub App ID to be a number, not a string
        # such as "'4408213'".
        if env_key == "GITHUB_APP_ID":
            value = str(value).strip().strip("\\\"'")
        if yaml_key == "github_catalog_org" and str(value).strip() == legacy_org:
            continue
        print(f"{env_key}={value}")
PY
  )

  [ -n "${GITHUB_TOKEN:-}" ] && return 0
  _github_app_config_complete && return 0
  return 1
}

_load_github_creds_from_file_legacy() {
  local creds_file="$1"
  local existing_token val var env_name
  existing_token=$(grep -E '^github_token:' "$creds_file" 2>/dev/null | sed 's/^github_token:[[:space:]]*//' | tr -d '"' || echo "")
  if [ -n "$existing_token" ]; then
    GITHUB_TOKEN="$existing_token"
  fi
  for var in github_app_id github_app_client_id github_app_client_secret github_app_private_key_path github_oauth_client_id github_oauth_client_secret github_catalog_org; do
    val=$(grep -E "^${var}:" "$creds_file" 2>/dev/null | sed "s/^${var}:[[:space:]]*//" | tr -d '"' || echo "")
    if [ "$var" = "github_app_id" ]; then
      val="${val//\'/}"
    fi
    if [ -n "$val" ]; then
      env_name=$(echo "$var" | tr '[:lower:]' '[:upper:]')
      if [ "$var" = "github_catalog_org" ]; then
        if [ "$val" = "acme-scm" ]; then
          continue
        fi
        env_name="GITHUB_SAVED_CATALOG_ORG"
      fi
      printf -v "$env_name" '%s' "$val"
    fi
  done
  [ -n "${GITHUB_TOKEN:-}" ] && return 0
  _github_app_config_complete && return 0
  return 1
}

_pod_watcher() {
  local ns="$1" interval="${2:-30}"
  sleep 15
  while true; do
    local pods
    pods=$(kubectl get pods -n "$ns" --no-headers 2>/dev/null || true)
    if [ -n "$pods" ]; then
      local total ready
      total=$(echo "$pods" | wc -l | tr -d ' ')
      ready=$(echo "$pods" | grep -c 'Running\|Completed' || true)
      echo -e "\n${GREEN}[pod-status $(date +%H:%M:%S)]${NC} ${ns}: ${ready}/${total} pods running"
      echo "$pods" | grep -v 'Running\|Completed' | while IFS= read -r line; do
        [ -n "$line" ] && echo -e "  ${YELLOW}${line}${NC}"
      done
    fi
    sleep "$interval"
  done
}

_watcher_pid=""
_stop_pod_watcher() {
  [ -n "$_watcher_pid" ] || return 0
  kill "$_watcher_pid" 2>/dev/null || true
  wait "$_watcher_pid" 2>/dev/null || true
  _watcher_pid=""
}

# Addon contract: deploy.sh [deploy|--delete]

# ---------------------------------------------------------------------------
# Prerequisites
# ---------------------------------------------------------------------------

_find_compatible_python() {
  # Ansible doesn't support Python 3.15+ yet (as of Ansible 14.6.0 / 2026-11)
  # Try to find Python 3.11-3.14 in order of preference
  local python_cmd=""

  # Honor the configured interpreter if it is compatible with Ansible.
  if [ -n "${APME_PYTHON_BIN:-}" ] && command -v "$APME_PYTHON_BIN" &>/dev/null; then
    local configured_version
    configured_version=$(env -u PYTHONPATH "$APME_PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)
    case "$configured_version" in
      3.11 | 3.12 | 3.13 | 3.14)
        printf '%s\n' "$APME_PYTHON_BIN"
        return 0
        ;;
    esac
  fi

  # Try specific versions first (newest compatible to oldest)
  for py_version in python3.14 python3.13 python3.12 python3.11; do
    if command -v "$py_version" &>/dev/null; then
      python_cmd="$py_version"
      echo "$python_cmd"
      return 0
    fi
  done

  # Fall back to python3, but check if it's compatible
  if command -v python3 &>/dev/null; then
    local py_ver
    py_ver=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "0.0")
    case "$py_ver" in
      3.11 | 3.12 | 3.13 | 3.14)
        echo "python3"
        return 0
        ;;
      *)
        # Incompatible version
        return 1
        ;;
    esac
  fi

  return 1
}

setup_venv() {
  # Create venv with full Ansible suite + collections for local playbook execution
  local req_checksum_file="${VENV_DIR}/.requirements_checksum"
  local pip_checksum_file="${VENV_DIR}/.pip_requirements_checksum"
  local requested_python_version existing_python_version

  requested_python_version=$("$APME_PYTHON_BIN" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')

  if [ -d "$VENV_DIR" ] && { [ ! -x "$VENV_DIR/bin/python3" ] || [ ! -x "$VENV_DIR/bin/pip" ]; }; then
    warn "APME venv at $VENV_DIR is incomplete — recreating..."
    rm -rf "$VENV_DIR"
  fi

  if [ -d "$VENV_DIR" ]; then
    existing_python_version=$(
      env -u PYTHONPATH "$VENV_DIR/bin/python3" \
        -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")' 2>/dev/null || true
    )
    if [ "$existing_python_version" != "$requested_python_version" ]; then
      warn "APME venv uses Python ${existing_python_version:-unknown}; recreating with Python ${requested_python_version}..."
      rm -rf "$VENV_DIR"
    fi
  fi

  if [ ! -d "$VENV_DIR" ]; then
    info "Creating Python venv with Ansible and collections..."
    env -u PYTHONPATH "$APME_PYTHON_BIN" -m venv "$VENV_DIR"
    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"

    env -u PYTHONPATH "$VENV_DIR/bin/python3" -m pip install --quiet --upgrade pip
    env -u PYTHONPATH "$VENV_DIR/bin/python3" -m pip install --quiet -r "${SCRIPT_DIR}/requirements.txt"
    sha256sum "${SCRIPT_DIR}/requirements.txt" >"$pip_checksum_file"

    env -u PYTHONPATH "$VENV_DIR/bin/ansible-galaxy" collection install -r "${SCRIPT_DIR}/requirements.yml"
    sha256sum "${SCRIPT_DIR}/requirements.yml" >"$req_checksum_file"

    info "Venv created at $VENV_DIR (~150MB)"
  else
    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"

    # Reinstall pip packages only when requirements.txt changed
    if ! sha256sum --check "$pip_checksum_file" --status 2>/dev/null; then
      info "requirements.txt changed — upgrading pip packages..."
      env -u PYTHONPATH "$VENV_DIR/bin/python3" -m pip install --quiet --upgrade -r "${SCRIPT_DIR}/requirements.txt"
      sha256sum "${SCRIPT_DIR}/requirements.txt" >"$pip_checksum_file"
    else
      info "pip packages up to date (requirements.txt unchanged)"
    fi

    # Reinstall collections only when requirements.yml changed
    if ! sha256sum --check "$req_checksum_file" --status 2>/dev/null; then
      info "requirements.yml changed — reinstalling Ansible collections..."
      env -u PYTHONPATH "$VENV_DIR/bin/ansible-galaxy" collection install -r "${SCRIPT_DIR}/requirements.yml" --force
      sha256sum "${SCRIPT_DIR}/requirements.yml" >"$req_checksum_file"
    else
      info "Ansible collections up to date (requirements.yml unchanged)"
    fi
  fi
}

_ensure_skopeo() {
  if command -v skopeo &>/dev/null; then
    return 0
  fi

  info "skopeo not found — installing (required for portal image cache validation)..."
  case "$(uname -s)" in
    Darwin)
      if command -v brew &>/dev/null; then
        brew install skopeo
      else
        die "skopeo not found. Install Homebrew, then: brew install skopeo"
      fi
      ;;
    Linux)
      if command -v dnf &>/dev/null; then
        sudo dnf install -y skopeo
      else
        die "skopeo not found and cannot auto-install. Install it before enabling apme-eap."
      fi
      ;;
    *)
      die "skopeo not found. Install skopeo for your platform before enabling apme-eap."
      ;;
  esac
}

_helm_version_ok() {
  local helm_version helm_major helm_minor
  helm_version=$(helm version --short 2>/dev/null | grep -oE 'v[0-9]+\.[0-9]+' | sed 's/v//')
  [ -n "$helm_version" ] || return 1
  helm_major=$(echo "$helm_version" | cut -d. -f1)
  helm_minor=$(echo "$helm_version" | cut -d. -f2)
  # Require helm >= 3.10 (v4+ is also OK)
  if [ "$helm_major" -gt 3 ]; then
    return 0
  fi
  if [ "$helm_major" -eq 3 ] && [ "$helm_minor" -ge 10 ]; then
    return 0
  fi
  return 1
}

_ensure_helm() {
  # Homebrew (macOS) and common install paths — ansible playbook tasks also prepend these
  export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}"

  if command -v helm &>/dev/null && _helm_version_ok; then
    info "helm found: $(command -v helm) ($(helm version --short 2>/dev/null || echo 'unknown version'))"
    return 0
  fi

  if command -v helm &>/dev/null; then
    die "Helm 3.10+ required (found: $(helm version --short 2>/dev/null || echo 'unknown')). Upgrade from https://helm.sh/docs/intro/install/"
  fi

  info "helm not found — installing (required for portal Helm chart deployment)..."
  case "$(uname -s)" in
    Darwin)
      if command -v brew &>/dev/null; then
        brew install helm
      else
        die "helm not found. Install Homebrew, then: brew install helm"
      fi
      ;;
    Linux)
      if command -v dnf &>/dev/null; then
        sudo dnf install -y helm
      else
        die "helm not found and cannot auto-install. Install Helm 3.10+ from https://helm.sh/docs/intro/install/"
      fi
      ;;
    *)
      die "helm not found. Install Helm 3.10+ from https://helm.sh/docs/intro/install/"
      ;;
  esac

  if ! command -v helm &>/dev/null; then
    die "helm install completed but helm is still not on PATH"
  fi
  if ! _helm_version_ok; then
    die "Helm 3.10+ required after install (found: $(helm version --short 2>/dev/null || echo 'unknown'))"
  fi
  info "helm installed: $(command -v helm) ($(helm version --short 2>/dev/null || echo 'unknown version'))"
}

check_prerequisites() {
  info "Checking system prerequisites..."

  # Check kubectl
  if ! command -v kubectl &>/dev/null; then
    die "kubectl not found. Please install kubectl or oc."
  fi

  # Check cluster connectivity
  if ! kubectl cluster-info &>/dev/null; then
    die "kubectl not connected to a cluster. Run 'aap-demo create' first."
  fi

  # Check for compatible Python version (Ansible requires 3.11-3.14)
  local python_cmd
  if ! python_cmd=$(_find_compatible_python); then
    local current_py_ver
    current_py_ver=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "not found")
    die "Python 3.11-3.14 required for Ansible (found: python3 = $current_py_ver)
Ansible does not yet support Python 3.15+. Install a compatible version:
  brew install python@3.12"
  fi
  APME_PYTHON_BIN=$(command -v "$python_cmd")
  info "Using Python: $APME_PYTHON_BIN"

  _ensure_skopeo

  # Portal/gateway Helm releases use kubernetes.core.helm (requires helm binary on PATH)
  _ensure_helm

  # MicroShift lacks an integrated registry; only local fallback delivery needs it.
  if apme_preloaded_image_selected_or_default; then
    info "Preloaded portal image configured"
  elif ! kubectl get deployment registry -n aap-demo-registry &>/dev/null; then
    info "Deploying in-cluster registry for APME plugins..."
    if ! bash "${SCRIPT_DIR}/../registry/deploy.sh"; then
      die "Unable to deploy the local registry required for APME plugins."
    fi
  else
    info "In-cluster registry already running"
  fi

  info "Prerequisites check complete"
}

# ---------------------------------------------------------------------------
# Environment Discovery
# ---------------------------------------------------------------------------

detect_architecture() {
  local arch
  arch=$(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}' 2>/dev/null || echo "unknown")

  case "$arch" in
    amd64 | x86_64)
      echo "x86"
      ;;
    arm64 | aarch64)
      echo "arm"
      ;;
    *)
      die "Unknown architecture: $arch"
      ;;
  esac
}

discover_environment() {
  info "Discovering aap-demo environment..."

  # 1. KUBECONFIG
  if [ -z "${KUBECONFIG:-}" ]; then
    KUBECONFIG="$(aap_demo_resolve_kubeconfig)"
    export KUBECONFIG
    if [ -f "$KUBECONFIG" ]; then
      info "Using KUBECONFIG: $KUBECONFIG"
    else
      warn "KUBECONFIG not set and aap-demo kubeconfig not found at $AAP_DEMO_KUBECONFIG"
    fi
  fi

  # 2. OpenShift API URL
  OPENSHIFT_API_URL=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}' 2>/dev/null || echo "")
  if [ -z "$OPENSHIFT_API_URL" ]; then
    die "Could not determine OpenShift API URL from kubeconfig"
  fi
  info "OpenShift API: $OPENSHIFT_API_URL"

  # 3. Cluster domain (from console route or any route)
  CLUSTER_DOMAIN=$(kubectl get route -n openshift-console console -o jsonpath='{.spec.host}' 2>/dev/null | sed 's/^console-openshift-console\.//' || echo "")
  if [ -z "$CLUSTER_DOMAIN" ]; then
    # Fallback: try to get from AAP route
    CLUSTER_DOMAIN=$(kubectl get route -n aap-operator -o jsonpath='{.items[0].spec.host}' 2>/dev/null | sed 's/^[^.]*\.//' || echo "apps.crc.testing")
  fi
  info "Cluster domain: $CLUSTER_DOMAIN"

  # 4. AAP route
  AAP_ROUTE=$(kubectl get route -n aap-operator -o jsonpath='{.items[0].spec.host}' 2>/dev/null || echo "")
  if [ -z "$AAP_ROUTE" ]; then
    die "AAP route not found. Deploy AAP first with 'aap-demo deploy'"
  fi
  AAP_HOST="https://${AAP_ROUTE}"
  info "AAP host: $AAP_HOST"
  AAP_HOST_URL=$(apme_aap_portal_host_url "$AAP_HOST" "$CLUSTER_DOMAIN")
  info "AAP portal host URL: $AAP_HOST_URL"

  # 5. AAP CR name
  AAP_CR_NAME=$(kubectl get aap -n aap-operator -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || echo "")
  if [ -z "$AAP_CR_NAME" ]; then
    die "AAP CR not found in aap-operator namespace"
  fi

  # 6. AAP admin password
  AAP_PASSWORD=$(kubectl get secret -n aap-operator "${AAP_CR_NAME}-admin-password" -o jsonpath='{.data.password}' 2>/dev/null | base64 -d || echo "")
  if [ -z "$AAP_PASSWORD" ]; then
    die "Could not retrieve AAP admin password from secret"
  fi
  info "AAP admin password retrieved"

  # 7. Architecture
  ARCH=$(detect_architecture)
  info "Cluster architecture: $ARCH"
}

# ---------------------------------------------------------------------------
# GitHub Token Prompt
# ---------------------------------------------------------------------------

_normalize_github_catalog_org() {
  local raw="$1"
  raw="${raw#"${raw%%[![:space:]]*}"}"
  raw="${raw%"${raw##*[![:space:]]}"}"
  raw="${raw#https://github.com/}"
  raw="${raw#http://github.com/}"
  raw="${raw#/}"
  raw="${raw%%/*}"
  printf '%s' "$raw"
}

_github_app_config_complete() {
  [ -n "${GITHUB_APP_ID:-}" ] \
    && [ -n "${GITHUB_APP_CLIENT_ID:-}" ] \
    && [ -n "${GITHUB_APP_CLIENT_SECRET:-}" ] \
    && [ -n "${GITHUB_APP_PRIVATE_KEY_PATH:-}" ] \
    && [ -f "${GITHUB_APP_PRIVATE_KEY_PATH}" ]
}

_github_integration_active() {
  [ -n "${GITHUB_TOKEN:-}" ] || _github_app_config_complete
}

resolve_github_catalog_org() {
  if ! _github_integration_active; then
    unset APME_GITHUB_CATALOG_ORG
    return 0
  fi

  if [ -n "${APME_GITHUB_CATALOG_ORG:-}" ] && [ "${_GITHUB_CATALOG_ORG_CONFIRMED:-false}" = true ]; then
    APME_GITHUB_CATALOG_ORG="$(_normalize_github_catalog_org "$APME_GITHUB_CATALOG_ORG")"
    return 0
  fi

  if [ -n "${_CATALOG_ORG_FROM_ENV:-}" ]; then
    APME_GITHUB_CATALOG_ORG="$(_normalize_github_catalog_org "$_CATALOG_ORG_FROM_ENV")"
    _GITHUB_CATALOG_ORG_CONFIRMED=true
    return 0
  fi

  if [ -n "${GITHUB_SAVED_CATALOG_ORG:-}" ]; then
    APME_GITHUB_CATALOG_ORG="$(_normalize_github_catalog_org "$GITHUB_SAVED_CATALOG_ORG")"
    return 0
  fi

  if _apme_eap_can_prompt; then
    prompt_github_catalog_org_interactive
    return 0
  fi

  die "GitHub is configured but no sync org is set. Set APME_GITHUB_CATALOG_ORG=YourOrg (or GITHUB_CATALOG_ORG)."
}

prompt_github_catalog_org_interactive() {
  local default="${APME_GITHUB_CATALOG_ORG_DEFAULT}" org_input=""

  if ! _apme_eap_can_prompt; then
    return 0
  fi

  echo ""
  if ! _apme_eap_read_tty "GitHub organization to sync into automation portal [${default}]: "; then
    APME_GITHUB_CATALOG_ORG="$default"
    _GITHUB_CATALOG_ORG_CONFIRMED=true
    return 0
  fi
  org_input="$REPLY"
  if [ -z "$org_input" ]; then
    APME_GITHUB_CATALOG_ORG="$default"
  else
    APME_GITHUB_CATALOG_ORG="$(_normalize_github_catalog_org "$org_input")"
  fi
  _GITHUB_CATALOG_ORG_CONFIRMED=true
}

_clear_github_app_env() {
  unset GITHUB_APP_ID GITHUB_APP_CLIENT_ID GITHUB_APP_CLIENT_SECRET GITHUB_APP_PRIVATE_KEY_PATH
  unset GITHUB_OAUTH_CLIENT_ID GITHUB_OAUTH_CLIENT_SECRET
}

_github_creds_file_comment='# GitHub credentials for APME portal (persisted across deploys)'

_merge_github_token_into_creds_file() {
  local creds_file="$1"
  local token="$2"
  _apme_python - "$creds_file" "$token" <<'PY'
import sys
from pathlib import Path
import yaml
path = Path(sys.argv[1])
data = yaml.safe_load(path.read_text()) or {}
data["github_token"] = sys.argv[2]
path.write_text(yaml.safe_dump(data, default_flow_style=False, sort_keys=False))
PY
}

_save_github_creds_to_file() {
  mkdir -p "$(dirname "$GITHUB_CREDS_FILE")"
  if _github_app_config_complete; then
    cat >"$GITHUB_CREDS_FILE" <<CREDS
---
${_github_creds_file_comment}
github_app_id: "${GITHUB_APP_ID}"
github_app_client_id: "${GITHUB_APP_CLIENT_ID}"
github_app_client_secret: "${GITHUB_APP_CLIENT_SECRET}"
github_app_private_key_path: "${GITHUB_APP_PRIVATE_KEY_PATH}"
github_oauth_client_id: "${GITHUB_OAUTH_CLIENT_ID:-${GITHUB_APP_CLIENT_ID}}"
github_oauth_client_secret: "${GITHUB_OAUTH_CLIENT_SECRET:-${GITHUB_APP_CLIENT_SECRET}}"
CREDS
    if [ -n "${GITHUB_TOKEN:-}" ]; then
      _merge_github_token_into_creds_file "$GITHUB_CREDS_FILE" "$GITHUB_TOKEN"
    fi
  elif [ -n "${GITHUB_TOKEN:-}" ]; then
    cat >"$GITHUB_CREDS_FILE" <<CREDS
---
${_github_creds_file_comment}
github_token: "${GITHUB_TOKEN}"
CREDS
  else
    return 1
  fi
  chmod 600 "$GITHUB_CREDS_FILE"
  return 0
}

_persist_github_catalog_org_in_creds_file() {
  [ -f "$GITHUB_CREDS_FILE" ] || return 0
  [ "${_GITHUB_CATALOG_ORG_CONFIRMED:-false}" = true ] || return 0
  [ -n "${APME_GITHUB_CATALOG_ORG:-}" ] || return 0
  _apme_python - "$GITHUB_CREDS_FILE" "$APME_GITHUB_CATALOG_ORG" <<'PY'
import sys
from pathlib import Path

import yaml

path = Path(sys.argv[1])
org = sys.argv[2]
data = yaml.safe_load(path.read_text()) or {}
data["github_catalog_org"] = org
path.write_text(yaml.safe_dump(data, default_flow_style=False, sort_keys=False))
PY
}

prompt_github_token() {
  # Optional GitHub App or PAT for APME portal integration

  if [ -f "$GITHUB_CREDS_FILE" ]; then
    if _load_github_creds_from_file "$GITHUB_CREDS_FILE" || _load_github_creds_from_file_legacy "$GITHUB_CREDS_FILE"; then
      if [ -n "${GITHUB_TOKEN:-}" ] || _github_app_config_complete; then
        info "GitHub credentials found in $GITHUB_CREDS_FILE — reusing"
        return 0
      fi
    fi
  fi

  if _github_app_config_complete; then
    info "Using GitHub App credentials from environment variables"
    GITHUB_OAUTH_CLIENT_ID="${GITHUB_OAUTH_CLIENT_ID:-${GITHUB_APP_CLIENT_ID:-}}"
    GITHUB_OAUTH_CLIENT_SECRET="${GITHUB_OAUTH_CLIENT_SECRET:-${GITHUB_APP_CLIENT_SECRET:-}}"
    info "Catalog org will be collected next (or set APME_GITHUB_CATALOG_ORG)."
    return 0
  fi

  if [ -n "${GITHUB_TOKEN:-}" ]; then
    info "Using GitHub credentials from environment variables"
    GITHUB_OAUTH_CLIENT_ID="${GITHUB_OAUTH_CLIENT_ID:-${GITHUB_APP_CLIENT_ID:-}}"
    GITHUB_OAUTH_CLIENT_SECRET="${GITHUB_OAUTH_CLIENT_SECRET:-${GITHUB_APP_CLIENT_SECRET:-}}"
    info "Catalog org will be collected next (or set APME_GITHUB_CATALOG_ORG)."
    return 0
  fi

  if ! _apme_eap_can_prompt; then
    info "Skipping GitHub configuration (use GITHUB_TOKEN or GitHub App env vars, or run interactively)"
    return 0
  fi

  echo ""
  info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  info "GitHub integration (optional)"
  info ""
  info "APME uses GitHub for repository catalog sync, scanning, and PR workflows."
  info "Configure a GitHub App (recommended for portal push) OR a Personal Access Token."
  info "You do not need both."
  info ""
  info "GitHub App setup: https://github.com/settings/apps/new"
  info "  Permissions: Contents + Pull requests (read/write); Metadata read"
  info "  Install the app on your org; save the .pem to ~/.aap-demo/apme-github-app.pem"
  info ""
  info "PAT setup: https://github.com/settings/tokens/new (scope: repo)"
  info ""
  info "Skip now and edit later: $VARS_FILE"
  info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  echo ""

  if ! _apme_eap_read_tty "Do you want to configure GitHub integration now? [y/N]: "; then
    info "Skipping GitHub integration. You can configure it later."
    return 0
  fi
  configure_choice="$REPLY"

  if [[ ! "$configure_choice" =~ ^[Yy]$ ]]; then
    info "Skipping GitHub integration. You can configure it later."
    return 0
  fi

  echo ""
  read -r -p "Use GitHub App [A] or Personal access token [P]? [A/p]: " auth_mode
  auth_mode="${auth_mode:-A}"

  info "Repositories from this GitHub org will appear in automation portal catalog (Git Repositories → Sync Now)."
  prompt_github_catalog_org_interactive

  if [[ "$auth_mode" =~ ^[Pp]$ ]]; then
    _clear_github_app_env
    unset GITHUB_TOKEN
    echo ""
    info "Personal Access Token (https://github.com/settings/tokens/new, scope: repo)"
    read -r -s -p "Enter PAT (hidden): " github_token_input
    echo ""
    if [ -z "$github_token_input" ]; then
      warn "PAT required for token-only mode. Skipping GitHub integration."
      return 0
    fi
    GITHUB_TOKEN="$github_token_input"
    if ! _save_github_creds_to_file; then
      warn "Could not save GitHub credentials."
      return 0
    fi
    info "✓ GitHub PAT configured (saved to $GITHUB_CREDS_FILE)"
    info "  Portal sync org: ${APME_GITHUB_CATALOG_ORG}"
    return 0
  fi

  unset GITHUB_TOKEN
  echo ""
  info "GitHub App credentials (https://github.com/settings/apps/<your-app>)"
  echo ""

  read -r -p "App ID (numeric): " github_app_id_input
  if [ -z "$github_app_id_input" ]; then
    warn "App ID required. Skipping GitHub integration."
    return 0
  fi

  read -r -p "Client ID (Iv1… or Iv23…): " github_app_client_id_input
  if [ -z "$github_app_client_id_input" ]; then
    warn "Client ID required. Skipping."
    return 0
  fi

  read -r -s -p "Client secret (hidden): " github_app_client_secret_input
  echo ""
  if [ -z "$github_app_client_secret_input" ]; then
    warn "Client secret required. Skipping."
    return 0
  fi

  read -r -p "Private key path [~/.aap-demo/apme-github-app.pem]: " github_app_private_key_input
  github_app_private_key_input="${github_app_private_key_input:-$HOME/.aap-demo/apme-github-app.pem}"
  github_app_private_key_input="${github_app_private_key_input/#\~/$HOME}"

  if [ ! -f "$github_app_private_key_input" ]; then
    warn "Private key file not found: $github_app_private_key_input"
    warn "Then re-run deployment or edit: $VARS_FILE"
    return 0
  fi

  GITHUB_APP_ID="$github_app_id_input"
  GITHUB_APP_CLIENT_ID="$github_app_client_id_input"
  GITHUB_APP_CLIENT_SECRET="$github_app_client_secret_input"
  GITHUB_APP_PRIVATE_KEY_PATH="$github_app_private_key_input"
  GITHUB_OAUTH_CLIENT_ID="$github_app_client_id_input"
  GITHUB_OAUTH_CLIENT_SECRET="$github_app_client_secret_input"

  if ! _save_github_creds_to_file; then
    warn "Could not save GitHub credentials."
    return 0
  fi

  info "✓ GitHub App configured (saved to $GITHUB_CREDS_FILE)"
  info "  App ID: $GITHUB_APP_ID"
  info "  Private Key: $GITHUB_APP_PRIVATE_KEY_PATH"
  info "  Portal sync org: ${APME_GITHUB_CATALOG_ORG}"
  return 0
}

prompt_apme_quay_token() {
  local preloaded_auth username token image_ref image_registry

  apme_preloaded_image_selected_or_default || return 0

  APME_PRELOADED_IMAGE_PULL_SECRET="${APME_PRELOADED_IMAGE_PULL_SECRET:-automation-portal-pull-secret}"
  export APME_PRELOADED_IMAGE_PULL_SECRET

  image_ref="${APME_PRELOADED_IMAGE_REF:-}"
  if [ -z "$image_ref" ] && [ -f "$VARS_FILE" ]; then
    image_ref=$(apme_saved_yaml_value "$VARS_FILE" apme_preloaded_image_ref '""')
    image_ref="${image_ref#\"}"
    image_ref="${image_ref%\"}"
  fi
  if [ -z "$image_ref" ]; then
    image_ref=$(sed -n 's/^apme_preloaded_image_ref:[[:space:]]*//p' "${SCRIPT_DIR}/defaults.yml" | head -1 | tr -d '"')
  fi
  image_registry="${image_ref%%/*}"

  if [ -n "${APME_PRELOADED_IMAGE_AUTH_FILE:-}" ]; then
    [ -f "$APME_PRELOADED_IMAGE_AUTH_FILE" ] || die "Registry auth file does not exist: $APME_PRELOADED_IMAGE_AUTH_FILE"
    info "Using registry credentials from $APME_PRELOADED_IMAGE_AUTH_FILE"
    export APME_PRELOADED_IMAGE_AUTH_FILE
    return 0
  fi

  # Credentials for mirrors are supplied by the caller. Never replace a
  # caller-selected auth file or ask for a Quay token for another registry.
  [ "$image_registry" = quay.io ] || return 0

  preloaded_auth=$(apme_saved_yaml_value "$VARS_FILE" apme_preloaded_image_auth_file '""')
  preloaded_auth="${preloaded_auth#\"}"
  preloaded_auth="${preloaded_auth%\"}"
  if [ -n "$preloaded_auth" ] && [ -f "$preloaded_auth" ]; then
    APME_PRELOADED_IMAGE_AUTH_FILE="$preloaded_auth"
    export APME_PRELOADED_IMAGE_AUTH_FILE
    info "Reusing Quay pull credentials from $preloaded_auth"
    return 0
  fi

  username="${APME_QUAY_USERNAME:-${QUAY_USERNAME:-ansible-automation-platform-dev-preview+devtools-read}}"
  token="${APME_QUAY_PULL_TOKEN:-${QUAY_PULL_TOKEN:-}}"
  if [ -z "$token" ] || [ -z "$username" ]; then
    if ! _apme_eap_can_prompt; then
      die "A Quay pull token and username are required for the preloaded portal image. Set APME_QUAY_PULL_TOKEN and APME_QUAY_USERNAME."
    fi
    echo ""
    info "The preloaded portal image requires Quay read-only credentials."
    info "The token will be stored locally at $QUAY_AUTH_FILE with mode 0600."
    if [ -z "$username" ]; then
      _apme_eap_read_tty "Quay robot-account username: " || die "Could not read the Quay username."
      username="$REPLY"
    fi
    if [ -z "$token" ]; then
      _apme_eap_read_tty "Quay read-only token (hidden): " true || die "Could not read the Quay pull token."
      token="$REPLY"
    fi
  fi

  [ -n "$username" ] || die "A Quay username is required for the preloaded portal image."
  [ -n "$token" ] || die "A Quay pull token is required for the preloaded portal image."
  apme_write_registry_auth_file "$QUAY_AUTH_FILE" "$username" "$token" \
    || die "Could not create the local Quay auth file."
  APME_PRELOADED_IMAGE_AUTH_FILE="$QUAY_AUTH_FILE"
  export APME_PRELOADED_IMAGE_AUTH_FILE APME_PRELOADED_IMAGE_PULL_SECRET
  info "Quay pull credentials configured for the portal deployment."
}

apme_preloaded_image_selected_or_default() {
  if [ "${APME_PRELOADED_IMAGE_REF+x}" = x ]; then
    [ -n "$APME_PRELOADED_IMAGE_REF" ]
    return
  fi
  apme_preloaded_image_selected "$VARS_FILE" && return 0
  [ -f "$VARS_FILE" ] && return 1
  [ -n "$(sed -n 's/^apme_preloaded_image_ref:[[:space:]]*//p' "${SCRIPT_DIR}/defaults.yml" | head -1 | tr -d '"')" ]
}

# ---------------------------------------------------------------------------
# Vars File Generation
# ---------------------------------------------------------------------------

generate_vars_file() {
  info "Generating playbook vars file: $VARS_FILE"

  mkdir -p "$(dirname "$VARS_FILE")"

  # Preserve external artifact settings when the generated vars file is regenerated.
  local apme_source_repo_value=ansible/ansible-rhdh-plugins
  local apme_source_ref_value=""
  local apme_source_artifact_name_value=""
  local apme_pack_format_value=oci
  local preloaded_ref preloaded_secret preloaded_auth preloaded_verify
  local podman_connection=""
  local registry_service_ip=""
  local registry_push_registry=""
  if command -v podman >/dev/null 2>&1 \
    && podman system connection list --format '{{.Name}}' 2>/dev/null | grep -qx aap-demo; then
    podman_connection=aap-demo
  fi
  registry_service_ip=$(kubectl get svc registry -n aap-demo-registry \
    -o jsonpath='{.spec.clusterIP}' 2>/dev/null || true)
  if [ -n "$registry_service_ip" ]; then
    registry_push_registry="${registry_service_ip}:5000/apme"
  fi
  if [ -f "$VARS_FILE" ]; then
    preloaded_ref=$(apme_saved_yaml_value "$VARS_FILE" apme_preloaded_image_ref '""')
  else
    preloaded_ref=$(sed -n 's/^apme_preloaded_image_ref:[[:space:]]*//p' "${SCRIPT_DIR}/defaults.yml" | head -1 | tr -d '"')
  fi
  preloaded_secret=$(apme_saved_yaml_value "$VARS_FILE" apme_preloaded_image_pull_secret '""')
  preloaded_auth=$(apme_saved_yaml_value "$VARS_FILE" apme_preloaded_image_auth_file '""')
  preloaded_verify=$(apme_saved_yaml_value "$VARS_FILE" apme_preloaded_image_verify true)
  if [ "${APME_PRELOADED_IMAGE_REF+x}" = x ]; then
    preloaded_ref=$(_apme_python -c 'import json, os; print(json.dumps(os.environ["APME_PRELOADED_IMAGE_REF"]))')
  fi
  if [ -n "${APME_PRELOADED_IMAGE_AUTH_FILE:-}" ] && [ "$preloaded_secret" = '""' ]; then
    preloaded_secret='"automation-portal-pull-secret"'
  fi
  if [ "${APME_PRELOADED_IMAGE_PULL_SECRET+x}" = x ]; then
    preloaded_secret=$(_apme_python -c 'import json, os; print(json.dumps(os.environ["APME_PRELOADED_IMAGE_PULL_SECRET"]))')
  fi
  if [ -n "${APME_PRELOADED_IMAGE_AUTH_FILE:-}" ]; then
    preloaded_auth=$(_apme_python -c 'import json, os; print(json.dumps(os.environ["APME_PRELOADED_IMAGE_AUTH_FILE"]))')
  fi
  if [ -f "$VARS_FILE" ]; then
    apme_source_repo_value=$(sed -n 's/^apme_source_repo:[[:space:]]*//p' "$VARS_FILE" | tail -1 | tr -d '"')
    apme_source_ref_value=$(sed -n 's/^apme_source_ref:[[:space:]]*//p' "$VARS_FILE" | tail -1 | tr -d '"')
    apme_source_artifact_name_value=$(sed -n 's/^apme_source_artifact_name:[[:space:]]*//p' "$VARS_FILE" | tail -1 | tr -d '"')
    apme_pack_format_value=$(sed -n 's/^apme_pack_format:[[:space:]]*//p' "$VARS_FILE" | tail -1 | tr -d '"')
  fi
  apme_source_repo_value=${APME_SOURCE_REPO:-${apme_source_repo_value:-ansible/ansible-rhdh-plugins}}
  apme_source_ref_value=${APME_SOURCE_REF:-${apme_source_ref_value:-}}
  apme_source_artifact_name_value=${APME_ARTIFACT_NAME:-${apme_source_artifact_name_value:-}}
  apme_pack_format_value=${APME_PACK_FORMAT:-${apme_pack_format_value:-oci}}

  local portal_helm_chart_version_value
  portal_helm_chart_version_value=$(
    sed -n 's/^portal_helm_chart_version:[[:space:]]*//p' "${SCRIPT_DIR}/defaults.yml" | head -1 | tr -d '"'
  )
  portal_helm_chart_version_value="${portal_helm_chart_version_value:-2.2.10}"

  # Extract token for API and registry authentication.
  # CRC kubeconfig uses client certificate auth (no token field), so fall back
  # to the active oc session token.
  local openshift_token
  openshift_token=$(kubectl config view --minify --raw -o jsonpath='{.users[0].user.token}' 2>/dev/null || echo "")
  if [ -z "$openshift_token" ]; then
    openshift_token=$(oc whoami -t 2>/dev/null || echo "")
  fi

  cat >"$VARS_FILE" <<EOF
---
# Auto-generated by aap-demo enable apme-eap
EOF
  chmod 600 "$VARS_FILE"
  cat >>"$VARS_FILE" <<EOF
# Do not edit directly — regenerated on each deploy
# Generated at: $(date -u +"%Y-%m-%d %H:%M:%S UTC")

# OpenShift (discovered from aap-demo environment)
openshift_api_url: "${OPENSHIFT_API_URL}"
openshift_project_name: ${NAMESPACE}
openshift_cluster_domain: "${CLUSTER_DOMAIN}"
openshift_validate_certs: false
# Token extracted from kubeconfig (if available)
$(if [ -n "$openshift_token" ]; then echo "openshift_token: \"${openshift_token}\""; else echo "# openshift_token not available - using KUBECONFIG"; fi)

# AAP (for OAuth app creation - external route for redirect)
aap_host: "${AAP_HOST}"
# AAP URL used by the portal backend for in-cluster OAuth/API calls
aap_host_url: "${AAP_HOST_URL}"
aap_username: admin
aap_password: "${AAP_PASSWORD}"

# Helm chart configuration (portal)
portal_helm_chart_repo: openshift-helm-charts
portal_helm_chart_repo_url: https://charts.openshift.io/
portal_helm_chart_name: redhat-rhaap-portal
portal_helm_chart_version: ${portal_helm_chart_version_value}
portal_helm_release_name: redhat-rhaap-portal
portal_helm_install_timeout: 1800

# Helm chart configuration (APME gateway)
apme_helm_chart_repo: apme
apme_helm_chart_repo_url: https://ansible.github.io/apme
apme_helm_chart_name: apme
apme_helm_chart_version: ""
apme_helm_chart_fallback_version: 0.1.8
apme_helm_release_name: apme

# AAP organization
aap_apme_prerequisites_oauth_application_name: "APME Portal OAuth"
EOF

  # GitHub secrets configuration
  if _github_app_config_complete; then
    cat >>"$VARS_FILE" <<EOF

# GitHub secrets configuration (GitHub App integration)
configure_github_secrets: true
github_oauth_client_id: "${GITHUB_OAUTH_CLIENT_ID:-${GITHUB_APP_CLIENT_ID}}"
github_oauth_client_secret: "${GITHUB_OAUTH_CLIENT_SECRET:-${GITHUB_APP_CLIENT_SECRET}}"
github_app_id: "${GITHUB_APP_ID}"
github_app_client_id: "${GITHUB_APP_CLIENT_ID}"
github_app_client_secret: "${GITHUB_APP_CLIENT_SECRET}"
github_app_private_key_path: "${GITHUB_APP_PRIVATE_KEY_PATH}"
EOF
    if [ -n "${GITHUB_TOKEN:-}" ]; then
      cat >>"$VARS_FILE" <<EOF
github_token: "${GITHUB_TOKEN}"
EOF
    fi
  elif [ -n "${GITHUB_TOKEN:-}" ]; then
    # Token-only configuration (limited functionality)
    cat >>"$VARS_FILE" <<EOF

# GitHub secrets configuration (token-only mode)
configure_github_secrets: true
github_token: "${GITHUB_TOKEN}"

# Note: Token-only mode provides limited functionality.
# For full integration (repository push from portal), configure GitHub App:
# github_oauth_client_id: ""
# github_oauth_client_secret: ""
# github_app_id: ""
# github_app_client_id: ""
# github_app_client_secret: ""
# github_app_private_key_path: "$HOME/.aap-demo/apme-github-app.pem"
EOF
  else
    # No GitHub integration
    cat >>"$VARS_FILE" <<EOF

# GitHub secrets configuration
configure_github_secrets: false
# To enable GitHub integration, provide credentials during deployment or edit this file.
#
# Option 1: Token-only (basic scanning)
# github_token: "ghp_..."
# configure_github_secrets: true
#
# Option 2: GitHub App (portal push, PR creation; PAT not required)
# github_app_id: "123456"
# github_app_client_id: "Iv1...."
# github_app_client_secret: "..."
# github_app_private_key_path: "$HOME/.aap-demo/apme-github-app.pem"
# configure_github_secrets: true
#
# Setup guide: https://github.com/settings/apps/new
EOF
  fi

  if _github_integration_active && [ -n "${APME_GITHUB_CATALOG_ORG:-}" ]; then
    cat >>"$VARS_FILE" <<EOF

# GitHub catalog crawl org (Git Repositories → Sync Now)
apme_github_catalog_org: "${APME_GITHUB_CATALOG_ORG}"
EOF
  else
    cat >>"$VARS_FILE" <<EOF

# GitHub catalog crawl org (used when configure_github_secrets is true; default in addons/apme-eap/defaults.yml)
EOF
  fi

  cat >>"$VARS_FILE" <<EOF

# Container image registry configuration
oci_registry: "registry.${CLUSTER_DOMAIN}/apme"
oci_registry_internal: "registry.aap-demo-registry.svc.cluster.local:5000/apme"
apme_image_build_podman_connection: "${podman_connection}"
apme_image_build_push_registry: "${registry_push_registry}"

# Verified external plugin artifact source; the artifact is baked into the portal image.
apme_source_repo: "${apme_source_repo_value}"
apme_source_ref: "${apme_source_ref_value}"
apme_source_artifact_name: "${apme_source_artifact_name_value}"
apme_pack_format: "${apme_pack_format_value}"

# Optional published portal image. Empty retains the local plugin/build fallback.
# Example: apme_preloaded_image_ref: quay.io/ansible-automation-platform-dev-preview/automation-portal:latest
# Use an immutable tag or digest for repeatable deployments.
apme_preloaded_image_ref: ${preloaded_ref}
apme_preloaded_image_pull_secret: ${preloaded_secret}
apme_preloaded_image_auth_file: ${preloaded_auth}
apme_preloaded_image_verify: ${preloaded_verify}

# setup-pah / Automation Hub (reads ~/.aap-demo/galaxy-token and pah-config.yml)
apme_pah_run_setup_pah: true
apme_pah_seed_apme_galaxy_servers: true
apme_pah_collections_enabled: auto
apme_pah_aap_namespace: "${AAP_NAMESPACE:-aap-operator}"

# Architecture (informational)
# cluster_arch: ${ARCH}
EOF

  info "Vars file generated successfully"
  info "To configure GitHub integration, edit: $VARS_FILE"
}

# ---------------------------------------------------------------------------
# Deployment
# ---------------------------------------------------------------------------

deploy() {
  info "Deploying APME using official welcome pack playbooks..."
  info "(pod status updates every 30s during helm installs)"

  # Set environment for kubernetes.core modules
  export K8S_AUTH_KUBECONFIG="${KUBECONFIG:-$(aap_demo_resolve_kubeconfig)}"
  export ANSIBLE_ROLES_PATH="${SCRIPT_DIR}/playbooks/roles"

  _pod_watcher "$NAMESPACE" 30 &
  _watcher_pid=$!
  trap '_stop_pod_watcher' EXIT

  # Run main deployment playbook directly
  # Note: Load defaults first, then vars file so user config takes precedence
  env -u PYTHONPATH "$VENV_DIR/bin/ansible-playbook" "${SCRIPT_DIR}/playbooks/deploy_apme_portal.yml" \
    -e "@${SCRIPT_DIR}/defaults.yml" \
    -e "@${VARS_FILE}"

  _stop_pod_watcher
  trap - EXIT

  info "APME deployment completed successfully"
  show_routes
}

show_routes() {
  local apme_route
  apme_route=$(kubectl get route -n "$NAMESPACE" redhat-rhaap-portal -o jsonpath='{.spec.host}' 2>/dev/null || echo "")

  info ""
  info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  info "APME Portal deployed successfully!"
  info ""

  if [ -n "$apme_route" ]; then
    info "Portal Access:"
    info "  URL:      https://${apme_route}"
    info "  Username: admin"
    info "  Password: ${AAP_PASSWORD}"
    info ""
    info "  (Uses AAP OAuth - login with AAP admin credentials shown above)"
  else
    warn "Portal route not found yet - may still be deploying"
  fi

  info ""
  warn "Re-running aap-demo enable apme-eap resets the Ansible Modernization Content"
  warn "Engine to the bundled demo config. AI providers you configured in the automation"
  warn "portal are cleared — re-add them under Git Repositories → Modernization → AI"
  warn "providers if you use AI escalation. See docs/adr/047-apme-abbenay-bundled-config.md"
  info ""
  info "Verify deployment:"
  info "  kubectl get pods -n $NAMESPACE"
  info "  kubectl get route -n $NAMESPACE"
  info ""
  info "To check status: aap-demo status"
  info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
}

# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------

_purge_apme_local_credentials() {
  local key_path="${GITHUB_APP_PRIVATE_KEY_PATH:-$HOME/.aap-demo/apme-github-app.pem}"

  if [ -f "$GITHUB_CREDS_FILE" ]; then
    rm -f "$GITHUB_CREDS_FILE"
    info "Removed $GITHUB_CREDS_FILE"
  fi
  if [ -f "$QUAY_AUTH_FILE" ]; then
    rm -f "$QUAY_AUTH_FILE"
    info "Removed $QUAY_AUTH_FILE"
  fi
  if [ -n "${key_path:-}" ] && [ -f "$key_path" ]; then
    rm -f "$key_path"
    info "Removed $key_path"
  fi
}

_should_purge_apme_credentials() {
  if [ "${APME_PURGE_CREDS:-}" = "true" ] || [ "${APME_PURGE_CREDS:-}" = "1" ]; then
    return 0
  fi
  for _arg in "$@"; do
    [ "$_arg" = "--purge-creds" ] && return 0
  done
  if [ -t 0 ] && [ "${CI:-}" != "true" ]; then
    local reply=""
    read -r -p "Remove saved GitHub credentials and private key? [y/N]: " reply
    [[ "$reply" =~ ^[Yy]$ ]]
    return $?
  fi
  return 1
}

cleanup() {
  info "Removing APME namespace and resources..."

  # Delete namespace
  kubectl delete namespace "$NAMESPACE" --ignore-not-found=true

  # Remove generated vars file
  if [ -f "$VARS_FILE" ]; then
    rm -f "$VARS_FILE"
  fi

  if _should_purge_apme_credentials "$@"; then
    _purge_apme_local_credentials
  else
    info "Preserved GitHub credentials (set APME_PURGE_CREDS=true or use --purge-creds to remove)"
  fi

  info "APME cleanup complete"
  info "To fully remove the venv: rm -rf $VENV_DIR"
}

# ---------------------------------------------------------------------------
# Main Execution
# ---------------------------------------------------------------------------

if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  return 0
fi

case "$ACTION" in
  deploy | --deploy)
    check_prerequisites
    detect_architecture
    discover_environment
    setup_venv
    _CATALOG_ORG_FROM_ENV="${APME_GITHUB_CATALOG_ORG:-${GITHUB_CATALOG_ORG:-}}"
    _GITHUB_CATALOG_ORG_CONFIRMED=false
    if [ -n "${_CATALOG_ORG_FROM_ENV:-}" ]; then
      _GITHUB_CATALOG_ORG_CONFIRMED=true
    fi
    unset GITHUB_SAVED_CATALOG_ORG
    prompt_github_token
    resolve_github_catalog_org
    prompt_apme_quay_token
    if [ "${_GITHUB_CATALOG_ORG_CONFIRMED:-false}" = true ] \
      && _github_integration_active \
      && [ -n "${APME_GITHUB_CATALOG_ORG:-}" ] \
      && [ -f "$GITHUB_CREDS_FILE" ]; then
      _persist_github_catalog_org_in_creds_file
    fi
    generate_vars_file
    deploy
    ;;

  --delete | delete | remove)
    cleanup "$@"
    ;;

  *)
    echo "Usage: $0 [deploy|--delete [--purge-creds]]"
    echo "  deploy              - Deploy APME using official welcome pack playbooks (local execution)"
    echo "  --delete            - Remove APME namespace and resources (preserve GitHub creds by default)"
    echo "  --delete --purge-creds - Also remove ~/.aap-demo/apme-eap-github-creds.yml and private key"
    exit 1
    ;;
esac
