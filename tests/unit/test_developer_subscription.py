"""Issue #349 through the deploy and config entry points, with isolated credentials."""

from __future__ import annotations

import io
import json
import urllib.error
import warnings

import pytest

from aap_demo.cli import lifecycle, main, ops
from aap_demo.cluster import aap, deploy, subscription
from aap_demo.cluster import developer_subscription as dev
from aap_demo.cluster.deploy import DeployResult
from aap_demo.core.errors import AapDemoError, UsageError
from aap_demo.core.secrets import SecretStore

LOGIN = {
    "subscriptions_username": "test-user",
    "subscriptions_password": "test-input",  # pragma: allowlist secret
}
DEVELOPER = {
    "valid_key": True,
    "license_type": "enterprise",
    "product_name": "Red Hat Ansible Automation Platform",
    "subscription_name": dev.INDIVIDUAL,
    "subscription_id": "001",
}
PAID = dict(DEVELOPER, subscription_name="Red Hat Developer Subscription for Teams")


class Gateway:
    def __init__(self):
        self.info = {}
        self.options = [PAID, DEVELOPER]
        self.attached = DEVELOPER
        self.requests = []

    def __call__(self, request, *, context, timeout):
        assert context == "verified" and timeout > 0
        path = request.full_url.removeprefix("https://gateway.test" + subscription.CONFIG_PATH)
        data = json.loads(request.data) if request.data else None
        self.requests.append((path, data))
        reply = {
            "": {"license_info": self.info},
            "subscriptions/": self.options,
            "attach/": self.attached,
        }[path]
        if isinstance(reply, Exception):
            raise reply
        response = io.BytesIO(json.dumps(reply).encode())
        response.status = 200
        return response


@pytest.fixture
def gateway(app_ctx, monkeypatch):
    ca = app_ctx.paths.ingress_ca
    ca.parent.mkdir(parents=True, exist_ok=True)
    ca.write_text("fixture")

    def verify(*, cafile):
        assert cafile == str(ca)
        return "verified"

    monkeypatch.setattr(subscription.ssl, "create_default_context", verify)
    return Gateway()


def run(ctx, gateway, read=lambda _: pytest.fail("unexpected prompt")):
    subscription.ensure(
        ctx,
        route="gateway.test",
        password="fixture",  # pragma: allowlist secret
        auto_attach_subscription=True,
        opener=gateway,
        read=read,
    )


