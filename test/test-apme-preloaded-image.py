"""Exercise the deployment roles against local files and container-command doubles."""

import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/apme-eap"
ROLES = ADDON / "playbooks/roles"
DIGEST = "sha256:" + "a" * 64
PUSH_DIGEST = "sha256:" + "b" * 64
PLUGIN_NAMES = (
    "ansible-plugin-scaffolder-backend-module-backstage-rhaap",
    "ansible-backstage-plugin-catalog-backend-module-rhaap",
    "ansible-plugin-backstage-self-service",
    "ansible-backstage-plugin-auth-backend-module-rhaap-provider",
    "ansible-plugin-backstage-apme",
    "ansible-backstage-plugin-catalog-backend-module-apme",
)


class InstalledPluginTests(unittest.TestCase):
    def test_complete_pack_passes_but_missing_or_wrong_identity_fails(self):
        validate = runpy.run_path(str(ROLES / "apme_preloaded_image/files/verify_plugins.py"))["validate"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in PLUGIN_NAMES:
                (root / name).mkdir()
                (root / name / "package.json").write_text(json.dumps({"name": name + "-dynamic"}))
            validate(root)
            (root / PLUGIN_NAMES[-1] / "package.json").unlink()
            with self.assertRaisesRegex(ValueError, "missing or invalid package.json"):
                validate(root)
            (root / PLUGIN_NAMES[-1] / "package.json").write_text('{"name":"wrong-plugin"}')
            with self.assertRaisesRegex(ValueError, "invalid package.json identity"):
                validate(root)


class SavedImageSettingsTests(unittest.TestCase):
    def test_scalar_quoting_is_preserved_and_empty_reference_selects_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            variables = Path(directory) / "vars.yml"
            variables.write_text('apme_preloaded_image_ref: "quay.io/example/portal:latest"\n'
                                 'apme_preloaded_image_auth_file: "/path with spaces/auth.json"\n')
            result = subprocess.run(
                ["bash", "-c", 'source "$1"; apme_saved_yaml_value "$2" apme_preloaded_image_auth_file \'""\'; '
                 'if apme_preloaded_image_selected "$2"; then exit 1; fi', "test", str(ADDON / "lib.sh"), str(variables)],
                env={**os.environ, "APME_PRELOADED_IMAGE_REF": ""}, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), '"/path with spaces/auth.json"')


