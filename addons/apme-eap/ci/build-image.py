#!/usr/bin/env python3
"""Build a verified upstream pack locally; only --push publishes to Quay.

Usage: build-image.py [--source-ref latest|<workflow-sha>|run:<id>|plugin:<sha>]
                      [--source-repo owner/repo] [--tag <tag>]
                      [--pack-sha256 sha256:<digest>] [--output-dir <directory>]
                      [--push] [--pack-dir <trusted-resolver-output>]
                      [--architecture amd64|arm64] [--reuse-existing]
Requires Podman and Skopeo for mutable base tags; fetching requires GH_TOKEN.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
IMAGE_REPO = "quay.io/ansible-automation-platform-dev-preview/automation-portal"
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REF_RE = re.compile(r"^latest$|^[0-9a-f]{40}$|^run:[1-9][0-9]*$|^plugin:[0-9a-f]{40}$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
RESERVED_TAG_RE = re.compile(r"^apme-[0-9a-f]{40}-[0-9a-f]{12}(-[0-9a-f]{12})?(-[a-z0-9]+)?$")
SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
UNKNOWN_RE = re.compile(r"(^|[^a-z_])(manifest unknown|name unknown)(:|\s|$)", re.IGNORECASE)

USAGE = """Usage: build-image.py [--source-ref latest|<workflow-sha>|run:<id>|plugin:<sha>] [--source-repo owner/repo]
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
"""

# Podman credential helper: reads env, emits JSON, never persists. No credentials
# in this file; podman invokes it as docker-credential-apme-env from PATH.
CRED_HELPER = """#!/usr/bin/env python3
import json, os, sys
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
data = sys.stdin.read()
if cmd == "get":
    registry = data.strip()
    if registry == "quay.io":
        u, s = os.environ.get("QUAY_USERNAME"), os.environ.get("QUAY_TOKEN")
    elif registry == "registry.redhat.io":
        u, s = os.environ.get("REGISTRY_REDHAT_USERNAME"), os.environ.get("REGISTRY_REDHAT_PASSWORD")
    else:
        sys.exit(1)
    if u and s:
        print(json.dumps({"Username": u, "Secret": s}))
        sys.exit(0)
    sys.exit(1)
elif cmd in ("store", "erase"):
    sys.stdin.read()
    sys.exit(0)
else:
    sys.exit(1)
