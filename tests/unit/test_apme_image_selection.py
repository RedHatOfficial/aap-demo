"""Exercise the install wrapper before any cluster or registry operation."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


@pytest.mark.parametrize("mode", ["fallback", "auth_file"])
def test_fresh_install_image_selection(tmp_path, mode):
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
    env["APME_PYTHON_BIN"] = Path(sys.executable).as_posix()
    # Resolve PATH first so Windows starts the configured Git Bash executable.
    bash = shutil.which("bash")
    assert bash is not None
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