def interactive(monkeypatch):
    monkeypatch.setattr(dev.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(dev.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(dev.getpass, "getpass", lambda _: LOGIN["subscriptions_password"])


def test_first_run_reuse_and_clear(app_ctx, gateway, monkeypatch):
    interactive(monkeypatch)
    app_ctx.secrets.set("galaxy-token", "separate")
    run(app_ctx, gateway, lambda _: LOGIN["subscriptions_username"])
    assert gateway.requests == [
        ("", None),
        ("subscriptions/", LOGIN),
        ("attach/", {"subscription_id": "001"}),
    ]
    assert "Developer subscription attached" in app_ctx.console.stdout
    assert json.loads(app_ctx.secrets.get(dev.LOGIN)) == LOGIN
    app_ctx.assume_yes = True
    gateway.requests.clear()
    run(app_ctx, gateway)
    assert gateway.requests[-1] == ("attach/", {"subscription_id": "001"})
    gateway.info = {"valid_key": True}
    gateway.requests.clear()
    run(app_ctx, gateway)
    assert gateway.requests == [("", None)]

    args = main.build_parser().parse_args(["config", "--clear-credentials"])
    assert args.func(app_ctx, args) == args.func(app_ctx, args) == 0
    assert app_ctx.secrets.get(dev.LOGIN) is None
    assert app_ctx.secrets.get("galaxy-token") == "separate"
    for value in LOGIN.values():
        assert value not in app_ctx.console.stdout + app_ctx.console.stderr
        assert value not in repr(app_ctx.config.as_dict())
        for path in app_ctx.paths.config_dir.parent.rglob("*"):
            if path.is_file():
                assert value.encode() not in path.read_bytes()


@pytest.mark.parametrize("switch", ["no-terminal", "assume_yes", "quiet", "json"])
def test_first_run_needs_a_person(app_ctx, gateway, monkeypatch, switch):
    interactive(monkeypatch)
    if switch == "no-terminal":
        app_ctx.env = {"AAP_DEMO_INTERACTIVE": "1"}
        monkeypatch.setattr(dev.sys.stdin, "isatty", lambda: False)
    elif switch == "assume_yes":
        app_ctx.assume_yes = True
    elif switch == "quiet":
        app_ctx.config.set("core.quiet", True)
    else:
        app_ctx.output = "json"
    run(app_ctx, gateway)
    assert gateway.requests == [("", None)]
    assert app_ctx.secrets.get(dev.LOGIN) is None


@pytest.mark.parametrize("failure", ["unavailable", "echo", "empty", "eof"])
def test_unusable_store_or_prompt_never_submits(app_ctx, gateway, monkeypatch, failure):
    interactive(monkeypatch)
    if failure == "unavailable":
        app_ctx.secrets = SecretStore(backend="none")
    elif failure == "echo":

        def echo(_):
            warnings.warn("echo", dev.getpass.GetPassWarning, stacklevel=2)
            pytest.fail("must not read an echoed password")

        monkeypatch.setattr(dev.getpass, "getpass", echo)
    elif failure == "eof":

        def eof(_):
            raise EOFError

        monkeypatch.setattr(dev.getpass, "getpass", eof)
    else:
        monkeypatch.setattr(dev.getpass, "getpass", lambda _: "")
    run(app_ctx, gateway, lambda _: "user")
    assert gateway.requests == [("", None)]


@pytest.mark.parametrize(
    "options",
    [
        [PAID],
        [dict(DEVELOPER, valid_key=False)],
        [dict(DEVELOPER, subscription_id=None)],
        [dict(DEVELOPER, product_name="Other")],
        [DEVELOPER, dict(DEVELOPER, subscription_id="002")],
        [],
        {"detail": "wrong shape"},
        [None, "bad"],
    ],
)
def test_skips_unsafe_or_ambiguous_options(app_ctx, gateway, options):
    gateway.options = options
    app_ctx.secrets.set(dev.LOGIN, json.dumps(LOGIN))
    run(app_ctx, gateway)
    assert gateway.requests == [("", None), ("subscriptions/", LOGIN)]


def test_developer_type_and_numeric_id(app_ctx, gateway):
    gateway.info = {"valid_key": False}
    gateway.attached = dict(
        DEVELOPER, subscription_name="RHEL Developer", license_type="developer", subscription_id=47
    )
    gateway.options = [gateway.attached, gateway.attached]
    app_ctx.secrets.set(dev.LOGIN, json.dumps(LOGIN))
    run(app_ctx, gateway)
    assert gateway.requests[-1] == ("attach/", {"subscription_id": 47})
    assert "Developer subscription attached" in app_ctx.console.stdout


@pytest.mark.parametrize("failure", ["lookup", "attach", "wrong-id", "read", "write", "corrupt"])
def test_failures_are_nonfatal_and_private(app_ctx, gateway, monkeypatch, failure):
    interactive(monkeypatch)
    secret = LOGIN["subscriptions_password"]
    reject = urllib.error.HTTPError(
        "url", 400, secret, None, io.BytesIO(json.dumps(LOGIN).encode())
    )
    if failure == "lookup":
        gateway.options = reject
    elif failure == "attach":
        gateway.attached = reject
    elif failure == "wrong-id":
        gateway.attached = dict(DEVELOPER, subscription_id="another")
    elif failure == "corrupt":
        app_ctx.secrets.set(dev.LOGIN, secret)
    else:

        def locked(*_):
            raise RuntimeError(secret)

        monkeypatch.setattr(app_ctx.secrets, "get" if failure == "read" else "set", locked)
    run(app_ctx, gateway, lambda _: LOGIN["subscriptions_username"])
    text = app_ctx.console.stdout + app_ctx.console.stderr
    assert secret not in text
    if failure == "write":
        assert "Developer subscription attached" in text
    else:
        assert "Developer subscription attached" not in text
    assert app_ctx.console.stderr or "WARN" in text.upper()
    if failure in ("lookup", "read", "corrupt"):
        assert all(path != "attach/" for path, _ in gateway.requests)


@pytest.mark.parametrize("failure", ["licensed", "no-ca", "unknown-status"])
def test_no_login_read_before_verified_unlicensed_aap(app_ctx, gateway, monkeypatch, failure):
    if failure == "no-ca":
        app_ctx.paths.ingress_ca.unlink()
    else:
        gateway.info = {"valid_key": True} if failure == "licensed" else {"unexpected": True}
    monkeypatch.setattr(app_ctx.secrets, "native", lambda: pytest.fail("must not open keyring"))
    run(app_ctx, gateway)
    assert gateway.requests == ([] if failure == "no-ca" else [("", None)])


def test_failed_clear_is_reported_without_backend_text(app_ctx, monkeypatch):
    def locked(_):
        raise RuntimeError(LOGIN["subscriptions_password"])

    monkeypatch.setattr(app_ctx.secrets, "delete", locked)
    args = main.build_parser().parse_args(["config", "--clear-credentials"])
    with pytest.raises(AapDemoError, match="OS credential store") as exc:
        ops.config(app_ctx, args)
    assert LOGIN["subscriptions_password"] not in str(exc.value)
    assert exc.value.__suppress_context__


def test_locked_keyring_explains_how_to_unlock(app_ctx, monkeypatch):
    class KeyringLocked(Exception):
        pass

    class LockedStore:
        def get(self, _name):
            raise KeyringLocked()

    monkeypatch.setattr(dev.sys, "platform", "linux")
    monkeypatch.setattr(dev.shutil, "which", lambda name: "/usr/bin/seahorse")
    monkeypatch.setattr(app_ctx.secrets, "native", lambda: LockedStore())
    dev.attach(app_ctx, call=lambda **_: pytest.fail("must not call AAP"), read=input)
    output = app_ctx.console.stdout + app_ctx.console.stderr
    assert "Passwords and Keys (Seahorse)" in output
    assert "Subscription guide for CLI instructions" in output


def test_locked_keyring_uses_cli_guidance_without_seahorse(monkeypatch):
    class KeyringLocked(Exception):
        pass

    monkeypatch.setattr(dev.sys, "platform", "linux")
    monkeypatch.setattr(dev.shutil, "which", lambda _name: None)
    hint = dev._login_store_hint(KeyringLocked())
    assert "Passwords and Keys (Seahorse)" not in hint
    assert "Subscription guide for CLI instructions" in hint


def test_macos_keychain_parameter_error_recommends_older_python(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dev.sys, "platform", "darwin")
    error = Exception("Can't get password on keychain: (-50, 'Unknown Error')")
    hint = dev._login_store_hint(error)
    assert "Python 3.13 or earlier" in hint


@pytest.mark.parametrize("command", ["deploy", "deploy-all"])
def test_deploy_dispatch_and_manifest_conflicts(app_ctx, monkeypatch, command):
    args, _, _ = main._parse([command, "--auto-attach-subscription"], {})
    monkeypatch.setattr(lifecycle.deploy_mod, "ensure_cluster_running", lambda ctx: None)

    def deploy(ctx, *, cr_name, auto_attach_subscription):
        assert auto_attach_subscription is True
        return DeployResult(ready=True)

    monkeypatch.setattr(lifecycle.deploy_mod, "run", deploy)
    assert args.func(app_ctx, args) == 0
    for flags in (["--manifest", "example.zip"], ["--no-auto-license"], ["--auto-license"]):
        with pytest.raises(UsageError):
            main._parse([command, "--auto-attach-subscription", *flags], {})


def test_clear_cannot_be_combined_with_other_config_actions(app_ctx):
    args = main.build_parser().parse_args(["config", "--clear-credentials", "list"])
    with pytest.raises(UsageError):
        args.func(app_ctx, args)


@pytest.mark.parametrize("identified", [False, True])
def test_deploy_uses_only_the_operator_gateway_for_a_login(app_ctx, monkeypatch, identified):
    def gateway(_):
        if not identified:
            raise AapDemoError("route lookup failed")
        return "https://operator-gateway.test"

    calls = []
    monkeypatch.setattr(deploy.gateway, "gateway_url", gateway)
    monkeypatch.setattr(subscription, "ensure", lambda ctx, **kwargs: calls.append(kwargs))
    ready = aap.AapReadiness(ready=True, elapsed=1, route="a-different-service.test")
    deploy._ensure_subscription(app_ctx, ready, auto_attach_subscription=True)
    assert [call["route"] for call in calls] == (["operator-gateway.test"] if identified else [])


def test_unexpected_gateway_error_does_not_fail_deploy(app_ctx, monkeypatch):
    monkeypatch.setattr(
        deploy.gateway, "gateway_url", lambda _: (_ for _ in ()).throw(RuntimeError())
    )
    calls = []
    monkeypatch.setattr(subscription, "ensure", lambda ctx, **kwargs: calls.append(kwargs))
    ready = aap.AapReadiness(ready=True, elapsed=1, route="a-different-service.test")
    deploy._ensure_subscription(app_ctx, ready, auto_attach_subscription=True)
    assert calls == []


@pytest.mark.parametrize("command", ["create", "deploy"])
@pytest.mark.parametrize("flag, value", [("--auto-license", True), ("--no-auto-license", False)])
def test_manifest_flags_override_a_saved_value(command, flag, value):
    args, supplied, _ = main._parse([command, flag], {"deploy": {"auto_license": not value}})
    assert args.deploy__auto_license is value
    assert supplied.deploy__auto_license is value