"""


def die(msg: str, code: int = 1) -> "None":
    print(f"APME image build: {msg}", file=sys.stderr)
    sys.exit(code)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def load_artifact_env(path: Path) -> dict:
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        parts = shlex.split(line)
        if parts and parts[0] == "export":
            parts = parts[1:]
        for p in parts:
            if "=" in p:
                k, v = p.split("=", 1)
                env[k] = v
    return env


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, **kw)


def main(argv: list[str]) -> int:
    os.umask(0o077)
    source_repo = os.environ.get("APME_SOURCE_REPO", "ansible/ansible-rhdh-plugins")
    source_ref = os.environ.get("APME_SOURCE_REF") or (
        f"run:{os.environ['APME_RUN_ID']}" if os.environ.get("APME_RUN_ID") else "")
    source_ref = source_ref or os.environ.get("APME_SOURCE_SHA") or "latest"
    expected_pack_sha = os.environ.get("APME_PACK_SHA256", "")
    base_image = os.environ.get("BASE_IMAGE", "registry.redhat.io/rhdh/rhdh-hub-rhel9:1.10")
    build_recipe = SCRIPT_DIR.parent / "Containerfile.ci"
    tag = ""
    output = ""
    push = False
    pack_dir = ""
    architecture = ""
    reuse_existing = False

    i = 0
    value_opts = {"--source-ref", "--source-repo", "--tag", "--pack-sha256",
                  "--output-dir", "--pack-dir", "--architecture"}
    while i < len(argv):
        a = argv[i]
        if a in value_opts:
            if i + 1 >= len(argv) or not argv[i + 1] or argv[i + 1].startswith("--"):
                die(f"missing value for {a}")
            val = argv[i + 1]
            if a == "--source-ref": source_ref = val
            elif a == "--source-repo": source_repo = val
            elif a == "--tag": tag = val
            elif a == "--pack-sha256": expected_pack_sha = val
            elif a == "--output-dir": output = val
            elif a == "--pack-dir": pack_dir = val
            elif a == "--architecture": architecture = val
            i += 2
        elif a == "--push":
            push = True; i += 1
        elif a == "--reuse-existing":
            reuse_existing = True; i += 1
        elif a in ("--help", "-h"):
            print(USAGE); return 0
        else:
            die(f"unknown argument: {a}")

    if not REPO_RE.match(source_repo):
        die("invalid source repository; use owner/repo")
    if not REF_RE.match(source_ref):
        die("source ref must be latest, a full workflow SHA, run:<id>, or plugin:<full-sha>")
    if tag and not TAG_RE.match(tag):
        die("invalid image tag")
    if RESERVED_TAG_RE.match(tag):
        die("artifact-derived tags are reserved; --tag must name an explicit non-release alias")
    if push and tag == "latest":
        die("latest is reserved for verified multi-architecture workflow promotion")
    if expected_pack_sha and not SHA256_RE.match(expected_pack_sha):
        die("invalid expected pack SHA256")
    if architecture and architecture not in ("amd64", "arm64"):
        die("architecture must be amd64 or arm64")
    if architecture and tag:
        die("architecture builds cannot publish unqualified aliases")
    build_input_env = os.environ.get("APME_BUILD_INPUT_SHA256", "")
    if build_input_env and not HEX64_RE.match(build_input_env):
        die("invalid build input SHA256")
    if reuse_existing and not (push and pack_dir and architecture and not tag):
        die("--reuse-existing requires --push, --pack-dir, and an explicit --architecture without aliases")

    rh_user = os.environ.get("REGISTRY_REDHAT_USERNAME", "")
    rh_pass = os.environ.get("REGISTRY_REDHAT_PASSWORD", "")
    if (rh_user or rh_pass) and not (rh_user and rh_pass):
        die("provide both Red Hat registry credentials")

    if push:
        if not (os.environ.get("QUAY_USERNAME") and os.environ.get("QUAY_TOKEN")):
            die("--push requires QUAY_USERNAME and QUAY_TOKEN")
        if shutil.which("skopeo") is None:
            die("--push requires skopeo for remote publication checks")
        if not architecture:
            machine = subprocess.run(["uname", "-m"], capture_output=True, text=True).stdout.strip()
            if machine in ("x86_64", "amd64"): architecture = "amd64"
            elif machine in ("aarch64", "arm64"): architecture = "arm64"
            else: die("unsupported host architecture; specify --architecture amd64 or arm64")

    build_recipe_sha256 = sha256_file(build_recipe)
    extractor_sha256 = sha256_file(SCRIPT_DIR / "extract-plugin-pack.py")
    for tool in ("podman",):
        if shutil.which(tool) is None:
            die(f"required command unavailable: {tool}")

    if not output:
        output = tempfile.mkdtemp(prefix="apme-image.", dir=os.environ.get("TMPDIR", "/tmp"))
    os.makedirs(output, exist_ok=True)
    output_path = Path(output).resolve()
    context = ""
    auth_dir = ""
    try:
        # --- Obtain the pack ---------------------------------------------
        if pack_dir:
            pd = Path(pack_dir).resolve()
            if pd != output_path:
                shutil.copy2(pd / "plugin-pack.tar.gz", output_path / "plugin-pack.tar.gz")
                shutil.copy2(pd / "artifact.env", output_path / "artifact.env")
        else:
            env = dict(os.environ)
            env["APME_SOURCE_REPO"] = source_repo
            env["APME_SOURCE_REF"] = source_ref
            r = subprocess.run([sys.executable, str(SCRIPT_DIR / "fetch-plugin-artifact.py"),
                                str(output_path)], env=env)
            if r.returncode != 0:
                die("plugin pack resolution failed")

        meta = load_artifact_env(output_path / "artifact.env")
        if expected_pack_sha and expected_pack_sha != meta.get("APME_PACK_SHA256"):
            die("downloaded pack does not match the recorded SHA256")
        pack_format = meta.get("APME_PACK_FORMAT", "")
        if pack_format not in ("oci", "npm"):
            die("unsupported resolved pack format")
        resolved_repo = meta.get("APME_SOURCE_REPO", "")
        if not REPO_RE.match(resolved_repo):
            die("invalid resolved source repository")
        resolved_sha = meta.get("APME_SOURCE_SHA", "")
        if not HEX40_RE.match(resolved_sha):
            die("invalid resolved source SHA")
        pack_sha256 = meta.get("APME_PACK_SHA256", "")
        if not SHA256_RE.match(pack_sha256):
            die("invalid resolved pack SHA256")
        print(f"Artifact metadata: {output_path}/artifact.env")

        context = tempfile.mkdtemp(prefix=".context.", dir=str(output_path))
        os.makedirs(f"{context}/ci", exist_ok=True)
        shutil.copy2(output_path / "plugin-pack.tar.gz", f"{context}/plugin-pack.tar.gz")
        shutil.copy2(SCRIPT_DIR / "extract-plugin-pack.py", f"{context}/ci/extract-plugin-pack.py")
        if pack_dir:
            env = dict(os.environ)
            env["PLUGIN_PACK_SHA256"] = pack_sha256
            env["PLUGIN_PACK_FORMAT"] = pack_format
            r = subprocess.run([sys.executable, str(SCRIPT_DIR / "extract-plugin-pack.py"),
                                "--archive", f"{context}/plugin-pack.tar.gz",
                                "--dest", f"{context}/verified-plugins"], env=env)
            if r.returncode != 0:
                die("pack revalidation failed")
            shutil.rmtree(f"{context}/verified-plugins", ignore_errors=True)

        # --- Credential helper -------------------------------------------
        auth_dir = tempfile.mkdtemp(prefix=".auth.", dir=str(output_path))
        os.makedirs(f"{auth_dir}/bin", exist_ok=True)
        helper_path = Path(auth_dir) / "bin" / "docker-credential-apme-env"
        helper_path.write_text(CRED_HELPER)
        helper_path.chmod(0o700)
        os.environ["PATH"] = f"{auth_dir}/bin:" + os.environ.get("PATH", "")

        # --- Resolve base image digest -----------------------------------
        if "@" in base_image:
            if not HEX64_RE.match(base_image.split("@", 1)[1].removeprefix("sha256:")):
                die("invalid pinned base image digest")
        else:
            inspect = ["skopeo", "inspect", "--override-os", "linux", "--no-tags"]
            if architecture:
                inspect += ["--override-arch", architecture]
            if base_image.startswith("registry.redhat.io/") and rh_user:
                Path(f"{auth_dir}/auth.json").write_text(
                    '{"auths":{},"credHelpers":{"registry.redhat.io":"apme-env"}}\n')
                inspect += ["--authfile", f"{auth_dir}/auth.json"]
            r = run([*inspect, f"docker://{base_image}"])
            if r.returncode != 0:
                die("cannot resolve base image digest")
            info = json.loads(r.stdout)
            name = info.get("Name", "")
            dg = info.get("Digest", "")
            if not name or not HEX64_RE.match(dg.removeprefix("sha256:") if dg.startswith("sha256:") else ""):
                die("cannot resolve base image digest")
            base_image = f"{name}@{dg}"

        build_input_sha256 = build_input_env or sha256_text(
            f"{base_image}:{build_recipe_sha256}:{extractor_sha256}")
        build_input_tag = build_input_sha256[:12]
        pack_hex = pack_sha256.removeprefix("sha256:")
        immutable_tag = f"apme-{resolved_sha}-{pack_hex[:12]}-{build_input_tag}"
        if architecture:
            immutable_tag += f"-{architecture}"
        image = f"{IMAGE_REPO}:{immutable_tag}"
        alias_image = f"{IMAGE_REPO}:{tag}" if tag and tag != immutable_tag else ""

        # --- reuse-existing provenance check -----------------------------
        if reuse_existing:
            Path(f"{auth_dir}/auth.json").write_text(
                '{"auths":{},"credHelpers":{"quay.io":"apme-env"}}\n')
            r = run(["skopeo", "inspect", "--raw", "--authfile", f"{auth_dir}/auth.json",
                     f"docker://{image}"])
            if r.returncode == 0:
                manifest = json.loads(r.stdout)
                if not (manifest.get("schemaVersion") == 2 and "manifests" not in manifest):
                    die("Expected a single-architecture image manifest")
                dm = run(["skopeo", "manifest-digest", "-"])
                # manifest-digest reads the manifest from a file in bash; pass via file
                mf = Path(f"{context}/existing-manifest.json")
                mf.write_bytes(r.stdout)
                dm = run(["skopeo", "manifest-digest", str(mf)])
                if dm.returncode != 0:
                    die("Invalid existing image digest")
                registry_digest = dm.stdout.decode().strip()
                if not SHA256_RE.match(registry_digest):
                    die("Invalid existing image digest")
                r2 = run(["skopeo", "inspect", "--authfile", f"{auth_dir}/auth.json",
                          f"docker://{IMAGE_REPO}@{registry_digest}"])
                if r2.returncode != 0:
                    die("Cannot verify existing image metadata")
                img = json.loads(r2.stdout)
                plugin_repo = meta.get("APME_PLUGIN_REPO") or resolved_repo
                expected_labels = {
                    "org.opencontainers.image.source": f"https://github.com/{plugin_repo}",
                    "org.opencontainers.image.revision": resolved_sha,
                    "io.apme.pack.sha256": pack_sha256,
                    "io.apme.base.image": base_image,
                    "io.apme.build.recipe.sha256": build_recipe_sha256,
                    "io.apme.extractor.sha256": extractor_sha256,
                }
                labels = img.get("Labels", {})
                ok = (img.get("Os") == "linux" and img.get("Architecture") == architecture
                      and img.get("Digest") == registry_digest
                      and all(labels.get(k) == v for k, v in expected_labels.items()))
                if not ok:
                    die("Existing image platform or source/pack provenance does not match resolved inputs")
                print(f"Reused immutable image: {image}")
                print(f"Registry digest: {registry_digest}")
                print(f"Image reference: {IMAGE_REPO}@{registry_digest}")
                return 0
            else:
                err = r.stderr.decode("utf-8", "replace")
                if not UNKNOWN_RE.search(err):
                    die("Cannot confirm immutable image is absent; check registry connectivity and pull permission")

        # --- Build --------------------------------------------------------
        build_cmd = ["podman", "build"]
        if architecture:
            build_cmd += ["--arch", architecture]
        if rh_user:
            Path(f"{auth_dir}/auth.json").write_text(
                '{"auths":{},"credHelpers":{"registry.redhat.io":"apme-env"}}\n')
            login = subprocess.run(["podman", "login", "--authfile", f"{auth_dir}/auth.json",
                                    "--username", rh_user, "--password-stdin", "registry.redhat.io"],
                                   input=rh_pass + "\n", text=True, capture_output=True)
            if login.returncode != 0:
                die("Red Hat registry login failed", login.returncode)
            build_cmd += ["--authfile", f"{auth_dir}/auth.json"]
        plugin_repo = meta.get("APME_PLUGIN_REPO") or resolved_repo
        workflow_sha = meta.get("APME_WORKFLOW_SHA", resolved_sha)
        created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        build_cmd += [
            "--file", str(build_recipe),
            "--build-arg", f"BASE_IMAGE={base_image}",
            "--build-arg", f"PLUGIN_PACK_SHA256={pack_sha256}",
            "--build-arg", f"PLUGIN_PACK_FORMAT={pack_format}",
            "--label", f"org.opencontainers.image.source=https://github.com/{plugin_repo}",
            "--label", f"org.opencontainers.image.revision={resolved_sha}",
            "--label", f"org.opencontainers.image.created={created}",
            "--label", f"io.apme.workflow.revision={workflow_sha}",
            "--label", f"io.apme.workflow.run={meta.get('APME_RUN_ID', '')}",
            "--label", f"io.apme.artifact.id={meta.get('APME_ARTIFACT_ID', '')}",
            "--label", f"io.apme.pack.sha256={pack_sha256}",
            "--label", f"io.apme.base.image={base_image}",
            "--label", f"io.apme.build.recipe.sha256={build_recipe_sha256}",
            "--label", f"io.apme.extractor.sha256={extractor_sha256}",
            "--tag", image, context,
        ]
        r = run(build_cmd)
        if r.returncode != 0:
            die("podman build failed", r.returncode)
        r = run(["podman", "image", "inspect", "--format", "{{.Id}}", image])
        if r.returncode != 0:
            die("cannot inspect local image")
        local_digest = r.stdout.decode().strip()
        if HEX64_RE.match(local_digest):
            local_digest = f"sha256:{local_digest}"
        if not SHA256_RE.match(local_digest):
            die("invalid local image digest")
        print(f"Local image: {image}")
        print(f"Local image digest (config): {local_digest}")

        # --- Push ---------------------------------------------------------
        if push:
            Path(f"{auth_dir}/auth.json").write_text(
                '{"auths":{},"credHelpers":{"quay.io":"apme-env"}}\n')
            login = subprocess.run(["podman", "login", "--authfile", f"{auth_dir}/auth.json",
                                    "--username", os.environ["QUAY_USERNAME"],
                                    "--password-stdin", "quay.io"],
                                   input=os.environ["QUAY_TOKEN"] + "\n", text=True, capture_output=True)
            if login.returncode != 0:
                die("Quay login failed", login.returncode)
            r = subprocess.run([sys.executable, str(SCRIPT_DIR / "require-unpublished.py"),
                                image, "--authfile", f"{auth_dir}/auth.json"])
            if r.returncode != 0:
                sys.exit(r.returncode)
            r = run(["podman", "push", "--authfile", f"{auth_dir}/auth.json",
                     "--digestfile", f"{context}/immutable.digest", image, f"docker://{image}"])
            if r.returncode != 0:
                die("podman push failed", r.returncode)
            registry_digest = Path(f"{context}/immutable.digest").read_text().strip()
            if not SHA256_RE.match(registry_digest):
                die("invalid pushed image digest")
            print(f"Published immutable image: {image}")
            print(f"Registry digest: {registry_digest}")
            print(f"Image reference: {IMAGE_REPO}@{registry_digest}")
            if alias_image:
                r = run(["podman", "tag", image, alias_image])
                if r.returncode != 0:
                    die("podman tag failed", r.returncode)
                r = run(["podman", "push", "--authfile", f"{auth_dir}/auth.json",
                         "--digestfile", f"{context}/alias.digest", alias_image, f"docker://{alias_image}"])
                if r.returncode != 0:
                    die("alias push failed", r.returncode)
                alias_digest = Path(f"{context}/alias.digest").read_text().strip()
                if not SHA256_RE.match(alias_digest):
                    die("invalid pushed alias digest")
                print(f"Published alias image: {alias_image}")
                print(f"Alias registry digest: {alias_digest}")
        print(f"Artifact metadata: {output_path}/artifact.env")
        return 0
    finally:
        if context:
            shutil.rmtree(context, ignore_errors=True)
        if auth_dir:
            shutil.rmtree(auth_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
