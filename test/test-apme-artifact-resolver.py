#!/usr/bin/env python3
"""Offline resolver contract tests for ci/fetch-plugin-artifact.py.

Ported from the bash harness (test-apme-artifact-resolver.sh). Only the
GitHub API and ZIP transport are stubbed; API pagination, artifact
selection, tar inspection, checksums, and metadata parsing run for real
through the resolver's own code paths. The artifact.env provenance file is
parsed with shlex, which enforces the same POSIX shell-quoting contract the
bash harness verified by sourcing in a clean shell.

Run a subset with unittest selection, e.g.:
    python3 -m unittest test.test-apme-artifact-resolver.IdentityRegressionTests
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
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESOLVER = ROOT / "addons" / "apme-eap" / "ci" / "fetch-plugin-artifact.py"
FIXTURE_RUNS = ROOT / "test" / "fixtures" / "apme-artifact-runs.json"
FIXTURE_ARTIFACTS = ROOT / "test" / "fixtures" / "apme-artifacts.json"
PLUGINS = (
    "ansible-plugin-scaffolder-backend-module-backstage-rhaap",
    "ansible-backstage-plugin-catalog-backend-module-rhaap",
    "ansible-plugin-backstage-self-service",
    "ansible-backstage-plugin-auth-backend-module-rhaap-provider",
    "ansible-plugin-backstage-apme",
    "ansible-backstage-plugin-catalog-backend-module-apme",
)
APME_PLUGIN = PLUGINS[4]

GH_STUB = r'''#!/usr/bin/env python3
# Stub for the gh CLI: serves fixture JSON documents for the resolver.
import json
import os
import re
import sys
from pathlib import Path

FIXTURE = Path(os.environ["FIXTURE_DIR"])
LOG = Path(os.environ["API_LOG"])


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")


def main():
    args = sys.argv[1:]
    if not args or args[0] != "api" or not os.environ.get("GH_TOKEN"):
        return 91
    if len(args) < 2:
        sys.stderr.write("Unexpected endpoint: \n")
        return 95
    endpoint = args[1]
    flags = args[2:]
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(endpoint + "\n")
    if os.environ.get("API_FAIL") == "yes":
        return 92
    if endpoint in ("repos/ansible/ansible-rhdh-plugins", "repos/ansible/apme"):
        emit({"default_branch": os.environ.get("DEFAULT_BRANCH", "main")})
    elif endpoint.endswith("/actions/runs"):
        joined = " " + " ".join(flags) + " "
        if "--paginate " not in joined or "--method GET " not in joined:
            return 93
        # Emit two API pages, deliberately leaving the newest run on page two.
        runs = json.loads((FIXTURE / "runs.json").read_text(encoding="utf-8"))
        emit({"workflow_runs": runs["workflow_runs"][:3]})
        emit({"workflow_runs": runs["workflow_runs"][3:]})
    elif "/commits/" in endpoint:
        short = endpoint.rsplit("/", 1)[-1]
        emit({"sha": short + "a" * max(0, 40 - len(short))})
    elif endpoint.endswith("/actions/artifacts"):
        sys.stdout.write((FIXTURE / "by-plugin.json").read_text(encoding="utf-8"))
    else:
        match = re.fullmatch(r"repos/.+/actions/runs/(\d+)(/artifacts)?", endpoint)
        if match is not None:
            run_id, want_artifacts = match.group(1), bool(match.group(2))
            if not want_artifacts:
                runs = json.loads((FIXTURE / "runs.json").read_text(encoding="utf-8"))
                for run in runs["workflow_runs"]:
                    if str(run.get("id")) == run_id:
                        emit(run)
                return 0
            path = FIXTURE / ("artifacts-%s.json" % run_id)
            if not path.is_file():
                path = FIXTURE / "artifacts.json"
            arts = json.loads(path.read_text(encoding="utf-8"))["artifacts"]
            emit({"artifacts": arts[:2]})
            emit({"artifacts": arts[2:]})
        elif endpoint.endswith("/zip"):
            payload = os.environ.get("ZIP_PAYLOAD")
            if payload:
                sys.stdout.buffer.write(Path(payload).read_bytes())
            else:
                sys.stdout.buffer.write(b"fixture ZIP bytes")
        else:
            sys.stderr.write("Unexpected endpoint: %s\n" % endpoint)
            return 95
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

UNZIP_STUB = r'''#!/usr/bin/env python3
# Stub for unzip: serves a canned entry listing and the fixture pack bytes.
import os
import sys
from pathlib import Path

FIXTURE = Path(os.environ["FIXTURE_DIR"])

if os.environ.get("UNZIP_FAIL") == "yes":
    sys.exit(96)
args = sys.argv[1:]
if args[:1] == ["-Z1"]:
    sys.stdout.write((FIXTURE / "zip-entries").read_text(encoding="utf-8"))
elif args[:1] == ["-p"] and len(args) == 3:
    expected = os.environ.get("PACK_ENTRY", "nested/plugins.oci.tar.gz")
    if args[2] != expected:
        sys.exit(97)
    sys.stdout.buffer.write((FIXTURE / "pack.tar.gz").read_bytes())
else:
    sys.exit(98)
'''

BAD_HASH_STUB = "#!/usr/bin/env python3\nprint('invalid-digest')\n"


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def padded_sha(short):
    # Mirrors bash: printf '%-40s' "$short" | tr ' ' a
    return short + "a" * max(0, 40 - len(short))


class ResolverCase(unittest.TestCase):
    """Shared fixture: stubbed gh/unzip, fresh workdir, and pack builders."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="apme-resolver-")
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.bin = self.work / "bin"
        self.bin.mkdir()
        for name, source in (("gh", GH_STUB), ("unzip", UNZIP_STUB), ("bad-hash", BAD_HASH_STUB)):
            path = self.bin / name
            path.write_text(source, encoding="utf-8")
            path.chmod(0o755)
        self.api_log = self.work / "api.log"
        self.out = self.work / "output with spaces"
        self.last_env = {}
        self.last_stderr = ""
        self.reset_case()

    # -- fixture helpers -------------------------------------------------

    def reset_case(self):
        shutil.copy(FIXTURE_RUNS, self.work / "runs.json")
        shutil.copy(FIXTURE_ARTIFACTS, self.work / "artifacts.json")
        for stale in ("artifacts-20.json", "by-plugin.json", "transport.zip"):
            (self.work / stale).unlink(missing_ok=True)
        self.api_log.write_text("", encoding="utf-8")
        shutil.rmtree(self.out, ignore_errors=True)
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "FIXTURE_DIR": str(self.work),
            "API_LOG": str(self.api_log),
            "APME_GH_CMD": str(self.bin / "gh"),
            "APME_UNZIP_CMD": str(self.bin / "unzip"),
            "GH_TOKEN": "offline-test-token",
            "APME_SOURCE_REPO": "ansible/ansible-rhdh-plugins",
            "APME_SOURCE_REF": "latest",
        }
        self.set_zip_entries("nested/plugins.oci.tar.gz\nreadme.txt\n")
        self.make_pack("oci")
        self.env.pop("APME_PACK_FORMAT", None)
        self.last_env = {}
        self.last_stderr = ""

    def set_zip_entries(self, text):
        (self.work / "zip-entries").write_text(text, encoding="utf-8")

    def run_tar(self, *args):
        subprocess.run(["tar", *args], check=True)

    def make_pack(self, format, count=6):
        self.env["APME_PACK_FORMAT"] = format
        for name in ("pack", "layer", "npm"):
            shutil.rmtree(self.work / name, ignore_errors=True)
        (self.work / "pack").mkdir()
        (self.work / "layer").mkdir()
        (self.work / "npm" / "package").mkdir(parents=True)
        for index in range(count):
            plugin = PLUGINS[index]
            if format == "oci":
                (self.work / "layer" / plugin).mkdir()
                (self.work / "layer" / plugin / "package.json").write_text(
                    '{"name":"%s"}\n' % plugin, encoding="utf-8"
                )
            else:
                (self.work / "npm" / "package" / "package.json").write_text(
                    '{"name":"%s"}\n' % plugin, encoding="utf-8"
                )
                self.run_tar(
                    "czf", str(self.work / "pack" / (plugin + "-dynamic-1.0.0.tgz")),
                    "-C", str(self.work / "npm"), "package",
                )
        if format == "oci":
            self.run_tar("cf", str(self.work / "pack" / "layer.tar"), "-C", str(self.work / "layer"), ".")
            (self.work / "pack" / "manifest.json").write_text(
                '[{"Layers":["layer.tar"]}]\n', encoding="utf-8"
            )
        self.repack()

    def repack(self):
        self.run_tar("czf", str(self.work / "pack.tar.gz"), "-C", str(self.work / "pack"), ".")

    def rewrite_identity(self, format, package_json):
        if format == "npm":
            (self.work / "npm" / "package" / "package.json").write_text(
                package_json + "\n", encoding="utf-8"
            )
            self.run_tar(
                "czf", str(self.work / "pack" / (APME_PLUGIN + "-dynamic-1.0.0.tgz")),
                "-C", str(self.work / "npm"), "package",
            )
        else:
            (self.work / "layer" / APME_PLUGIN / "package.json").write_text(
                package_json + "\n", encoding="utf-8"
            )
            self.run_tar(
                "cf", str(self.work / "pack" / "layer.tar"), "-C", str(self.work / "layer"), "."
            )
        self.repack()

    def add_replacement_layer(self, member="."):
        self.run_tar(
            "cf", str(self.work / "pack" / "replacement.tar"),
            "-C", str(self.work / "replacement"), member,
        )
        (self.work / "pack" / "manifest.json").write_text(
            '[{"Layers":["layer.tar","replacement.tar"]}]\n', encoding="utf-8"
        )
        self.repack()

    def edit_artifacts(self, mutate):
        path = self.work / "artifacts.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        mutate(doc)
        path.write_text(json.dumps(doc), encoding="utf-8")

    def edit_runs(self, mutate):
        path = self.work / "runs.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        mutate(doc)
        path.write_text(json.dumps(doc), encoding="utf-8")

    def make_oci_layout(self, bad_layers=False):
        blobs = self.work / "pack" / "blobs" / "sha256"
        blobs.mkdir(parents=True)
        layer_hash = sha256_file(self.work / "pack" / "layer.tar")
        shutil.move(
            str(self.work / "pack" / "layer.tar"), str(blobs / layer_hash)
        )
        (self.work / "config.json").write_text("{}\n", encoding="utf-8")
        config_hash = sha256_file(self.work / "config.json")
        shutil.copy(str(self.work / "config.json"), str(blobs / config_hash))
        manifest = {
            "schemaVersion": 2,
            "config": {"digest": "sha256:" + config_hash},
            "layers": [{"digest": "sha256:" + layer_hash}],
        }
        if bad_layers:
            manifest["layers"] = [None] + manifest["layers"]
        manifest_path = self.work / "oci-manifest.json"
        manifest_path.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
        manifest_hash = sha256_file(manifest_path)
        shutil.copy(str(manifest_path), str(blobs / manifest_hash))
        index = {"schemaVersion": 2, "manifests": [{"digest": "sha256:" + manifest_hash}]}
        (self.work / "pack" / "index.json").write_text(json.dumps(index) + "\n", encoding="utf-8")
        (self.work / "pack" / "manifest.json").unlink()
        self.repack()
        self.oci_layer_blob = blobs / layer_hash

    # -- resolution harness ------------------------------------------------

    def resolve(self):
        return subprocess.run(
            [sys.executable, str(RESOLVER), str(self.out)],
            env=self.env, capture_output=True, text=True,
        )

    @staticmethod
    def parse_artifact_env(path):
        values = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            if not line.startswith("export "):
                raise AssertionError("artifact.env line is not an export: %r" % line)
            parts = shlex.split(line[len("export "):])
            if len(parts) != 1:
                raise AssertionError("artifact.env line does not round-trip: %r" % line)
            key, _, value = parts[0].partition("=")
            values[key] = value
        return values

    def run_success(self):
        proc = self.resolve()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        pack = self.out / "plugin-pack.tar.gz"
        self.assertTrue(pack.is_file(), "normalized pack missing")
        self.assertEqual(
            pack.read_bytes(), (self.work / "pack.tar.gz").read_bytes(), "pack bytes changed"
        )
        self.last_env = self.parse_artifact_env(self.out / "artifact.env")
        for key in (
            "APME_SOURCE_REPO", "APME_SOURCE_SHA", "APME_RUN_ID", "APME_ARTIFACT_ID",
            "APME_ARTIFACT_NAME", "APME_PACK_FILENAME", "APME_PACK_FORMAT", "APME_PACK_SHA256",
        ):
            self.assertIn(key, self.last_env, "%s is not exported" % key)
        self.assertEqual(self.last_env["APME_PACK_FILENAME"], "plugin-pack.tar.gz")
        expected = "sha256:" + sha256_file(self.work / "pack.tar.gz")
        self.assertEqual(self.last_env["APME_PACK_SHA256"], expected)

    def run_failure(self, expected):
        proc = self.resolve()
        self.assertNotEqual(proc.returncode, 0, "resolver accepted invalid input (%s)" % expected)
        self.last_stderr = proc.stderr
        self.assertIn(
            expected.lower(), proc.stderr.lower(),
            "missing diagnostic %r: %s" % (expected, proc.stderr),
        )
        self.assertFalse((self.out / "artifact.env").exists(), "failure left usable metadata")
        self.assertFalse((self.out / "plugin-pack.tar.gz").exists(), "failure left a usable pack")

    def assert_log(self, needle):
        self.assertIn(needle, self.api_log.read_text(encoding="utf-8"))


