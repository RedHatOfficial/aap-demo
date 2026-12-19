#!/usr/bin/env python3
"""Resolve and validate the AMCE plugin pack from GitHub Actions artifacts.

Usage: APME_SOURCE_REPO=owner/repo APME_SOURCE_REF=latest|<workflow-sha>|run:<id>|plugin:<sha> \
       GH_TOKEN=... fetch-plugin-artifact.py <output-directory>

Defaults: ansible/ansible-rhdh-plugins, latest, APME_PACK_FORMAT=oci.
APME_ARTIFACT_NAME overrides automatic format/name selection.
Outputs: plugin-pack.tar.gz and artifact.env (shell-safe provenance exports).
APME_PACK_FILENAME is the normalized output filename; format is oci or npm.
Command overrides are executable paths, not shell fragments, for offline tests:
APME_GH_CMD, APME_UNZIP_CMD, APME_TAR_CMD, APME_SHA256_CMD (sha256sum interface).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REQUIRED_PLUGINS = (
    "ansible-plugin-scaffolder-backend-module-backstage-rhaap",
    "ansible-backstage-plugin-catalog-backend-module-rhaap",
    "ansible-plugin-backstage-self-service",
    "ansible-backstage-plugin-auth-backend-module-rhaap-provider",
    "ansible-plugin-backstage-apme",
    "ansible-backstage-plugin-catalog-backend-module-apme",
)

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REF_RE = re.compile(r"^latest$|^[0-9a-f]{40}$|^run:[1-9][0-9]*$|^plugin:[0-9a-f]{40}$")
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
RUN_ID_RE = re.compile(r"^[1-9][0-9]*$")
TS_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
PACK_NAME_RE = re.compile(r"^early-access-plugins-.+-([0-9a-f]{7,40})-[0-9]{14}(\.oci)?\.tar\.gz$")
PLUGIN_REV_RE = re.compile(r"-([0-9a-f]{7,40})-[0-9]{14}")
WORD_OCI = re.compile(r"(^|[^a-z0-9])oci([^a-z0-9]|$)")
WORD_NPM = re.compile(r"(^|[^a-z0-9])npm([^a-z0-9]|$)")
WORD_BUILD = re.compile(r"(^|[^a-z0-9])(docker(build)?|build|image)([^a-z0-9]|$)")
WORD_APME = re.compile(r"apme|plugin")


def die(msg: str) -> "None":
    print(f"APME artifact resolver: {msg}", file=sys.stderr)
    sys.exit(1)


def iter_json_docs(text: str):
    dec = json.JSONDecoder()
    idx = 0
    n = len(text)
    while idx < n:
        while idx < n and text[idx] in " \t\r\n":
            idx += 1
        if idx >= n:
            break
        obj, end = dec.raw_decode(text, idx)
        yield obj
        idx = end


def canonical(p: str) -> str:
    return "/".join(seg for seg in p.split("/") if seg not in ("", "."))


def safe_paths(listing: str) -> None:
    for p in listing.splitlines():
        if (p.startswith("/") or "\\" in p or p.startswith("../") or "/../" in p
                or p.endswith("/..") or p == ".."):
            die(f"unsafe archive path: {p}")


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not argv[0]:
        die("usage: fetch-plugin-artifact.py <output-directory>")
    output_dir = Path(argv[0])
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir.resolve()
    for stale in (output / "artifact.env", output / "plugin-pack.tar.gz"):
        stale.unlink(missing_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".apme-resolve.", dir=str(output)))

    try:
        run_main(output, work)
        return 0
    except json.JSONDecodeError as exc:
        # A non-JSON GitHub response is an API failure, not a traceback.
        die(f"invalid GitHub API response: {exc}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_main(output: Path, work: Path) -> None:
    source_repo = os.environ.get("APME_SOURCE_REPO", "ansible/ansible-rhdh-plugins")
    source_ref = os.environ.get("APME_SOURCE_REF", "latest")
    requested_format = os.environ.get("APME_PACK_FORMAT", "oci")
    artifact_name_override = os.environ.get("APME_ARTIFACT_NAME", "")
    if requested_format not in ("oci", "npm"):
        die("APME_PACK_FORMAT must be oci or npm")
    if not REPO_RE.match(source_repo):
        die("invalid source repository; use owner/repo")
    if not REF_RE.match(source_ref):
        die("source ref must be latest, a full workflow SHA, run:<id>, or plugin:<full-sha>")
    if not os.environ.get("GH_TOKEN"):
        die("GH_TOKEN is required for GitHub artifact access")

    gh_cmd = os.environ.get("APME_GH_CMD", "gh")
    unzip_cmd = os.environ.get("APME_UNZIP_CMD", "unzip")
    tar_cmd = os.environ.get("APME_TAR_CMD", "tar")
    for tool in (gh_cmd, unzip_cmd, tar_cmd):
        if shutil.which(tool) is None:
            die(f"required command unavailable: {tool}")
    sha_env = os.environ.get("APME_SHA256_CMD")
    if sha_env:
        hash_cmd = [sha_env]
    elif shutil.which("sha256sum"):
        hash_cmd = ["sha256sum"]
    elif shutil.which("shasum"):
        hash_cmd = ["shasum", "-a", "256"]
    else:
        hash_cmd = []
    if not hash_cmd or shutil.which(hash_cmd[0]) is None:
        die("a SHA256 digest tool is required")

    def digest(path: Path) -> str:
        proc = subprocess.run([*hash_cmd, str(path)], capture_output=True, text=True)
        if proc.returncode != 0:
            die("SHA256 digest calculation failed")
        first = proc.stdout.strip().split(" ", 1)[0]
        if not re.match(r"^[0-9a-f]{64}$", first):
            die("invalid SHA256 digest output")
        return f"sha256:{first}"

    def api(args: list[str], binary: bool = False):
        # gh api takes the endpoint as a single argument: join the leading
        # path segments, then pass the remaining flags through unchanged.
        split = next((i for i, a in enumerate(args) if a.startswith("--")), len(args))
        endpoint = "/".join(args[:split])
        proc = subprocess.run([gh_cmd, "api", endpoint, *args[split:]],
                              capture_output=True)
        if proc.returncode != 0:
            die("GitHub API request failed")
        return proc.stdout  # bytes

    def api_json(args: list[str]):
        return json.loads(api(args).decode("utf-8"))

    # --- Resolve the run -------------------------------------------------
    requested_run = ""
    if source_ref.startswith("run:"):
        requested_run = source_ref[4:]
    elif source_ref.startswith("plugin:"):
        plugin_ref = source_ref[7:]
        pages = list(iter_json_docs(api(["repos", source_repo, "actions", "artifacts",
                                         "--method", "GET", "--paginate",
                                         "--raw-field", "per_page=100"]).decode()))
        run_ids = set()
        for page in pages:
            for a in page.get("artifacts", []):
                if a.get("expired") is not False:
                    continue
                name = a.get("name", "")
                if artifact_name_override and name != artifact_name_override:
                    continue
                if name.endswith(".oci.tar.gz") != (requested_format == "oci"):
                    continue
                if not PACK_NAME_RE.match(name):
                    continue
                m = PLUGIN_REV_RE.search(name)
                if not m or not plugin_ref.startswith(m.group(1)):
                    continue
                wid = a.get("workflow_run", {}).get("id")
                if wid is not None:
                    run_ids.add(wid)
        uniq = sorted(run_ids)
        if len(uniq) != 1:
            die("plugin revision has no unique matching run; select run:<id>")
        requested_run = str(uniq[0])

    if requested_run:
        if not RUN_ID_RE.match(requested_run):
            die("invalid requested run ID")
        run = api_json(["repos", source_repo, "actions", "runs", requested_run])
        if not (str(run.get("id")) == requested_run
                and run.get("status") == "completed"
                and run.get("conclusion") == "success"):
            die("requested run is not a successful completed run")
    else:
        run_filters = ["--method", "GET", "--raw-field", "status=success",
                       "--raw-field", "per_page=100"]
        branch = ""
        if source_ref == "latest":
            repo = api_json(["repos", source_repo])
            db = repo.get("default_branch")
            if not isinstance(db, str) or not db:
                die("GitHub repository has no default branch")
            branch = db
            run_filters += ["--raw-field", f"branch={branch}"]
        else:
            run_filters += ["--raw-field", f"head_sha={source_ref}"]
        pages = list(iter_json_docs(api(["repos", source_repo, "actions", "runs",
                                         "--paginate", *run_filters]).decode()))
        candidates = []
        for page in pages:
            for r in page.get("workflow_runs", []):
                if not (r.get("status") == "completed" and r.get("conclusion") == "success"):
                    continue
                if source_ref == "latest":
                    if r.get("head_branch") != branch:
                        continue
                else:
                    if r.get("head_sha") != source_ref:
                        continue
                candidates.append(r)
        for r in candidates:
            ca = r.get("created_at")
            if not isinstance(ca, str) or not TS_RE.match(ca):
                die("invalid run timestamp")
        if not candidates:
            die(f"no successful run for {source_repo} ref {source_ref}")
        candidates.sort(key=lambda r: (r.get("created_at"), r.get("id")))
        run = candidates[-1]

    run_id = run.get("id")
    if not isinstance(run_id, int) or run_id <= 0:
        die("invalid GitHub run ID")
    workflow_sha = run.get("head_sha")
    if not isinstance(workflow_sha, str) or not SHA40_RE.match(workflow_sha):
        die("selected run has an invalid source SHA")
    created = run.get("created_at")
    if not isinstance(created, str) or not TS_RE.match(created):
        die("selected run has an invalid timestamp")

    # --- Resolve the artifact --------------------------------------------
    pages = list(iter_json_docs(api(["repos", source_repo, "actions", "runs",
                                     str(run_id), "artifacts", "--method", "GET",
                                     "--paginate", "--raw-field", "per_page=100"]).decode()))
    matches = []
    for page in pages:
        for a in page.get("artifacts", []):
            if a.get("expired") is not False:
                continue
            name = a.get("name", "")
            if artifact_name_override:
                if name == artifact_name_override:
                    matches.append(a)
                continue
            low = name.lower()
            if not WORD_APME.search(low):
                continue
            if WORD_BUILD.search(low):
                continue
            is_oci = bool(WORD_OCI.search(low))
            if requested_format == "oci":
                if is_oci:
                    matches.append(a)
            else:
                if (not is_oci) and (WORD_NPM.search(low) or low.endswith(".tar.gz")):
                    matches.append(a)
    if len(matches) != 1:
        names = [a.get("name", "") for page in pages for a in page.get("artifacts", [])]
        die(f"zero or ambiguous artifact matches ({len(matches)}) for format "
            f"'{requested_format}', name '{artifact_name_override or 'automatic'}'; "
            "set APME_ARTIFACT_NAME to an exact pack name or choose APME_PACK_FORMAT=oci|npm; "
            f"candidate names (including expired): {json.dumps(names)}")
    artifact = matches[0]
    artifact_id = artifact.get("id")
    if not isinstance(artifact_id, int) or artifact_id <= 0:
        die("invalid GitHub artifact ID")
    art_name = artifact.get("name")
    if not isinstance(art_name, str) or not art_name or "\x00" in art_name:
        die("invalid GitHub artifact name")

    plugin_sha = ""
    plugin_repo = ""
    m = PACK_NAME_RE.match(art_name)
    if m:
        short_sha = m.group(1)
        plugin_repo = "ansible/ansible-backstage-plugins"
        commit = api_json(["repos", plugin_repo, "commits", short_sha])
        full = commit.get("sha")
        if not isinstance(full, str) or not SHA40_RE.match(full) or not full.startswith(short_sha):
            die("cannot resolve artifact plugin revision")
        plugin_sha = full
    if source_ref.startswith("plugin:") and plugin_sha != source_ref[7:]:
        die("artifact does not match requested plugin revision")
    source_sha = plugin_sha or workflow_sha

    payload_digest = artifact.get("digest")
    if payload_digest is not None:
        if not isinstance(payload_digest, str) or not DIGEST_RE.match(payload_digest):
            die("invalid GitHub artifact payload digest")
    else:
        payload_digest = ""

    payload_path = work / "artifact.payload"
    payload_path.write_bytes(api(["repos", source_repo, "actions", "artifacts",
                                  str(artifact_id), "zip"],
                                 binary=True))
    if payload_digest and digest(payload_path) != payload_digest:
        die("GitHub artifact payload digest mismatch")

    # --- Extract the pack ------------------------------------------------
    pack_path = work / "plugin-pack.tar.gz"
    magic = payload_path.read_bytes()[:2]
    if magic == b"\x1f\x8b":
        shutil.copyfile(payload_path, pack_path)
    else:
        zl = subprocess.run([unzip_cmd, "-Z1", str(payload_path)], capture_output=True, text=True)
        if zl.returncode != 0:
            die("invalid artifact ZIP")
        entries = zl.stdout.splitlines()
        safe_paths("\n".join(entries))
        packs = [e for e in entries if e.endswith(".tar.gz")]
        if len(packs) != 1:
            die(f"artifact ZIP must contain exactly one .oci.tar.gz or .tar.gz pack "
                f"(found {len(packs)})")
        if re.search(r"[*?\[\]]", packs[0]):
            die("unsafe wildcard in ZIP pack filename")
        up = subprocess.run([unzip_cmd, "-p", str(payload_path), packs[0]],
                            capture_output=True)
        if up.returncode != 0:
            die("ZIP plugin pack extraction failed")
        pack_path.write_bytes(up.stdout)

    pack_sha256 = digest(pack_path)
    outer = subprocess.run([tar_cmd, "-tzf", str(pack_path)], capture_output=True, text=True)
    if outer.returncode != 0:
        die("invalid plugin pack archive")
    outer_list = outer.stdout.splitlines()
    safe_paths("\n".join(outer_list))

    def member(wanted: str) -> list[str]:
        w = canonical(wanted)
        return [line for line in outer_list if canonical(line) == w]

    def read_member(wanted: str, listing: list[str], binary: bool = True) -> bytes:
        w = canonical(wanted)
        found = [line for line in listing if canonical(line) == w]
        if len(found) != 1 or "\n" in found[0]:
            die(f"missing or duplicate archive member: {wanted}")
        proc = subprocess.run([tar_cmd, "-xOf", str(pack_path), found[0]],
                              capture_output=True)
        if proc.returncode != 0:
            die(f"unreadable archive member: {wanted}")
        return proc.stdout

    def validate_package_identity(package_json: bytes, plugin: str) -> None:
        scoped = "@ansible/" + plugin[len("ansible-"):] if plugin.startswith("ansible-") else "@ansible/" + plugin
        try:
            objs = list(iter_json_docs(package_json.decode("utf-8", "replace")))
        except json.JSONDecodeError:
            objs = []
        ok = (len(objs) == 1 and isinstance(objs[0], dict)
              and objs[0].get("name") in (plugin, plugin + "-dynamic", scoped, scoped + "-dynamic"))
        if not ok:
            die(f"invalid package.json identity for {plugin} "
                f"(expected {scoped} or its dynamic/flattened variant)")

    missing: list[str] = []
    if member("manifest.json") or member("index.json"):
        pack_format = "oci"
        if member("manifest.json"):
            manifest = json.loads(read_member("manifest.json", outer_list))
            if not (isinstance(manifest, list) and len(manifest) == 1
                    and isinstance(manifest[0], dict)):
                die("invalid or ambiguous OCI/Docker manifest")
            layers = manifest[0].get("Layers")
            if not (isinstance(layers, list) and len(layers) > 0
                    and all(isinstance(x, str) and x for x in layers)):
                die("invalid or ambiguous OCI/Docker manifest")
        else:
            index = json.loads(read_member("index.json", outer_list))
            mans = index.get("manifests") if isinstance(index, dict) else None
            if not (isinstance(mans, list) and len(mans) == 1
                    and isinstance(mans[0], dict)):
                die("invalid or ambiguous OCI index")
            md = mans[0].get("digest")
            if not isinstance(md, str) or not DIGEST_RE.match(md):
                die("invalid or ambiguous OCI index")
            manifest_bytes = read_member(f"blobs/sha256/{md[7:]}", outer_list)
            manifest_path = work / "manifest.json"
            manifest_path.write_bytes(manifest_bytes)
            if digest(manifest_path) != md:
                die("OCI manifest digest mismatch")
            manifest = json.loads(manifest_bytes)
            layers = manifest.get("layers") if isinstance(manifest, dict) else None
            if not (isinstance(layers, list) and len(layers) > 0
                    and all(isinstance(l, dict) and isinstance(l.get("digest"), str)
                            and DIGEST_RE.match(l["digest"]) for l in layers)):
                die("invalid OCI layers")
            layers = ["blobs/sha256/" + l["digest"][7:] for l in layers]

        verified: list[str] = []
        typed_lines: list[str] = []
        for layer in layers:
            if not SAFE_PATH_RE.match(layer):
                die("unsafe OCI layer path")
            safe_paths(layer)
            layer_tar = work / "layer.tar"
            layer_tar.write_bytes(read_member(layer, outer_list))
            lm = re.match(r"^blobs/sha256/([0-9a-f]{64})$", layer)
            if lm and digest(layer_tar) != f"sha256:{lm.group(1)}":
                die("OCI layer digest mismatch")
            tl = subprocess.run([tar_cmd, "-tf", str(layer_tar)], capture_output=True, text=True)
            if tl.returncode != 0:
                die("invalid OCI layer archive")
            layer_list = tl.stdout.splitlines()
            safe_paths("\n".join(layer_list))
            tv = subprocess.run([tar_cmd, "-tvf", str(layer_tar)], capture_output=True, text=True)
            if tv.returncode != 0:
                die("invalid OCI layer entry types")
            verbose = tv.stdout.splitlines()
            if len(verbose) != len(layer_list):
                die("invalid OCI typed archive listing")
            types = [v[0] for v in verbose]
            typed_lines.extend(f"{t}\t{n}" for t, n in zip(types, layer_list))
            validate_oci_paths(typed_lines)
            if any(re.search(r"(^|/)\.wh\.", n) for n in layer_list):
                die("unsupported OCI whiteout in plugin pack")
            for plugin in REQUIRED_PLUGINS:
                if member_in(layer_list, f"{plugin}/package.json"):
                    pkg = read_member_bytes(layer_tar, layer_list, f"{plugin}/package.json")
                    validate_package_identity(pkg, plugin)
                    verified.append(plugin)
        for plugin in REQUIRED_PLUGINS:
            if plugin not in verified:
                missing.append(plugin)
    else:
        pack_format = "npm"
        for plugin in REQUIRED_PLUGINS:
            pat = re.compile(r"/?" + re.escape(plugin) + r"-dynamic-.*\.tgz$")
            found = [e for e in outer_list if pat.search("/" + e.lstrip("./"))]
            if not found:
                missing.append(plugin)
                continue
            if len(found) != 1:
                die(f"ambiguous npm packages for {plugin}")
            if not SAFE_PATH_RE.match(found[0]):
                die("unsafe npm package path")
            pkg_tgz = read_member(found[0].lstrip("./"), outer_list)
            pkg_path = work / "package.tgz"
            pkg_path.write_bytes(pkg_tgz)
            pl = subprocess.run([tar_cmd, "-tzf", str(pkg_path)], capture_output=True, text=True)
            if pl.returncode != 0:
                die(f"invalid npm archive for {plugin}")
            pkg_list = pl.stdout.splitlines()
            safe_paths("\n".join(pkg_list))
            pj = read_member_bytes(pkg_path, pkg_list, "package/package.json")
            validate_package_identity(pj, plugin)

    if missing:
        die("missing required plugins: " + " ".join(missing))

    pack_filename = "plugin-pack.tar.gz"
    env_vars = {
        "APME_WORKFLOW_SHA": workflow_sha,
        "APME_PLUGIN_REPO": plugin_repo,
        "APME_PLUGIN_SHA": plugin_sha,
        "APME_SOURCE_REPO": source_repo,
        "APME_SOURCE_SHA": source_sha,
        "APME_RUN_ID": str(run_id),
        "APME_ARTIFACT_ID": str(artifact_id),
        "APME_ARTIFACT_NAME": art_name,
        "APME_PACK_FILENAME": pack_filename,
        "APME_PACK_FORMAT": pack_format,
        "APME_PACK_SHA256": pack_sha256,
    }
    env_path = work / "artifact.env"
    env_path.write_text("".join(
        f"export {k}={shlex.quote(str(v))}\n" for k, v in env_vars.items()))
    shutil.move(str(pack_path), str(output / "plugin-pack.tar.gz"))
    shutil.move(str(env_path), str(output / "artifact.env"))
    print(f"Resolved {source_repo}@{source_sha} run {run_id} artifact {art_name} "
          f"({pack_format}, {pack_sha256})")


def member_in(listing: list[str], wanted: str) -> bool:
    w = canonical(wanted)
    return any(canonical(line) == w for line in listing)


def read_member_bytes(archive: Path, listing: list[str], wanted: str) -> bytes:
    w = canonical(wanted)
    found = [line for line in listing if canonical(line) == w]
    if len(found) != 1 or "\n" in found[0]:
        die(f"missing or duplicate archive member: {wanted}")
    proc = subprocess.run(["tar", "-xOf", str(archive), found[0]], capture_output=True)
    if proc.returncode != 0:
        die(f"unreadable archive member: {wanted}")
    return proc.stdout


def validate_oci_paths(typed_lines: list[str]) -> None:
    required = set(REQUIRED_PLUGINS)
    kinds: dict[str, str] = {}
    for line in typed_lines:
        parts = line.split("\t")
        if len(parts) != 2:
            print("conflicting OCI filesystem entry: invalid typed archive listing",
                  file=sys.stderr)
            die("conflicting OCI filesystem replacements")
        typ, entry = parts
        segs = [s for s in entry.split("/") if s not in ("", ".")]
        path = ""
        root = ""
        for seg in segs:
            if not root:
                root = seg
            if root not in required:
                break
            if path:
                if kinds.get(path, "d") != "d":
                    print(f"conflicting OCI filesystem entry: {path}", file=sys.stderr)
                    die("conflicting OCI filesystem replacements")
                kinds[path] = "d"
            path = (path + "/" + seg) if path else seg
        if root not in required:
            continue
        if typ not in ("d", "-"):
            print(f"conflicting OCI filesystem entry: {path}", file=sys.stderr)
            die("conflicting OCI filesystem replacements")
        if path == root and typ != "d":
            print(f"conflicting OCI filesystem entry: {path}", file=sys.stderr)
            die("conflicting OCI filesystem replacements")
        if path in kinds and kinds[path] != typ:
            print(f"conflicting OCI filesystem entry: {path}", file=sys.stderr)
            die("conflicting OCI filesystem replacements")
        kinds[path] = typ


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
