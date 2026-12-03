#!/usr/bin/env bash
# =============================================================================
# aap-demo - AAP Deployment Tool
# =============================================================================
#
# Deploy Ansible Automation Platform 2.6 or 2.7 to OpenShift Local.
#
# Usage:
#   ./aap-demo.sh                     # Deploy selected AAP version (default: 2.7)
#   ./aap-demo.sh clean               # Remove AAP deployment
#   ./aap-demo.sh destroy             # Delete entire cluster
#   ./aap-demo.sh stop                # Stop OpenShift Local cluster
#   ./aap-demo.sh start               # Start stopped cluster
#   ./aap-demo.sh repair              # Repair after crash
#   ./aap-demo.sh setup               # Setup only (no deploy)
#   ./aap-demo.sh create              # Create cluster only
#
# Environment variables:
#   AAP_VERSION  - AAP version to deploy: 2.6 or 2.7 (default: 2.7)
#   NAMESPACE    - Kubernetes namespace (default: aap-operator)
#   QUIET        - Suppress disclaimer (true/false)
#   FORCE        - Force reinstall even if AAP exists (true/false)
#
# =============================================================================

set -e

_err() { printf '\033[0;31mERROR:\033[0m %s\n' "$*" >&2; }

trap '_err "aap-demo.sh failed unexpectedly at line $LINENO (exit code $?)"' ERR

# Resolve symlinks to get actual script directory
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ $SOURCE != /* ]] && SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"

# shellcheck source=includes/aap-demo-version.sh
source "${SCRIPT_DIR}/includes/aap-demo-version.sh"

# shellcheck source=includes/aap-demo-paths.sh
source "${SCRIPT_DIR}/includes/aap-demo-paths.sh"
# shellcheck source=includes/kubeconfig-guard.sh
source "${SCRIPT_DIR}/includes/kubeconfig-guard.sh"
# shellcheck source=includes/ao-llm.sh
source "${SCRIPT_DIR}/includes/ao-llm.sh"
# shellcheck source=includes/ao-host-ollama.sh
source "${SCRIPT_DIR}/includes/ao-host-ollama.sh"
# shellcheck source=includes/json-utils.sh
source "${SCRIPT_DIR}/includes/json-utils.sh"

# shellcheck source=includes/persistent-crio-store.sh
source "${SCRIPT_DIR}/includes/persistent-crio-store.sh"

# shellcheck source=includes/aap-readiness.sh
source "${SCRIPT_DIR}/includes/aap-readiness.sh"

# KUBECONFIG is set later by setup_kubeconfig() after argument parsing

# Recommended CRC/MicroShift version for stable deployments
# Older versions may encounter VM transport or operator catalog issues.
CRC_RECOMMENDED_VERSION="4.22"

# Minimum CRC/MicroShift version threshold for deployment
# Default: 4.22 (avoids signature validation issues)
# Override to lower value to force deployment on older versions (advanced users only)
CRC_VERSION="${CRC_VERSION:-4.22}"

# Default values
_NAMESPACE_EXPLICIT="${NAMESPACE:+true}"
NAMESPACE="${NAMESPACE:-aap-operator}"
QUIET="${QUIET:-false}"
FORCE="${FORCE:-false}"
FLEET_BACKEND="${FLEET_BACKEND:-qemu}"
_AAP_DEMO_KUBECONFIG_FROM_ENV="${KUBECONFIG+x}"

# Config file for persistent settings
AAP_DEMO_CONFIG="${AAP_DEMO_CONFIG:-$HOME/.aap-demo/config}"
AAP_DEMO_CONFIG_FILE="$AAP_DEMO_CONFIG"
export AAP_DEMO_CONFIG

# Values in the shared config are inherited by every addon. Keep credentials in
# dedicated files or one-shot process environment variables instead of making
# them persistent in this broadly readable settings file.
aap_demo_config_key_allowed() {
  case "$1" in
    *_FILE | *_PATH)
      return 0
      ;;
  esac
  local upper_key
  upper_key="$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]')"
  case "$upper_key" in
    *API_KEY* | *ACCESS_KEY* | *PRIVATE_KEY* | *TOKEN* | *PASSWORD* | *SECRET* | *CREDENTIAL*)
      return 1
      ;;
    *)
      return 0
      ;;
  esac
}

# Source config file (command-line env vars take precedence)
if [ -f "$AAP_DEMO_CONFIG" ]; then
  while IFS='=' read -r key value || [ -n "$key" ]; do
    # Skip comments and empty lines
    [[ "$key" =~ ^#.*$ || -z "$key" ]] && continue
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    aap_demo_config_key_allowed "$key" || continue
    # Only set if not already set in environment
    if [ -z "${!key+x}" ]; then
      export "$key=$value"
    fi
  done <"$AAP_DEMO_CONFIG"
fi

# shellcheck source=includes/aap-version.sh
source "${SCRIPT_DIR}/includes/aap-version.sh"
aap_demo_configure_aap_version "${AAP_VERSION:-2.7}" || exit 1

# Collection authentication environment variables
GALAXY_TOKEN_FILE="${GALAXY_TOKEN_FILE:-$HOME/.aap-demo/galaxy-token}"
PAH_CONFIG_FILE="${PAH_CONFIG_FILE:-$HOME/.aap-demo/pah-config.yml}"
SKIP_COLLECTIONS="${SKIP_COLLECTIONS:-false}"

# Infrastructure type (OpenShift Local only)
INFRA_TYPE="crc"
KUBECTL_CONTEXT=""
KUBECTL_KUBECONFIG=""

# Parse command line arguments
COMMAND=""
EXTRA_ARGS=()
V2_ARGS=()
V2_MODE=false
PENDING_FLAG=""

for arg in "$@"; do
  if [ "$V2_MODE" = true ]; then
    V2_ARGS+=("$arg")
    continue
  fi

  # Handle pending flag value
  if [ -n "$PENDING_FLAG" ]; then
    case "$PENDING_FLAG" in
      branch)
        UPDATE_BRANCH="$arg"
        ;;
      context)
        KUBECTL_CONTEXT="$arg"
        ;;
      kubeconfig)
        KUBECTL_KUBECONFIG="$arg"
        ;;
      backend)
        FLEET_BACKEND="$arg"
        ;;
    esac
    PENDING_FLAG=""
    continue
  fi

  # shellcheck disable=SC2221,SC2222
  case "$arg" in
    --branch=*)
      UPDATE_BRANCH="${arg#*=}"
      ;;
    --branch)
      PENDING_FLAG="branch"
      ;;
    --context=*)
      KUBECTL_CONTEXT="${arg#*=}"
      ;;
    --context)
      PENDING_FLAG="context"
      ;;
    --kubeconfig=*)
      KUBECTL_KUBECONFIG="${arg#*=}"
      ;;
    --kubeconfig)
      PENDING_FLAG="kubeconfig"
      ;;
    --backend=*)
      FLEET_BACKEND="${arg#*=}"
      ;;
    --backend)
      PENDING_FLAG="backend"
      ;;
    deploy | deploy-all | repair | trust-ca | clean | stop | start | setup | create | storage | watch | status | update | config | redeploy | redeploy-all | redhat-status | rh-status | kubeconfig | ssh | idle | diagnose | must-gather | enable | disable | wire | keycloak | v2 | version | help | --help | -h | --version | -V)
      case "$arg" in
        --version | -V) COMMAND="version" ;;
        keycloak)
          if [ -z "$COMMAND" ]; then COMMAND="keycloak"; else EXTRA_ARGS+=("$arg"); fi
          ;;
        --help | -h)
          if [ "$COMMAND" = "enable" ]; then
            EXTRA_ARGS+=("$arg")
          else
            COMMAND="help"
          fi
          ;;
        v2)
          COMMAND="v2"
          V2_MODE=true
          ;;
        *) COMMAND="$arg" ;;
      esac
      ;;
    fleet)
      # fleet is both a command and an addon name. enable/disable must keep it
      # as an addon; otherwise the token overwrites the command.
      if [ "$COMMAND" = "enable" ] || [ "$COMMAND" = "disable" ]; then
        EXTRA_ARGS+=("$arg")
      elif [ -n "$COMMAND" ]; then
        echo "Unknown argument for '$COMMAND': $arg"
        echo "Run '$0 help' for usage"
        exit 1
      else
        COMMAND="fleet"
      fi
      ;;
    destroy)
      # Fleet owns destroy as a subcommand; otherwise destroy is top-level.
      if [ "$COMMAND" = "fleet" ]; then
        EXTRA_ARGS+=("$arg")
      elif [ -n "$COMMAND" ]; then
        echo "Unknown argument for '$COMMAND': $arg"
        echo "Run '$0 help' for usage"
        exit 1
      else
        COMMAND="$arg"
      fi
      ;;
    --ai | --reset | --skip-cache | --force | --refresh-catalog | --purge-data | --purge-creds | --no-import)
      # Flags for diagnose --ai, destroy --reset, addon deploy.sh options.
      # --no-import is forwarded to Python for: enable fleet --backend kube-native
      EXTRA_ARGS+=("$arg")
      ;;
    add | remove | list)
      # Subcommand args for fleet command
      EXTRA_ARGS+=("$arg")
      ;;
    fleet | mcp-server | portal | portal-operator | setup-pah | ao | ao-eap | ao-pr-testing | apme-eap | local-cache | product-demos-base | product-demos | product-demo-linux | product-demo-windows | product-demo-network | product-demo-cloud | product-demo-openshift | product-demo-satellite | opa | ollama | keycloak | eda-playground)
      # Addon names for enable/disable commands
      EXTRA_ARGS+=("$arg")
      ;;
    save | load | clear)
      if [ "$COMMAND" = "enable" ] || [ "$COMMAND" = "disable" ]; then
        EXTRA_ARGS+=("$arg")
      else
        echo "Unknown argument: $arg" >&2
        echo "Run 'aap-demo help' for usage" >&2
        exit 1
      fi
      ;;
    true | false)
      # Boolean args for idle command
      EXTRA_ARGS+=("$arg")
      ;;
    github)
      # Pass-through arg for config command
      EXTRA_ARGS+=("$arg")
      ;;
    *=*)
      # Handle KEY=VALUE arguments
      # shellcheck disable=SC2163
      export "$arg"
      ;;
    *)
      # Commands that accept arbitrary args
      if [ "$COMMAND" = "must-gather" ] || [ "$COMMAND" = "clean" ] || [ "$COMMAND" = "fleet" ] || [ "$COMMAND" = "keycloak" ] || [ "$COMMAND" = "storage" ]; then
        EXTRA_ARGS+=("$arg")
      elif [ -n "$COMMAND" ]; then
        echo "Unknown argument for '$COMMAND': $arg"
        echo "Run '$0 help' for usage"
        exit 1
      else
        echo "Unknown argument: $arg"
        echo "Run '$0 help' for usage"
        exit 1
      fi
      ;;
  esac
done

# Check for unprocessed pending flag
if [ -n "$PENDING_FLAG" ]; then
  echo "ERROR: --$PENDING_FLAG requires a value"
  exit 1
fi

# --skip-cache is accepted as a deploy optimization flag as well as for the
# destroy command. Keep the setting in the environment so child addon scripts
# inherit the same behavior.
for _arg in "${EXTRA_ARGS[@]}"; do
  if [ "$_arg" = "--skip-cache" ]; then
    AAP_DEMO_SKIP_CACHE=true
    export AAP_DEMO_SKIP_CACHE
  fi
done

# Fleet VMs and the host-side image cache are deferred from the Windows build.
# Keep the Linux/macOS Bash behavior unchanged.
case "$(uname -s)" in
  MINGW* | MSYS* | CYGWIN*)
    AAP_DEMO_SKIP_CACHE=true
    _DESTROY_SKIP_CACHE=true
    export AAP_DEMO_SKIP_CACHE
    ;;
esac

# Load infrastructure abstraction layer
source "${SCRIPT_DIR}/includes/infra-api.sh"
# shellcheck source=includes/ingress-ca-trust.sh
source "${SCRIPT_DIR}/includes/ingress-ca-trust.sh"

# -----------------------------------------------------------------------------
# Prerequisite Checks
# -----------------------------------------------------------------------------

check_kubectl() {
  if command -v kubectl &>/dev/null && kubectl version --client &>/dev/null; then
    return 0
  fi

  # OpenShift Local / MicroShift hosts often have oc but not kubectl (common on Windows).
  if command -v oc &>/dev/null; then
    kubectl() {
      oc "$@"
    }
    export -f kubectl
    return 0
  fi

  if command -v crc &>/dev/null; then
    local _crc_oc_path
    _crc_oc_path=$(crc oc-env 2>/dev/null | grep 'PATH=' | sed 's/.*PATH="\([^:]*\):.*/\1/' | head -1)
    if [ -n "$_crc_oc_path" ] && [ -d "$_crc_oc_path" ] && [ -x "$_crc_oc_path/oc" ]; then
      export PATH="$_crc_oc_path:$PATH"
      kubectl() {
        oc "$@"
      }
      export -f kubectl
      return 0
    fi
  fi

  _err "kubectl not found"
  echo ""
  echo "Install kubectl or the OpenShift CLI (oc):"
  echo ""
  case "$(uname -s)" in
    Darwin)
      echo "  # macOS (Homebrew)"
      echo "  brew install kubectl"
      echo ""
      echo "  # macOS (manual)"
      if [ "$(uname -m)" = "arm64" ]; then
        echo "  curl -LO https://dl.k8s.io/release/\$(curl -L -s https://dl.k8s.io/release/stable.txt)/bin/darwin/arm64/kubectl"
      else
        echo "  curl -LO https://dl.k8s.io/release/\$(curl -L -s https://dl.k8s.io/release/stable.txt)/bin/darwin/amd64/kubectl"
      fi
      echo "  chmod +x kubectl && sudo mv kubectl /usr/local/bin/"
      ;;
    MINGW* | MSYS* | CYGWIN*)
      echo "  winget install --id RedHat.OpenShift-Client -e --source winget"
      echo "  # oc works as kubectl for aap-demo commands"
      ;;
    *)
      echo "  # Linux"
      echo "  sudo dnf install kubectl"
      echo "  OR"
      echo "  curl -LO https://dl.k8s.io/release/\$(curl -L -s https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl"
      echo "  chmod +x kubectl && sudo mv kubectl /usr/local/bin/"
      ;;
  esac
  echo ""
  echo "Or download from: https://kubernetes.io/docs/tasks/tools/"
  return 1
}

# jq is required by the Bash deploy and addon wiring paths. Keep this check
# Windows-only here so Linux and macOS retain their existing prerequisite flow.
check_jq_windows() {
  case "$(uname -s)" in
    MINGW* | MSYS* | CYGWIN*)
      if command -v jq &>/dev/null; then
        return 0
      fi
      _err "jq not found"
      echo ""
      echo "Install jq from PowerShell or Git Bash with:"
      echo "  winget install --id jqlang.jq -e --source winget"
      echo ""
      return 1
      ;;
  esac
  return 0
}

# Demo provisioning/imports use Python. Keep this check Windows-only so Linux
# and macOS retain their existing optional-runtime behavior.
check_python_windows() {
  case "$(uname -s)" in
    MINGW* | MSYS* | CYGWIN*)
      local _python
      for _python in python3 python py; do
        if command -v "$_python" &>/dev/null \
          && "$_python" -c 'import sys' &>/dev/null 2>&1; then
          return 0
        fi
      done
      _err "Python runtime not found"
      echo ""
      echo "Install Python from PowerShell or Git Bash with:"
      echo "  winget install --id Python.Python.3.12 -e --source winget"
      echo ""
      return 1
      ;;
  esac
  return 0
}

reject_windows_deferred_addon() {
  local _addon="${1:-}"
  case "$(uname -s)" in
    MINGW* | MSYS* | CYGWIN*)
      case "$_addon" in
        fleet | local-cache)
          _err "Addon '$_addon' is disabled on Windows for now"
          return 1
          ;;
      esac
      ;;
  esac
  return 0
}

# -----------------------------------------------------------------------------
# Infrastructure Type Handling
# -----------------------------------------------------------------------------

# Setup KUBECONFIG based on infrastructure type.
# Refuse a remote current context before any API call. oc login rewrites this
# file when the shell exports it, and cluster-info would otherwise succeed.
setup_kubeconfig() {
  check_kubectl || exit 1
  # Apply --kubeconfig override first (takes precedence)
  if [ -n "$KUBECTL_KUBECONFIG" ]; then
    if [ ! -f "$KUBECTL_KUBECONFIG" ]; then
      echo "ERROR: Kubeconfig file not found: $KUBECTL_KUBECONFIG"
      exit 1
    fi
    export KUBECONFIG="$KUBECTL_KUBECONFIG"
  else
    mkdir -p "$AAP_DEMO_DIR"
    KUBECONFIG="$(aap_demo_resolve_kubeconfig)"
    export KUBECONFIG
  fi

  # Apply context override if specified
  if [ -n "$KUBECTL_CONTEXT" ]; then
    if ! kubectl config use-context "$KUBECTL_CONTEXT" >/dev/null 2>&1; then
      echo "ERROR: Context '$KUBECTL_CONTEXT' not found"
      echo ""
      echo "Available contexts:"
      kubectl config get-contexts -o name 2>/dev/null | sed 's/^/  /' || echo "  (none)"
      exit 1
    fi
  fi

  if ! aap_demo_reject_remote_kubeconfig; then
    exit 1
  fi

  # Refresh from the VM only after the current context is local. A reachable
  # remote context used to skip this refresh and keep the remote target.
  if [ -z "$KUBECTL_KUBECONFIG" ]; then
    if ! kubectl cluster-info --request-timeout=3s &>/dev/null 2>&1; then
      # Ensure infra backend is loaded to set CRC_SSH_KEY
      _infra_ensure_backend 2>/dev/null || true
      if [ -n "$CRC_SSH_KEY" ]; then
        if ssh -p 2222 -i "$CRC_SSH_KEY" \
          -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
          -o ConnectTimeout=2 -o BatchMode=yes \
          core@127.0.0.1 'sudo cat /var/lib/microshift/resources/kubeadmin/kubeconfig' \
          >"${AAP_DEMO_KUBECONFIG}.tmp" 2>/dev/null; then
          mv "${AAP_DEMO_KUBECONFIG}.tmp" "$AAP_DEMO_KUBECONFIG"
          chmod 600 "$AAP_DEMO_KUBECONFIG"
          export KUBECONFIG="$AAP_DEMO_KUBECONFIG"
          # The VM kubeconfig can be valid while leaving current-context
          # empty. Select the local context explicitly so kubectl does not
          # silently fall back to localhost:8080.
          if kubectl config get-contexts -o name 2>/dev/null | grep -Fxq "aap-demo"; then
            kubectl config use-context "aap-demo" >/dev/null 2>&1 || true
          fi
          if ! aap_demo_reject_remote_kubeconfig; then
            exit 1
          fi
        else
          rm -f "${AAP_DEMO_KUBECONFIG}.tmp"
        fi
      fi
    fi
  fi

  # A kubeconfig supplied by the VM may already be reachable but still have
  # no selected context. Repair that state on every default local invocation.
  if [ -z "$KUBECTL_KUBECONFIG" ] \
    && kubectl config get-contexts -o name 2>/dev/null | grep -Fxq "aap-demo"; then
    kubectl config use-context "aap-demo" >/dev/null 2>&1 || true
  fi

  if [ -z "$KUBECTL_KUBECONFIG" ]; then
    aap_demo_offer_kubeconfig_shell_setup "$QUIET" "$_AAP_DEMO_KUBECONFIG_FROM_ENV"
  fi
}

# Verify cluster state
verify_cluster_type() {
  local state
  state=$(infra_get_state)
  if [ "$state" = "not_created" ]; then
    echo "WARNING: No cluster exists"
    echo "  Run 'aap-demo create' first"
    echo ""
  elif [ "$state" = "stopped" ]; then
    echo "WARNING: Cluster exists but is stopped"
    echo "  Run 'crc start' to start it"
    echo ""
  fi
  return 0
}

# -----------------------------------------------------------------------------
# Help
# -----------------------------------------------------------------------------
# One-line addon blurbs already documented in help. Names with no blurb are
# still printed from AVAILABLE_ADDONS so the catalog cannot drift.
_help_addon_summary() {
  case "$1" in
    fleet)
      printf '%s\n' "Managed nodes for demos (requires AAP)"
      ;;
    mcp-server)
      printf '%s\n' "MCP server for AI assistants (required by ao)"
      ;;
    portal)
      printf '%s\n' "Self-Service Portal (Helm; auto-detects arm64 vs amd64). Requires AAP 2.6+ and registry.redhat.io credentials (Helm auto-installed if missing)"
      ;;
    portal-operator)
      printf '%s\n' "AAP Automation Portal Operator (Technology Preview, AMD64 only)"
      ;;
    setup-pah)
      printf '%s\n' "Configure Private Automation Hub remotes and credentials"
      ;;
    ao)
      printf '%s\n' "Automation Orchestrator (prompts for LLM or no LLM)"
      ;;
    ao-pr-testing)
      printf '%s\n' "PR validation workflow and read-only OpenShift MCP (requires ao)"
      ;;
    local-cache)
      printf '%s\n' "Cache container images locally (~30GB). save, load, or clear"
      ;;
    keycloak)
      printf '%s\n' "Keycloak OIDC provider for local AAP and AO authentication tests"
      ;;
    *) ;;
  esac
}