class QuayAuthFileTests(unittest.TestCase):
    def test_deployment_uses_the_shared_read_only_quay_username_by_default(self):
        self.assertIn(
            'QUAY_USERNAME:-ansible-automation-platform-dev-preview+devtools-read',
            (ADDON / "deploy.sh").read_text(),
        )

    def test_registry_auth_file_contains_only_quay_credentials_and_is_private(self):
        with tempfile.TemporaryDirectory() as directory:
            auth_file = Path(directory) / "auth.json"
            result = subprocess.run(
                ["bash", "-c", 'source "$1"; apme_write_registry_auth_file "$2" "$3" "$4"',
                 "test", str(ADDON / "lib.sh"), str(auth_file), "robot-user", "read-only-token"],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(auth_file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(auth_file.read_text()), {
                "auths": {"quay.io": {"username": "robot-user", "password": "read-only-token",
                                        "auth": "cm9ib3QtdXNlcjpyZWFkLW9ubHktdG9rZW4="}}
            })

    def test_quay_token_prompt_is_hidden(self):
        script = (ADDON / "deploy.sh").read_text()
        self.assertIn(
            '_apme_eap_read_tty "Quay read-only token (hidden): " true',
            script,
        )
        self.assertIn('read -r -s -p "$prompt_text" REPLY', script)

@unittest.skipIf(shutil.which("ansible-playbook") is None, "ansible-playbook is not installed")
class DeploymentImageTests(unittest.TestCase):
    @staticmethod
    def build_input_tag(base="registry.redhat.io/rhdh/rhdh-hub-rhel9:1.10"):
        recipe_sha = hashlib.sha256((ADDON / "Containerfile.ci").read_text().rstrip("\n").encode()).hexdigest()
        extractor_sha = hashlib.sha256((ADDON / "ci/extract-plugin-pack.py").read_text().rstrip("\n").encode()).hexdigest()
        return hashlib.sha256(f"{base}@{DIGEST}:{recipe_sha}:{extractor_sha}".encode()).hexdigest()[:12]

    def run_roles(self, variables, roles, check=False, tasks=None, prepare=None, run_exit=0,
                  inspect_exit=0, base_inspect_exit=0, build_exit=0, installed_plugins=None, pushed_digest=PUSH_DIGEST,
                  inspected_digest=DIGEST):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            if prepare:
                prepare(work)
            variables = dict(variables)
            fixture_pack = work / "plugin-pack.tar.gz"
            fixture_pack.write_bytes(b"transient test artifact")
            if variables.get("apme_oci_tar_resolved") and not Path(variables["apme_oci_tar_resolved"]).exists():
                variables["apme_oci_tar_resolved"] = str(fixture_pack)
            variables.setdefault("apme_image_build_pack_sha256", DIGEST)
            variables.setdefault("apme_image_build_pack_format", "oci")
            plugin_root = work / "installed-plugins"
            if installed_plugins is not None:
                for name, identity in installed_plugins.items():
                    (plugin_root / name).mkdir(parents=True)
                    (plugin_root / name / "package.json").write_text(json.dumps({"name": identity}))
            recorder_source = (
                "#!/usr/bin/env python3\nimport json, sys\nfrom pathlib import Path\n"
                f"with open({str(work / 'commands')!r}, 'a') as f: f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                "command = sys.argv[1]\n"
                "if Path(sys.argv[0]).name == 'skopeo' and command != 'inspect':\n"
                "    sys.exit('host Skopeo cannot read Podman VM storage')\n"
                "if command == 'run':\n"
                f"    if {installed_plugins is not None!r}:\n"
                "        from unittest.mock import patch\n"
                "        real_path = Path\n"
                f"        container_root = real_path({str(plugin_root)!r})\n"
                "        with patch('pathlib.Path', side_effect=lambda value: container_root\n"
                "                   if value == '/opt/app-root/src/dynamic-plugins/dist' else real_path(value)):\n"
                "            exec(sys.argv[-1], {'__name__': '__main__'})\n"
                f"    sys.exit({run_exit})\n"
                "if command == 'inspect':\n"
                "    is_base = ('rhdh-hub-rhel9:1.10' in sys.argv[-1]\n"
                "               or 'rhdh-community/rhdh:1.10' in sys.argv[-1])\n"
                f"    if is_base and {base_inspect_exit}: sys.exit({base_inspect_exit})\n"
                f"    if not is_base and {inspect_exit}: sys.exit({inspect_exit})\n"
                f"if command == 'build' and {build_exit}: sys.exit({build_exit})\n"
                "if command == 'push' and '--digestfile' in sys.argv:\n"
                f"    Path(sys.argv[sys.argv.index('--digestfile') + 1]).write_text({pushed_digest!r})\n"
                f"print(json.dumps({{'Digest': {inspected_digest!r}}}) if 'inspect' in sys.argv else 'validated six plugins')\n"
            )
            for name in ("podman", "skopeo"):
                recorder = work / name
                recorder.write_text(recorder_source)
                recorder.chmod(0o755)
            defaults = {
                "collection_root": str(ADDON),
                "apme_portal_helm_values_path": str(work / "values.yml"),
                "apme_portal_overlay_values_path": str(work / "values.yml"),
                "ansible_python_interpreter": "{{ ansible_playbook_python }}",
                "ansible_architecture": "x86_64",
                "openshift_project_name": "apme",
                "openshift_cluster_domain": "apps.example.test",
                "openshift_api_url": "https://api.example.test:6443",
                "aap_host": "https://aap.example.test",
                "configure_github_secrets": False,
                "apme_preloaded_image_skopeo_binary": str(work / "skopeo"),
                "apme_preloaded_image_podman_binary": str(work / "podman"),
                "apme_image_build_skopeo_binary": str(work / "skopeo"),
                "apme_image_build_podman_binary": str(work / "podman"),
                **variables,
            }
            play = {"name": "Test image deployment", "hosts": "localhost", "gather_facts": False,
                    "vars": defaults, "roles": roles}
            if tasks:
                play["tasks"] = tasks
            playbook = work / "play.yml"
            playbook.write_text(yaml.safe_dump([play]))
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook)]
                + (["--check"] if check else []),
                env={**os.environ, "ANSIBLE_ROLES_PATH": str(ROLES),
                     "ANSIBLE_COLLECTIONS_PATH": str(work / "collections") + os.pathsep
                     + os.environ.get("ANSIBLE_COLLECTIONS_PATH", str(Path.home() / ".ansible/collections")),
                     "ANSIBLE_LOCAL_TEMP": str(work / "local"),
                     "ANSIBLE_REMOTE_TEMP": str(work / "remote"), "ANSIBLE_NOCOLOR": "1"},
                text=True, capture_output=True,
            )
            output = result.stdout + result.stderr
            values = yaml.safe_load((work / "values.yml").read_text()) \
                if result.returncode == 0 and (work / "values.yml").exists() else None
            commands = [json.loads(line) for line in (work / "commands").read_text().splitlines()] \
                if (work / "commands").exists() else []
            return result.returncode, output, values, commands

    def test_tag_image_renders_all_six_local_plugins_and_never_builds(self):
        rc, output, values, commands = self.run_roles(
            {"apme_preloaded_image_ref": "quay.io/ansible-automation-platform-dev-preview/automation-portal:release-1"},
            ["apme_preloaded_image", "apme_helm_values"],
        )
        self.assertEqual(rc, 0, output)
        image = values["redhat-developer-hub"]["upstream"]["backstage"]["image"]
        self.assertEqual(image["registry"], "quay.io")
        self.assertEqual(image["repository"], "ansible-automation-platform-dev-preview/automation-portal")
        self.assertEqual(image["digest"], DIGEST)
        plugins = values["redhat-developer-hub"]["global"]["dynamic"]["plugins"]
        self.assertEqual(sum(p["package"].startswith("./dynamic-plugins/dist/ansible-") for p in plugins), 6)
        self.assertFalse(any(p["package"].startswith("oci://") for p in plugins))
        self.assertTrue(any(c[0] == "run" and "quay.io/ansible-automation-platform-dev-preview/automation-portal@" + DIGEST in c for c in commands))
        self.assertFalse(any(c[0] == "build" for c in commands))

    def test_digest_preserved_without_remote_inspection_in_check_mode(self):
        ref = "registry.example.test:5000/team/apme@" + DIGEST
        rc, output, _, commands = self.run_roles(
            {"apme_preloaded_image_ref": ref}, ["apme_preloaded_image"], check=True,
            tasks=[{"name": "Check parsed digest", "ansible.builtin.assert": {"that": [
                "apme_preloaded_registry == 'registry.example.test:5000'",
                "apme_preloaded_repository == 'team/apme'",
                "apme_preloaded_digest == '" + DIGEST + "'",
                "apme_preloaded_tag == 'latest'",
                "not apme_preloaded_image_validated",
            ]}}],
        )
        self.assertEqual(rc, 0, output)
        self.assertEqual(commands, [])

    def test_unqualified_or_malformed_image_fails_before_container_commands(self):
        for ref in ("apme:latest", "team/apme:latest", "team-name/apme:latest", "quay.io/team/apme",
                    "quay.io/team/apme@sha256:abc", "https://quay.io/team/apme:latest",
                    "registry:5000:6000/team/apme:v1", "quay.io/team/apme--:v1"):
            with self.subTest(ref=ref):
                rc, output, _, commands = self.run_roles({"apme_preloaded_image_ref": ref}, ["apme_preloaded_image"])
                self.assertNotEqual(rc, 0, output)
                self.assertIn(ref, output)
                self.assertEqual(commands, [])

    def test_qualified_port_and_repeated_hyphens_preserve_tag_or_digest(self):
        for ref, registry, repository, tag, digest in (
            ("registry:5000/team/apme:v1", "registry:5000", "team/apme", "v1", ""),
            ("registry:5000/team/apme--eap@" + DIGEST, "registry:5000", "team/apme--eap", "", DIGEST),
            ("quay.io/team--name/apme---eap:v1", "quay.io", "team--name/apme---eap", "v1", ""),
        ):
            with self.subTest(ref=ref):
                rc, output, _, commands = self.run_roles(
                    {"apme_preloaded_image_ref": ref}, ["apme_preloaded_image"], check=True,
                    tasks=[{"name": "Check parsed image", "ansible.builtin.assert": {"that": [
                        "apme_preloaded_registry == '" + registry + "'",
                        "apme_preloaded_repository == '" + repository + "'",
                        "apme_preloaded_tag == '" + (tag or "latest") + "'",
                        "apme_preloaded_digest == '" + digest + "'",
                        "not apme_preloaded_image_validated",
                    ]}}],
                )
                self.assertEqual(rc, 0, output)
                self.assertEqual(commands, [])

    def test_fallback_requires_resolved_pack_even_in_check_mode(self):
        rc, output, _, commands = self.run_roles(
            {"plugin_sha": "8593383", "oci_registry": "registry.example.test/apme"},
            ["apme_image_build"], check=True,
        )
        self.assertNotEqual(rc, 0, output)
        self.assertIn("apme_oci_tar_resolved", output)
        self.assertEqual(commands, [])

    def test_prebuilt_mode_has_no_plugin_archive_resolution_step(self):
        playbook = (ADDON / "playbooks/deploy_apme_portal.yml").read_text()
        self.assertNotIn("resolve_plugin_pack.yml", playbook)
        self.assertNotIn("apme_oci_push", playbook)

    def test_failed_plugin_check_stops_before_helm_rendering(self):
        rc, output, values, _ = self.run_roles(
            {"apme_preloaded_image_ref": "quay.io/ansible-automation-platform-dev-preview/automation-portal:v1"},
            ["apme_preloaded_image", "apme_helm_values"], run_exit=1,
        )
        self.assertNotEqual(rc, 0, output)
        self.assertIsNone(values)
        self.assertNotIn("Copy portal Helm values template", output)

    def test_main_playbook_prebuilt_mode_skips_local_push_and_build(self):
        play = yaml.safe_load((ADDON / "playbooks/deploy_apme_portal.yml").read_text())[0]
        roles = [role for role in play["roles"] if role["role"] in (
            "apme_preloaded_image", "apme_image_build"
        )]
        rc, output, _, commands = self.run_roles(
            {"apme_preloaded_image_ref": "quay.io/ansible-automation-platform-dev-preview/automation-portal:v1"}, roles, check=True,
        )
        self.assertEqual(rc, 0, output)
        self.assertEqual(commands, [])

    def test_local_build_uses_verified_normalized_pack_and_retains_registry_namespace(self):
        rc, output, values, commands = self.run_roles(
            {"plugin_sha": "8593383", "oci_registry": "registry.example.test/apme",
             "oci_registry_internal": "registry.svc:5000/apme", "apme_image_build_force": True,
             "apme_oci_tar_resolved": str(ADDON / "plugin_packs/apme-prototype-plugins-8593383-20260718025043.oci.tar.gz")},
            ["apme_image_build", "apme_helm_values"],
        )
        self.assertEqual(rc, 0, output)
        image = values["redhat-developer-hub"]["upstream"]["backstage"]["image"]
        self.assertEqual(image["registry"], "registry.example.test")
        self.assertEqual(image["repository"], "apme/rhdh-apme-preloaded")
        self.assertEqual(image["digest"], PUSH_DIGEST)
        self.assertEqual(image["tag"], "8593383-" + DIGEST[7:19] + "-" + self.build_input_tag())
        build = next(c for c in commands if c[0] == "build")
        self.assertIn("--build-arg=PLUGIN_PACK_FORMAT=oci", build)
        self.assertIn("--build-arg=PLUGIN_PACK_SHA256=" + DIGEST, build)
        push = next(c for c in commands if c[0] == "push")
        self.assertIn("--digestfile", push)
        expected_tag = "8593383-" + DIGEST[7:19] + "-" + self.build_input_tag()
        self.assertEqual(push[-2:], ["localhost/rhdh-apme-preloaded:" + expected_tag,
                                    "docker://registry.example.test/apme/rhdh-apme-preloaded:" + expected_tag])
        self.assertFalse(any(c[0] == "run" for c in commands))

    def local_image_variables(self):
        return {
            "plugin_sha": "8593383", "oci_registry": "registry.example.test/apme",
            "oci_registry_internal": "registry.svc:5000/apme",
            "apme_oci_tar_resolved": str(ADDON / "plugin_packs/apme-prototype-plugins-8593383-20260718025043.oci.tar.gz"),
        }

    def test_cached_image_is_reused_only_after_all_six_plugins_validate(self):
        rc, output, values, commands = self.run_roles(
            self.local_image_variables(), ["apme_image_build", "apme_helm_values"],
            installed_plugins={name: name + "-dynamic" for name in PLUGIN_NAMES},
        )
        self.assertEqual(rc, 0, output)
        self.assertIsNotNone(values)
        image = values["redhat-developer-hub"]["upstream"]["backstage"]["image"]
        self.assertEqual(image["registry"], "registry.example.test")
        self.assertEqual(image["repository"], "apme/rhdh-apme-preloaded")
        self.assertEqual(image["digest"], DIGEST)
        self.assertEqual(image["tag"], "8593383-" + DIGEST[7:19] + "-" + self.build_input_tag())
        self.assertEqual([c[0] for c in commands], ["inspect", "inspect", "run"])
        validation = commands[2]
        self.assertIn("registry.example.test/apme/rhdh-apme-preloaded@" + DIGEST, validation)
        self.assertIn("--pull=always", validation)
        self.assertIn("--tls-verify=false", validation)
        self.assertIn("--network=none", validation)
        self.assertIn("--read-only", validation)
        self.assertIn("--entrypoint=python3", validation)

    def test_base_image_change_selects_a_new_cache_tag(self):
        installed = {name: name + "-dynamic" for name in PLUGIN_NAMES}
        tags = []
        for base in ("registry.redhat.io/rhdh/rhdh-hub-rhel9:1.10",
                     "registry.redhat.io/rhdh/rhdh-hub-rhel9:1.11"):
            rc, output, values, _ = self.run_roles(
                {**self.local_image_variables(), "apme_image_build_base_x86": base},
                ["apme_image_build", "apme_helm_values"], installed_plugins=installed,
            )
            self.assertEqual(rc, 0, output)
            tags.append(values["redhat-developer-hub"]["upstream"]["backstage"]["image"]["tag"])
        self.assertNotEqual(tags[0], tags[1])

    def test_incomplete_or_wrong_identity_cached_image_is_rebuilt_before_rendering(self):
        incomplete = {name: name + "-dynamic" for name in PLUGIN_NAMES[:-1]}
        wrong_identity = {name: name + "-dynamic" for name in PLUGIN_NAMES}
        wrong_identity[PLUGIN_NAMES[-1]] = "wrong-plugin"
        for installed in (incomplete, wrong_identity):
            with self.subTest(installed=installed):
                rc, output, values, commands = self.run_roles(
                    self.local_image_variables(), ["apme_image_build", "apme_helm_values"],
                    installed_plugins=installed,
                )
                self.assertEqual(rc, 0, output)
                self.assertIsNotNone(values)
                self.assertEqual(values["redhat-developer-hub"]["upstream"]["backstage"]["image"]["digest"], PUSH_DIGEST)
                self.assertEqual([c[0] for c in commands], ["inspect", "inspect", "run", "build", "push", "rmi"])

    def test_malformed_cached_or_pushed_digest_blocks_rendering(self):
        for variables, kwargs in (
            (self.local_image_variables(), {"inspected_digest": "bad"}),
            ({**self.local_image_variables(), "apme_image_build_force": True}, {"pushed_digest": "bad"}),
            ({**self.local_image_variables(), "apme_image_build_force": True}, {"pushed_digest": ""}),
        ):
            with self.subTest(kwargs=kwargs):
                rc, output, values, _ = self.run_roles(
                    variables, ["apme_image_build", "apme_helm_values"], **kwargs,
                )
                self.assertNotEqual(rc, 0, output)
                self.assertIsNone(values)

    def test_failed_rebuild_of_invalid_cache_stops_before_helm_rendering(self):
        rc, output, values, commands = self.run_roles(
            self.local_image_variables(), ["apme_image_build", "apme_helm_values"],
            installed_plugins={}, build_exit=1,
        )
        self.assertNotEqual(rc, 0, output)
        self.assertIsNone(values)
        self.assertEqual([c[0] for c in commands], ["inspect", "inspect", "run", "build"])
        self.assertNotIn("Copy portal Helm values template", output)

    def test_missing_cached_image_builds_without_running_cache_validation(self):
        rc, output, _, commands = self.run_roles(
            self.local_image_variables(), ["apme_image_build"], inspect_exit=1,
        )
        self.assertEqual(rc, 0, output)
        self.assertEqual([c[0] for c in commands], ["inspect", "inspect", "build", "push", "rmi"])

    def test_local_build_check_mode_never_inspects_validates_builds_or_pushes(self):
        for force in (False, True):
            with self.subTest(force=force):
                rc, output, _, commands = self.run_roles(
                    {**self.local_image_variables(), "apme_image_build_force": force},
                    ["apme_image_build"], check=True,
                )
                self.assertEqual(rc, 0, output)
                self.assertEqual(commands, [])

    def test_named_pull_secret_requires_explicit_credentials(self):
        rc, output, _, _ = self.run_roles(
            {"apme_preloaded_image_ref": "quay.io/ansible-automation-platform-dev-preview/automation-portal:v1",
             "apme_preloaded_image_pull_secret": "quay-pull", "apme_preloaded_image_auth_file": ""},
            ["apme_preloaded_image"], check=True,
        )
        self.assertNotEqual(rc, 0, output)
        self.assertIn("Set apme_preloaded_image_auth_file", output)

    def test_private_image_creates_scoped_pull_secret_and_renders_its_name(self):
        def prepare(work):
            (work / "auth.json").write_text(json.dumps({"auths": {
                "quay.io": {"auth": "fixture-auth"}, "other.example": {"auth": "unused-fixture"}
            }}))
            module = work / "collections/ansible_collections/kubernetes/core/plugins/modules/k8s.py"
            module.parent.mkdir(parents=True)
            module.write_text(
                "from ansible.module_utils.basic import AnsibleModule\nimport json, base64\n"
                "def main():\n"
                "    m = AnsibleModule(argument_spec={k: {'type': 'raw'} for k in "
                "['state', 'api_key', 'kubeconfig', 'host', 'validate_certs', 'definition']}, supports_check_mode=True)\n"
                "    d = m.params['definition']\n"
                "    auth = json.loads(base64.b64decode(d['data']['.dockerconfigjson']))\n"
                "    if d['type'] != 'kubernetes.io/dockerconfigjson' or d['metadata'] != "
                "{'name': 'quay-pull', 'namespace': 'apme'} or auth != "
                "{'auths': {'quay.io': {'auth': 'fixture-auth'}}}:\n"
                "        m.fail_json(msg='incorrect pull secret payload')\n"
                f"    with open({str(work / 'commands')!r}, 'a') as f: f.write('[\"secret-created\"]\\n')\n"
                "    m.exit_json(changed=False)\n"
                "if __name__ == '__main__': main()\n"
            )
            # The renderer parses (but must skip) MicroShift-only info tasks.
            module.with_name("k8s_info.py").write_text(
                "from ansible.module_utils.basic import AnsibleModule\n"
                "AnsibleModule(argument_spec={}).fail_json(msg='unexpected cluster lookup')\n"
            )

        rc, output, values, commands = self.run_roles(
            {"apme_preloaded_image_ref": "quay.io/ansible-automation-platform-dev-preview/automation-portal:v1",
             "apme_preloaded_image_pull_secret": "quay-pull",
             "apme_preloaded_image_auth_file": "{{ apme_portal_helm_values_path | dirname }}/auth.json"},
            ["apme_preloaded_image", "apme_helm_values"], prepare=prepare,
        )
        self.assertEqual(rc, 0, output)
        self.assertEqual(values["redhat-developer-hub"]["upstream"]["backstage"]["image"]["pullSecrets"], ["quay-pull"])
        self.assertIn(["secret-created"], commands)


if __name__ == "__main__":
    unittest.main()
