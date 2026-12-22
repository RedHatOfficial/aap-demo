"""EDA Playground runs natively in Python (ADR-060): no bash bridge."""

from __future__ import annotations

import pytest

from aap_demo.addons import get, names
from aap_demo.addons.eda_playground import (
    Gateway,
    OAuthState,
    render_anchored_namespace,
    render_deployment,
    render_namespace_manifest,
    render_route,
    resolve_image,
    resolve_ownership_delete,
    resolve_ownership_enable,
    valid_domain,
    validate_namespace,
)
from aap_demo.addons.shell import ShellAddon
from aap_demo.core.errors import AddonError


class _Env:
    def __init__(self, env):
        self.env = env


def test_eda_playground_is_native() -> None:
    addon = get("eda-playground")

    assert addon.name == "eda-playground"
    assert addon.kind == "native"
    assert addon.public is True
    assert not isinstance(addon, ShellAddon)
    assert "eda-playground" in names()


@pytest.mark.parametrize("namespace", ["eda-playground", "eda-lab", "a1b-2c3"])
def test_validate_namespace_accepts_safe_names(namespace: str) -> None:
    assert validate_namespace(namespace, "aap-operator") == namespace


@pytest.mark.parametrize(
    "namespace",
    [
        "Eda",
        "kube-system",
        "openshift-x",
        "aap-operator",
        "default",
        "a" * 64,
        "eda_playground",
        "-eda",
        "eda-",
    ],
)
def test_validate_namespace_rejects_unsafe(namespace: str) -> None:
    with pytest.raises(AddonError):
        validate_namespace(namespace, "aap-operator")


def test_validate_namespace_rejects_aap_namespace() -> None:
    with pytest.raises(AddonError):
        validate_namespace("eda-playground", "eda-playground")


def test_valid_domain() -> None:
    assert valid_domain("apps.example.com")
    assert valid_domain("a" * 63 + ".com")
    assert not valid_domain("Apps.example.com")
    assert not valid_domain("-example.com")
    assert not valid_domain("example.com.")
    assert not valid_domain("a" * 64 + ".com")


def test_resolve_image_requires_digest_or_opt_in() -> None:
    image = "ghcr.io/x@sha256:" + "a" * 64
    assert resolve_image(_Env({}), image) == image
    with pytest.raises(AddonError):
        resolve_image(_Env({}), "ghcr.io/x@sha256:abc")
    with pytest.raises(AddonError):
        resolve_image(_Env({"EDA_PLAYGROUND_IMAGE": "ghcr.io/y:tag"}), "")
    assert (
        resolve_image(
            _Env(
                {
                    "EDA_PLAYGROUND_IMAGE": "ghcr.io/y:tag",
                    "EDA_PLAYGROUND_ALLOW_UNPINNED_IMAGE": "true",
                }
            ),
            "",
        )
        == "ghcr.io/y:tag"
    )
    with pytest.raises(AddonError):
        resolve_image(_Env({"EDA_PLAYGROUND_IMAGE": "ghcr.io/bad|image@sha256:x"}), "")


def test_enable_ownership_resolution() -> None:
    apps = [{"id": 7, "name": "EDA Playground"}]

    assert resolve_ownership_enable("7", apps, "EDA Playground") == ("7", None)
    assert resolve_ownership_enable("8", apps, "EDA Playground")[1]
    assert "not owned" in resolve_ownership_enable("", apps, "EDA Playground")[1]
    assert resolve_ownership_enable("", [], "EDA Playground") == ("", None)

    dupes = [{"id": 7, "name": "EDA Playground"}, {"id": 8, "name": "EDA Playground"}]
    mismatch = resolve_ownership_enable("8", apps, "EDA Playground")[1]
    duplicates = resolve_ownership_enable("", dupes, "EDA Playground")[1]
    assert mismatch is not None and "restore matching state" in mismatch
    assert duplicates is not None and "restore matching saved credentials" in duplicates


def test_update_redirect_patches_the_live_callback() -> None:
    gateway = Gateway("https://aap.example.com/api/gateway/v1", "password", insecure=True)
    seen: dict = {}

    def fake_json(method, path, payload=None, timeout=30):
        del timeout
        seen["method"] = method
        seen["path"] = path
        seen["payload"] = payload
        return {}

    gateway._json = fake_json  # type: ignore[method-assign]
    gateway.update_redirect("7", "https://eda.example.com/auth/callback")

    assert seen == {
        "method": "PATCH",
        "path": "/applications/7/",
        "payload": {"redirect_uris": "https://eda.example.com/auth/callback"},
    }