_help_print_addons() {
  local addon summary
  local -a help_addons=()
  read -r -a help_addons <<<"${AVAILABLE_ADDONS-}"
  for addon in "${help_addons[@]}"; do
    [ -z "$addon" ] && continue
    summary="$(_help_addon_summary "$addon")"
    if [ -n "$summary" ]; then
      printf '  %-24s %s\n' "$addon" "$summary"
    else
      printf '  %s\n' "$addon"
    fi
  done
}

show_welcome() {
  cat <<EOF
aap-demo - Deploy AAP $AAP_VERSION to OpenShift Local

Usage: aap-demo [options] <command>

Cluster
  create            Create the OpenShift Local cluster
  start             Start a stopped cluster
  stop              Stop the cluster
  ssh               SSH into the cluster node

AAP
  deploy            Deploy AAP $AAP_VERSION
  status            Show cluster and AAP status
  idle              Scale AAP down or up

  storage [DISK] [PV]  Show or change the VM disk and persistent-volume size
  destroy            Delete the local cluster

Health
  diagnose          Check environment health

Fleet
  enable fleet       Enable Fleet managed VMs; QEMU can download a CentOS image
  fleet               Manage Fleet node VMs (--backend qemu|kube-native|all)

Addons
  enable            Enable an addon
  fleet             Manage fleet node VMs

Examples
  aap-demo create
  aap-demo deploy
  aap-demo status

Run 'aap-demo help' for the full command reference.
EOF
}

show_help() {
  cat <<EOF
aap-demo - Deploy AAP $AAP_VERSION to OpenShift Local

Usage: aap-demo [options] <command>

Cluster
  create            Create the OpenShift Local cluster
  start             Start a stopped cluster (re-applies CoreDNS config)
  stop              Stop the cluster
  ssh               SSH into the cluster node
  destroy           Delete the local cluster
  repair            Repair the cluster after a crash
  trust-ca          Repair ingress certificate trust only
  setup             Run setup only (storage, CoreDNS)
  kubeconfig        Extract and merge kubeconfig
  redeploy-all      Destroy the cluster and redeploy fresh

COMMANDS (all infrastructure types):
    deploy          Deploy AAP $AAP_VERSION (operator + CR)
    status          Show cluster and AAP status
    clean           Remove AAP deployment
    watch           Watch AAP deployment status
    redeploy        Clean AAP and redeploy
    idle [true|false] Scale down/up AAP to save resources
                    No arg: show current state
                    true:   scale down all components
                    false:  scale up all components
    diagnose [--ai] Check environment health and identify common issues
                    Checks: cluster, storage, SCCs, pods, PVCs, DNS
                    --ai: analyze issues with Claude AI (requires 'claude' CLI)
    must-gather [dir] Collect AAP and cluster diagnostics
                    Uses AAP must-gather image for AAP-specific collection
                    Output saved to must-gather.local.<timestamp> (or specified dir)
    v2 [args...]     Run the Python v2 CLI (for example: aap-demo.sh v2 deploy)
    enable [addon]  Enable an addon (fleet, olm, console, registry, mcp-server, portal)
                    Fleet backends: --backend qemu|kube-native
                    --no-import with --backend kube-native skips AAP registration
    disable [addon] Disable an addon
                    Fleet: --backend kube-native delegates to the Python addon
    fleet --backend qemu|kube-native|all <action>
    fleet add [N] --image <path>  Create N managed RHEL VMs (requires: enable fleet)
    fleet remove [N|name]  Remove last N VMs or a specific VM by name
    fleet list             List running fleet node VMs
    fleet destroy          Remove all VMs and AAP resources
    (legacy Bash v1; local QEMU VMs only)
    Kubernetes-native fleet: aap-demo fleet list (Kubernetes pod-backed nodes)
    enable [addon]  Enable an addon (ao, ao-pr-testing, mcp-server, opa, portal, portal-operator, setup-pah, product-demos, local-cache, ollama, keycloak, fleet, eda-playground)
                    portal-operator is Technology Preview and AMD64 only
                    eda-playground: EDA Playground for testing event-driven integrations
    keycloak configure [--target aap|ao|all] [--map-groups] [--apply]
                    Configure Keycloak OIDC consumers; dry-run unless --apply
                    --map-groups aligns Keycloak groups with AAP roles and AO groups
    disable [addon] Disable an addon
                    local-cache: Cache container images locally (~30GB).
                    Saves images from a running cluster for fast reloads.
                    Usage: enable local-cache [save|load|clear]
    redhat-status   Check Red Hat registry status (alias: rh-status)
    config          Configure aap-demo settings
    update          Pull latest code and reinstall
    version         Show aap-demo version and build timestamp
    help            Show this help

COMMANDS:
    create          Create OpenShift Local cluster
                    Interactive runs also ask for disk and persistent-volume size
    storage [DISK_GB] [PV_GB]
                    Show or change the OpenShift Local disk and persistent-volume pool
                    Disk must be at least 31GB and the PV pool at least 15GB
                    Example: aap-demo storage 160 100
    destroy [--reset] [--skip-cache] Delete local cluster (--reset also clears config)
    stop            Stop local cluster gracefully
    start           Start stopped cluster (re-applies CoreDNS config)
    ssh             SSH into cluster node
    repair          Repair cluster after crash
    trust-ca        Repair ingress certificate trust only
    setup           Run setup only (storage, coredns)
    kubeconfig      Extract and merge kubeconfig
    redeploy-all    Destroy cluster and redeploy fresh

ENVIRONMENT:
    AAP_VERSION=2.6|2.7  AAP version to deploy (default: 2.7)
    CRC_DISK            VM disk size in GiB (default: 120, minimum 31)
    CRC_PV_SIZE         Persistent-volume pool in GiB (default: 70, minimum 15, must be < CRC_DISK)
    QUIET=true          Skip the CPU, memory, and storage prompts
    AAP_DEMO_ANSIBLE    Use Ansible by default (true/false)
    AAP_PERSISTENT_IMAGE_STORE=true
                        Keep CRI-O image storage on a persistent qcow2 disk
                        (Linux/libvirt only; macOS uses the OCI image cache)
    AAP_IMAGE_STORE_DISK Path to the persistent image disk
    AAP_IMAGE_STORE_SIZE_GB  Persistent disk size (default: 60)
    AAP_IMAGE_STORE_FORMAT=true
                        Explicitly format a blank persistent disk once
    FLEET_IMAGE         Local QCOW2 path or http(s) URL used by Fleet
    FLEET_IMAGE_URL     Download this URL when FLEET_IMAGE is unset
    FLEET_DOWNLOAD_IMAGE=true
                        Download CentOS Stream 9 GenericCloud for this architecture
    FLEET_IMAGE_SHA256  SHA256 to require before accepting a downloaded QCOW2

EXAMPLES:
    aap-demo create                              # Create OpenShift Local cluster
    aap-demo storage                             # Show disk and persistent-volume size
    aap-demo storage 160 100                     # Set a 160GB disk and 100GB PV pool
    aap-demo deploy                              # Deploy AAP $AAP_VERSION
    aap-demo enable fleet                            # Enable QEMU fleet and bring in a QCOW2
    FLEET_DOWNLOAD_IMAGE=true aap-demo enable fleet  # Download CentOS Stream 9 without prompting
    aap-demo fleet add 3 --image ~/rhel9.qcow2       # Create 3 managed VMs from a local image
    aap-demo fleet list                          # Show running fleet nodes
    aap-demo status                              # Show cluster and AAP status
    aap-demo stop                                # Stop cluster
    aap-demo start                               # Start stopped cluster
    aap-demo ssh                                 # SSH into cluster node
    aap-demo enable setup-pah                    # Configure Private Automation Hub remotes
Health
  diagnose          Check environment health
  must-gather       Collect AAP and cluster diagnostics
  redhat-status     Check Red Hat registry status

Addons
  enable            Enable an addon
  disable           Disable an addon
  fleet             Manage fleet node VMs
  keycloak          Configure Keycloak OIDC for AAP and AO
  eda-playground    EDA Playground for testing event-driven integrations

Other
  config            Configure aap-demo settings
  update            Pull latest code and reinstall
  v2 [args...]      Run the Python v2 CLI (for example: aap-demo v2 deploy)
  version           Show version and build timestamp
  help              Show this help

Options
  --kubeconfig=FILE   Path to kubeconfig file (default: ~/.aap-demo/kubeconfig.microshift)
  --context=NAME      kubectl context to use (default: current context)
  --backend=NAME      Fleet backend: qemu, kube-native, or all

Environment
  NAMESPACE=<name>    Kubernetes namespace (default: aap-operator)
  QUIET=true          Suppress the disclaimer
  FORCE=true          Force reinstall even if AAP exists
  AAP_VERSION=2.6|2.7 AAP version to deploy (default: 2.7)
  AAP_DEMO_ALLOW_REMOTE_KUBECONFIG=true
                      Allow a remote kubeconfig context. Default is to
                      refuse, so oc login cannot retarget deploy or enable.
  AAP_DEMO_ANSIBLE    Use Ansible by default (true/false)
  AAP_PERSISTENT_IMAGE_STORE=true
                      Keep CRI-O image storage on a persistent qcow2 disk
                      (Linux/libvirt only; macOS uses the OCI image cache)
  AAP_IMAGE_STORE_DISK Path to the persistent image disk
  AAP_IMAGE_STORE_SIZE_GB  Persistent disk size (default: 60)
  AAP_IMAGE_STORE_FORMAT=true
                      Explicitly format a blank persistent disk once

Notes
  idle                No argument shows state; true scales down; false scales up
  diagnose            Checks cluster, storage, SCCs, pods, PVCs, and DNS
  diagnose --ai       AI analysis (Cursor Agent, Cursor CLI, or Claude CLI)
                      AAP_DIAGNOSE_AI_BACKEND=embedded|cursor|claude|auto
  must-gather [dir]   Uses the AAP must-gather image. Output is
                      must-gather.local.<timestamp>, or the directory given
  destroy             --reset also clears config; --skip-cache skips the image cache
  fleet               add, list, remove, destroy
                      --backend qemu|kube-native|all
                      add [N] --image <path> creates N RHEL VMs (requires: enable fleet)
                      (legacy Bash v1; local QEMU VMs only)
                      Kubernetes-native fleet: aap-demo fleet list (Kubernetes pod-backed nodes)
                      --no-import with --backend kube-native skips AAP registration
                      disable --backend kube-native delegates to the Python addon
  local-cache         save, load, or clear. Saves images from a running cluster
  keycloak configure  [--target aap|ao|all] [--map-groups] [--apply]
                      Dry-run unless --apply
                      --map-groups aligns Keycloak groups with AAP roles and AO groups
  aliases             deploy-all = deploy, rh-status = redhat-status

Available addons
EOF
  _help_print_addons
  cat <<EOF

Examples
  aap-demo create
  aap-demo deploy
  aap-demo status
  aap-demo enable portal
  aap-demo idle true

Requirements
  - OpenShift Local — https://console.redhat.com/openshift/create/local
  - On Linux: libvirt-daemon, libvirt-daemon-driver-storage, qemu-kvm

  For all deployments:
  - kubectl
  - Pull secret at ~/.aap-demo/pull-secret.txt (from console.redhat.com)
EOF
}

# -----------------------------------------------------------------------------
# Pull Secret Selection
# -----------------------------------------------------------------------------
determine_pull_secret() {
  for path in "${PULL_SECRET_PATH:-}" "$HOME/.aap-demo/pull-secret" "$HOME/.aap-demo/pull-secret.txt" "$HOME/.aap-demo/pull-secret.json"; do
    if [ -n "$path" ] && [ -f "$path" ]; then
      echo "$path"
      return
    fi
  done
}

# -----------------------------------------------------------------------------
# Commands
# -----------------------------------------------------------------------------

cmd_repair() {
  NAMESPACE="${NAMESPACE:-aap-operator}"
  export KUBECONFIG="${KUBECONFIG:-$(aap_demo_resolve_kubeconfig)}"

  echo "Running repair..."
  echo ""

  _grant_sccs "$NAMESPACE"

  verify_coredns

  install_ingress_ca_trust

  local _problem_pods
  _problem_pods=$(kubectl get pods -n "$NAMESPACE" --no-headers 2>/dev/null | grep -E "CrashLoopBackOff|Error|ImagePullBackOff" | awk '{print $1}' || true)
  if [ -n "$_problem_pods" ]; then
    echo "  Restarting problem pods..."
    while IFS= read -r pod; do
      [ -z "$pod" ] && continue
      kubectl delete pod "$pod" -n "$NAMESPACE" 2>/dev/null || true
    done <<<"$_problem_pods"
  fi

  echo ""
  echo "✓ In-cluster repair complete"
  echo ""
  echo "If issues persist (ImagePullBackOff, NFS/storage, wedged VM):"
  echo "  crc stop && crc start"
}

cmd_trust_ca() {
  NAMESPACE="${NAMESPACE:-aap-operator}"
  export KUBECONFIG="${KUBECONFIG:-$(aap_demo_resolve_kubeconfig)}"
  fix_ingress_ca_trust
}

# Shared function: display cluster info for warnings
# shellcheck disable=SC2120
_show_cluster_info() {
  local _CLUSTER _API _AAP_COUNT _POD_COUNT
  _CLUSTER=$(kubectl config current-context 2>/dev/null) || _CLUSTER="unknown"
  _API=$(kubectl cluster-info --request-timeout=2s 2>/dev/null | head -1 | sed 's/.*is running at //' | sed 's/\x1b\[[0-9;]*m//g') || _API="unknown"
  _AAP_COUNT=$(kubectl get aap -n "${NAMESPACE:-aap-operator}" --no-headers --request-timeout=2s 2>/dev/null | wc -l | tr -d ' ') || _AAP_COUNT="0"
  _POD_COUNT=$(kubectl get pods -A --no-headers --request-timeout=2s 2>/dev/null | wc -l | tr -d ' ') || _POD_COUNT="0"

  echo "  Infra:            crc"
  echo "  Cluster Context:  ${_CLUSTER}"
  echo "  API Server:       ${_API}"
  echo "  Namespace:        ${NAMESPACE:-aap-operator}"
  echo "  AAP Instances:    ${_AAP_COUNT}"
  if [ -n "${1:-}" ]; then
    echo "  Total Pods:       ${_POD_COUNT}"
  fi
  return 0
}

# Prune unused container images on cluster VM
_prune_unused_images() {

  _infra_ensure_backend 2>/dev/null || return 0

  echo ""
  echo "Pruning unused container images..."
  local _prune_output
  _prune_output=$(infra_exec_cmd bash -c 'sudo crictl rmi --prune 2>&1' 2>/dev/null) || _prune_output=""
  local _pruned
  _pruned=$(echo "$_prune_output" | grep -ci "deleted" 2>/dev/null) || _pruned=0

  if [ "$_pruned" -gt 0 ] 2>/dev/null; then
    echo "  ✓ Pruned ${_pruned} unused images"
  else
    echo "  ✓ No unused images to prune"
  fi
}

# Check disk space on the CRC VM
# Warns at >80% usage, errors at >95%
_check_disk_space() {

  _infra_ensure_backend 2>/dev/null || return 0

  local disk_usage=""
  disk_usage=$(infra_exec_cmd bash -c "df /var --output=pcent 2>/dev/null | tail -1 | tr -d ' %'" 2>/dev/null) || true

  if [ -z "$disk_usage" ]; then
    return 0
  fi

  if [ "$disk_usage" -ge 95 ] 2>/dev/null; then
    echo ""
    echo "ERROR: Cluster VM disk is ${disk_usage}% full"
    echo ""
    echo "  Free space by pruning unused container images:"
    echo "    aap-demo ssh"
    echo "    sudo crictl rmi --prune"
    echo ""
    echo "  Or destroy and recreate with a larger disk:"
    echo "    aap-demo destroy && aap-demo create"
    return 1
  elif [ "$disk_usage" -ge 80 ] 2>/dev/null; then
    echo ""
    printf "  \033[1;33mWARNING: Cluster VM disk is ${disk_usage}%% full\033[0m\n"
    echo "  Consider pruning unused images: aap-demo ssh && sudo crictl rmi --prune"
    echo ""
  fi
  return 0
}

# Verify cluster is accessible — used before deploy, enable, and other cluster operations
_verify_crc_version() {
  # Check that the installed CRC version matches the required version
  local installed_version

  # Get installed CRC version from status
  local _crc_status_json
  _crc_status_json=$(crc status -o json 2>/dev/null || echo '{}')
  installed_version=$(aap_demo_json_value openshiftVersion "$_crc_status_json" 2>/dev/null \
    | grep -oE '^[0-9]+\.[0-9]+' || echo "")

  if [ -z "$installed_version" ]; then
    echo ""
    echo "ERROR: Could not detect CRC version"
    echo ""
    echo "Ensure CRC cluster is created and running:"
    echo "  aap-demo create"
    echo ""
    echo "Or bypass version check with explicit override:"
    echo "  CRC_VERSION=4.22 aap-demo deploy"
    echo ""
    return 1
  fi

  # Parse major.minor from installed version
  local major="${installed_version%%.*}"
  local minor="${installed_version#*.}"
  minor="${minor%%.*}" # Handle 4.22.5 → 4.22

  # Parse major.minor from required version (CRC_VERSION)
  local req_major="${CRC_VERSION%%.*}"
  local req_minor="${CRC_VERSION#*.}"
  req_minor="${req_minor%%.*}" # Handle 4.22.5 → 4.22

  # Always warn when the actual cluster is below the recommended version,
  # including when an advanced CRC_VERSION override allows deployment.
  local recommended_major="${CRC_RECOMMENDED_VERSION%%.*}"
  local recommended_minor="${CRC_RECOMMENDED_VERSION#*.}"
  recommended_minor="${recommended_minor%%.*}"
  if [ "$major" -lt "$recommended_major" ] \
    || { [ "$major" -eq "$recommended_major" ] && [ "$minor" -lt "$recommended_minor" ]; }; then
    echo ""
    echo "WARNING: CRC/MicroShift version is below the recommended version"
    echo "  Recommended: $CRC_RECOMMENDED_VERSION or newer"
    echo "  Installed: $installed_version"
    echo "  You may encounter deployment or VM stability issues on older versions."
    echo "  Download latest CRC: https://console.redhat.com/openshift/create/local"
    echo ""
  fi

  # Reject if installed < CRC_VERSION (same logic as needs_signature_policy_relaxation)
  if [ "$major" -lt "$req_major" ] || { [ "$major" -eq "$req_major" ] && [ "$minor" -lt "$req_minor" ]; }; then
    echo ""
    echo "ERROR: CRC version too old"
    echo "  Required: $CRC_VERSION or newer"
    echo "  Installed: $installed_version"
    echo ""
    echo "MicroShift 4.22+ is required to avoid signature validation issues with the operator catalog."
    echo ""
    echo "To fix:"
    echo "  1. Delete the current cluster: aap-demo destroy"
    echo "  2. Download latest CRC: https://console.redhat.com/openshift/create/local"
    echo "  3. Install and create new cluster: aap-demo create"
    echo ""
    echo "Or override the version check: CRC_VERSION=$installed_version aap-demo deploy"
    echo ""
    return 1
  fi

  return 0
}

_verify_cluster() {
  setup_kubeconfig
  if kubectl cluster-info &>/dev/null 2>&1; then
    return 0
  fi

  # Cluster not accessible — try to recover
  local cluster_state
  cluster_state=$(infra_get_state 2>/dev/null || echo "not_created")

  if [ "$cluster_state" = "stopped" ]; then
    echo "Cluster is stopped. Starting..."
    _start_crc_cluster
    setup_kubeconfig
    if kubectl cluster-info &>/dev/null 2>&1; then
      return 0
    fi
  elif [ "$cluster_state" = "not_created" ]; then
    echo ""
    echo "No cluster found."
    echo ""
    if [ -t 0 ]; then
      printf "Create one now? [Y/n]: "
      read -t 15 -r _create_choice || true
      if [ -z "$_create_choice" ] || [[ "$_create_choice" =~ ^[Yy] ]]; then
        cmd_create || return 1
        setup_kubeconfig
        if kubectl cluster-info &>/dev/null 2>&1; then
          return 0
        fi
      fi
    else
      echo "  Run: aap-demo create"
    fi
  fi

  echo ""
  echo "ERROR: Cluster is not accessible"
  echo "  Run: aap-demo create   # Create a new cluster"
  echo "  Run: crc start    # Start a stopped cluster"
  echo "  Run: aap-demo status   # Check cluster status"
  return 1
}

