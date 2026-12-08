#!/usr/bin/env bash
# Build a verified upstream pack locally; only --push publishes to Quay.
# Disable inherited tracing before handling any credentials.
set +x
set -euo pipefail

die() {
  printf 'APME image build: %s\n' "$*" >&2
  exit 1
}
usage() {
  cat <<'USAGE'
Usage: build-image.sh [--source-ref latest|<workflow-sha>|run:<id>|plugin:<sha>] [--source-repo owner/repo]
                      [--tag <tag>] [--pack-sha256 sha256:<digest>]
                      [--output-dir <directory>] [--push]
                      [--pack-dir <trusted-resolver-output>] [--architecture amd64|arm64]
Requires Podman and Skopeo for mutable base tags; fetching requires GH_TOKEN. Only --push requires Quay credentials.
--pack-dir consumes trusted artifact.env and revalidates the pack without fetching.
--push always publishes an architecture-suffixed immutable tag (host default).
--architecture selects amd64 or arm64 explicitly; --tag adds an explicit alias.
latest and artifact-derived release aliases are reserved for the workflow.
Existing immutable tags are never overwritten. Workflow-only --reuse-existing
requires --push, --pack-dir and --architecture; validates existing image provenance.
Optional: BASE_IMAGE, REGISTRY_REDHAT_USERNAME/REGISTRY_REDHAT_PASSWORD.
Replay: source a trusted artifact.env; APME_RUN_ID and APME_PACK_SHA256
pin the next resolution and verify the downloaded pack again.
USAGE
}

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source_repo="${APME_SOURCE_REPO:-ansible/ansible-rhdh-plugins}"
source_ref="${APME_SOURCE_REF:-${APME_RUN_ID:+run:$APME_RUN_ID}}"
source_ref="${source_ref:-${APME_SOURCE_SHA:-latest}}"
expected_pack_sha="${APME_PACK_SHA256:-}"
base_image="${BASE_IMAGE:-registry.redhat.io/rhdh/rhdh-hub-rhel9:1.10}"
build_recipe="${script_dir}/../Containerfile.ci"
image_repo=quay.io/ansible-automation-platform-dev-preview/automation-portal
tag=''
output=''
push=false
pack_dir=''
architecture=''
reuse_existing=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --source-ref | --source-repo | --tag | --pack-sha256 | --output-dir | --pack-dir | --architecture)
      [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || die "missing value for $1"
      case "$1" in
        --source-ref) source_ref="$2" ;;
        --source-repo) source_repo="$2" ;;
        --tag) tag="$2" ;;
        --pack-sha256) expected_pack_sha="$2" ;;
        --output-dir) output="$2" ;;
        --pack-dir) pack_dir="$2" ;;
        --architecture) architecture="$2" ;;
      esac
      shift 2
      ;;
    --push)
      push=true
      shift
      ;;
    --reuse-existing)
      reuse_existing=true
      shift
      ;;
    --help | -h)
      usage
      exit 0
      ;;
    *) die "unknown argument: $1" ;;
  esac
done
[[ "$source_repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die 'invalid source repository; use owner/repo'
[[ "$source_ref" == latest || "$source_ref" =~ ^[0-9a-f]{40}$ ||
  "$source_ref" =~ ^run:[1-9][0-9]*$ || "$source_ref" =~ ^plugin:[0-9a-f]{40}$ ]] || die 'source ref must be latest, a full workflow SHA, run:<id>, or plugin:<full-sha>'
[[ -z "$tag" || "$tag" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]] || die 'invalid image tag'
if [[ "$tag" =~ ^apme-[0-9a-f]{40}-[0-9a-f]{12}(-[0-9a-f]{12})?(-[a-z0-9]+)?$ ]]; then
  die 'artifact-derived tags are reserved; --tag must name an explicit non-release alias'
fi
if "$push" && [[ "$tag" == latest ]]; then
  die 'latest is reserved for verified multi-architecture workflow promotion'
fi
[[ -z "$expected_pack_sha" || "$expected_pack_sha" =~ ^sha256:[0-9a-f]{64}$ ]] || die 'invalid expected pack SHA256'
[[ -z "$architecture" || "$architecture" == amd64 || "$architecture" == arm64 ]] || die 'architecture must be amd64 or arm64'
[[ -z "$architecture" || -z "$tag" ]] || die 'architecture builds cannot publish unqualified aliases'
[[ -z "${APME_BUILD_INPUT_SHA256:-}" || "${APME_BUILD_INPUT_SHA256}" =~ ^[0-9a-f]{64}$ ]] \
  || die 'invalid build input SHA256'
if "$reuse_existing"; then
  [[ "$push" == true && -n "$pack_dir" && -n "$architecture" && -z "$tag" ]] \
    || die '--reuse-existing requires --push, --pack-dir, and an explicit --architecture without aliases'
fi
if "$push"; then
  [[ -n "${QUAY_USERNAME:-}" && -n "${QUAY_TOKEN:-}" ]] || die '--push requires QUAY_USERNAME and QUAY_TOKEN'
  command -v skopeo >/dev/null 2>&1 || die '--push requires skopeo for remote publication checks'
  if [[ -z "$architecture" ]]; then
    case "$(uname -m)" in
      x86_64 | amd64) architecture=amd64 ;;
      aarch64 | arm64) architecture=arm64 ;;
      *) die 'unsupported host architecture; specify --architecture amd64 or arm64' ;;
    esac
  fi