class IdentityRegressionTests(ResolverCase):
    def test_pack_identity_is_validated_in_both_formats(self):
        for format in ("npm", "oci"):
            for bad in (
                '{"name":"unrelated-package"}',
                "{}",
                '{"name":"@other/plugin-backstage-apme-dynamic"}',
            ):
                with self.subTest(format=format, identity=bad):
                    self.reset_case()
                    self.make_pack(format)
                    self.rewrite_identity(format, bad)
                    self.run_failure("identity")
            for good in (
                "@ansible/plugin-backstage-apme-dynamic",
                "@ansible/plugin-backstage-apme",
                "ansible-plugin-backstage-apme-dynamic",
            ):
                with self.subTest(format=format, identity=good):
                    self.reset_case()
                    self.make_pack(format)
                    self.rewrite_identity(format, '{"name":"%s"}' % good)
                    self.run_success()


class LayerRegressionTests(ResolverCase):
    def replacement(self):
        shutil.rmtree(self.work / "replacement", ignore_errors=True)
        (self.work / "replacement").mkdir()
        return self.work / "replacement"

    def test_regular_file_cannot_replace_plugin_directory(self):
        target = self.replacement()
        (target / APME_PLUGIN).write_text("replacement file\n", encoding="utf-8")
        self.add_replacement_layer()
        self.run_failure("conflicting OCI")

    def test_directory_cannot_replace_validated_package_json(self):
        target = self.replacement()
        (target / APME_PLUGIN / "package.json").mkdir(parents=True)
        self.add_replacement_layer()
        self.run_failure("conflicting OCI")

    def test_symlink_cannot_replace_plugin_directory(self):
        target = self.replacement()
        os.symlink(PLUGINS[0], str(target / APME_PLUGIN))
        self.add_replacement_layer()
        self.run_failure("conflicting OCI")

    def test_implicit_parent_directories_are_protected(self):
        # The original layer deliberately omits all directory entries.
        self.run_tar(
            "cf", str(self.work / "pack" / "layer.tar"), "-C", str(self.work / "layer"),
            *(plugin + "/package.json" for plugin in PLUGINS),
        )
        target = self.replacement()
        (target / APME_PLUGIN).write_text("replacement file\n", encoding="utf-8")
        self.add_replacement_layer()
        self.run_failure("conflicting OCI")

    def test_regular_file_cannot_replace_plugin_subdirectory(self):
        (self.work / "layer" / APME_PLUGIN / "dist").mkdir()
        (self.work / "layer" / APME_PLUGIN / "dist" / "index.js").write_text(
            "plugin code\n", encoding="utf-8"
        )
        self.run_tar(
            "cf", str(self.work / "pack" / "layer.tar"), "-C", str(self.work / "layer"), "."
        )
        target = self.replacement()
        (target / APME_PLUGIN).mkdir()
        (target / APME_PLUGIN / "dist").write_text("replacement file\n", encoding="utf-8")
        self.add_replacement_layer()
        self.run_failure("conflicting OCI")

    def test_replacement_package_json_must_retain_identity(self):
        target = self.replacement()
        (target / APME_PLUGIN).mkdir()
        (target / APME_PLUGIN / "package.json").write_text(
            '{"name":"unrelated-package"}\n', encoding="utf-8"
        )
        self.add_replacement_layer()
        self.run_failure("identity")

    def test_dot_path_aliases_cannot_hide_directory_replacements(self):
        target = self.replacement()
        (target / APME_PLUGIN).write_text("replacement file\n", encoding="utf-8")
        self.add_replacement_layer("././" + APME_PLUGIN)
        self.run_failure("conflicting OCI")

    def test_compatible_merges_and_valid_updates_remain_supported(self):
        target = self.replacement()
        (target / APME_PLUGIN).mkdir()
        (target / APME_PLUGIN / "package.json").write_text(
            '{"name":"@ansible/plugin-backstage-apme-dynamic"}\n', encoding="utf-8"
        )
        self.add_replacement_layer()
        self.run_success()