# Wait for MicroShift's OVN components before starting OLM/AAP installation.
# The Kubernetes API can be reachable while the node CNI is still unhealthy,
# which leaves newly-created operator pods stuck in ContainerCreating.
_wait_for_ovn_ready() {
  local ovn_namespace="openshift-ovn-kubernetes"
  local timeout="${AAP_OVN_TIMEOUT:-180}"
  local interval=5
  local elapsed=0
  local node_desired node_ready master_desired master_ready

  if ! kubectl get namespace "$ovn_namespace" &>/dev/null; then
    echo ""
    echo "ERROR: OVN namespace '$ovn_namespace' was not found"
    echo "  The cluster network is not ready for AAP deployment."
    return 1
  fi

  echo "Waiting for OVN networking to become ready..."
  while [ "$elapsed" -lt "$timeout" ]; do
    node_desired=$(kubectl get daemonset ovnkube-node -n "$ovn_namespace" \
      -o jsonpath='{.status.desiredNumberScheduled}' 2>/dev/null || echo "")
    node_ready=$(kubectl get daemonset ovnkube-node -n "$ovn_namespace" \
      -o jsonpath='{.status.numberReady}' 2>/dev/null || echo "")
    master_desired=$(kubectl get daemonset ovnkube-master -n "$ovn_namespace" \
      -o jsonpath='{.status.desiredNumberScheduled}' 2>/dev/null || echo "")
    master_ready=$(kubectl get daemonset ovnkube-master -n "$ovn_namespace" \
      -o jsonpath='{.status.numberReady}' 2>/dev/null || echo "")

    if [ "$node_desired" -gt 0 ] 2>/dev/null \
      && [ "$node_ready" -eq "$node_desired" ] 2>/dev/null \
      && [ "$master_desired" -gt 0 ] 2>/dev/null \
      && [ "$master_ready" -eq "$master_desired" ] 2>/dev/null; then
      echo "  ✓ OVN networking is ready"
      return 0
    fi

    printf "  Waiting for OVN... node %s/%s, master %s/%s (%ss/%ss)\n" \
      "${node_ready:-0}" "${node_desired:-0}" \
      "${master_ready:-0}" "${master_desired:-0}" "$elapsed" "$timeout"
    sleep "$interval"
    elapsed=$((elapsed + interval))
  done

  echo ""
  echo "ERROR: OVN networking was not ready after ${timeout}s"
  echo "  Check: kubectl get pods -n ${ovn_namespace} -o wide"
  echo "  Check: kubectl get events -n ${ovn_namespace} --sort-by=.lastTimestamp"
  kubectl get daemonset ovnkube-node ovnkube-master -n "$ovn_namespace" 2>/dev/null || true
  kubectl get pods -n "$ovn_namespace" -o wide 2>/dev/null || true
  return 1
}

cmd_clean() {
  setup_kubeconfig
  _clean_operator
}

_clean_operator() {
  local ns="${NAMESPACE:-aap-operator}"

  echo ""
  printf "\033[1maap-demo clean\033[0m - Removing AAP operator deployment...\n"
  echo ""

  echo "WARNING: AAP CLEANUP - DESTRUCTIVE OPERATION!"
  echo ""
  _show_cluster_info
  echo ""

  local _aap_count
  _aap_count=$(kubectl get aap -n "$ns" --no-headers --request-timeout=2s 2>/dev/null | wc -l | tr -d ' ')
  if [ "${_aap_count:-0}" -gt 0 ] 2>/dev/null; then
    echo "  AAP resources that will be DELETED:"
    kubectl get aap -n "$ns" --no-headers --request-timeout=2s 2>/dev/null | awk '{print "    - " $1}'
    echo ""
  fi

  echo "This will DELETE the namespace '$ns' and all resources within it!"
  echo ""

  if [ "${QUIET:-false}" != "true" ]; then
    echo "Press Ctrl+C to cancel, or press Enter to continue immediately..."
    echo "Auto-continuing in 10 seconds..."
    read -t 10 -r || true
    echo ""
  fi

  if kubectl get namespace "$ns" >/dev/null 2>&1; then
    # Clean up OLM resources created by operator-sdk run bundle
    if command -v operator-sdk &>/dev/null; then
      echo "  Cleaning up OLM resources..."
      operator-sdk cleanup ansible-automation-platform-operator -n "$ns" 2>/dev/null || true
      # Ensure OLM operators weren't scaled down by cleanup
      kubectl scale deploy catalog-operator olm-operator -n olm --replicas=1 2>/dev/null || true
    fi

    # Remove ownerReferences from child CRs to prevent cascade deletion deadlock
    # (blockOwnerDeletion: true causes namespace termination to hang)
    for aap_cr in $(kubectl get aap -n "$ns" --no-headers -o name 2>/dev/null); do
      echo "  Removing owner references from children..."
      kubectl patch "$aap_cr" -n "$ns" --type merge -p '{"spec":{"remove_owner_references_from_children": true}}' 2>/dev/null || true
      # Give the operator a moment to reconcile and strip ownerRefs
      sleep 3
      echo "  Deleting AAP CR..."
      kubectl delete "$aap_cr" -n "$ns" --timeout=30s 2>/dev/null || true
    done

    echo "Deleting namespace $ns..."
    kubectl delete namespace "$ns" --timeout=60s 2>/dev/null || true
    echo "✓ AAP operator deployment removed"

    # Prune unused container images on cluster VM to reclaim disk space
    _prune_unused_images
  else
    echo "Namespace $ns not found - nothing to clean"
  fi
}

cmd_storage() {
  local requested_disk="${1:-}"
  local requested_pv="${2:-}"
  # shellcheck source=includes/crc-storage.sh
  source "${SCRIPT_DIR}/includes/crc-storage.sh"

  if [ "$#" -gt 2 ]; then
    printf "Usage: aap-demo storage [DISK_GB] [PV_GB]\n" >&2
    exit 1
  fi

  aap_demo_resolve_crc_storage
  local current_disk="$CRC_DISK"
  local current_pv="$CRC_PV_SIZE"

  if [ -z "$requested_disk" ]; then
    aap_demo_print_crc_storage "$current_disk" "$current_pv"
    aap_demo_note_crc_storage_limits "$current_disk"
    aap_demo_note_existing_crc_disk || true
    if [ "${QUIET:-false}" = "true" ] || ! aap_demo_resource_prompt_enabled; then
      return 0
    fi
    echo ""
    echo "Enter a new size, or press Enter to keep the current value."
    if ! aap_demo_prompt_crc_storage; then
      exit 1
    fi
  else
    CRC_DISK="$requested_disk"
    if [ -n "$requested_pv" ]; then
      CRC_PV_SIZE="$requested_pv"
    fi
    if ! aap_demo_validate_crc_storage "$CRC_DISK" "$CRC_PV_SIZE"; then
      printf 'Usage: aap-demo storage DISK_GB [PV_GB]\n' >&2
      exit 1
    fi
  fi

  if ! aap_demo_apply_crc_storage_config "$CRC_DISK" "$CRC_PV_SIZE"; then
    exit 1
  fi
  aap_demo_save_crc_storage
  aap_demo_print_crc_storage "$CRC_DISK" "$CRC_PV_SIZE"
  aap_demo_note_crc_storage_limits "$CRC_DISK"
  if ! aap_demo_note_existing_crc_disk; then
    printf 'Saved. The next aap-demo create will use this size.\n'
  fi
}

cmd_config() {
  local key="${1:-}"
  local value="${2:-}"

  # Ensure config directory exists
  mkdir -p "$(dirname "$AAP_DEMO_CONFIG")"
}

cmd_version() {
  aap_demo_print_version
}

cmd_update() {
  echo ""
  printf "\033[1maap-demo update\033[0m - Pulling latest code and reinstalling...\n"
  printf "  Current:   %s\n" "$(aap_demo_version_short)"
  echo ""

  local repo_root="$SCRIPT_DIR"
  if [ ! -f "${repo_root}/aap-demo.sh" ]; then
    _err "aap-demo repo not found at ${repo_root}"
    echo "  Run from the repo directory or reinstall with ./install.sh"
    return 1
  fi

  if ! git -C "$repo_root" rev-parse --is-inside-work-tree &>/dev/null; then
    _err "Not a git repository: ${repo_root}"
    return 1
  fi

  echo "  Pulling latest code..."
  if ! git -C "$repo_root" pull; then
    _err "git pull failed"
    return 1
  fi

  echo "  Reinstalling launcher..."
  if ! bash "${repo_root}/install.sh"; then
    _err "install.sh failed"
    return 1
  fi

  echo ""
  echo "  ✓ Update complete"
  aap_demo_reload_version
  printf "  Now:       %s\n" "$(aap_demo_version_short)"
  printf "  Built:     %s\n" "$AAP_DEMO_GIT_DATE"
}

cmd_redhat_status() {
  echo ""
  printf "\033[1maap-demo redhat-status\033[0m - Checking Red Hat service status...\n"
  echo ""

  RSS_URL="https://status.redhat.com/history.rss"

  # Fetch RSS feed
  RSS_CONTENT=$(curl -s --connect-timeout 5 "$RSS_URL" 2>/dev/null)
  if [ -z "$RSS_CONTENT" ]; then
    echo "Unable to fetch status from $RSS_URL"
    exit 1
  fi

  # Parse active incidents (not Resolved/Completed)
  # Filter for registry-related issues
  echo "Active Incidents:"
  echo "================="

  # Extract items and check for active registry issues
  ACTIVE_FOUND=false
  while IFS= read -r item; do
    # Skip resolved/completed items
    if echo "$item" | grep -qi "Resolved\|Completed"; then
      continue
    fi

    # Check if it's registry-related or recent (within last 24h would need date parsing)
    if echo "$item" | grep -qi "registry\|quay\|rhsso\|login\|403\|authentication"; then
      TITLE=$(echo "$item" | sed -n 's/.*<title>\([^<]*\)<\/title>.*/\1/p' | head -1 | sed 's/&amp;/\&/g; s/&lt;/</g; s/&gt;/>/g')
      STATUS=$(echo "$item" | grep -oE "(Investigating|Identified|Monitoring|In progress|Update)" | head -1)
      LINK=$(echo "$item" | sed -n 's/.*<link>\([^<]*\)<\/link>.*/\1/p' | head -1)

      if [ -n "$TITLE" ]; then
        ACTIVE_FOUND=true
        echo ""
        printf "  \033[1;33m⚠ %s\033[0m\n" "$TITLE"
        [ -n "$STATUS" ] && echo "    Status: $STATUS"
        [ -n "$LINK" ] && echo "    Details: $LINK"
      fi
    fi
  done <<<"$(echo "$RSS_CONTENT" | tr '\n' ' ' | sed 's/<item>/\n<item>/g')"

  if [ "$ACTIVE_FOUND" = false ]; then
    printf "  \033[1;32m✓ No active registry-related incidents\033[0m\n"
  fi

  echo ""
  echo "Full status: https://status.redhat.com"
}

cmd_idle() {
  local value="${1:-}"

  # Check if AAP CR exists
  local AAP_NAME
  AAP_NAME=$(kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null)
  if [ -z "$AAP_NAME" ]; then
    echo "✗ No AAP instance found in namespace $NAMESPACE"
    exit 1
  fi

  local CURRENT
  CURRENT=$(kubectl get aap "$AAP_NAME" -n "$NAMESPACE" -o jsonpath='{.spec.idle_aap}' 2>/dev/null)

  # No argument: show current state
  if [ -z "$value" ]; then
    if [ "$CURRENT" = "true" ]; then
      echo "AAP '$AAP_NAME' is idle (scaled down)"
      echo "  Resume with: aap-demo idle false"
    else
      echo "AAP '$AAP_NAME' is running"
      echo "  Scale down with: aap-demo idle true"
    fi
    return 0
  fi

  case "$value" in
    true)
      if [ "$CURRENT" = "true" ]; then
        echo "AAP '$AAP_NAME' is already idle"
        return 0
      fi
      echo ""
      printf "\033[1maap-demo idle true\033[0m - Scaling down AAP deployment...\n"
      kubectl patch aap "$AAP_NAME" -n "$NAMESPACE" --type merge -p '{"spec":{"idle_aap":true}}'
      echo ""
      echo "✓ AAP '$AAP_NAME' set to idle"
      echo "  The operator will scale down all components (this may take a minute)"
      echo "  Resume with: aap-demo idle false"
      ;;
    false)
      if [ "$CURRENT" != "true" ]; then
        echo "AAP '$AAP_NAME' is already running"
        return 0
      fi
      echo ""
      printf "\033[1maap-demo idle false\033[0m - Scaling up AAP deployment...\n"
      kubectl patch aap "$AAP_NAME" -n "$NAMESPACE" --type merge -p '{"spec":{"idle_aap":false}}'
      echo ""
      echo "✓ AAP '$AAP_NAME' waking up"
      echo "  The operator will scale up all components (this may take a few minutes)"
      echo "  Monitor with: aap-demo watch"
      ;;
    *)
      echo "Usage: aap-demo idle [true|false]"
      echo "  true   Scale down all AAP components"
      echo "  false  Scale up all AAP components"
      echo "  (no arg) Show current idle state"
      exit 1
      ;;
  esac
}

cmd_must_gather() {
  echo ""
  printf "\033[1maap-demo must-gather\033[0m - Collecting diagnostic information...\n"
  echo ""

  local dest_dir="${1:-must-gather.local.$(date +%Y%m%d%H%M%S)}"
  local aap_image="registry.redhat.io/ansible-automation-platform-26/aap-must-gather-rhel9:latest"

  echo "Output directory: ${dest_dir}"
  echo ""

  mkdir -p "${dest_dir}/aap-demo"

  # Collect aap-demo specific diagnostics
  echo "Collecting aap-demo diagnostics..."
  cp "${HOME}/.aap-demo/config" "${dest_dir}/aap-demo/config" 2>/dev/null || true
  crc status >"${dest_dir}/aap-demo/crc-status.txt" 2>&1 || true
  crc version >"${dest_dir}/aap-demo/crc-version.txt" 2>&1 || true
  kubectl get sc -o yaml >"${dest_dir}/aap-demo/storageclasses.yaml" 2>/dev/null || true
  kubectl get pvc -n "$NAMESPACE" -o yaml >"${dest_dir}/aap-demo/pvcs.yaml" 2>/dev/null || true
  kubectl get pods -n "$NAMESPACE" -o wide >"${dest_dir}/aap-demo/pods.txt" 2>/dev/null || true
  kubectl get events -n "$NAMESPACE" --sort-by='.lastTimestamp' >"${dest_dir}/aap-demo/events.txt" 2>/dev/null || true
  kubectl get aap -n "$NAMESPACE" -o yaml >"${dest_dir}/aap-demo/aap-cr.yaml" 2>/dev/null || true
  {
    echo "=== ClusterRoleBindings (SCC grants) for $NAMESPACE ==="
    kubectl get clusterrolebinding -o wide 2>/dev/null | grep -E "scc:.*(${NAMESPACE}|system:serviceaccounts:${NAMESPACE})" || echo "(none found)"
    echo ""
    echo "=== RoleBindings in $NAMESPACE ==="
    kubectl get rolebinding -n "$NAMESPACE" -o wide 2>/dev/null || echo "(none)"
  } >"${dest_dir}/aap-demo/scc-bindings.txt" 2>/dev/null || true
  kubectl get pods -n nfs-storage -o wide >"${dest_dir}/aap-demo/nfs-pods.txt" 2>/dev/null || true
  kubectl get configmap -n openshift-dns dns-default -o yaml >"${dest_dir}/aap-demo/coredns-config.yaml" 2>/dev/null || true
  echo "  ✓ aap-demo diagnostics collected"
  echo ""

  # Run AAP must-gather
  echo "Running AAP must-gather..."
  echo "  This will launch a pod to collect AAP-specific diagnostics."
  echo "  It may take several minutes to complete."
  echo ""

  oc adm must-gather \
    --image="${aap_image}" \
    --dest-dir="${dest_dir}" 2>&1 | while IFS= read -r line; do
    echo "  $line"
  done

  local exit_code=${PIPESTATUS[0]}

  echo ""
  if [ "$exit_code" -eq 0 ]; then
    echo "✓ Must-gather complete: ${dest_dir}"
  else
    echo "⚠ AAP must-gather failed (exit code: ${exit_code})"
    echo "  aap-demo diagnostics were still collected successfully."
  fi

  echo ""
  echo "Contents:"
  ls -1 "${dest_dir}" 2>/dev/null | sed 's/^/  /'
  echo ""
  echo "To share: tar czf must-gather.tar.gz ${dest_dir}"
}

# Prompt shared by diagnose --ai backends (Cursor Agent, Cursor CLI, Claude CLI)
_DIAGNOSE_AI_PROMPT='You are an AAP Demo troubleshooting assistant. Analyze the diagnostic output below and:
1. Identify the root cause of any issues
2. Provide specific fix commands the user can run
3. If the issue appears to be a bug in aap-demo itself, suggest filing a GitHub issue at https://github.com/RedHatOfficial/aap-demo/issues

Be concise and actionable. Focus on what the user needs to do next.'

_diagnose_ai_resolve_backend() {
  local backend="${AAP_DIAGNOSE_AI_BACKEND:-auto}"
  case "$backend" in
    embedded | cursor | claude)
      echo "$backend"
      return 0
      ;;
    auto)
      if [ "${CURSOR_AGENT:-}" = "1" ]; then
        echo embedded
      elif command -v cursor &>/dev/null; then
        echo cursor
      elif command -v claude &>/dev/null; then
        echo claude
      else
        echo none
      fi
      ;;
    *)
      echo none
      ;;
  esac
}

_build_diagnose_ai_context() {
  local issues="$1" warnings="$2"
  local pod_output problem_pod_names problem_pod_logs

  pod_output=$(kubectl get pods -n "$NAMESPACE" -o wide --no-headers 2>/dev/null || echo "No pods")
  problem_pod_names=$(echo "$pod_output" | grep -E "CrashLoopBackOff|Error|ImagePullBackOff|Pending" | awk '{print $1}' || true)
  problem_pod_logs=""
  if [ -n "$problem_pod_names" ]; then
    while IFS= read -r pod; do
      problem_pod_logs="${problem_pod_logs}--- ${pod} ---
$(kubectl logs "$pod" -n "$NAMESPACE" --tail=20 2>/dev/null || true)
"
    done <<<"$problem_pod_names"
  fi

  cat <<EOF
AAP Demo Diagnose Results:
Issues: $issues, Warnings: $warnings
Infra: OpenShift Local (CRC)
Namespace: $NAMESPACE

Cluster State:
$pod_output

PVC State:
$(kubectl get pvc -n "$NAMESPACE" 2>/dev/null || echo "No PVCs")

Storage Classes:
$(kubectl get sc 2>/dev/null || echo "No storage classes")

AAP CR Status:
$(kubectl get aap -n "$NAMESPACE" -o yaml 2>/dev/null | grep -A20 "status:" || echo "No AAP CR")

Recent Events:
$(kubectl get events -n "$NAMESPACE" --sort-by='.lastTimestamp' 2>/dev/null | tail -20 || echo "No events")

Problem Pods:
$(echo "$pod_output" | grep -E "CrashLoopBackOff|Error|ImagePullBackOff|Pending" || echo "None")

Problem Pod Logs:
${problem_pod_logs:-None}
EOF
}

_run_diagnose_ai_claude() {
  local context="$1"
  echo "$context" | claude -p "${_DIAGNOSE_AI_PROMPT}

Diagnostic data:"
}

_run_diagnose_ai_analysis() {
  local issues="$1" warnings="$2"
  local backend context context_file

  backend=$(_diagnose_ai_resolve_backend)
  context=$(_build_diagnose_ai_context "$issues" "$warnings")

  echo ""
  echo "─────────────────────────────────────"

  case "$backend" in
    embedded)
      printf "\033[1mAI Analysis\033[0m (Cursor Agent)\n"
      echo ""
      echo "Diagnostic context for the active Cursor agent:"
      echo ""
      printf '%s\n' "$context"
      echo ""
      echo "$_DIAGNOSE_AI_PROMPT"
      context_file="${AAP_DEMO_HOME:-$HOME/.aap-demo}/diagnose-ai-context.txt"
      mkdir -p "$(dirname "$context_file")"
      printf '%s\n' "$context" >"$context_file"
      echo ""
      echo "Context saved to: $context_file"
      ;;
    cursor)
      printf "\033[1mAI Analysis\033[0m (powered by Cursor)\n"
      echo ""
      echo "(Diagnostic data is sent to Cursor for analysis)"
      echo ""
      if cursor agent --print --mode ask "${_DIAGNOSE_AI_PROMPT}

${context}" 2>&1; then
        return 0
      fi
      echo ""
      echo "⚠ Cursor agent failed. Try: cursor agent login"
      if command -v claude &>/dev/null; then
        echo "  Falling back to Claude CLI..."
        _run_diagnose_ai_claude "$context" || true
      else
        echo "  Showing diagnostic context for manual analysis:"
        echo ""
        printf '%s\n' "$context"
      fi
      ;;
    claude)
      printf "\033[1mAI Analysis\033[0m (powered by Claude)\n"
      echo ""
      echo "(Diagnostic data is sent to the Claude API for analysis)"
      echo ""
      _run_diagnose_ai_claude "$context" || {
        echo ""
        echo "⚠ AI analysis failed. The diagnostic data above should help with manual troubleshooting."
      }
      ;;
    none)
      echo "✗ No AI backend available for diagnose --ai"
      echo ""
      echo "  Options:"
      echo "    • Run from Cursor Agent (CURSOR_AGENT=1) for embedded analysis"
      echo "    • Install Cursor CLI: cursor agent login"
      echo "    • Install Claude CLI: https://docs.anthropic.com/en/docs/claude-code"
      echo "    • Set AAP_DIAGNOSE_AI_BACKEND=embedded|cursor|claude"
      return 1
      ;;
  esac
}