fi
if [[ -n "${REGISTRY_REDHAT_USERNAME:-}${REGISTRY_REDHAT_PASSWORD:-}" ]]; then
  [[ -n "${REGISTRY_REDHAT_USERNAME:-}" && -n "${REGISTRY_REDHAT_PASSWORD:-}" ]] || die 'provide both Red Hat registry credentials'
fi
build_recipe_sha256="$(sha256sum "$build_recipe" | awk '{print $1}')"
extractor_sha256="$(sha256sum "$script_dir/extract-plugin-pack.py" | awk '{print $1}')"
for tool in podman jq; do
  command -v "$tool" >/dev/null 2>&1 || die "required command unavailable: $tool"
done

# Retain only the verified pack and provenance, including on build/push failure.
# Never delete a caller-supplied output directory.
umask 077
if [[ -z "$output" ]]; then
  output="$(mktemp -d "${TMPDIR:-/tmp}/apme-image.XXXXXX")"
fi
mkdir -p -- "$output"
output="$(cd "$output" && pwd -P)"
context=''
auth_dir=''
cleanup() {
  local status=$?
  [[ -z "$context" ]] || rm -rf -- "$context"
  [[ -z "$auth_dir" ]] || rm -rf -- "$auth_dir"
  return "$status"
}
trap cleanup EXIT
if [[ -n "$pack_dir" ]]; then
  pack_dir="$(cd "$pack_dir" && pwd -P)"
  if [[ "$pack_dir" != "$output" ]]; then
    cp "$pack_dir/plugin-pack.tar.gz" "$pack_dir/artifact.env" "$output/"
  fi
else
  APME_SOURCE_REPO="$source_repo" APME_SOURCE_REF="$source_ref" \
    bash "$script_dir/fetch-plugin-artifact.sh" "$output"
fi
# This metadata was generated locally by the resolver, never taken from the ZIP.
# shellcheck disable=SC1091
source "$output/artifact.env"
if [[ -n "$expected_pack_sha" && "$expected_pack_sha" != "$APME_PACK_SHA256" ]]; then
  die 'downloaded pack does not match the recorded SHA256'
fi
[[ "$APME_PACK_FORMAT" == oci || "$APME_PACK_FORMAT" == npm ]] || die 'unsupported resolved pack format'
[[ "$APME_SOURCE_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die 'invalid resolved source repository'
[[ "$APME_SOURCE_SHA" =~ ^[0-9a-f]{40}$ ]] || die 'invalid resolved source SHA'
[[ "$APME_PACK_SHA256" =~ ^sha256:[0-9a-f]{64}$ ]] || die 'invalid resolved pack SHA256'
printf 'Artifact metadata: %s/artifact.env\n' "$output"

context="$(mktemp -d "$output/.context.XXXXXX")"
mkdir -p "$context/ci"
cp "$output/plugin-pack.tar.gz" "$context/plugin-pack.tar.gz"
cp "$script_dir/extract-plugin-pack.py" "$context/ci/extract-plugin-pack.py"
if [[ -n "$pack_dir" ]]; then
  PLUGIN_PACK_SHA256="$APME_PACK_SHA256" PLUGIN_PACK_FORMAT="$APME_PACK_FORMAT" \
    python3 "$script_dir/extract-plugin-pack.py" \
    --archive "$context/plugin-pack.tar.gz" --dest "$context/verified-plugins"
  rm -rf -- "$context/verified-plugins"
fi

# Use a standard credential helper that reads the environment and discards
# stores. Podman login normally persists passwords even with --password-stdin;
# this helper keeps credentials in process pipes, including during login.
# The helper script and auth configuration themselves contain no credentials.
auth_dir="$(mktemp -d "$output/.auth.XXXXXX")"
mkdir -p "$auth_dir/bin"
cat >"$auth_dir/bin/docker-credential-apme-env" <<'HELPER'
#!/usr/bin/env bash
set +x
set -euo pipefail
case "${1:-}" in
  get)
    registry="$(cat)"
    case "$registry" in
      quay.io) jq -en '{Username: env.QUAY_USERNAME, Secret: env.QUAY_TOKEN} | select(.Username != null and .Secret != null)' ;;
      registry.redhat.io) jq -en '{Username: env.REGISTRY_REDHAT_USERNAME, Secret: env.REGISTRY_REDHAT_PASSWORD} | select(.Username != null and .Secret != null)' ;;
      *) exit 1 ;;
    esac
    ;;
  store | erase) cat >/dev/null ;;
  *) exit 1 ;;
