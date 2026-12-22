"""Windows bootstrap smoke tests without changing PATH, pipx, or profiles."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from aap_demo.setup import SetupManager

pytestmark = pytest.mark.skipif(
    os.name != "nt" or sys.version_info < (3, 11), reason="Windows bootstrap needs Python 3.11+"
)


@pytest.mark.parametrize("shell", ["powershell.exe", "pwsh.exe"])
def test_installer_delegates_and_shim_runs_cli(shell, tmp_path, monkeypatch):
    root = tmp_path / "test checkout"
    install = root / "powershell" / "install.ps1"
    install.parent.mkdir(parents=True)
    shutil.copyfile(Path(__file__).resolve().parents[2] / "powershell" / "install.ps1", install)
    setup = root / "src" / "aap_demo" / "setup.py"
    setup.parent.mkdir(parents=True)
    # Stop after delegation so the installer never touches real shell profiles.
    setup.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "Path('args.json').write_text(json.dumps(sys.argv[1:]))\nsys.exit(42)\n"
    )
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-File", str(install), "-Quiet"],
        cwd=tmp_path,
        timeout=30,
        check=False,
    )
    assert result.returncode == 42
    args = json.loads((tmp_path / "args.json").read_text())
    assert args == ["install", "--repo-root", str(root), "--quiet"]

    monkeypatch.setenv("PIPX_BIN_DIR", str(tmp_path / "bin with spaces"))
    monkeypatch.setenv("AAP_DEMO_DIR", str(tmp_path / "state"))
    manager = SetupManager(repo_root=root, home=tmp_path)
    monkeypatch.setattr(manager, "_pipx_venv_python", lambda: Path(sys.executable))
    manager._write_python_shim()
    monkeypatch.setenv("TEST_SHIM", str(manager.bin_dir / "aap-demo.cmd"))
    result = subprocess.run(
        [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "& $env:TEST_SHIM --help; exit $LASTEXITCODE",
        ],
        check=True,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert "aap-demo" in result.stdout