cmd_diagnose() {
  echo ""
  printf "\033[1maap-demo diagnose\033[0m - Checking environment health...\n"
  echo ""

  local issues=0
  local warnings=0

  _check_pass() { printf "  \033[32m✓\033[0m %s\n" "$1"; }
  _check_fail() {
    printf "  \033[31m✗\033[0m %s\n" "$1"
    issues=$((issues + 1))
  }
  _check_warn() {
    printf "  \033[33m⚠\033[0m %s\n" "$1"
    warnings=$((warnings + 1))
  }
  _check_info() { printf "  \033[36m·\033[0m %s\n" "$1"; }

  # =========================================================================
  # Cluster connectivity
  # =========================================================================
  echo "Cluster:"
  local crc_state status_json
  status_json=$(crc status -o json 2>/dev/null || echo '{}')
  crc_state=$(aap_demo_json_value crcStatus "$status_json" 2>/dev/null || echo "unknown")
  if [ "$crc_state" = "Running" ]; then
    local ms_version
    ms_version=$(aap_demo_json_value openshiftVersion "$status_json" 2>/dev/null || echo "")
    _check_pass "OpenShift Local running"
  elif [ "$crc_state" = "Stopped" ]; then
    _check_fail "OpenShift Local is stopped — run: crc start"
  else
    _check_fail "OpenShift Local cluster not found — run: aap-demo create"
  fi

  if kubectl cluster-info &>/dev/null; then
    _check_pass "kubectl connected"
  else
    _check_fail "kubectl cannot connect to cluster"
    echo ""
    echo "Cannot proceed without cluster connectivity."
    echo "  Check KUBECONFIG: ${KUBECONFIG:-$AAP_DEMO_KUBECONFIG}"
    return 1
  fi
  echo ""

  # =========================================================================
  # Storage
  # =========================================================================
  echo "Storage:"
  if kubectl get sc topolvm-provisioner &>/dev/null; then
    _check_pass "topolvm-provisioner StorageClass (default)"
  else
    _check_warn "topolvm-provisioner StorageClass not found"
  fi

  if kubectl get sc nfs-local-rwx &>/dev/null; then
    _check_pass "nfs-local-rwx StorageClass (RWX)"
    # Check NFS server health
    local nfs_ready
    nfs_ready=$(kubectl get deployment nfs-server -n nfs-storage -o jsonpath='{.status.readyReplicas}' 2>/dev/null || echo "0")
    if [ "${nfs_ready:-0}" -gt 0 ]; then
      _check_pass "NFS server pod running"
    else
      _check_fail "NFS server pod not running — run: aap-demo create (or kubectl rollout restart deployment/nfs-server -n nfs-storage)"
    fi
  else
    _check_warn "nfs-local-rwx StorageClass not found — hub RWX storage unavailable"
    _check_info "Fix: re-run 'aap-demo create' to deploy NFS provisioner, or create the StorageClass manually"
  fi

  # Check disk usage
  local disk_pct
  disk_pct=$(aap_demo_json_disk_percent "$status_json" 2>/dev/null || echo "0")
  if [ "$disk_pct" -gt 90 ]; then
    _check_fail "Disk usage: ${disk_pct}% — critically low space"
  elif [ "$disk_pct" -gt 80 ]; then
    _check_warn "Disk usage: ${disk_pct}% — consider pruning: aap-demo ssh && sudo crictl rmi --prune"
  else
    _check_pass "Disk usage: ${disk_pct}%"
  fi
  echo ""

  # =========================================================================
  # Security
  # =========================================================================
  echo "Security:"
  local ns_exists=false
  kubectl get namespace "$NAMESPACE" &>/dev/null && ns_exists=true

  local scc_anyuid=0 scc_privileged=0
  if $ns_exists; then
    # SCC grants create ClusterRoleBindings, not namespace RoleBindings
    local _crb_list
    _crb_list=$(kubectl get clusterrolebinding -o wide 2>/dev/null || true)
    scc_anyuid=$(echo "$_crb_list" | grep -c "scc:anyuid.*system:serviceaccounts:${NAMESPACE}" || true)
    scc_privileged=$(echo "$_crb_list" | grep -c "scc:privileged.*system:serviceaccounts:${NAMESPACE}" || true)
    # Fallback: check namespace rolebindings (older oc versions)
    if [ "${scc_anyuid:-0}" -eq 0 ]; then
      scc_anyuid=$(kubectl get rolebinding -n "$NAMESPACE" -o wide 2>/dev/null | grep -c "scc:anyuid" || true)
    fi
    if [ "${scc_privileged:-0}" -eq 0 ]; then
      scc_privileged=$(kubectl get rolebinding -n "$NAMESPACE" -o wide 2>/dev/null | grep -c "scc:privileged" || true)
    fi
  fi

  if [ "${scc_anyuid:-0}" -gt 0 ] && [ "${scc_privileged:-0}" -gt 0 ]; then
    _check_pass "SCCs granted (anyuid + privileged) in $NAMESPACE"
  elif [ "$scc_anyuid" -gt 0 ]; then
    _check_warn "Only anyuid SCC granted — privileged missing in $NAMESPACE"
  elif [ "$scc_privileged" -gt 0 ]; then
    _check_warn "Only privileged SCC granted — anyuid missing in $NAMESPACE"
  else
    if $ns_exists; then
      _check_fail "No SCCs granted in $NAMESPACE — pods will fail to start"
      _check_info "Fix: oc adm policy add-scc-to-group anyuid system:serviceaccounts:$NAMESPACE"
      _check_info "Fix: oc adm policy add-scc-to-group privileged system:serviceaccounts:$NAMESPACE"
    else
      _check_info "Namespace $NAMESPACE does not exist yet (will be created on deploy)"
    fi
  fi

  # Check supplementalGroups on gateway deployment (OpenShift Local needs group 0)
  if $ns_exists; then
    local _gw_deploy _gw_sg
    _gw_deploy=$(kubectl get deployment -n "$NAMESPACE" -o name 2>/dev/null | grep gateway | grep -v operator | head -1)
    if [ -n "$_gw_deploy" ]; then
      _gw_sg=$(kubectl get "$_gw_deploy" -n "$NAMESPACE" -o jsonpath='{.spec.template.spec.securityContext.supplementalGroups}' 2>/dev/null || echo "")
      if [ "$_gw_sg" = "[0]" ]; then
        _check_pass "Gateway has supplementalGroups: [0]"
      else
        _check_fail "Gateway missing supplementalGroups: [0] — supervisord will crash with EACCES"
        _check_info "Fix: kubectl patch $_gw_deploy -n $NAMESPACE --type=json -p '[{\"op\":\"add\",\"path\":\"/spec/template/spec/securityContext/supplementalGroups\",\"value\":[0]}]'"
      fi
    fi
  fi

  # Check namespace PSA labels
  local psa_enforce
  if $ns_exists; then
    psa_enforce=$(kubectl get namespace "$NAMESPACE" -o jsonpath='{.metadata.labels.pod-security\.kubernetes\.io/enforce}' 2>/dev/null || echo "")
    if [ "$psa_enforce" = "privileged" ]; then
      _check_pass "Namespace PSA labels: privileged"
    elif [ -n "$psa_enforce" ]; then
      _check_warn "Namespace PSA enforce: $psa_enforce (expected: privileged)"
    else
      _check_fail "Namespace $NAMESPACE missing PSA labels"
    fi
  fi
  echo ""

  # =========================================================================
  # AAP deployment
  # =========================================================================
  echo "AAP Deployment:"
  local aap_name
  aap_name=$(kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)

  if [ -z "$aap_name" ]; then
    _check_info "No AAP instance found in $NAMESPACE"
  else
    # Check idle state
    local idle_state
    idle_state=$(kubectl get aap "$aap_name" -n "$NAMESPACE" -o jsonpath='{.spec.idle_aap}' 2>/dev/null)
    if [ "$idle_state" = "true" ]; then
      _check_info "AAP '$aap_name' is idle (scaled down)"
    else
      # Check AAP status conditions
      local aap_status
      aap_status=$(kubectl get aap "$aap_name" -n "$NAMESPACE" -o jsonpath='{.status.conditions[?(@.type=="Successful")].status}' 2>/dev/null || echo "")
      local aap_running
      aap_running=$(kubectl get aap "$aap_name" -n "$NAMESPACE" -o jsonpath='{.status.conditions[?(@.type=="Running")].status}' 2>/dev/null || echo "")
      local aap_successful_reason
      aap_successful_reason=$(kubectl get aap "$aap_name" -n "$NAMESPACE" -o jsonpath='{.status.conditions[?(@.type=="Successful")].reason}' 2>/dev/null || echo "")
      local aap_failure
      aap_failure=$(kubectl get aap "$aap_name" -n "$NAMESPACE" -o jsonpath='{.status.conditions[?(@.type=="Failure")].status}' 2>/dev/null || echo "")

      if aap_condition_is_complete "$aap_status" "$aap_running" "$aap_successful_reason" "$aap_failure"; then
        _check_pass "AAP '$aap_name' deployed successfully"
      elif [ "$aap_failure" = "True" ]; then
        local fail_msg
        fail_msg=$(kubectl get aap "$aap_name" -n "$NAMESPACE" -o jsonpath='{.status.conditions[?(@.type=="Failure")].message}' 2>/dev/null || echo "")
        _check_fail "AAP '$aap_name' has failures: ${fail_msg:-unknown}"
      else
        _check_warn "AAP '$aap_name' is still reconciling"
      fi
    fi

    # Check pods
    local total_pods running_pods problem_pods
    total_pods=$(kubectl get pods -n "$NAMESPACE" --no-headers 2>/dev/null | grep -cv "Completed" || true)
    running_pods=$(kubectl get pods -n "$NAMESPACE" --no-headers 2>/dev/null | grep -c "Running" || true)
    problem_pods=$(kubectl get pods -n "$NAMESPACE" --no-headers 2>/dev/null | grep -cE "CrashLoopBackOff|Error|ImagePullBackOff|Pending" || true)

    if [ "${problem_pods:-0}" -gt 0 ]; then
      _check_fail "$problem_pods pod(s) in error state ($running_pods/${total_pods:-0} running)"
      local problem_list
      problem_list=$(kubectl get pods -n "$NAMESPACE" --no-headers 2>/dev/null | grep -E "CrashLoopBackOff|Error|ImagePullBackOff|Pending" || true)
      if [ -n "$problem_list" ]; then
        while IFS= read -r line; do
          _check_info "  $line"
        done <<<"$problem_list"
      fi

    elif [ "${total_pods:-0}" -gt 0 ]; then
      _check_pass "All pods healthy ($running_pods/$total_pods running)"
    fi

    # Check PVCs
    local pending_pvcs
    pending_pvcs=$(kubectl get pvc -n "$NAMESPACE" --no-headers 2>/dev/null | grep -c "Pending" || true)
    if [ "${pending_pvcs:-0}" -gt 0 ]; then
      _check_fail "$pending_pvcs PVC(s) pending"
      local pending_list
      pending_list=$(kubectl get pvc -n "$NAMESPACE" --no-headers 2>/dev/null | grep "Pending" || true)
      if [ -n "$pending_list" ]; then
        while IFS= read -r line; do
          _check_info "  $line"
        done <<<"$pending_list"
      fi
    else
      local bound_pvcs
      bound_pvcs=$(kubectl get pvc -n "$NAMESPACE" --no-headers 2>/dev/null | grep -c "Bound" || true)
      if [ "$bound_pvcs" -gt 0 ]; then
        _check_pass "All PVCs bound ($bound_pvcs)"
      fi
    fi
  fi
  echo ""

  # =========================================================================
  # DNS
  # =========================================================================
  echo ""
  echo "DNS:"
  local coredns_running corefile
  coredns_running=$(kubectl get pods -n openshift-dns --no-headers 2>/dev/null | grep -c "Running" || echo "0")
  if [ "$coredns_running" -gt 0 ]; then
    _check_pass "CoreDNS running ($coredns_running pods)"
  else
    _check_warn "CoreDNS pods not found in openshift-dns"
  fi
  corefile=$(kubectl get configmap dns-default -n openshift-dns \
    -o jsonpath='{.data.Corefile}' 2>/dev/null || echo "")
  if echo "$corefile" | grep -q "router-internal-default"; then
    _check_pass "CoreDNS route rewrite present"
  elif [ -n "$corefile" ]; then
    _check_fail "CoreDNS missing rewrite for apps.<domain> route hostnames"
    _check_info "AO/portal/MCP cannot resolve AAP routes from inside the cluster"
    verify_coredns
    corefile=$(kubectl get configmap dns-default -n openshift-dns \
      -o jsonpath='{.data.Corefile}' 2>/dev/null || echo "")
    if echo "$corefile" | grep -q "router-internal-default"; then
      _check_pass "CoreDNS route rewrite restored"
    else
      _check_info "Fix: aap-demo start   (or aap-demo wire / aap-demo enable ao)"
    fi
  fi
  echo ""

  # =========================================================================
  # Summary
  # =========================================================================
  echo "─────────────────────────────────────"
  if [ "$issues" -eq 0 ] && [ "$warnings" -eq 0 ]; then
    printf "\033[32m✓ All checks passed — environment is healthy\033[0m\n"
  elif [ "$issues" -eq 0 ]; then
    printf "\033[33m⚠ %d warning(s), no critical issues\033[0m\n" "$warnings"
  else
    printf "\033[31m✗ %d issue(s), %d warning(s)\033[0m\n" "$issues" "$warnings"
    echo ""
    echo "For detailed diagnostics: aap-demo must-gather"
    echo "For AI-assisted analysis:  aap-demo diagnose --ai"
  fi

  # AI analysis mode
  if [ "${_DIAGNOSE_AI:-false}" = "true" ]; then
    _run_diagnose_ai_analysis "$issues" "$warnings"
  fi
}

cmd_ssh() {
  # Ensure infra backend is loaded to set CRC_SSH_KEY
  _infra_ensure_backend 2>/dev/null || true
  if [ -z "$CRC_SSH_KEY" ]; then
    _err "No CRC SSH key found. Is OpenShift Local running?"
    return 1
  fi
  exec ssh -p 2222 -i "$CRC_SSH_KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null core@127.0.0.1
}

cmd_kubeconfig() {
  echo ""
  printf "\033[1maap-demo kubeconfig\033[0m - Syncing local aap-demo kubeconfig...\n"
  echo ""

  # Temp file tracking for cleanup
  TEMP_FILES=()
  cleanup_temp_files() {
    for f in "${TEMP_FILES[@]}"; do
      rm -f "$f" 2>/dev/null
    done
  }
  trap cleanup_temp_files EXIT

  # Check cluster is reachable
  local cluster_name
  cluster_name=$(infra_get_name 2>/dev/null || echo "")
  if [ -z "$cluster_name" ]; then
    echo "  ERROR: Cluster not running"
    echo "         Run 'aap-demo create' first"
    exit 1
  fi

  # Extract kubeconfig with validation
  echo "  Extracting kubeconfig from ${cluster_name}..."
  mkdir -p "$HOME/.aap-demo"
  TEMP_KUBECONFIG=$(mktemp)
  TEMP_FILES+=("$TEMP_KUBECONFIG")
  chmod 600 "$TEMP_KUBECONFIG"

  if ! infra_get_kubeconfig "$TEMP_KUBECONFIG" 2>/dev/null; then
    echo "  ERROR: Failed to extract kubeconfig"
    echo "         OpenShift Local may still be initializing. Wait and retry."
    exit 1
  fi

  # Validate extracted kubeconfig
  if ! KUBECONFIG="$TEMP_KUBECONFIG" kubectl config view >/dev/null 2>&1; then
    echo "  ERROR: Extracted kubeconfig is invalid"
    echo "         OpenShift Local may still be initializing. Wait and retry."
    exit 1
  fi

  # Rename context/cluster/user to unique names before saving
  # OpenShift Local defaults to generic names (microshift, user) that collide
  local ctx_name="aap-demo"
  KUBECONFIG="$TEMP_KUBECONFIG" kubectl config rename-context microshift "$ctx_name" >/dev/null 2>&1 || true
  KUBECONFIG="$TEMP_KUBECONFIG" kubectl config set-context "$ctx_name" --cluster="$ctx_name" --user="$ctx_name" >/dev/null 2>&1 || true
  # Rename cluster entry
  local server
  server=$(KUBECONFIG="$TEMP_KUBECONFIG" kubectl config view -o jsonpath='{.clusters[0].cluster.server}' 2>/dev/null)
  KUBECONFIG="$TEMP_KUBECONFIG" kubectl config set-cluster "$ctx_name" --server="$server" --insecure-skip-tls-verify=true >/dev/null 2>&1
  KUBECONFIG="$TEMP_KUBECONFIG" kubectl config unset clusters.microshift >/dev/null 2>&1 || true
  # Copy user credentials to new name
  local client_cert client_key
  client_cert=$(KUBECONFIG="$TEMP_KUBECONFIG" kubectl config view --raw -o jsonpath='{.users[?(@.name=="user")].user.client-certificate-data}' 2>/dev/null)
  client_key=$(KUBECONFIG="$TEMP_KUBECONFIG" kubectl config view --raw -o jsonpath='{.users[?(@.name=="user")].user.client-key-data}' 2>/dev/null)
  if [ -n "$client_cert" ]; then
    local cert_tmp key_tmp
    cert_tmp=$(mktemp) || {
      echo "  ERROR: Failed to create temporary file for client certificate" >&2
      exit 1
    }
    key_tmp=$(mktemp) || {
      rm -f "$cert_tmp"
      echo "  ERROR: Failed to create temporary file for client key" >&2
      exit 1
    }
    TEMP_FILES+=("$cert_tmp" "$key_tmp")
    if ! printf '%s' "$client_cert" | base64 -d >"$cert_tmp" \
      || ! printf '%s' "$client_key" | base64 -d >"$key_tmp"; then
      echo "  ERROR: Failed to decode kubeconfig client credentials"
      exit 1
    fi
    KUBECONFIG="$TEMP_KUBECONFIG" kubectl config set-credentials "$ctx_name" \
      --client-certificate="$cert_tmp" \
      --client-key="$key_tmp" \
      --embed-certs=true >/dev/null 2>&1
    rm -f "$cert_tmp" "$key_tmp"
    TEMP_FILES=("$TEMP_KUBECONFIG")
    KUBECONFIG="$TEMP_KUBECONFIG" kubectl config unset users.user >/dev/null 2>&1 || true
  fi
  KUBECONFIG="$TEMP_KUBECONFIG" kubectl config use-context "$ctx_name" >/dev/null 2>&1

  mv "$TEMP_KUBECONFIG" "$AAP_DEMO_KUBECONFIG"
  TEMP_FILES=() # Clear since file was moved successfully
  chmod 600 "$AAP_DEMO_KUBECONFIG"
  echo "  ✓ Saved to $AAP_DEMO_KUBECONFIG"
  export KUBECONFIG="$AAP_DEMO_KUBECONFIG"

  trap - EXIT
  echo ""
  echo "  kubectl now connects to OpenShift Local cluster."
  echo "  Context: $ctx_name"
  echo "  export KUBECONFIG=$AAP_DEMO_KUBECONFIG"
}

