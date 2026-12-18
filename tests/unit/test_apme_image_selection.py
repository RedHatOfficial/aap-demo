"""Exercise the install wrapper before any cluster or registry operation."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


@pytest.mark.parametrize("mode", ["fallback", "auth_file"])
def test_fresh_install_image_selection(tmp_path, mode, bash):
    addon = Path(__file__).resolve().parents[2] / "addons/apme-eap"
    script = """
set -eu
source "$1/deploy.sh"
VARS_FILE="$PWD/vars.yml"
QUIET=true
podman() { return 1; }
kubectl() { return 1; }
oc() { return 1; }
case "$2" in
  fallback) export APME_PRELOADED_IMAGE_REF="" ;;
  auth_file)
    printf '{}' > auth.json
    export APME_PRELOADED_IMAGE_AUTH_FILE=auth.json
    ;;
esac
prompt_apme_quay_token
OPENSHIFT_API_URL=https://api.invalid CLUSTER_DOMAIN=apps.invalid AAP_HOST=aap.invalid \
  AAP_HOST_URL=https://aap.invalid AAP_PASSWORD="" ARCH=amd64 generate_vars_file
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APME_", "GITHUB_", "QUAY_"))}
    env["HOME"] = tmp_path.as_posix()
    # Git Bash falls back to the real user profile (USERPROFILE, or
    # HOMEDRIVE/HOMEPATH) when HOME is not the form it expects, and
    # deploy.sh derives every config path from ~ — pin all of them to the
    # temp directory so nothing touches the real profile (#509).
    env["USERPROFILE"] = tmp_path.as_posix()
    env["HOMEDRIVE"] = tmp_path.drive
    env["HOMEPATH"] = str(tmp_path)[len(tmp_path.drive) :]
    env["APME_PYTHON_BIN"] = Path(sys.executable).as_posix()
    subprocess.run(
        [bash, "-c", script, "test", addon.as_posix(), mode],
        cwd=tmp_path,
        env=env,
        check=True,
    )
    values = yaml.safe_load((tmp_path / "vars.yml").read_text(encoding="utf-8"))
    if mode == "fallback":
        assert values["apme_preloaded_image_ref"] == ""
        assert values["apme_preloaded_image_pull_secret"] == ""
    else:
        assert values["apme_preloaded_image_auth_file"] == "auth.json"
        resource_name = "automation-portal-pull-secret"
        assert values["apme_preloaded_image_pull_secret"] == resource_name