def test_delete_ownership_resolution() -> None:
    apps = [{"id": "7", "name": "EDA Playground"}]

    assert resolve_ownership_delete("7", apps, "EDA Playground") == ("7", None, None)

    app_id, message, error = resolve_ownership_delete("8", apps, "EDA Playground")
    assert app_id == "" and "mismatch" in (message or "") and error is None

    app_id, message, _ = resolve_ownership_delete("", apps, "EDA Playground")
    assert app_id == "" and "No saved" in (message or "")

    dupes = [{"id": "7", "name": "EDA Playground"}, {"id": "8", "name": "EDA Playground"}]
    assert resolve_ownership_delete("", dupes, "EDA Playground")[2]


def test_oauth_state_roundtrip(tmp_path) -> None:
    state = OAuthState(tmp_path / "eda")

    assert state.load_ownership() == ""

    state.save({"oauth_app_id": "42", "client_id": "cid", "client_secret": "sec"}, "42")
    assert state.load_ownership() == "42"
    assert state.read_credentials()["client_id"] == "cid"

    state.remove_state()
    assert not state.credentials.exists()
    assert state.load_ownership() == ""


def test_oauth_state_conflict_is_refused(tmp_path) -> None:
    state = OAuthState(tmp_path / "eda")
    state.save({"oauth_app_id": "42", "client_id": "c", "client_secret": "s"}, "42")
    state.tombstone.write_text("43\n")

    with pytest.raises(AddonError):
        state.load_ownership()


def test_render_namespace_manifest() -> None:
    text = "metadata:\n  name: eda-playground\nspec:\n  namespace: eda-playground\n"

    out = render_namespace_manifest(text, "custom-ns")

    assert "  name: custom-ns" in out
    assert "  namespace: custom-ns" in out


def test_render_anchored_namespace_leaves_comments() -> None:
    text = "metadata:\n  namespace: eda-playground\n# namespace: eda-playground comment\n"

    out = render_anchored_namespace(text, "ns2")
    lines = out.splitlines()

    assert lines[1] == "  namespace: ns2"
    assert "eda-playground" in lines[2]


def test_render_deployment_and_route() -> None:
    dep = render_deployment(
        "image: __EDA_PLAYGROUND_IMAGE__\n  namespace: eda-playground\n",
        "ns3",
        "img@sha256:x",
        "https://aap.example.com",
        "https://r/auth/callback",
    )
    assert "img@sha256:x" in dep and "namespace: ns3" in dep

    route = render_route(
        "host: __EDA_PLAYGROUND_ROUTE_HOST__\n  namespace: eda-playground\n",
        "ns3",
        "eda.example.com",
    )
    assert "eda.example.com" in route and "namespace: ns3" in route


@pytest.mark.parametrize("owned", [False, True])
def test_failed_cleanup_retains_ownership(tmp_path, monkeypatch, owned):
    from types import SimpleNamespace

    from aap_demo.addons import eda_playground as eda

    state = OAuthState(tmp_path / "eda")
    state.save({"oauth_app_id": "7", "client_id": "c", "client_secret": "s"}, "7")
    calls = []

    def run(argv):
        calls.append(argv)
        value = ""
        if "namespace" in argv:
            value = (
                "namespace/eda-playground"
                if "name" in argv
                else (eda.MANAGED_BY if owned else "other")
            )
        return SimpleNamespace(ok=True, stdout=value, stderr="")

    ctx = SimpleNamespace(
        env={"EDA_PLAYGROUND_STATE_DIR": str(state.dir)}, runner=SimpleNamespace(run=run)
    )
    monkeypatch.setattr(eda.shutil, "which", lambda _: "/bin/kubectl")
    with pytest.raises(AddonError, match="credentials unavailable" if owned else "not owned"):
        eda.EdaPlaygroundAddon().disable(ctx, None)
    assert state.load_ownership() == "7"
    assert state.read_credentials()["client_id"] == "c"
    assert not any("delete" in call for call in calls)
    if not owned:
        assert not any("route" in call for call in calls)