cmd_status() {
  echo ""
  printf "\033[1mAAP Demo Status\033[0m\n"
  echo "==============="
  printf "Tool:        %s\n" "$(aap_demo_version_short)"
  printf "Built:       %s\n" "$AAP_DEMO_GIT_DATE"
  echo ""

  # Check cluster status via infra abstraction
  local cluster_state
  cluster_state=$(infra_get_state 2>/dev/null || echo "not_created")
  local cluster_name
  cluster_name=$(infra_get_name 2>/dev/null || echo "")

  printf "Infra:       OpenShift Local (CRC)\n"

  if [ "$cluster_state" = "running" ]; then
    printf "Cluster:     \033[1;32mrunning\033[0m"
    [ -n "$cluster_name" ] && printf " (%s)" "$cluster_name"
    echo ""
  elif [ "$cluster_state" = "stopped" ]; then
    printf "Cluster:     \033[1;33mstopped\033[0m\n"
    echo ""
    echo "Start with: crc start"
    return 0
  else
    printf "Cluster:     \033[1;31mnot running\033[0m\n"
    echo ""
    echo "Start with: aap-demo create"
    return 0
  fi

  # Status must inspect CRC state before touching Kubernetes. A stopped CRC
  # VM, or a VM with an unhealthy API server, can leave a stale kubeconfig
  # probe hanging indefinitely.
  setup_kubeconfig

  # Export CA env vars if installed, don't prompt for sudo
  local ca_path
  ca_path=$(get_ingress_ca_cert_path)
  if [ -f "$ca_path" ]; then
    _ingress_ca_export_env "$ca_path"
  fi

  echo ""
  echo "TLS:"
  echo "----"
  ingress_ca_trust_status "$ca_path" || true
  echo ""

  # Show kubeconfig
  echo "Kubeconfig:  $KUBECONFIG"
  echo "Source:      $AAP_DEMO_REPO_ROOT (branch: $AAP_DEMO_GIT_BRANCH)"
  [ -n "$AAP_DEMO_GIT_REMOTE" ] && echo "Repo:        $AAP_DEMO_GIT_REMOTE"

  # VM stats
  echo ""
  echo "VM:"
  echo "---"
  local vm_info
  vm_info=$(infra_exec_cmd bash -c '
        # RHEL version
        RHEL=$(cat /etc/redhat-release 2>/dev/null || echo "unknown")
        # OpenShift version
        USHIFT=$(microshift version 2>/dev/null | awk "/MicroShift Version:/{print \$3}" || rpm -q microshift --qf "%{VERSION}" 2>/dev/null || echo "unknown")
        # CPU
        CPUS=$(nproc)
        # Memory
        MEM_TOTAL=$(free -h | awk "/Mem:/{print \$2}")
        MEM_USED=$(free -h | awk "/Mem:/{print \$3}")
        MEM_AVAIL=$(free -h | awk "/Mem:/{print \$7}")
        # Load
        LOAD=$(cat /proc/loadavg | awk "{print \$1, \$2, \$3}")
        # Disk
        DISK=$(df -h /var 2>/dev/null | awk "NR==2{print \$3\"/\"\$2\" (\" \$5 \" used)\"}")
        echo "  OS:           $RHEL"
        echo "  OpenShift:    $USHIFT"
        echo "  CPUs:         $CPUS"
        echo "  Memory:       ${MEM_USED} / ${MEM_TOTAL} (${MEM_AVAIL} available)"
        echo "  Load:         $LOAD"
        echo "  Disk:         $DISK"
  ' 2>/dev/null)
  echo "$vm_info"
  persistent_crio_store_status
  echo ""

  # List application namespaces with pod counts (skip openshift-* and kube-* system namespaces)
  echo "Namespaces:"
  echo "-----------"
  NAMESPACES=$(kubectl get ns --no-headers -o custom-columns=':metadata.name' 2>/dev/null \
    | grep -vE '^(openshift|kube-|default$)' | sort)

  if [ -z "$NAMESPACES" ]; then
    echo "  (no application namespaces found)"
  else
    for ns in $NAMESPACES; do
      POD_TOTAL=$(kubectl get pods -n "$ns" --no-headers 2>/dev/null | grep -cv Completed 2>/dev/null | tr -d "
" || echo 0)
      POD_RUNNING=$(kubectl get pods -n "$ns" --no-headers 2>/dev/null | grep -c "Running" 2>/dev/null || true)
      [ -z "$POD_RUNNING" ] && POD_RUNNING=0
      # Skip empty namespaces
      if [ "$POD_TOTAL" -eq 0 ] 2>/dev/null; then continue; fi
      AAP_CR=$(kubectl get aap -n "$ns" --no-headers 2>/dev/null | awk '{print $1}' | head -1 || true)

      if [ -n "$AAP_CR" ]; then
        AAP_STATUS=$(kubectl get aap "$AAP_CR" -n "$ns" -o jsonpath='{.status.conditions[?(@.type=="Successful")].status}' 2>/dev/null || echo "")
        AAP_RUNNING=$(kubectl get aap "$AAP_CR" -n "$ns" -o jsonpath='{.status.conditions[?(@.type=="Running")].status}' 2>/dev/null || echo "")
        AAP_SUCCESSFUL_REASON=$(kubectl get aap "$AAP_CR" -n "$ns" -o jsonpath='{.status.conditions[?(@.type=="Successful")].reason}' 2>/dev/null || echo "")
        AAP_FAILURE=$(kubectl get aap "$AAP_CR" -n "$ns" -o jsonpath='{.status.conditions[?(@.type=="Failure")].status}' 2>/dev/null || echo "")
        if aap_condition_is_complete "$AAP_STATUS" "$AAP_RUNNING" "$AAP_SUCCESSFUL_REASON" "$AAP_FAILURE"; then
          printf "  %-30s %s/%s pods   \033[1;32m%s\033[0m\n" "$ns" "$POD_RUNNING" "$POD_TOTAL" "$AAP_CR"
        else
          if [ "$AAP_RUNNING" = "True" ]; then
            printf "  %-30s %s/%s pods   \033[1;33m%s (Deploying)\033[0m\n" "$ns" "$POD_RUNNING" "$POD_TOTAL" "$AAP_CR"
          else
            printf "  %-30s %s/%s pods   %s\n" "$ns" "$POD_RUNNING" "$POD_TOTAL" "$AAP_CR"
          fi
        fi
      else
        printf "  %-30s %s/%s pods\n" "$ns" "$POD_RUNNING" "$POD_TOTAL"
      fi
    done
  fi
  echo ""

  # Show deployment routes (exclude OpenShift/system namespaces)
  echo "AAP Deployments:"
  echo "----------------"
  ROUTES=$(kubectl get route -A --no-headers 2>/dev/null \
    | grep -v -E '^(openshift-|kube-|aap-demo-)' \
    | awk '{printf "  https://%s\n", $3}' | sort -u)
  if [ -n "$ROUTES" ]; then
    echo "$ROUTES"
  else
    echo "  (no routes found)"
  fi
  echo ""

  # Show credentials for AAP namespaces
  local _cred_namespaces _cred_found
  _cred_namespaces=$(kubectl get aap -A --no-headers 2>/dev/null | awk '{print $1}' | sort -u)
  _cred_found=false
  if [ -n "$_cred_namespaces" ]; then
    for ns in $_cred_namespaces; do
      local ADMIN_PASSWORD=""
      local ADMIN_SECRET
      ADMIN_SECRET=$(kubectl get aap -n "$ns" -o jsonpath='{.items[0].status.adminPasswordSecret}' 2>/dev/null || true)
      if [ -n "$ADMIN_SECRET" ]; then
        ADMIN_PASSWORD=$(kubectl get secret -n "$ns" "$ADMIN_SECRET" -o jsonpath='{.data.password}' 2>/dev/null | base64 -d 2>/dev/null || true)
      fi
      if [ -z "$ADMIN_PASSWORD" ]; then
        for secret_name in myaap-admin-password aap-admin-password aap-controller-admin-password custom-admin-password; do
          ADMIN_PASSWORD=$(kubectl get secret -n "$ns" "$secret_name" -o jsonpath='{.data.password}' 2>/dev/null | base64 -d 2>/dev/null || true)
          [ -n "$ADMIN_PASSWORD" ] && break
        done
      fi

      if [ -n "$ADMIN_PASSWORD" ]; then
        if [ "$_cred_found" = "false" ]; then
          echo "Credentials:"
          echo "------------"
          _cred_found=true
        fi
        printf "  %-20s admin / %s\n" "$ns:" "$ADMIN_PASSWORD"
      fi
    done
    [ "$_cred_found" = "true" ] && echo ""
  fi

  # Show credentials for Automation Orchestrator (ao addon)
  if echo "$(_addons_list)" | grep -qw "ao" || kubectl get namespace automation-orchestrator &>/dev/null 2>&1; then
    local _ao_ns="automation-orchestrator"
    local _ao_pw="" _ao_secret=""
    _ao_secret=$(kubectl get secret -n "$_ao_ns" -o name 2>/dev/null | grep -i "admin-password" | head -1 || true)
    if [ -n "$_ao_secret" ]; then
      _ao_pw=$(kubectl get "$_ao_secret" -n "$_ao_ns" -o jsonpath='{.data.password}' 2>/dev/null | base64 -d 2>/dev/null || true)
    fi
    if [ -n "$_ao_pw" ]; then
      if [ "$_cred_found" = "false" ]; then
        echo "Credentials:"
        echo "------------"
      fi
      printf "  %-20s admin / %s\n" "$_ao_ns:" "$_ao_pw"
      _cred_found=true
      echo ""
    fi
  fi

  # Show the credential paths for the Keycloak OIDC lab addon without exposing
  # secret values in terminal output or CI logs.
  local _keycloak_state_root="${AAP_DEMO_STATE_DIR:-${AAP_DEMO_DIR:-${XDG_STATE_HOME:-${HOME}/.local/state}/aap-demo}}"
  local _keycloak_state_dir="${KEYCLOAK_STATE_DIR:-${_keycloak_state_root}/addons/keycloak}"
  if [ -z "${KEYCLOAK_STATE_DIR:-}" ] && [ ! -d "$_keycloak_state_dir" ] && [ -d "${HOME}/.aap-demo/keycloak" ]; then
    _keycloak_state_dir="${HOME}/.aap-demo/keycloak"
  fi
  if [ -d "$_keycloak_state_dir" ]; then
    if [ -f "$_keycloak_state_dir/admin-password" ]; then
      if [ "$_cred_found" = "false" ]; then
        echo "Credentials:"
        echo "------------"
        _cred_found=true
      fi
      echo "  Keycloak user password files:"
      echo "    aap-oidc-admin:     ${_keycloak_state_dir}/aap-oidc-admin-password"
      echo "    aap-oidc-operator:  ${_keycloak_state_dir}/aap-oidc-operator-password"
      echo "    aap-oidc-auditor:   ${_keycloak_state_dir}/aap-oidc-auditor-password"
      echo "    aap-oidc-developer: ${_keycloak_state_dir}/aap-oidc-developer-password"
      echo ""
    fi
  fi

  # Show addons with URLs or enable instructions
  local saved_addons
  saved_addons=$(_addons_list)
  echo "Addons:"
  echo "-------"
  for a in $AVAILABLE_ADDONS; do
    local url="" label="" enabled=false
    if echo "$saved_addons" | grep -qw "$a"; then
      enabled=true
    fi
    case "$a" in
      fleet)
        if [ "$enabled" = true ]; then
          if [ -d "${HOME}/.aap-demo/fleet" ] && [ -f "${SCRIPT_DIR}/addons/fleet/fleet.sh" ]; then
            source "${SCRIPT_DIR}/addons/fleet/fleet.sh"
            local _fc
            _fc=$(fleet_count 2>/dev/null || echo "0")
            if [ "$_fc" -gt 0 ] 2>/dev/null; then
              label="${_fc} node(s) running"
            else
              label="enabled (no nodes)"
            fi
          else
            label="enabled"
          fi
        else
          label="disabled"
        fi
        ;;
      mcp-server)
        if [ "$enabled" = true ]; then
          url="https://aap-mcp-${NAMESPACE:-aap-operator}.apps.127.0.0.1.nip.io/mcp"
          if ! kubectl get ansiblemcpserver aap-mcp-server -n "${NAMESPACE:-aap-operator}" &>/dev/null; then
            label="not-deployed"
          fi
        else
          label="disabled"
        fi
        ;;
      portal)
        if [ "$enabled" = true ]; then
          url="https://$(kubectl get route redhat-rhaap-portal -n redhat-rhaap-portal -o jsonpath='{.spec.host}' 2>/dev/null || kubectl get route redhat-rhaap-portal -n ${NAMESPACE:-aap-operator} -o jsonpath='{.spec.host}' 2>/dev/null || true)"
          if [ -z "$url" ] || [ "$url" = "https://" ]; then
            url=""
            label="not-deployed"
          fi
        else
          label="disabled"
        fi
        ;;
      portal-operator)
        local _note=" (AMD64 only)"
        if [ "$enabled" = true ]; then
          label="enabled${_note}"
        else
          label="disabled${_note}"
        fi
        ;;
      ao)
        if [ "$enabled" = true ] || kubectl get namespace automation-orchestrator &>/dev/null 2>&1; then
          label="enabled"
        else
          label="disabled"
        fi
        ;;
      keycloak)
        local _keycloak_namespace="${KEYCLOAK_NAMESPACE:-aap-demo-keycloak}"
        if [ "$enabled" = true ] || kubectl get namespace "$_keycloak_namespace" &>/dev/null 2>&1; then
          url="https://$(kubectl get route keycloak -n "$_keycloak_namespace" -o jsonpath='{.spec.host}' 2>/dev/null || true)"
          if [ "$url" = "https://" ]; then
            url=""
            label="not-deployed"
          fi
        else
          label="disabled"
        fi
        ;;
      *)
        if [ "$enabled" = true ]; then
          label="enabled"
        else
          label="disabled"
        fi
        ;;
    esac
    if [ -n "$url" ] && [ -z "$label" ]; then
      printf "  %-15s %s\n" "$a" "$url"
    elif [ -n "$label" ]; then
      printf "  %-15s %s\n" "$a" "$label"
    else
      printf "  %-15s disabled\n" "$a"
    fi
  done
  echo ""

  # Show both fleet backends. Bash v1 stores QEMU nodes on the host; Python v2
  # stores pod-backed nodes in Kubernetes, so neither state can be inferred
  # from the other's config or filesystem.
  echo "Fleet:"
  echo "------"

  local _fleet_v2_rows _fleet_v2_total _fleet_v2_ready _fleet_v2_err _fleet_v2_rc
  local _fleet_kubectl
  # status does not run cluster setup, so pass the flags the user already gave.
  _fleet_kubectl=(kubectl)
  if [ -n "${KUBECTL_CONTEXT:-}" ]; then
    _fleet_kubectl+=(--context "$KUBECTL_CONTEXT")
  fi
  if [ -n "${KUBECTL_KUBECONFIG:-}" ]; then
    _fleet_kubectl+=(--kubeconfig "$KUBECTL_KUBECONFIG")
  fi
  _fleet_v2_err=$(mktemp)
  # set -e would exit on a failing assignment before the rc could be read.
  _fleet_v2_rc=0
  # -A because the Fleet namespace is configurable. The label keeps the list
  # small, and the timeout keeps a stopped cluster from slowing status down.
  _fleet_v2_rows=$("${_fleet_kubectl[@]}" --request-timeout=5s get pods -A \
    -l app.kubernetes.io/name=fleet-node \
    --no-headers \
    -o custom-columns='NAMESPACE:.metadata.namespace,NAME:.metadata.name,READY:.status.containerStatuses[0].ready,PHASE:.status.phase' \
    2>"$_fleet_v2_err") || _fleet_v2_rc=$?
  if [ "$_fleet_v2_rc" -ne 0 ]; then
    echo "Kubernetes-native Fleet: kubectl failed ($(head -1 "$_fleet_v2_err" | cut -c1-120))"
    rm -f "$_fleet_v2_err"
  elif [ -n "$_fleet_v2_rows" ]; then
    rm -f "$_fleet_v2_err"
    _fleet_v2_total=$(printf '%s\n' "$_fleet_v2_rows" | awk 'NF {count++} END {print count + 0}')
    _fleet_v2_ready=$(printf '%s\n' "$_fleet_v2_rows" | awk '$3 == "true" {count++} END {print count + 0}')
    echo "Kubernetes-native Fleet:"
    printf "  %s/%s pod nodes ready\n" "$_fleet_v2_ready" "$_fleet_v2_total"
    printf '%s\n' "$_fleet_v2_rows" | sed 's/^/  /'
  else
    rm -f "$_fleet_v2_err"
    echo "Kubernetes-native Fleet: no pod nodes"
  fi

  if [ -d "${HOME}/.aap-demo/fleet" ] && [ -f "${SCRIPT_DIR}/addons/fleet/fleet.sh" ]; then
    source "${SCRIPT_DIR}/addons/fleet/fleet.sh"
    local _node_count
    _node_count=$(fleet_count 2>/dev/null || echo "0")
    if [ "$_node_count" -gt 0 ] 2>/dev/null; then
      echo "Legacy Bash v1 Fleet:"
      fleet_list | sed 's/^/  /'
    else
      echo "Legacy Bash v1 Fleet: no QEMU nodes"
    fi
  else
    echo "Legacy Bash v1 Fleet: no QEMU nodes"
  fi
  echo ""
}

cmd_redeploy() {
  # Ensure cluster is accessible (auto-create if needed)
  _verify_cluster || exit 1

  _clean_operator

  # Small pause
  sleep 2

  # Deploy fresh
  echo ""
  echo "Redeploying AAP..."
  echo ""

  deploy_latest
}

cmd_redeploy-all() {
  # Destroy existing cluster (warning shown by cmd_destroy)
  cmd_destroy

  # Small pause
  sleep 2

  # Run full deploy flow (creates cluster, setup, deploy)
  cmd_deploy
}

_remove_temp_swap() {
  [ "$(uname -s)" = "Linux" ] || return 0

  if [ ! -f "${SCRIPT_DIR}/includes/temp-swap.sh" ]; then
    return 0
  fi

  # shellcheck source=includes/temp-swap.sh
  source "${SCRIPT_DIR}/includes/temp-swap.sh"
  echo ""
  echo "Removing temp swap..."
  if aap_demo_temp_swap_disable; then
    return 0
  fi
  echo "  ⚠ Temp swap removal failed (sudo may be required)"
  echo "    Run: ${SCRIPT_DIR}/scripts/enable-temp-swap.sh disable"
  return 1
}
_maybe_save_local_cache_before_destroy() {
  if [ "${_DESTROY_SKIP_CACHE:-false}" = "true" ]; then
    echo "Skipping local image cache save and validation (--skip-cache)"
    return 0
  fi

  # Cache saving is intentionally opt-in: a full AAP image cache can use tens
  # of gigabytes and may take a while to create.
  if [ "${QUIET:-false}" = "true" ] || [ ! -t 0 ]; then
    return 0
  fi

  printf "Cache container images locally before destroying the cluster? [y/N]: "
  local _cache_choice=""
  read -r _cache_choice </dev/tty || _cache_choice=""
  case "${_cache_choice:-n}" in
    [yY]*)
      echo ""
      echo "The next deploy can reuse these cached containers instead of downloading them again."
      echo "Saving container images for the next deployment..."
      if ! bash "${SCRIPT_DIR}/addons/local-cache/deploy.sh" save; then
        echo "⚠ Could not save the local image cache — continuing with cluster deletion"
      elif ! bash "${SCRIPT_DIR}/addons/local-cache/deploy.sh" validate; then
        echo "⚠ Local image cache validation failed — continuing with cluster deletion"
      fi
      ;;
    *)
      echo ""
      ;;
  esac
}

_crc_wait_for_stopped() {
  local timeout="${1:-30}"
  local elapsed=0
  local interval=2
  local status_line state

  while [ "$elapsed" -lt "$timeout" ]; do
    status_line=$(crc status 2>/dev/null | awk -F: '/^[[:space:]]*CRC VM:/ {print $2; exit}' || true)
    state=$(printf '%s' "$status_line" | xargs 2>/dev/null || true)
    case "$state" in
      Stopped) return 0 ;;
      "") sleep "$interval" ;;
      *) sleep "$interval" ;;
    esac
    elapsed=$((elapsed + interval))
  done
  return 1
}

_crc_vm_state() {
  local status_line
  status_line=$(crc status 2>/dev/null | awk -F: '/^[[:space:]]*CRC VM:/ {print $2; exit}' || true)
  printf '%s' "$status_line" | xargs 2>/dev/null || true
}

_crc_stop_if_needed() {
  local state
  state="$(_crc_vm_state)"
  case "$state" in
    Running | Starting | Stopping)
      echo "Stopping CRC cluster before delete..."
      crc stop >/dev/null 2>&1 || true
      _crc_wait_for_stopped 60 || sleep 5
      ;;
  esac
}

_crc_delete_cluster() {
  local output
  _crc_stop_if_needed

  if output=$(crc delete -f 2>&1); then
    return 0
  fi

  if echo "$output" | grep -qi 'invalid state for action'; then
    echo "CRC delete reported an invalid VM state - stopping CRC and retrying..."
    crc stop >/dev/null 2>&1 || true
    _crc_wait_for_stopped 60 || sleep 5
    if output=$(crc delete -f 2>&1); then
      return 0
    fi
  fi

  if output=$(crc delete 2>&1); then
    return 0
  fi

  if echo "$output" | grep -qi 'invalid state for action'; then
    echo "CRC delete still reports an invalid VM state - running crc cleanup..."
    if output=$(crc cleanup 2>&1); then
      return 0
    fi
  fi

  [ -z "$output" ] || echo "$output"
  echo "Manual recovery: run 'crc cleanup' from an elevated PowerShell, then retry 'aap-demo create'."
  return 1
}

cmd_destroy() {
  _maybe_save_local_cache_before_destroy
  local _cache_status=$?
  [ "$_cache_status" -eq 0 ] || return "$_cache_status"
  echo ""
  printf "\033[1maap-demo destroy\033[0m - Deleting CRC cluster...\n"
  echo ""
  echo "✗  WARNING: This will DELETE the entire CRC cluster!"
  echo ""
  echo "  • All cluster data will be PERMANENTLY DESTROYED"
  echo "  • All PVC storage will be LOST"
  echo "  • All deployed applications will be removed"
  if [ "$(uname -s)" = "Linux" ]; then
    echo "  • Temp swap file (if any) will be removed"
  fi
  echo "  • You will need to redeploy AAP from scratch"
  echo ""
  if [ "${QUIET:-false}" != "true" ]; then
    echo "Press Ctrl+C to cancel, or press Enter to continue..."
    echo "Auto-continuing in 10 seconds..."
    read -t 10 -r || true
    echo ""
  fi
  if ! persistent_crio_store_detach; then
    echo "✗ Persistent CRI-O image storage could not be detached — refusing to delete the cluster"
    return 1
  fi

  # Clean up fleet nodes before destroying cluster (addon)
  if [ -d "${HOME}/.aap-demo/fleet" ] && [ -f "${SCRIPT_DIR}/addons/fleet/fleet.sh" ]; then
    source "${SCRIPT_DIR}/addons/fleet/fleet.sh"
    fleet_destroy_all
  fi
  if _crc_delete_cluster; then
    podman system connection remove aap-demo 2>/dev/null || true
    _addons_save ""
    echo "✓ CRC cluster deleted"
    if [ "${_DESTROY_RESET:-false}" = "true" ]; then
      rm -f "$AAP_DEMO_CONFIG"
      echo "✓ Config reset — next 'aap-demo create' will start fresh"
    fi
  else
    echo "✗ CRC delete failed — config preserved"
  fi
  _remove_temp_swap || true
}

cmd_stop() {
  echo ""
  printf "\033[1maap-demo stop\033[0m - Stopping CRC cluster...\n"

  # Stop fleet node VMs (addon; ephemeral — must be recreated after start)
  if [ -d "${HOME}/.aap-demo/fleet" ] && [ -f "${SCRIPT_DIR}/addons/fleet/fleet.sh" ]; then
    source "${SCRIPT_DIR}/addons/fleet/fleet.sh"
    fleet_stop_all
    echo "  (Fleet nodes are ephemeral — recreate with: aap-demo fleet add)"
  fi

  crc stop || true
  echo "✓ CRC cluster stopped"
  echo "To restart: aap-demo start"
}