class SelectionTests(ResolverCase):
    def test_default_oci_selection_ignores_npm_packs_and_image_records(self):
        self.run_success()
        self.assertEqual(self.last_env["APME_ARTIFACT_ID"], "301")

    def test_npm_format_selects_the_npm_tarball(self):
        self.make_pack("npm")
        self.run_success()
        self.assertEqual(self.last_env["APME_ARTIFACT_ID"], "306")

    def test_invalid_requested_format_fails_with_allowed_values(self):
        self.env["APME_PACK_FORMAT"] = "invalid"
        self.run_failure("oci or npm")

    def test_latest_selection_metadata(self):
        self.run_success()
        self.assertEqual(self.last_env["APME_RUN_ID"], "30")
        self.assertEqual(self.last_env["APME_WORKFLOW_SHA"], "3" * 40)
        self.assertEqual(self.last_env["APME_PLUGIN_SHA"], padded_sha("e3c16bd"))
        self.assertEqual(self.last_env["APME_PLUGIN_SHA"], self.last_env["APME_SOURCE_SHA"])
        self.assertEqual(self.last_env["APME_ARTIFACT_ID"], "301")
        self.assertEqual(self.last_env["APME_PACK_FORMAT"], "oci")
        self.assert_log("repos/ansible/ansible-rhdh-plugins/actions/runs/30/artifacts")
        self.assert_log("repos/ansible/ansible-rhdh-plugins/actions/artifacts/301/zip")

    def test_exact_sha_chooses_newest_matching_run(self):
        self.env["APME_SOURCE_REF"] = "1" * 40
        self.run_success()
        self.assertEqual(self.last_env["APME_RUN_ID"], "20")
        self.assertEqual(self.last_env["APME_WORKFLOW_SHA"], "1" * 40)
        self.assert_log("repos/ansible/ansible-rhdh-plugins/actions/runs/20/artifacts")

    def test_run_id_and_plugin_sha_distinguish_same_commit_dispatches(self):
        self.edit_runs(
            lambda doc: [
                run.update(head_sha="3" * 40)
                for run in doc["workflow_runs"]
                if run["id"] == 20
            ]
        )
        arts = json.loads((self.work / "artifacts.json").read_text(encoding="utf-8"))
        arts["artifacts"][2]["name"] = arts["artifacts"][2]["name"].replace("e3c16bd", "ba12345")
        (self.work / "artifacts-20.json").write_text(json.dumps(arts), encoding="utf-8")
        self.env["APME_SOURCE_REF"] = "run:20"
        self.run_success()
        self.assertEqual(self.last_env["APME_RUN_ID"], "20")
        plugin_sha = padded_sha("ba12345")
        self.assertEqual(self.last_env["APME_PLUGIN_SHA"], plugin_sha)
        (self.work / "by-plugin.json").write_text(
            json.dumps(
                {"artifacts": [dict(arts["artifacts"][2], workflow_run={"id": 20})]}
            ),
            encoding="utf-8",
        )
        self.env["APME_SOURCE_REF"] = "plugin:" + plugin_sha
        self.run_success()
        self.assertEqual(self.last_env["APME_RUN_ID"], "20")
        self.env.pop("APME_ARTIFACT_NAME", None)
        self.env["APME_SOURCE_REF"] = "run:30"
        self.run_success()
        self.assertEqual(self.last_env["APME_RUN_ID"], "30")
        self.assertEqual(self.last_env["APME_PLUGIN_SHA"], padded_sha("e3c16bd"))

    def test_latest_discovers_the_actual_default_branch(self):
        self.env["DEFAULT_BRANCH"] = "release"
        self.run_success()
        self.assertEqual(self.last_env["APME_RUN_ID"], "20")

    def test_supports_configurable_upstream_repository(self):
        self.env["APME_SOURCE_REPO"] = "ansible/apme"
        self.run_success()
        self.assert_log("repos/ansible/apme/actions/artifacts/301/zip")
        self.assertEqual(self.last_env["APME_SOURCE_REPO"], "ansible/apme")

    def test_normalizes_plain_tar_gz_of_six_npm_packages(self):
        self.env["PACK_ENTRY"] = "nested/plugins.tar.gz"
        self.set_zip_entries("nested/plugins.tar.gz\nreadme.txt\n")
        self.make_pack("npm")
        self.run_success()
        self.assertEqual(self.last_env["APME_PACK_FORMAT"], "npm")

    def test_exact_artifact_names_round_trip_safely(self):
        dangerous = "release pack; '$(touch SHOULD_NOT_EXIST)"
        self.env["APME_ARTIFACT_NAME"] = dangerous
        self.edit_artifacts(
            lambda doc: doc["artifacts"][2].__setitem__("name", dangerous)
        )
        self.run_success()
        self.assertEqual(self.last_env["APME_ARTIFACT_NAME"], dangerous)
        for base in (Path.cwd(), ROOT, self.work):
            self.assertFalse((base / "SHOULD_NOT_EXIST").exists(), "metadata executed shell content")

    def test_default_source_repository_and_latest_match_publishing_plan(self):
        self.env.pop("APME_SOURCE_REPO")
        self.env.pop("APME_SOURCE_REF")
        self.run_success()
        self.assertEqual(self.last_env["APME_SOURCE_REPO"], "ansible/ansible-rhdh-plugins")
        self.assertEqual(self.last_env["APME_RUN_ID"], "30")

    def test_resolved_six_plugin_oci_pack_passes_inspection(self):
        self.make_pack("oci")
        self.run_success()
        self.assertEqual(self.last_env["APME_PACK_FORMAT"], "oci")


