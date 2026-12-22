"""Run migration through CLI startup with isolated homes and credentials."""

import pytest

from aap_demo.cli import main
from aap_demo.core.errors import AapDemoError, UsageError
from aap_demo.core.paths import resolve_paths
from aap_demo.core.secrets import InMemorySecretStore


@pytest.fixture
def home(tmp_path, monkeypatch):
    env = {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    store = InMemorySecretStore()
    monkeypatch.setattr(main, "SecretStore", lambda **kwargs: store)
    return env, resolve_paths(env), store


@pytest.mark.parametrize("force", [[], ["--force"]])
def test_first_run_preview_does_not_migrate(home, force, capsys):
    env, paths, store = home
    paths.legacy_dir.mkdir()
    paths.legacy_config_file.write_text("NAMESPACE=from-legacy")
    token = paths.legacy_dir / "galaxy-token"
    token.write_text("example")
    login = paths.legacy_dir / "kubeconfig.microshift"
    login.write_text("saved")
    assert main.run(["config", "--output", "basic", "migrate", "--dry-run", *force], env=env) == 0
    assert "[dry-run]" in capsys.readouterr().out
    assert not paths.config_dir.exists()
    assert not paths.state_dir.exists()
    assert not paths.migrated_marker.exists()
    assert token.read_text() == "example" and login.read_text() == "saved"
    assert store.get("galaxy-token") is None


def test_force_needs_a_source_even_on_first_run(home):
    env, paths, _ = home
    with pytest.raises(UsageError, match="defaults"):
        main.run(["config", "migrate", "--force"], env=env)
    assert not paths.config_file.exists()


def test_force_replaces_yaml_only_after_import(home, monkeypatch):
    env, paths, store = home
    paths.config_dir.mkdir(parents=True)
    paths.config_file.write_text("core: {namespace: existing}")
    paths.legacy_dir.mkdir()
    paths.legacy_config_file.write_text("NAMESPACE=from-legacy")
    token = paths.legacy_dir / "galaxy-token"
    token.write_text("example")

    def refuse(*args):
        raise RuntimeError("unavailable")

    argv = ["config", "migrate", "--force"]
    with monkeypatch.context() as patch:
        patch.setattr(store, "set", refuse)
        with pytest.raises(AapDemoError, match="Could not import"):
            main.run(argv, env=env)
    assert paths.config_file.read_text() == "core: {namespace: existing}"
    assert token.is_file()
    assert main.run(argv, env=env) == 0
    assert "from-legacy" in paths.config_file.read_text()
    assert store.get("galaxy-token") == "example"