_wait_for_start_ready() {
  local timeout="${AAP_DEMO_START_TIMEOUT:-180}"
  local interval=5
  local elapsed=0

  while [ "$elapsed" -lt "$timeout" ]; do
    if kubectl cluster-info --request-timeout=5s >/dev/null 2>&1 \
      && kubectl wait --for=condition=Ready node --all --timeout=5s >/dev/null 2>&1; then
      return 0
    fi
    sleep "$interval"
    elapsed=$((elapsed + interval))
  done

  echo "ERROR: Kubernetes was not ready after ${timeout}s" >&2
  echo "  Check: aap-demo diagnose" >&2
  return 1
}

_restart_crc_after_failed_start() {
  echo "CRC did not become ready; restarting CRC to recover its VM state..." >&2
  crc stop >/dev/null 2>&1 || true
  _crc_wait_for_stopped 60 || true
  crc start
}

cmd_start() {
  echo ""
  printf "\033[1maap-demo start\033[0m - Starting CRC cluster...\n"
  _start_crc_cluster
  setup_kubeconfig

  if ! _wait_for_start_ready; then
    if ! _restart_crc_after_failed_start; then
      return 1
    fi
    setup_kubeconfig
    if ! _wait_for_start_ready; then
      return 1
    fi
  fi

  if ! _wait_for_ovn_ready; then
    return 1
  fi

  # Re-apply CoreDNS config (fixes DNS after restarts)
  if [ -f "${SCRIPT_DIR}/includes/crc-create.sh" ]; then
    bash -c "
      AAP_DEMO_CONFIGURE_COREDNS_ONLY=1
      source '${SCRIPT_DIR}/includes/crc-create.sh'
      configure_coredns
    " || return 1
  fi

  if ! _wait_for_start_ready; then
    return 1
  fi

  echo "✓ CRC cluster started"
  echo ""
  echo "Run 'aap-demo status' to check cluster health"
}

_start_crc_cluster() {
  crc start || true
  persistent_crio_store_prepare_or_fallback
  if [ -f /etc/resolver/testing ]; then
    sudo rm -f /etc/resolver/testing
  fi
}

cmd_create() {
  # Show notice (skip if already shown or quiet mode)
  if [ "$QUIET" != "true" ] && [ "${AAP_DEMO_NOTICE_SHOWN:-}" != "1" ]; then
    bash "${SCRIPT_DIR}/includes/aap-demo-notice.sh" || true
    AAP_DEMO_NOTICE_SHOWN=1
  fi

  if ! bash "${SCRIPT_DIR}/includes/crc-create.sh"; then
    _err "OpenShift Local cluster creation failed"
    exit 1
  fi

  persistent_crio_store_prepare_or_fallback

  install_ingress_ca_trust
  setup_kubeconfig
}

# shellcheck source=includes/galaxy-auth.sh
source "${SCRIPT_DIR}/includes/galaxy-auth.sh"

cmd_setup() {
  echo "CRC setup is handled during 'aap-demo create'"
}

_verify_aap_storage_prerequisites() {
  local cr_name="${CR:-minimal}"
  local cr_file="${SCRIPT_DIR}/config/crs/aap-${cr_name}.yaml"

  # Let create_aap_instance report a missing CR file with its existing error.
  [ -f "$cr_file" ] || return 0

  # Only the CRs that explicitly request RWX NFS storage need this check.
  if ! grep -Eq '^[[:space:]]*file_storage_storage_class:[[:space:]]*nfs-local-rwx[[:space:]]*$' "$cr_file"; then
    return 0
  fi

  if kubectl get sc nfs-local-rwx &>/dev/null; then
    return 0
  fi

  echo "ERROR: AAP CR '${cr_name}' requires the missing nfs-local-rwx StorageClass"
  echo "  Hub file storage cannot be provisioned without RWX NFS storage."
  echo "  Run 'aap-demo create' to provision the NFS storage layer, then retry deploy."
  return 1
}

cmd_deploy() {
  aap_demo_configure_aap_version "$AAP_VERSION" || exit 1

  # Show notice/disclaimer
  if [ "$QUIET" != "true" ] && [ "${AAP_DEMO_NOTICE_SHOWN:-}" != "1" ]; then
    bash "${SCRIPT_DIR}/includes/aap-demo-notice.sh" || true
    AAP_DEMO_NOTICE_SHOWN=1
  fi

  # Ensure OpenShift Local is running
  local crc_state
  crc_state=$(infra_get_state 2>/dev/null || echo "not_created")
  if [ "$crc_state" = "not_created" ]; then
    echo "No cluster found. Creating one first..."
    cmd_create
  elif [ "$crc_state" = "stopped" ]; then
    echo "Cluster is stopped. Starting..."
    _start_crc_cluster
  fi

  install_ingress_ca_trust

  # anyuid and privileged SCCs granted in setup_namespace() for all SAs in the namespace
  echo ""
  printf "\033[1maap-demo deploy\033[0m - Deploying AAP to OpenShift Local...\n"
  echo ""
  echo "Infrastructure: OpenShift Local"
  if ! kubectl cluster-info &>/dev/null; then
    echo "ERROR: Cannot connect to cluster"
    echo "  Current context: $(kubectl config current-context 2>/dev/null || echo 'none')"
    echo "  Check your KUBECONFIG or use --context flag"
    exit 1
  fi
  echo "Connected to: $(kubectl config current-context 2>/dev/null)"
  echo ""

  # Verify CRC version matches required version
  _verify_crc_version || exit 1

  # The API can be available while OVN is still crash-looping. Do not create
  # OLM/AAP workloads until the cluster CNI can create pod sandboxes.
  _wait_for_ovn_ready || exit 1

  # Check if AAP already exists — skip OLM and the full deploy if so
  if [ "$FORCE" != "true" ]; then
    AAP_EXISTS=$(kubectl get aap -n "$NAMESPACE" 2>/dev/null | grep -v NAME | head -1 | awk '{print $1}' || true)
    if [ -n "$AAP_EXISTS" ]; then
      echo ""
      echo "✓ AAP instance '$AAP_EXISTS' already exists in namespace $NAMESPACE"
      echo "  Skipping installation, validating existing deployment..."
      echo "  (Use FORCE=true to reinstall)"
      echo ""
      watch_aap
      _aap_demo_run_addon_wire || true
      exit 0
    fi
  fi

  _verify_aap_storage_prerequisites || exit 1

  # Restore any cache left by a previous destroy before OLM and AAP begin
  # pulling images. The cluster and CNI must be ready first so the cache loader
  # can safely import images into the MicroShift runtime.
  # This is independent of the local-cache addon setting so a destroy/create
  # cycle does not require re-enabling the addon first.
  _load_local_cache

  # Install OLM if not present (OpenShift Local doesn't include it)
  if ! KUBECONFIG="${KUBECONFIG:-$(aap_demo_resolve_kubeconfig)}" bash "${SCRIPT_DIR}/addons/olm/deploy.sh"; then
    printf "\n\033[1;31mERROR: OLM installation failed\033[0m\n"
    printf "OLM is required for AAP deployments. Please fix OLM before continuing.\n"
    printf "Try: \033[1maap-demo enable olm\033[0m\n\n"
    exit 1
  fi

  # Refresh kubeconfig before deploy (certs may have changed during OLM install)
  _verify_cluster || exit 1

  # Deploy selected AAP version.
  deploy_latest
}

# -----------------------------------------------------------------------------
# Helper functions
# -----------------------------------------------------------------------------

patch_operator_serviceaccounts() {
  if [ -n "$PULL_SECRET" ]; then
    echo ""
    echo "Patching operator ServiceAccounts with pull secret..."
    sleep 5
    for sa in $(kubectl get serviceaccount -n "$NAMESPACE" -o name 2>/dev/null | grep -E 'operator|controller' | sed 's|serviceaccount/||'); do
      kubectl patch serviceaccount "$sa" -n "$NAMESPACE" \
        -p '{"imagePullSecrets": [{"name": "redhat-operators-pull-secret"}]}' 2>/dev/null || true
    done
    echo "  ✓ Operator ServiceAccounts patched"
  fi
}

deploy_latest() {
  aap_demo_configure_aap_version "$AAP_VERSION" || exit 1

  # Check disk space before deploying (latest catalog images are large)
  _check_disk_space || exit 1

  echo ""
  echo "Deploying AAP from latest catalog..."
  echo "  Version: $AAP_VERSION"
  echo "  Namespace: $NAMESPACE"
  echo ""

  # Auto-detect OCP version from CRC status (e.g. 4.22.0 → 4.22)
  if [ -z "${AAP_OCP_VERSION:-}" ]; then
    _crc_status_json=$(crc status -o json 2>/dev/null || echo '{}')
    _crc_ocp_version=$(aap_demo_json_value openshiftVersion "$_crc_status_json" 2>/dev/null || true)
    if [[ "$_crc_ocp_version" =~ ^([0-9]+\.[0-9]+) ]]; then
      AAP_OCP_VERSION="${BASH_REMATCH[1]}"
    else
      AAP_OCP_VERSION="4.20"
    fi
  fi

  # Validate OCP version format
  if ! [[ "$AAP_OCP_VERSION" =~ ^[0-9]+\.[0-9]+$ ]]; then
    echo "ERROR: Invalid AAP_OCP_VERSION: '$AAP_OCP_VERSION' (expected format: X.Y, e.g. 4.22)"
    exit 1
  fi

  # Setup namespace (creates aap-operator namespace + pull secret)
  setup_namespace
  verify_coredns

  # Relax container signature policy for operator index images (MicroShift 4.22+
  # enforces GPG signatures but the index images may fail verification).
  # Demo-only: disables signature verification for registry.redhat.io on the VM.
  # shellcheck source=includes/infra-crc.sh
  source "${SCRIPT_DIR}/includes/infra-crc.sh" 2>/dev/null || true
  # shellcheck source=includes/olm-catalog-signature.sh
  source "${SCRIPT_DIR}/includes/olm-catalog-signature.sh"
  _deploy_preset="$(_detect_crc_preset 2>/dev/null || echo microshift)"
  if [ "$_deploy_preset" = "microshift" ] && needs_signature_policy_relaxation; then
    echo ""
    echo "Relaxing container signature policy for registry.redhat.io (MicroShift 4.22+)..."
    refresh_crc_ssh_config 2>/dev/null || true
    if ! maybe_relax_redhat_registry_signature_policy; then
      echo "  WARNING: Could not relax signature policy — catalog pull may fail"
      echo "  Try: crc start && aap-demo ssh   # verify VM SSH works, then re-run deploy"
    fi
  fi

  # Create CatalogSource in aap-operator namespace
  # (not openshift-marketplace — upstream OLM doesn't create pods there on OpenShift Local)
  echo ""
  _catalog_image="registry.redhat.io/redhat/redhat-operator-index:v${AAP_OCP_VERSION}"
  _cached_catalog_image="$(_cached_operator_catalog_ref "$AAP_OCP_VERSION" "$AAP_VERSION")"
  _existing_catalog_address=$(kubectl get catalogsource redhat-operators -n "$NAMESPACE" \
    -o jsonpath='{.spec.address}' 2>/dev/null || true)
  _managed_catalog_address="redhat-operators-registry.${NAMESPACE}.svc:50051"
  if [ "$_existing_catalog_address" = "$_managed_catalog_address" ] \
    || { [ -z "$_existing_catalog_address" ] \
      && [ "$_deploy_preset" = "microshift" ] \
      && needs_signature_policy_relaxation; }; then
    # The 4.22 index can need over two minutes to initialize; OLM's generated
    # catalog pod has a fixed, shorter startup probe and restarts indefinitely.
    echo "Creating catalog registry with extended startup probe (OCP $AAP_OCP_VERSION)..."
    sed -e "s|image: registry.redhat.io/redhat/redhat-operator-index:v[0-9.]*|image: ${_cached_catalog_image:-$_catalog_image}|" \
      -e "s|namespace: aap-operator|namespace: $NAMESPACE|g" \
      "${SCRIPT_DIR}/config/olm/catalog-registry.yaml" | kubectl apply -f - || exit 1
    sed -e "s|namespace: aap-operator|namespace: $NAMESPACE|" \
      -e "s|address: redhat-operators-registry.aap-operator.svc:50051|address: ${_managed_catalog_address}|" \
      "${SCRIPT_DIR}/config/olm/catalogsource-address.yaml" | kubectl apply -f - || exit 1
  elif [ -n "$_existing_catalog_address" ]; then
    echo "Using existing external CatalogSource: $_existing_catalog_address"
  else
    if [ -n "$_cached_catalog_image" ]; then
      _catalog_image="$_cached_catalog_image"
      echo "Creating CatalogSource from cached digest (OCP $AAP_OCP_VERSION)..."
    else
      echo "Creating CatalogSource (OCP $AAP_OCP_VERSION)..."
    fi
    sed -e "s|image: registry.redhat.io/redhat/redhat-operator-index:v[0-9.]*|image: ${_catalog_image}|" \
      -e "s|namespace: aap-operator|namespace: $NAMESPACE|" \
      "${SCRIPT_DIR}/config/olm/catalogsource.yaml" | kubectl apply -f -
  fi

  # Wait for CatalogSource — skip if already READY
  _catsrc_status=$(kubectl get catalogsource redhat-operators -n "$NAMESPACE" \
    -o jsonpath='{.status.connectionState.lastObservedState}' 2>/dev/null || echo "")
  if [ "$_catsrc_status" = "READY" ]; then
    echo "  ✓ CatalogSource already ready"
    CATSRC_READY=true
  else
    echo ""
    echo "Waiting for CatalogSource to be ready..."
    echo "  (The operator index is multi-GB; this can take 10+ minutes on first pull)"
    if wait_for_catalog_ready "$NAMESPACE"; then
      echo "  ✓ CatalogSource is ready"
      CATSRC_READY=true
    else
      echo "✗ CatalogSource not ready after $(catalog_wait_timeout_seconds)s"
      echo "  Check: kubectl describe pods -n $NAMESPACE"
      exit 1
    fi
  fi

  # Create OperatorGroup
  echo ""
  echo "Creating OperatorGroup..."
  sed -e "s|namespace: aap|namespace: $NAMESPACE|g" \
    -e "s|name: aap-og|name: ${NAMESPACE}-og|" \
    -e "s|- aap|- $NAMESPACE|" \
    "${SCRIPT_DIR}/config/olm/operatorgroup.yaml" | kubectl apply -f -

  # Create Subscription
  echo ""
  echo "Creating Subscription..."
  sed -E -e "s|namespace: aap|namespace: $NAMESPACE|" \
    -e "s|channel: stable-2\.[0-9]+|channel: $AAP_CHANNEL|" \
    "${SCRIPT_DIR}/config/olm/subscription.yaml" | kubectl apply -f -

  # OLM creates the operator deployment asynchronously after the Subscription
  # is applied. Rewrite immediately, then repeat during the CSV wait so a
  # cached digest is applied as soon as the generated workload appears.
  _rewrite_local_cache_refs

  # Wait for CSV
  echo ""
  echo "Waiting for CSV to be created..."
  CSV_NAME=""
  for i in $(seq 1 60); do
    _rewrite_local_cache_refs
    CSV_NAME=""
    while IFS= read -r _csv_name; do
      if aap_demo_csv_matches_aap_version "$_csv_name"; then
        CSV_NAME="$_csv_name"
        break
      fi
    done < <(kubectl get csv -n "$NAMESPACE" -o name 2>/dev/null \
      | sed 's|^clusterserviceversion.operators.coreos.com/||')
    if [ -n "$CSV_NAME" ]; then
      echo "Found CSV: $CSV_NAME"
      break
    fi
    echo "  Waiting for CSV... ($i/60)"
    sleep 10
  done

  if [ -z "$CSV_NAME" ]; then
    echo "✗ CSV not found after 10 minutes"
    echo "Check: kubectl get subscription -n $NAMESPACE"
    exit 1
  fi

  # Wait for CSV to succeed
  echo ""
  echo "Waiting for CSV to reach Succeeded phase..."
  kubectl wait --for=jsonpath='{.status.phase}'=Succeeded csv/"$CSV_NAME" -n "$NAMESPACE" --timeout=600s || true

  create_aap_instance

  # Watch deployment
  watch_aap
}

verify_coredns() {
  local corefile
  corefile=$(kubectl get configmap dns-default -n openshift-dns -o jsonpath='{.data.Corefile}' 2>/dev/null || echo "")
  if [ -z "$corefile" ]; then
    return 0
  fi

  local _needs_fix=false
  if [[ "$corefile" == *"rewrite"*"router-internal-default"* ]]; then
    if [[ "$corefile" == *"baseDomain:"* ]]; then
      printf "  \033[1;33mCoreDNS rewrite rule is malformed — fixing...\033[0m\n"
      _needs_fix=true
    fi
  else
    printf "  CoreDNS missing rewrite rule — configuring...\n"
    _needs_fix=true
  fi

  if [ "$_needs_fix" = true ] && [ -f "${SCRIPT_DIR}/includes/crc-create.sh" ]; then
    bash -c "
      AAP_DEMO_CONFIGURE_COREDNS_ONLY=1
      source '${SCRIPT_DIR}/includes/crc-create.sh'
      configure_coredns
    " || {
      printf "  \033[1;33mWARNING: CoreDNS auto-fix failed\033[0m\n"
      echo "  Run 'aap-demo create' to configure CoreDNS manually."
    }
  fi
}

_grant_sccs() {
  local ns="$1"
  local _rc=0
  if command -v oc &>/dev/null; then
    local _scc_output
    _scc_output=$(oc adm policy add-scc-to-group anyuid "system:serviceaccounts:${ns}" 2>&1) || {
      _err "Failed to grant anyuid SCC to namespace ${ns}"
      echo "  oc output: $_scc_output"
      echo "  Fix manually: oc adm policy add-scc-to-group anyuid system:serviceaccounts:${ns}"
      _rc=1
    }
    _scc_output=$(oc adm policy add-scc-to-group privileged "system:serviceaccounts:${ns}" 2>&1) || {
      _err "Failed to grant privileged SCC to namespace ${ns}"
      echo "  oc output: $_scc_output"
      echo "  Fix manually: oc adm policy add-scc-to-group privileged system:serviceaccounts:${ns}"
      _rc=1
    }
  else
    # Fallback: apply SCCs via kubectl (OpenShift Local where oc may not be available)
    echo "  'oc' not found — granting SCCs via kubectl..."
    for scc_name in anyuid privileged; do
      local crb_name="system:openshift:scc:${scc_name}:${ns}"
      if ! kubectl get clusterrolebinding "$crb_name" &>/dev/null; then
        kubectl create clusterrolebinding "$crb_name" \
          --clusterrole="system:openshift:scc:${scc_name}" \
          --group="system:serviceaccounts:${ns}" 2>&1 || {
          _err "Failed to create ClusterRoleBinding for ${scc_name} SCC"
          _rc=1
        }
      fi
    done
  fi
  return $_rc
}

setup_namespace() {
  echo "Setting up namespace..."
  # If namespace is terminating, wait for it to finish (max 30s) then force-clear
  local _ns_status
  _ns_status=$(kubectl get namespace "$NAMESPACE" -o jsonpath='{.status.phase}' 2>/dev/null || echo "")
  if [ "$_ns_status" = "Terminating" ]; then
    echo "  Namespace $NAMESPACE is terminating, waiting..."
    for i in $(seq 1 15); do
      sleep 2
      _ns_status=$(kubectl get namespace "$NAMESPACE" -o jsonpath='{.status.phase}' 2>/dev/null || echo "")
      [ "$_ns_status" != "Terminating" ] && break
    done
    # Force-clear if still stuck
    if [ "$_ns_status" = "Terminating" ]; then
      echo "  Force-clearing stuck namespace..."
      kubectl get namespace "$NAMESPACE" -o json 2>/dev/null \
        | aap_demo_json_clear_namespace_finalizers \
        | kubectl replace --raw "/api/v1/namespaces/$NAMESPACE/finalize" -f - 2>/dev/null || true
      sleep 2
    fi
  fi
  kubectl create namespace "$NAMESPACE" 2>/dev/null || true

  # Grant SCCs — required for pods to bind privileged ports
  if ! command -v oc &>/dev/null && command -v crc &>/dev/null; then
    local _crc_oc_path
    _crc_oc_path=$(crc oc-env 2>/dev/null | grep 'PATH=' | sed 's/.*PATH="\([^:]*\):.*/\1/' | head -1)
    [ -n "$_crc_oc_path" ] && [ -d "$_crc_oc_path" ] && export PATH="$_crc_oc_path:$PATH"
  fi
  _grant_sccs "$NAMESPACE"
  kubectl label namespace "$NAMESPACE" \
    pod-security.kubernetes.io/enforce=privileged \
    pod-security.kubernetes.io/audit=privileged \
    pod-security.kubernetes.io/warn=privileged --overwrite

  # Create pull secret
  PULL_SECRET=""
  # Latest only needs registry.redhat.io credentials
  for path in "${PULL_SECRET_PATH:-}" "$HOME/.aap-demo/pull-secret" "$HOME/.aap-demo/pull-secret.txt" "$HOME/.aap-demo/pull-secret.json"; do
    if [ -n "$path" ] && [ -f "$path" ]; then
      PULL_SECRET="$path"
      break
    fi
  done

  if [ -n "$PULL_SECRET" ]; then
    echo "Using pull secret: $PULL_SECRET"
    kubectl delete secret redhat-operators-pull-secret -n "$NAMESPACE" 2>/dev/null || true
    kubectl create secret generic redhat-operators-pull-secret \
      --from-file=.dockerconfigjson="$PULL_SECRET" \
      --type=kubernetes.io/dockerconfigjson \
      -n "$NAMESPACE"

    # Add pull secret to default ServiceAccount (merge, don't replace)
    # This ensures pods using the default SA (e.g., postgres, redis) can pull images
    echo "Adding imagePullSecrets to default ServiceAccount..."
    EXISTING_SECRETS=$(kubectl get serviceaccount default -n "$NAMESPACE" -o jsonpath='{.imagePullSecrets[*].name}' 2>/dev/null || echo "")
    if echo "$EXISTING_SECRETS" | grep -q "redhat-operators-pull-secret"; then
      echo "  ✓ Pull secret already attached to default SA"
    else
      # Build merged imagePullSecrets array
      SECRETS_JSON='[{"name": "redhat-operators-pull-secret"}'
      for secret in $EXISTING_SECRETS; do
        SECRETS_JSON="${SECRETS_JSON}, {\"name\": \"${secret}\"}"
      done
      SECRETS_JSON="${SECRETS_JSON}]"
      kubectl patch serviceaccount default -n "$NAMESPACE" \
        -p "{\"imagePullSecrets\": ${SECRETS_JSON}}" 2>/dev/null || true
      echo "  ✓ Pull secret added to default SA"
    fi
  else
    echo "WARNING: No pull secret found"
  fi
}