class TransportTests(ResolverCase):
    def test_raw_gzip_artifact_verifies_transport_digest(self):
        for format in ("oci", "npm"):
            with self.subTest(format=format):
                self.reset_case()
                self.make_pack(format)
                self.env["ZIP_PAYLOAD"] = str(self.work / "pack.tar.gz")
                self.env["UNZIP_FAIL"] = "yes"
                payload_hash = sha256_file(self.work / "pack.tar.gz")
                self.edit_artifacts(
                    lambda doc, h=payload_hash: [
                        artifact.update(digest="sha256:" + h)
                        for artifact in doc["artifacts"]
                        if artifact["id"] in (301, 306)
                    ]
                )
                self.run_success()
                self.assertEqual(self.last_env["APME_PACK_FORMAT"], format)

    def test_raw_gzip_rejects_mismatched_github_digest(self):
        self.env["ZIP_PAYLOAD"] = str(self.work / "pack.tar.gz")
        self.edit_artifacts(
            lambda doc: doc["artifacts"][2].__setitem__("digest", "sha256:" + "0" * 64)
        )
        self.run_failure("digest")

    def test_raw_gzip_transport_still_requires_all_six_plugins(self):
        self.make_pack("oci", count=4)
        self.env["ZIP_PAYLOAD"] = str(self.work / "pack.tar.gz")
        self.run_failure("ansible-plugin-backstage-apme")

    def test_github_zip_digest_mismatch_is_rejected(self):
        self.edit_artifacts(
            lambda doc: doc["artifacts"][2].__setitem__("digest", "sha256:" + "0" * 64)
        )
        self.run_failure("digest")

    def test_github_zip_digest_is_verified_independently(self):
        zip_hash = hashlib.sha256(b"fixture ZIP bytes").hexdigest()
        self.edit_artifacts(
            lambda doc: doc["artifacts"][2].__setitem__("digest", "sha256:" + zip_hash)
        )
        self.run_success()