esac
HELPER
chmod 700 "$auth_dir/bin/docker-credential-apme-env"
export PATH="$auth_dir/bin:$PATH"
# Resolve mutable base tags before choosing a cache key, and build from those same bytes.
if [[ "$base_image" == *@* ]]; then
  [[ "${base_image##*@}" =~ ^sha256:[0-9a-f]{64}$ ]] || die 'invalid pinned base image digest'
else
  base_inspect=(skopeo inspect --override-os linux --no-tags)
  if [[ -n "$architecture" ]]; then
    base_inspect+=(--override-arch "$architecture")
  fi
  if [[ "$base_image" == registry.redhat.io/* && -n "${REGISTRY_REDHAT_USERNAME:-}" ]]; then
    printf '%s\n' '{"auths":{},"credHelpers":{"registry.redhat.io":"apme-env"}}' >"$auth_dir/auth.json"
    base_inspect+=(--authfile "$auth_dir/auth.json")
  fi
  base_image="$("${base_inspect[@]}" "docker://$base_image" | jq -er '
    select(.Name | type == "string" and length > 0)
    | select(.Digest | test("^sha256:[0-9a-f]{64}$")) | .Name + "@" + .Digest')" \
    || die 'cannot resolve base image digest'
fi
build_input_sha256="${APME_BUILD_INPUT_SHA256:-$(printf '%s:%s:%s' "$base_image" "$build_recipe_sha256" "$extractor_sha256" | sha256sum | awk '{print $1}')}"
build_input_tag="${build_input_sha256:0:12}"
pack_hex="${APME_PACK_SHA256#sha256:}"
immutable_tag="apme-${APME_SOURCE_SHA}-${pack_hex:0:12}-${build_input_tag}"
[[ -z "$architecture" ]] || immutable_tag+="-$architecture"
image="$image_repo:$immutable_tag"
alias_image=''
if [[ -n "$tag" && "$tag" != "$immutable_tag" ]]; then
  alias_image="$image_repo:$tag"
fi
if "$reuse_existing"; then
  printf '%s\n' '{"auths":{},"credHelpers":{"quay.io":"apme-env"}}' >"$auth_dir/auth.json"
  if skopeo inspect --raw --authfile "$auth_dir/auth.json" "docker://$image" \
    >"$context/existing-manifest.json" 2>"$context/inspect.error"; then
    jq -e '.schemaVersion == 2 and (has("manifests") | not)' \
      "$context/existing-manifest.json" >/dev/null || die 'Expected a single-architecture image manifest'
    registry_digest="$(skopeo manifest-digest "$context/existing-manifest.json")"
    [[ "$registry_digest" =~ ^sha256:[0-9a-f]{64}$ ]] || die 'Invalid existing image digest'
    # Inspect the captured digest, so tag changes cannot substitute other content.
    skopeo inspect --authfile "$auth_dir/auth.json" "docker://$image_repo@$registry_digest" \
      >"$context/existing-image.json" 2>"$context/inspect.error" || die 'Cannot verify existing image metadata'
    jq -e --arg arch "$architecture" --arg sha "$APME_SOURCE_SHA" \
      --arg source "https://github.com/${APME_PLUGIN_REPO:-$APME_SOURCE_REPO}" --arg pack "$APME_PACK_SHA256" \
      --arg base "$base_image" --arg recipe "$build_recipe_sha256" --arg extractor "$extractor_sha256" \
      --arg digest "$registry_digest" \
      '.Os == "linux" and .Architecture == $arch and .Digest == $digest and
       .Labels["org.opencontainers.image.source"] == $source and
       .Labels["org.opencontainers.image.revision"] == $sha and
       .Labels["io.apme.pack.sha256"] == $pack and
       .Labels["io.apme.base.image"] == $base and
       .Labels["io.apme.build.recipe.sha256"] == $recipe and
       .Labels["io.apme.extractor.sha256"] == $extractor' "$context/existing-image.json" >/dev/null \
      || die 'Existing image platform or source/pack provenance does not match resolved inputs'
    printf 'Reused immutable image: %s\nRegistry digest: %s\nImage reference: %s@%s\n' \
      "$image" "$registry_digest" "$image_repo" "$registry_digest"
    exit 0
  elif ! grep -Eiq '(^|[^a-z_])(manifest unknown|name unknown)(:|[[:space:]]|$)' "$context/inspect.error"; then
    die 'Cannot confirm immutable image is absent; check registry connectivity and pull permission'
  fi
fi
build_cmd=(podman build)
[[ -z "$architecture" ]] || build_cmd+=(--arch "$architecture")
if [[ -n "${REGISTRY_REDHAT_USERNAME:-}" ]]; then
  printf '%s\n' '{"auths":{},"credHelpers":{"registry.redhat.io":"apme-env"}}' >"$auth_dir/auth.json"
  printf '%s\n' "$REGISTRY_REDHAT_PASSWORD" | podman login \
    --authfile "$auth_dir/auth.json" --username "$REGISTRY_REDHAT_USERNAME" \
    --password-stdin registry.redhat.io
  build_cmd+=(--authfile "$auth_dir/auth.json")
fi
"${build_cmd[@]}" --file "$build_recipe" \
  --build-arg "BASE_IMAGE=$base_image" \
  --build-arg "PLUGIN_PACK_SHA256=$APME_PACK_SHA256" \
  --build-arg "PLUGIN_PACK_FORMAT=$APME_PACK_FORMAT" \
  --label "org.opencontainers.image.source=https://github.com/${APME_PLUGIN_REPO:-$APME_SOURCE_REPO}" \
  --label "org.opencontainers.image.revision=$APME_SOURCE_SHA" \
  --label "org.opencontainers.image.created=$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --label "io.apme.workflow.revision=${APME_WORKFLOW_SHA:-$APME_SOURCE_SHA}" \
  --label "io.apme.workflow.run=$APME_RUN_ID" \
  --label "io.apme.artifact.id=$APME_ARTIFACT_ID" \
  --label "io.apme.pack.sha256=$APME_PACK_SHA256" \
  --label "io.apme.base.image=$base_image" \
  --label "io.apme.build.recipe.sha256=$build_recipe_sha256" \
  --label "io.apme.extractor.sha256=$extractor_sha256" \
  --tag "$image" "$context"
local_digest="$(podman image inspect --format '{{.Id}}' "$image")"
# Podman versions can expose .Id as either bare hex or a prefixed digest.
if [[ "$local_digest" =~ ^[0-9a-f]{64}$ ]]; then
  local_digest="sha256:$local_digest"
fi
[[ "$local_digest" =~ ^sha256:[0-9a-f]{64}$ ]] || die 'invalid local image digest'
printf 'Local image: %s\nLocal image digest (config): %s\n' "$image" "$local_digest"

if "$push"; then
  printf '%s\n' '{"auths":{},"credHelpers":{"quay.io":"apme-env"}}' >"$auth_dir/auth.json"
  printf '%s\n' "$QUAY_TOKEN" | podman login --authfile "$auth_dir/auth.json" \
    --username "$QUAY_USERNAME" --password-stdin quay.io
  bash "$script_dir/require-unpublished.sh" "$image" --authfile "$auth_dir/auth.json"
  podman push --authfile "$auth_dir/auth.json" --digestfile "$context/immutable.digest" \
    "$image" "docker://$image"
  registry_digest="$(cat "$context/immutable.digest")"
  [[ "$registry_digest" =~ ^sha256:[0-9a-f]{64}$ ]] || die 'invalid pushed image digest'
  printf 'Published immutable image: %s\nRegistry digest: %s\nImage reference: %s@%s\n' \
    "$image" "$registry_digest" "$image_repo" "$registry_digest"
  if [[ -n "$alias_image" ]]; then
    podman tag "$image" "$alias_image"
    podman push --authfile "$auth_dir/auth.json" --digestfile "$context/alias.digest" \
      "$alias_image" "docker://$alias_image"
    alias_digest="$(cat "$context/alias.digest")"
    [[ "$alias_digest" =~ ^sha256:[0-9a-f]{64}$ ]] || die 'invalid pushed alias digest'
    printf 'Published alias image: %s\nAlias registry digest: %s\n' \
      "$alias_image" "$alias_digest"
  fi
fi
printf 'Artifact metadata: %s/artifact.env\n' "$output"