deploy_operator_sdk() {
  local bundle_img="$1"

  echo ""
  echo "Running operator-sdk bundle..."

  # Check for operator-sdk
  if ! command -v operator-sdk >/dev/null 2>&1; then
    echo "ERROR: operator-sdk not found"
    echo "Install with: brew install operator-sdk"
    exit 1
  fi

  operator-sdk run bundle "$bundle_img" \
    --namespace "$NAMESPACE" \
    --security-context-config restricted \
    --timeout 10m \
    --pull-secret-name redhat-operators-pull-secret
}

_load_local_cache() {
  if [ "${AAP_DEMO_SKIP_CACHE:-false}" = "true" ]; then
    echo "Skipping local image cache (AAP_DEMO_SKIP_CACHE=true)"
    return 0
  fi
  # Loading is safe and quiet when no cache exists. Always check so a
  # destroy/create cycle can reuse a cache even though destroy clears addons.
  AAP_DEMO_LOCAL_CACHE_QUIET=1 bash "${SCRIPT_DIR}/addons/local-cache/deploy.sh" load
}

_cached_operator_catalog_ref() {
  [ "${AAP_DEMO_SKIP_CACHE:-false}" = "true" ] && return 0
  AAP_DEMO_LOCAL_CACHE_QUIET=1 bash "${SCRIPT_DIR}/addons/local-cache/deploy.sh" \
    catalog-ref "$1" "${2:-$AAP_VERSION}" 2>/dev/null || true
}

_rewrite_local_cache_refs() {
  [ "${AAP_DEMO_SKIP_CACHE:-false}" = "true" ] && return 0
  # Operators publish image references in generated workload templates. Keep
  # those templates aligned with the platform digests imported from cache.
  AAP_DEMO_LOCAL_CACHE_QUIET=1 bash "${SCRIPT_DIR}/addons/local-cache/deploy.sh" rewrite || true
}

_ensure_aap_storage_pvcs() {
  local cr_file="$1"
  local aap_name ns manifest

  aap_name=$(grep '^  name:' "$cr_file" 2>/dev/null | head -1 | awk '{print $2}')
  [ -n "$aap_name" ] || aap_name="aap"
  ns="${NAMESPACE:-aap-operator}"

  if ! kubectl get sc nfs-local-rwx &>/dev/null; then
    return 0
  fi

  manifest="${SCRIPT_DIR}/config/manifests/aap-storage-pvcs.yaml"
  if [ ! -f "$manifest" ]; then
    echo "  ⚠ Storage PVC manifest not found — postgres may use cluster default StorageClass"
    return 0
  fi

  echo "  Ensuring postgres and hub-redis PVCs use nfs-local-rwx..."
  sed -e "s/__NAMESPACE__/${ns}/g" -e "s/__AAP_NAME__/${aap_name}/g" "$manifest" | kubectl apply -f -
}

create_aap_instance() {
  echo ""
  echo "Creating AAP instance..."

  # Determine CR file (default: minimal, can override with CR=name)
  local cr_name="${CR:-minimal}"
  local cr_file="${SCRIPT_DIR}/config/crs/aap-${cr_name}.yaml"

  if [ ! -f "$cr_file" ]; then
    echo "ERROR: CR file not found: $cr_file"
    echo "Available CRs:"
    ls -1 "${SCRIPT_DIR}/config/crs/" | sed 's/aap-//; s/.yaml//'
    exit 1
  fi

  _ensure_aap_storage_pvcs "$cr_file"

  # For noingress CRs, substitute PUBLIC_URL placeholder
  if [[ "$cr_name" == *"noingress"* ]]; then
    # Auto-construct URL from POD_NAME, POD_NAMESPACE, BASE_DOMAIN if PUBLIC_URL not provided
    if [ -z "$PUBLIC_URL" ]; then
      if [ -n "$POD_NAME" ] && [ -n "$POD_NAMESPACE" ] && [ -n "$BASE_DOMAIN" ]; then
        PUBLIC_URL="https://aap-${POD_NAME}-${POD_NAMESPACE}.${BASE_DOMAIN}"
        echo "Auto-constructed PUBLIC_URL: $PUBLIC_URL"
      else
        echo "ERROR: PUBLIC_URL required for noingress CR"
        echo ""
        echo "Option 1 - Full URL:"
        echo "  aap-demo deploy CR=minimal-noingress PUBLIC_URL=https://aap.apps.example.com"
        echo ""
        echo "Option 2 - Auto-construct from components:"
        echo "  aap-demo deploy CR=minimal-noingress POD_NAME=engkube-runner POD_NAMESPACE=engkube BASE_DOMAIN=apps.ocp.rdu.eng.ansible.com"
        echo "  -> https://aap-engkube-runner-engkube.apps.ocp.rdu.eng.ansible.com"
        exit 1
      fi
    fi
    echo "Using CR: $cr_name with PUBLIC_URL=$PUBLIC_URL"
    sed "s|__PUBLIC_BASE_URL__|${PUBLIC_URL}|g" "$cr_file" | kubectl apply -f - -n "$NAMESPACE"
  else
    echo "Using CR: $cr_name"
    # Inject route_host for nip.io domain resolution
    awk -v host="aap-hub-${NAMESPACE}.apps.127.0.0.1.nip.io" \
      '/storage_type: file/{print; print "    route_host: " host; next} {print}' \
      "$cr_file" | kubectl apply -f - -n "$NAMESPACE"
  fi

  # Patch gateway deployment for OpenShift Local compatibility
  # The gateway pod needs NET_BIND_SERVICE capability but the operator
  # doesn't add it. On full OpenShift the privileged SCC grants all
  # capabilities automatically, but on OpenShift Local the SCC admission
  # controller picks restricted-v2 which doesn't include it.
  _patch_gateway_capability
}

_patch_gateway_capability() {
  local aap_name
  aap_name=$(kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || echo "")
  [ -z "$aap_name" ] && return 0

  local deploy_name="${aap_name}-gateway"
  echo ""
  echo "Waiting for gateway deployment..."

  # Wait for gateway deployment to appear (operator creates it during reconciliation)
  local attempts=0
  while ! kubectl get deployment "$deploy_name" -n "$NAMESPACE" &>/dev/null; do
    attempts=$((attempts + 1))
    if [ "$attempts" -gt 60 ]; then
      echo "  ⚠ Gateway deployment not found after 5 minutes — skipping capability patch"
      return 0
    fi
    sleep 5
  done

  # Scale to 1 immediately — before capability patch — to prevent concurrent
  # migration race when 2+ replicas spin up simultaneously on fast systems.
  local current_replicas
  current_replicas=$(kubectl get deployment "$deploy_name" -n "$NAMESPACE" -o jsonpath='{.spec.replicas}' 2>/dev/null || echo "")
  if [ "$current_replicas" != "1" ]; then
    echo "  Setting gateway replicas to 1 (prevents concurrent migration race condition)..."
    if kubectl patch deployment "$deploy_name" -n "$NAMESPACE" --type=merge -p '{"spec":{"replicas":1}}' &>/dev/null; then
      echo "  ✓ Gateway replicas set to 1"
    else
      echo "  ⚠ Gateway replica patch failed — migration race may occur"
    fi
  fi

  # Check if already patched. OpenShift Local's restricted SCC also needs
  # supplemental group 0 for the gateway's supervisord socket.
  local existing_caps existing_supplemental_groups
  existing_caps=$(kubectl get deployment "$deploy_name" -n "$NAMESPACE" -o jsonpath='{.spec.template.spec.containers[?(@.name=="api")].securityContext.capabilities.add}' 2>/dev/null || echo "")
  existing_supplemental_groups=$(kubectl get deployment "$deploy_name" -n "$NAMESPACE" -o jsonpath='{.spec.template.spec.securityContext.supplementalGroups}' 2>/dev/null || echo "")

  local needs_capability=true needs_supplemental_group=true
  if [[ "$existing_caps" == *"NET_BIND_SERVICE"* ]]; then
    needs_capability=false
  fi
  if [[ "$existing_supplemental_groups" == *"0"* ]]; then
    needs_supplemental_group=false
  fi

  if [ "$needs_capability" = false ] && [ "$needs_supplemental_group" = false ]; then
    echo "  ✓ Gateway already has NET_BIND_SERVICE and supplementalGroups [0]"
    return 0
  fi

  echo "  Patching gateway security context (NET_BIND_SERVICE + supplementalGroups [0])..."
  if kubectl patch deployment "$deploy_name" -n "$NAMESPACE" --type=strategic \
    -p '{"spec":{"template":{"spec":{"securityContext":{"supplementalGroups":[0]},"containers":[{"name":"api","securityContext":{"capabilities":{"add":["NET_BIND_SERVICE"]}}}]}}}}' &>/dev/null; then
    echo "  ✓ Gateway patched — pod will restart with correct security context"
  else
    echo "  ⚠ Gateway patch failed — may need manual fix if gateway crashes"
  fi
}

watch_aap() {
  NAMESPACE="${NAMESPACE:-aap-operator}"
  export KUBECONFIG="${KUBECONFIG:-$(aap_demo_resolve_kubeconfig)}"

  TIMEOUT=3600 # 60 minutes
  INTERVAL=10  # seconds between refreshes
  WATCH_START=$(date +%s)

  while true; do
    _rewrite_local_cache_refs
    # clear requires TERM to be set (fails in nohup/cron)
    if [ -n "${TERM:-}" ] && [ "$TERM" != "dumb" ]; then
      clear
    fi

    # Calculate elapsed time
    NOW=$(date +%s)
    ELAPSED=$((NOW - WATCH_START))

    # Get cluster info
    CLUSTER=$(kubectl config current-context 2>/dev/null || echo "unknown")

    echo "=== AAP Deployment Status (${ELAPSED}s elapsed) ==="
    echo "Cluster: $CLUSTER | Namespace: $NAMESPACE"
    echo "Press Ctrl+C to exit"
    echo ""

    # AAP CR status
    echo "AAP CR:"
    kubectl get aap -n "$NAMESPACE" 2>/dev/null || echo "  No AAP CR found"
    echo ""

    # AAP conditions
    echo "Conditions:"
    kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[*].status.conditions}' 2>/dev/null \
      | jq -r '.[] | "  \(.type): \(.status) - \(.reason // .message // "n/a")"' 2>/dev/null || echo "  No status yet"
    echo ""

    # Pods
    echo "Pods:"
    kubectl get pods -n "$NAMESPACE" 2>/dev/null || echo "  No pods found"
    echo ""

    # Routes
    echo "Routes:"
    kubectl get route -n "$NAMESPACE" 2>/dev/null || echo "  No routes found"
    echo ""

    # Always show credentials if admin secret exists
    ADMIN_SECRET=$(kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[0].status.adminPasswordSecret}' 2>/dev/null || true)
    if [ -n "$ADMIN_SECRET" ]; then
      ADMIN_PASSWORD=$(kubectl get secret -n "$NAMESPACE" "$ADMIN_SECRET" -o jsonpath='{.data.password}' 2>/dev/null | base64 -d 2>/dev/null || true)
      if [ -n "$ADMIN_PASSWORD" ]; then
        AAP_URL=$(kubectl get route -n "$NAMESPACE" -o jsonpath='{.items[0].spec.host}' 2>/dev/null || echo "(route not found)")
        echo "Credentials:"
        echo "  URL:      https://$AAP_URL"
        echo "  Username: admin"
        echo "  Password: $ADMIN_PASSWORD"
        echo ""
      fi
    fi

    # Check if deployment is complete. AAP 2.7 reports a terminal
    # Successful=False/reason=Successful alongside Running=True.
    SUCCESSFUL=$(kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[0].status.conditions[?(@.type=="Successful")].status}' 2>/dev/null || echo "")
    RUNNING=$(kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[0].status.conditions[?(@.type=="Running")].status}' 2>/dev/null || echo "")
    SUCCESSFUL_REASON=$(kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[0].status.conditions[?(@.type=="Successful")].reason}' 2>/dev/null || echo "")
    FAILURE=$(kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[0].status.conditions[?(@.type=="Failure")].status}' 2>/dev/null || echo "")
    if aap_condition_is_complete "$SUCCESSFUL" "$RUNNING" "$SUCCESSFUL_REASON" "$FAILURE"; then
      # Get admin password from secret
      ADMIN_PASSWORD=""
      ADMIN_SECRET=$(kubectl get aap -n "$NAMESPACE" -o jsonpath='{.items[0].status.adminPasswordSecret}' 2>/dev/null || true)
      if [ -n "$ADMIN_SECRET" ]; then
        ADMIN_PASSWORD=$(kubectl get secret -n "$NAMESPACE" "$ADMIN_SECRET" -o jsonpath='{.data.password}' 2>/dev/null | base64 -d 2>/dev/null || true)
      fi
      # Fallback to common secret names
      if [ -z "$ADMIN_PASSWORD" ]; then
        for secret_name in aap-admin-password aap-controller-admin-password custom-admin-password; do
          ADMIN_PASSWORD=$(kubectl get secret -n "$NAMESPACE" "$secret_name" -o jsonpath='{.data.password}' 2>/dev/null | base64 -d 2>/dev/null || true)
          if [ -n "$ADMIN_PASSWORD" ]; then
            break
          fi
        done
      fi

      echo "✓ AAP deployment successful!"
      echo ""
      # Show CSV and namespace
      CSV_NAME=$(kubectl get csv -n "$NAMESPACE" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)
      if [ -n "$CSV_NAME" ]; then
        echo "CSV: $CSV_NAME"
      fi
      echo "Namespace: $NAMESPACE"
      echo ""
      AAP_URL=$(kubectl get route -n "$NAMESPACE" -o jsonpath='{.items[0].spec.host}' 2>/dev/null || echo "(route not found)")
      echo "AAP UI: https://$AAP_URL"
      echo ""
      echo "Username: admin"
      if [ -n "$ADMIN_PASSWORD" ]; then
        echo "Password: $ADMIN_PASSWORD"
      else
        echo "Password: (run: kubectl get secret -n $NAMESPACE aap-admin-password -o jsonpath='{.data.password}' | base64 -d)"
      fi
      echo ""

      _aap_demo_run_addon_wire || true
      return 0
    fi

    # Check timeout
    if [ "$ELAPSED" -ge "$TIMEOUT" ]; then
      echo "WARNING: Deployment not complete after 60 minutes"
      echo "Check: kubectl get aap -n $NAMESPACE -o yaml"
      return 1
    fi

    sleep "$INTERVAL"
  done
}

# ---------------------------------------------------------------------------
# Fleet nodes: managed RHEL VMs for AAP demos (addon)
# ---------------------------------------------------------------------------

# A pip/pipx entry point: an .exe launcher on Windows, a python shebang, or
# pip's /bin/sh wrapper that execs python, written when the interpreter path
# has a space or is too long for a shebang (pipx on macOS).
_fleet_is_python_entry_point() {
  local first="" second=""
  case "$1" in
    *.exe) return 0 ;;
  esac
  [ -f "$1" ] || return 1
  { IFS= read -r first && IFS= read -r second; } <"$1" 2>/dev/null || true
  case "$first" in
    '#!'*python*) return 0 ;;
  esac
  case "$first" in
    '#!/bin/sh'*) case "$second" in "'''exec' "*python*) return 0 ;; esac ;;
  esac
  return 1
}

_fleet_delegate_v2() {
  local python_bin=""
  local candidate
  local forwarded=("$@")

  if [ -n "${KUBECTL_CONTEXT:-}" ]; then
    forwarded=(--context "$KUBECTL_CONTEXT" "${forwarded[@]}")
  fi
  if [ -n "${KUBECTL_KUBECONFIG:-}" ]; then
    forwarded=(--kubeconfig "$KUBECTL_KUBECONFIG" "${forwarded[@]}")
  fi

  if [ -n "${AAP_DEMO_PYTHON:-}" ] && command -v "$AAP_DEMO_PYTHON" >/dev/null 2>&1; then
    if "$AAP_DEMO_PYTHON" -c 'import yaml' >/dev/null 2>&1; then
      python_bin="$AAP_DEMO_PYTHON"
    fi
  fi

  # The installed Python release comes before a checkout's .venv, so a stale
  # .venv cannot shadow it. Only a pipx/pip entry point counts: a Python
  # shebang, or an .exe launcher on Windows. Anything else named aap-demo
  # (this bash script, a wrapper) is skipped.
  if [ -z "$python_bin" ]; then
    candidate=$(command -v aap-demo 2>/dev/null || true)
    if [ -n "$candidate" ] && _fleet_is_python_entry_point "$candidate"; then
      "$candidate" "${forwarded[@]}"
      return
    fi
  fi

  for candidate in "${SCRIPT_DIR}/.venv/bin/python" "${SCRIPT_DIR}/.venv/bin/python3"; do
    if [ -z "$python_bin" ] && [ -x "$candidate" ] && "$candidate" -c 'import yaml' >/dev/null 2>&1; then
      python_bin="$candidate"
    fi
  done

  if [ -z "$python_bin" ] && command -v python3 >/dev/null 2>&1 \
    && python3 -c 'import yaml' >/dev/null 2>&1; then
    python_bin="$(command -v python3)"
  fi

  if [ -z "$python_bin" ]; then
    _err "Python is required for the v2 CLI"
    echo "  Install the project dependencies or set AAP_DEMO_PYTHON=/path/to/python3"
    return 1
  fi
  if [ ! -d "${SCRIPT_DIR}/src/aap_demo" ]; then
    _err "Python v2 CLI is not available from this checkout"
    echo "  Install the Python aap-demo package or run the v2 checkout"
    return 1
  fi

  PYTHONPATH="${SCRIPT_DIR}/src${PYTHONPATH:+:${PYTHONPATH}}" \
    "$python_bin" -m aap_demo "${forwarded[@]}"
}

_fleet_delegate_kube_native() {
  _fleet_delegate_v2 fleet --backend kube-native "$@"
}

cmd_fleet_qemu() {
  local fleet_dir="${SCRIPT_DIR}/addons/fleet"
  if [ ! -f "${fleet_dir}/fleet.sh" ]; then
    _err "Fleet addon not found"
    echo "  Expected: ${fleet_dir}/fleet.sh"
    return 1
  fi

  source "${fleet_dir}/fleet.sh"
  source "${fleet_dir}/fleet-aap.sh"

  local subcmd="${1:-}"
  shift 2>/dev/null || true

  case "$subcmd" in
    add)
      local count="" image=""
      for narg in "$@"; do
        if [[ "$narg" =~ ^[0-9]+$ ]]; then
          count="$narg"
        elif [[ "$narg" == --image=* ]]; then
          image="${narg#*=}"
        else
          image="$narg"
        fi
      done

      count="${count:-1}"
      image="${image:-${FLEET_IMAGE:-}}"

      _verify_cluster || return 1
      fleet_check_prereqs || return 1
      if ! fleet_acquire_image "$image"; then
        return 1
      fi
      image="${FLEET_ACQUIRED_IMAGE:-}"
      if [ -z "$image" ]; then
        _err "Fleet did not resolve a QCOW2 image"
        return 1
      fi
      fleet_check_prereqs "$image" || return 1
      fleet_create_all "$count" "$image"
      _fleet_save_image_config "$image"
      fleet_register_aap
      ;;
    remove)
      local target="${1:-1}"
      if [[ "$target" =~ ^[0-9]+$ ]]; then
        for narg in "$@"; do
          if [[ "$narg" =~ ^[0-9]+$ ]]; then
            target="$narg"
            break
          fi
        done
        local indices
        indices=$(_fleet_running_indices)
        local to_remove
        to_remove=$(echo "$indices" | tail -n "$target")
        for idx in $to_remove; do
          local hn="aap-fleet-node-${idx}"
          fleet_node_deregister_host "$hn" 2>/dev/null || true
        done
        fleet_remove_last "$target"
      else
        local hn="$target"
        [[ "$hn" != aap-fleet-node-* ]] && hn="aap-fleet-node-${hn}"
        fleet_node_deregister_host "$hn" 2>/dev/null || true
        fleet_remove_by_name "$target"
      fi
      ;;
    list)
      echo ""
      printf "\033[1mLegacy QEMU Fleet Nodes (Bash v1)\033[0m\n"
      echo ""
      fleet_list
      ;;
    destroy)
      _verify_cluster 2>/dev/null && fleet_deregister_aap 2>/dev/null || true
      fleet_destroy_all
      ;;
    *)
      echo "Usage: aap-demo fleet <subcommand>"
      echo ""
      echo "Subcommands:"
      echo "  add [count] --image <path-or-url>  Create fleet node VMs"
      echo "  remove [count|name]          Remove fleet node VMs"
      echo "  list                         List fleet node VMs"
      echo "  destroy                      Remove all VMs and AAP resources"
      echo ""
      echo "Options:"
      echo "  --image <path-or-url>  Local QCOW2 or http(s) URL"
      echo "  FLEET_DOWNLOAD_IMAGE=true  Download CentOS Stream 9 GenericCloud"
      echo "  FLEET_NODE_MEM=N   VM memory in MB (default: 1024)"
      echo "  FLEET_NODE_CPUS=N  VM CPU count (default: 2)"
      echo ""
      echo "Examples:"
      echo "  aap-demo fleet add 3 --image ~/rhel9.qcow2"
      echo "  aap-demo fleet list"
      echo "  aap-demo fleet remove 1"
      echo "  aap-demo fleet destroy"
      ;;
  esac
}