@unittest.skipUnless(
    shutil.which("zip") and shutil.which("unzip"), "real ZIP transport needs zip and unzip"
)
class RealZipTransportTests(ResolverCase):
    def test_real_zip_transport_extracts_without_changing_bytes(self):
        subprocess.run(
            ["zip", "-q", "-j", str(self.work / "transport.zip"), str(self.work / "pack.tar.gz")],
            check=True,
        )
        self.env["ZIP_PAYLOAD"] = str(self.work / "transport.zip")
        self.env["APME_UNZIP_CMD"] = "unzip"
        self.run_success()


class FailClosedTests(ResolverCase):
    def test_boolean_digest_is_malformed_metadata(self):
        self.edit_artifacts(lambda doc: doc["artifacts"][2].__setitem__("digest", False))
        self.run_failure("digest")

    def test_explicitly_empty_digest_is_rejected(self):
        self.edit_artifacts(lambda doc: doc["artifacts"][2].__setitem__("digest", ""))
        self.run_failure("digest")

    def test_expired_artifacts_are_rejected(self):
        self.edit_artifacts(lambda doc: doc["artifacts"][2].__setitem__("expired", True))
        self.run_failure("candidate")

    def test_explicit_name_cannot_select_expired_artifact(self):
        self.env["APME_ARTIFACT_NAME"] = "apme-expired"
        self.run_failure("apme-expired")

    def test_ambiguous_selection_reports_all_matching_names(self):
        self.edit_artifacts(
            lambda doc: doc["artifacts"].append(
                {
                    "id": 305,
                    "name": "plugins-other-oci",
                    "expired": False,
                    "created_at": "2026-10-21T10:00:00Z",
                    "digest": None,
                }
            )
        )
        self.run_failure("ambiguous")
        self.assertIn("early-access-plugins", self.last_stderr)
        self.assertIn("plugins-other", self.last_stderr)
        self.assertIn("APME_ARTIFACT_NAME", self.last_stderr)

    def test_missing_exact_name_reports_available_candidates(self):
        self.env["APME_ARTIFACT_NAME"] = "not-present"
        self.run_failure("not-present")
        self.assertIn("early-access-plugins", self.last_stderr)

    def test_no_successful_run_fails_closed(self):
        self.edit_runs(lambda doc: doc.__setitem__("workflow_runs", []))
        self.run_failure("run")

    def test_abbreviated_sha_is_rejected(self):
        self.env["APME_SOURCE_REF"] = "3333333"
        self.run_failure("SHA")

    def test_exact_sha_never_falls_back_to_a_different_commit(self):
        self.env["APME_SOURCE_REF"] = "4" * 40
        self.run_failure("run")

    def test_missing_source_sha_cannot_fall_back_to_older_run(self):
        self.edit_runs(
            lambda doc: [
                run.update(head_sha=None)
                for run in doc["workflow_runs"]
                if run["id"] == 30
            ]
        )
        self.run_failure("SHA")

    def test_api_failures_are_fatal(self):
        self.env["API_FAIL"] = "yes"
        self.run_failure("GitHub")

    def test_invalid_zip_or_extraction_failure_is_fatal(self):
        self.env["UNZIP_FAIL"] = "yes"
        self.run_failure("ZIP")

    def test_zip_without_a_pack_is_rejected(self):
        self.set_zip_entries("readme.txt\n")
        self.run_failure("exactly one")

    def test_multiple_plugin_packs_are_rejected(self):
        self.set_zip_entries("one.oci.tar.gz\ntwo.tar.gz\n")
        self.run_failure("exactly one")

    def test_zip_traversal_names_are_rejected(self):
        self.set_zip_entries("../plugins.tar.gz\n")
        self.run_failure("unsafe")

    def test_zip_wildcard_patterns_cannot_select_ambiguous_entries(self):
        self.set_zip_entries("nested/plugins[1].tar.gz\n")
        self.run_failure("unsafe")

    def test_corrupt_plugin_pack_is_rejected(self):
        (self.work / "pack.tar.gz").write_text("broken gzip", encoding="utf-8")
        self.run_failure("archive")

    def test_four_plugin_npm_artifact_identifies_both_missing_plugins(self):
        self.make_pack("npm", count=4)
        self.run_failure("ansible-plugin-backstage-apme")
        self.assertIn("ansible-backstage-plugin-catalog-backend-module-apme", self.last_stderr)

    def test_four_plugin_oci_artifact_fails_closed(self):
        self.make_pack("oci", count=4)
        self.run_failure("ansible-plugin-backstage-apme")

    def test_malformed_checksum_output_is_rejected(self):
        self.env["APME_SHA256_CMD"] = str(self.bin / "bad-hash")
        self.run_failure("digest")

    def test_failed_rerun_removes_stale_success_outputs(self):
        self.run_success()
        self.edit_artifacts(lambda doc: doc.__setitem__("artifacts", []))
        self.run_failure("candidate")

    def test_manifest_cannot_discard_malformed_layer_entries(self):
        (self.work / "pack" / "manifest.json").write_text(
            '[{"Layers":["layer.tar", null]}]\n', encoding="utf-8"
        )
        self.repack()
        self.run_failure("manifest")

    def test_plugin_names_cannot_disguise_invalid_content(self):
        (self.work / "layer" / PLUGINS[0] / "package.json").write_text(
            "not JSON\n", encoding="utf-8"
        )
        self.run_tar(
            "cf", str(self.work / "pack" / "layer.tar"), "-C", str(self.work / "layer"), "."
        )
        self.repack()
        self.run_failure("package.json")

    def test_npm_names_cannot_disguise_a_corrupt_inner_archive(self):
        self.make_pack("npm")
        (self.work / "pack" / (PLUGINS[0] + "-dynamic-1.0.0.tgz")).write_text(
            "not a package\n", encoding="utf-8"
        )
        self.repack()
        self.run_failure("npm archive")

    def test_multiple_versions_of_the_same_npm_plugin_are_rejected(self):
        self.make_pack("npm")
        shutil.copyfile(
            str(self.work / "pack" / (PLUGINS[0] + "-dynamic-1.0.0.tgz")),
            str(self.work / "pack" / (PLUGINS[0] + "-dynamic-2.0.0.tgz")),
        )
        self.repack()
        self.run_failure("ambiguous npm")

    def test_manifests_must_refer_to_existing_layers(self):
        (self.work / "pack" / "manifest.json").write_text(
            '[{"Layers":["missing.tar"]}]\n', encoding="utf-8"
        )
        self.repack()
        self.run_failure("member")

    def test_missing_github_credentials_fail_before_api_access(self):
        self.env.pop("GH_TOKEN")
        self.run_failure("GH_TOKEN")

    def test_invalid_run_timestamp_cannot_select_an_older_run(self):
        self.edit_runs(
            lambda doc: [
                run.update(created_at=None)
                for run in doc["workflow_runs"]
                if run["id"] == 30
            ]
        )
        self.run_failure("run")


class OciLayoutTests(ResolverCase):
    def test_pure_oci_layout_follows_and_verifies_digests(self):
        self.make_oci_layout()
        self.run_success()
        self.assertEqual(self.last_env["APME_PACK_FORMAT"], "oci")

    def test_layout_layer_content_must_match_descriptor_digest(self):
        self.make_oci_layout()
        with open(self.oci_layer_blob, "ab") as handle:
            handle.write(b"corruption\n")
        self.repack()
        self.run_failure("digest")

    def test_layout_descriptors_cannot_discard_invalid_layer_entries(self):
        self.make_oci_layout(bad_layers=True)
        self.run_failure("layers")


if __name__ == "__main__":
    unittest.main(verbosity=2)