cmd_fleet() {
  local backend="${FLEET_BACKEND:-qemu}"
  case "$backend" in
    qemu)
      cmd_fleet_qemu "$@"
      ;;
    kube-native)
      _fleet_delegate_kube_native "$@"
      ;;
    all)
      if [ "${1:-}" != "list" ]; then
        _err "Fleet backend 'all' is read-only"
        echo "  Use --backend qemu or --backend kube-native for mutations"
        return 2
      fi
      _fleet_delegate_kube_native "$@" || return
      cmd_fleet_qemu "$@"
      ;;
    *)
      _err "Unknown Fleet backend: $backend"
      echo "  Choose: qemu, kube-native, or all"
      return 2
      ;;
  esac
}

# ---------------------------------------------------------------------------
# Addon management: enable / disable
# ---------------------------------------------------------------------------
# product-demos installs all APD domains (runs product-demos-base automatically).
# product-demos-base and individual domain addons are hidden from status; enable directly if needed.
AVAILABLE_ADDONS="fleet mcp-server portal portal-operator setup-pah ao ao-pr-testing apme-eap local-cache product-demos product-demo-satellite opa keycloak eda-playground"

_normalize_addon_name() {
  case "$1" in
    ao-eap) echo "ao" ;;
    *) echo "$1" ;;
  esac
}

_addons_config_file() {
  echo "${HOME}/.aap-demo/config"
}

_addons_list() {
  local config _raw _addon _normalized _result=""
  config="$(_addons_config_file)"
  if [ -f "$config" ]; then
    _raw=$(grep '^ADDONS=' "$config" 2>/dev/null | cut -d= -f2 | tr ',' ' ')
    for _addon in $_raw; do
      _normalized=$(_normalize_addon_name "$_addon")
      case " $_result " in
        *" $_normalized "*) ;;
        *)
          if [ -n "$_result" ]; then
            _result="$_result $_normalized"
          else
            _result="$_normalized"
          fi
          ;;
      esac
    done
  fi
  echo "$_result"
}

_addons_save() {
  local addons="$1"
  local config
  config="$(_addons_config_file)"
  mkdir -p "$(dirname "$config")"
  if [ -f "$config" ] && grep -q '^ADDONS=' "$config"; then
    sed -i.bak "s/^ADDONS=.*/ADDONS=${addons}/" "$config" && rm -f "${config}.bak"
  else
    echo "ADDONS=${addons}" >>"$config"
  fi
}

_addons_add() {
  local addon="$1"
  local current
  addon=$(_normalize_addon_name "$addon")
  current=$(_addons_list)
  # Don't add if already present
  if echo "$current" | grep -qw "$addon"; then
    return
  fi
  if [ -n "$current" ]; then
    _addons_save "$(echo "$current $addon" | tr ' ' ',')"
  else
    _addons_save "$addon"
  fi
}

_addons_remove() {
  local addon="$1"
  local current new
  addon=$(_normalize_addon_name "$addon")
  current=$(_addons_list)
  new=$(echo "$current" | tr ' ' '\n' | grep -v "^${addon}$" | tr '\n' ',' | sed 's/,$//')
  _addons_save "$new"
}

_ensure_addon_dependency() {
  local dep="$1"
  shift 2>/dev/null || true
  dep=$(_normalize_addon_name "$dep")
  if echo "$(_addons_list)" | grep -qw "$dep"; then
    return 0
  fi
  echo ""
  echo "Required addon: ${dep}"
  cmd_enable "$dep" "$@" || return 1
}

# Prompt user to enable product-demos before AO if no demo content is installed.
# Skipped in CI, QUIET mode, or when any product-demo addon is already enabled.
_ao_prompt_product_demos() {
  local _current _demo_addon
  _current=$(_addons_list)
  for _demo_addon in product-demos product-demos-base \
    product-demo-linux product-demo-windows product-demo-network \
    product-demo-cloud product-demo-openshift product-demo-satellite; do
    if echo "$_current" | grep -qw "$_demo_addon"; then
      return 0
    fi
  done

  if [ "${CI:-}" = "true" ] || [ "${QUIET:-false}" = "true" ] || [ ! -t 0 ]; then
    return 0
  fi

  echo ""
  echo "AO wires its workflows to AAP job templates at deploy time."
  echo "If you enable product-demos AFTER AO, those templates won't be wired correctly"
  echo "until you re-run 'aap-demo enable ao'."
  echo ""
  echo "No product-demos content detected. Enable product-demos before AO? [Y/n]"
  local _choice
  IFS= read -r _choice </dev/tty || _choice=""
  _choice="${_choice:-y}"
  case "$_choice" in
    [Yy]* | "")
      echo "Enabling product-demos first..."
      if ! cmd_enable product-demos; then
        echo ""
        echo "⚠ Some product-demos domains failed to install."
        echo "  AO will wire to the domains that succeeded."
        echo "  Retry failed domains with: aap-demo enable product-demos"
      fi
      ;;
    *)
      echo "Skipping product-demos. Re-run 'aap-demo enable ao' after enabling demos if needed."
      ;;
  esac
}

# Auto-wire enabled addons (APD credentials, AO integrations). Runs after enable,
# deploy, and watch; idempotent and safe to call multiple times.
_aap_demo_run_addon_wire() {
  local strict="${1:-false}"
  setup_kubeconfig
  # shellcheck source=includes/addon-wire.sh
  source "${SCRIPT_DIR}/includes/addon-wire.sh"
  if [ "$strict" = true ]; then
    aap_demo_wire
  else
    aap_demo_wire || true
  fi
}

cmd_enable() {
  local addon="${1:-}"
  shift 2>/dev/null || true
  addon=$(_normalize_addon_name "$addon")
  if [ -z "$addon" ]; then
    echo "Usage: aap-demo enable <addon> [--force] [--refresh-catalog]"
    echo "       FORCE=1 aap-demo enable <addon>   # same as --force"
    echo ""
    local saved
    saved=$(_addons_list)
    echo "Available addons:"
    for a in $AVAILABLE_ADDONS; do
      local status="available"
      if echo "$saved" | grep -qw "$a"; then
        status="enabled"
      elif [ ! -d "${SCRIPT_DIR}/addons/${a}" ]; then
        status="not found"
      fi
      [ "$a" = "portal-operator" ] && status="${status}; AMD64 only"
      printf "  %-15s %s\n" "$a" "($status)"
    done
    return 0
  fi

  if [ "$addon" = "fleet" ]; then
    case "${FLEET_BACKEND:-qemu}" in
      kube-native)
        _fleet_delegate_v2 enable fleet "$@"
        return
        ;;
      qemu)
        # --no-import only means something to the kube-native backend.
        local _fleet_qemu_args=() _fleet_arg
        for _fleet_arg in "$@"; do
          if [ "$_fleet_arg" = "--no-import" ]; then
            printf 'WARNING: %s\n' "--no-import is ignored for the qemu backend (it applies to --backend kube-native)" >&2
          else
            _fleet_qemu_args+=("$_fleet_arg")
          fi
        done
        set -- ${_fleet_qemu_args[@]+"${_fleet_qemu_args[@]}"}
        ;;
      all)
        _err "Fleet backend 'all' cannot be enabled"
        echo "  Choose: qemu or kube-native"
        return 2
        ;;
      *)
        _err "Unknown Fleet backend: ${FLEET_BACKEND}"
        echo "  Choose: qemu or kube-native"
        return 2
        ;;
    esac
  fi

  local addon_dir="${SCRIPT_DIR}/addons/${addon}"
  if [ ! -d "$addon_dir" ]; then
    echo "Unknown addon: $addon"
    echo "Available: $AVAILABLE_ADDONS"
    return 1
  fi

  if [ ! -f "$addon_dir/deploy.sh" ]; then
    echo "Addon '$addon' has no deploy.sh"
    return 1
  fi

  local subcmd="${1:-}"
  local _skip_addon_save=false
  local _skip_cluster_verify=false
  if [ "$addon" = "local-cache" ]; then
    case "$subcmd" in
      load)
        _skip_addon_save=true
        echo "Loading cached container images..."
        ;;
      clear)
        _skip_addon_save=true
        _skip_cluster_verify=true
        echo "Clearing local image cache..."
        ;;
      *) echo "Enabling addon: $addon" ;;
    esac
  else
    echo "Enabling addon: $addon"
  fi
  aap_demo_reload_version
  printf '  Source: %s (%s)\n' "${addon_dir}/deploy.sh" "$(aap_demo_version_short)"
  if [ "$_skip_cluster_verify" != true ]; then
    _verify_cluster || return 1
  fi
  if [ "$addon" = "ao" ] && [ "$_skip_addon_save" != true ]; then
    aap_demo_ao_llm_prepare || return 1
    _ao_prompt_product_demos || return 1
    _ensure_addon_dependency mcp-server "$@" || return 1
    if [ "${AO_LLM_PROVIDER:-ollama}" = ollama ]; then
      # Ollama runs on the host (ADR-046). Check it and the path to it before installing AO.
      ao_host_ollama_prepare "$NAMESPACE" || return 1
    fi
  fi
  local _addon_was_enabled=false
  if echo "$(_addons_list)" | grep -qw "$addon"; then
    _addon_was_enabled=true
  fi
  if [ "$_skip_addon_save" != true ]; then
    _addons_add "$addon"
  fi
  # AO imports its workflows immediately after wiring because the importer needs
  # the AAP credential created by addon-wire.sh. Keep deferred wiring for others.
  if [ "$addon" = "ao" ]; then
    export AAP_DEMO_WIRE_AFTER_DEPLOY=1
  else
    export AAP_DEMO_WIRE_AFTER_DEPLOY=0
  fi
  if ! bash "$addon_dir/deploy.sh" "$@"; then
    # Do not leave a first-time failed deployment marked as enabled. Otherwise
    # dependency checks skip it on the next run even though setup is incomplete.
    if [ "$_skip_addon_save" != true ] && [ "$_addon_was_enabled" = false ]; then
      _addons_remove "$addon"
    fi
    unset AAP_DEMO_WIRE_AFTER_DEPLOY
    return 1
  fi
  unset AAP_DEMO_WIRE_AFTER_DEPLOY
  if [ "$_skip_addon_save" != true ]; then
    echo "  Saved to config: ADDONS=$(_addons_list | tr ' ' ',')"
  fi
  if [ "$addon" = "ao" ]; then
    # The AO addon performs wiring before provisioning AAP templates and
    # importing workflows. A second login here can fail when AO's initial
    # password secret is stale after the instance has already been initialized.
    # `aap-demo wire` remains available for an explicit retry.
    :
  elif [ "$addon" != "keycloak" ]; then
    _aap_demo_run_addon_wire false
  fi
}

cmd_wire() {
  echo "Re-running addon wiring (also runs automatically after enable and deploy)..."
  _verify_cluster || return 1
  _aap_demo_run_addon_wire true
}

cmd_keycloak() {
  local subcommand="${1:-configure}"
  shift 1 2>/dev/null || true
  case "$subcommand" in
    configure) bash "${SCRIPT_DIR}/addons/keycloak/configure.sh" "$@" ;;
    help | -h | --help) bash "${SCRIPT_DIR}/addons/keycloak/configure.sh" --help ;;
    *)
      echo "Usage: aap-demo keycloak configure [--target aap|ao|all] [--map-groups] [--apply]" >&2
      return 1
      ;;
  esac
}

cmd_disable() {
  local addon="${1:-}"
  shift 2>/dev/null || true
  addon=$(_normalize_addon_name "$addon")
  if [ -z "$addon" ]; then
    echo "Usage: aap-demo disable <addon> [options]"
    echo ""
    echo "Available addons: $AVAILABLE_ADDONS"
    echo ""
    echo "Addon options:"
    echo "  ao:       --purge-data  Remove the AO database and saved admin credential"
    echo "  apme-eap: --purge-creds   Remove saved GitHub credentials and private key"
    return 0
  fi

  if [ "$addon" = "fleet" ]; then
    case "${FLEET_BACKEND:-qemu}" in
      kube-native)
        _fleet_delegate_v2 disable fleet "$@"
        return
        ;;
      qemu) ;;
      all)
        _err "Fleet backend 'all' cannot be disabled"
        echo "  Choose: qemu or kube-native"
        return 2
        ;;
      *)
        _err "Unknown Fleet backend: ${FLEET_BACKEND}"
        echo "  Choose: qemu or kube-native"
        return 2
        ;;
    esac
  fi

  local addon_dir="${SCRIPT_DIR}/addons/${addon}"
  if [ ! -d "$addon_dir" ]; then
    echo "Unknown addon: $addon"
    return 1
  fi

  if [ -f "$addon_dir/deploy.sh" ]; then
    echo "Disabling addon: $addon"
    setup_kubeconfig
    if ! bash "$addon_dir/deploy.sh" --delete "$@"; then
      if [ "$addon" = "keycloak" ] || [ "$addon" = "eda-playground" ]; then
        echo "ERROR: $addon removal failed; leaving addon enabled in config" >&2
        return 1
      fi
    fi
    _addons_remove "$addon"
    echo "  Removed from config"
  else
    echo "Addon '$addon' has no deploy.sh"
    return 1
  fi
}

# ---------------------------------------------------------------------------
# Auto-update check (skip for help, update, and empty commands)
# ---------------------------------------------------------------------------
_check_for_updates() {
  local repo_root="$SCRIPT_DIR"
  local stamp_file="${HOME}/.aap-demo/.last_update_check"

  # Skip in CI and non-interactive sessions
  [ "${CI:-}" = "true" ] && return 0
  [ -t 0 ] || return 0

  # Throttle: check at most once per 4 hours
  if [ -f "$stamp_file" ]; then
    local last_check now
    last_check=$(cat "$stamp_file" 2>/dev/null || echo "0")
    now=$(date +%s)
    if [ $((now - last_check)) -lt 14400 ]; then
      return 0
    fi
  fi

  # Must be a git repo
  git -C "$repo_root" rev-parse --is-inside-work-tree &>/dev/null || return 0

  # Fetch latest (quick, no merge)
  git -C "$repo_root" fetch --quiet 2>/dev/null || return 0

  mkdir -p "$(dirname "$stamp_file")"
  date +%s >"$stamp_file"

  local local_head remote_head
  local_head=$(git -C "$repo_root" rev-parse HEAD 2>/dev/null)
  remote_head=$(git -C "$repo_root" rev-parse '@{u}' 2>/dev/null) || return 0

  if [ "$local_head" = "$remote_head" ]; then
    return 0
  fi

  local behind
  behind=$(git -C "$repo_root" rev-list --count HEAD..'@{u}' 2>/dev/null || echo "0")
  if [ "$behind" -eq 0 ]; then
    return 0
  fi

  echo ""
  printf "\033[0;33m▸ Update available:\033[0m %s commit(s) behind remote\n" "$behind"
  printf "  Pull latest now? [y/N] (auto-continuing in 10s): "
  read -t 10 -r _update_choice </dev/tty || _update_choice=""
  _update_choice="${_update_choice:-n}"

  case "$_update_choice" in
    [yY]*)
      echo "  Pulling latest..."
      if git -C "$repo_root" pull --quiet 2>/dev/null; then
        echo "  ✓ Updated to latest"
      else
        printf "  \033[0;33mWarning: git pull failed — continuing with current version\033[0m\n"
      fi
      ;;
    *)
      echo "  Skipped — run 'aap-demo update' later"
      ;;
  esac
  echo ""
}

case "$COMMAND" in
  status)
    _check_for_updates
    ;;
esac

# Setup KUBECONFIG based on infrastructure type (skip for help/config commands)
_ENABLE_HELP=false
if [ "$COMMAND" = "enable" ]; then
  for _arg in "${EXTRA_ARGS[@]}"; do
    if [ "$_arg" = "--help" ] || [ "$_arg" = "-h" ]; then
      _ENABLE_HELP=true
      break
    fi
  done
fi

case "$COMMAND" in
  help | --help | -h | config | update | version | v2 | "" | destroy | status | storage)
    # These commands don't need cluster access
    ;;
  enable)
    # enable ollama only prints that Ollama moved to the host (ADR-046).
    if [ "$_ENABLE_HELP" != true ] && [ "${EXTRA_ARGS[0]:-}" != ollama ]; then
      setup_kubeconfig
      verify_cluster_type || exit 1
    fi
    ;;
  redeploy-all | deploy | deploy-all | redeploy | create)
    # These handle their own cluster state (auto-start if stopped)
    if [[ "$COMMAND" != "create" ]]; then
      check_jq_windows || exit 1
      check_python_windows || exit 1
    fi
    setup_kubeconfig
    ;;
  *)
    setup_kubeconfig
    verify_cluster_type || exit 1
    ;;
esac

case "$COMMAND" in
  help | --help | -h)
    show_help
    ;;
  repair)
    cmd_repair
    ;;
  trust-ca)
    cmd_trust_ca
    ;;
  clean)
    cmd_clean
    ;;
  destroy)
    for _arg in "${EXTRA_ARGS[@]}"; do
      [ "$_arg" = "--reset" ] && _DESTROY_RESET=true
      [ "$_arg" = "--skip-cache" ] && _DESTROY_SKIP_CACHE=true
    done
    cmd_destroy
    ;;
  stop)
    cmd_stop
    ;;
  start)
    cmd_start
    ;;
  create)
    cmd_create
    ;;
  storage)
    cmd_storage "${EXTRA_ARGS[@]}"
    ;;
  setup)
    cmd_setup
    ;;
  setup-pah)
    echo "setup-pah is now an addon. Run: aap-demo enable setup-pah"
    ;;
  watch)
    watch_aap
    ;;
  status)
    cmd_status
    ;;
  update)
    cmd_update
    ;;
  version | --version | -V)
    cmd_version
    ;;
  v2)
    _fleet_delegate_v2 "${V2_ARGS[@]}"
    ;;
  config)
    cmd_config "${EXTRA_ARGS[@]}"
    ;;
  redeploy)
    cmd_redeploy
    ;;
  redeploy-all)
    cmd_redeploy-all
    ;;
  redhat-status | rh-status)
    cmd_redhat_status
    ;;
  kubeconfig)
    cmd_kubeconfig
    ;;
  ssh)
    cmd_ssh
    ;;
  idle)
    cmd_idle "${EXTRA_ARGS[0]:-}"
    ;;
  diagnose)
    # Check for --ai flag
    for _arg in "${EXTRA_ARGS[@]}"; do
      [ "$_arg" = "--ai" ] && _DIAGNOSE_AI=true
    done
    cmd_diagnose
    ;;
  must-gather)
    cmd_must_gather "${EXTRA_ARGS[0]:-}"
    ;;
  fleet)
    reject_windows_deferred_addon fleet || exit 1
    cmd_fleet "${EXTRA_ARGS[@]}" || exit
    ;;
  enable)
    reject_windows_deferred_addon "${EXTRA_ARGS[0]:-}" || exit 1
    case "${EXTRA_ARGS[0]:-}" in
      ao | product-demos | product-demos-base | product-demo-*)
        check_jq_windows || exit 1
        check_python_windows || exit 1
        ;;
    esac
    cmd_enable "${EXTRA_ARGS[@]}" || exit
    ;;
  wire)
    cmd_wire
    ;;
  disable)
    reject_windows_deferred_addon "${EXTRA_ARGS[0]:-}" || exit 1
    cmd_disable "${EXTRA_ARGS[@]}"
    ;;
  keycloak)
    cmd_keycloak "${EXTRA_ARGS[@]}"
    ;;
  deploy | deploy-all)
    cmd_deploy
    ;;
  *)
    # Default: show welcome if no command specified, or error for unknown commands
    if [ -z "$COMMAND" ] || [ "$COMMAND" = "" ]; then
      show_welcome
    else
      echo "Unknown command: $COMMAND"
      echo "Run 'aap-demo help' for usage"
      exit 1
    fi
    ;;
esac
