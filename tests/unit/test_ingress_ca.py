"""Ingress CA fetch and trust import."""

from __future__ import annotations

import base64
import shlex
from pathlib import Path

import pytest

from aap_demo.cluster import ingress_ca
from aap_demo.core.context import AppContext
from aap_demo.exec.runner import CompletedCommand, FakeRunner

PEM_LEAF = ""
PEM_CA = ""


CERTS = Path(__file__).resolve().parents[1] / "fixtures" / "certs"


@pytest.fixture(autouse=True)
def _enable_ca_imports_for_tests(request, app_ctx: AppContext) -> None:
    """Most tests exercise the import path; the default test keeps the real setting."""
    if request.node.name != "test_automatic_ca_trust_is_enabled_by_default":
        app_ctx.config.set("trust.install_ca", True)


def test_automatic_ca_trust_is_enabled_by_default(app_ctx: AppContext) -> None:
    assert ingress_ca._enabled(app_ctx) is True


def _cert(_tmp_path: Path, name: str) -> str:
    """A fixed self-signed certificate with ``CN=<name>``. No openssl needed, so it runs anywhere.

    The private keys were discarded when these were made. The tests only read
    and compare certificates.
    """
    return (CERTS / f"{name}.crt").read_text(encoding="utf-8")


def test_fetch_keeps_the_last_certificate_in_the_router_chain(
    app_ctx: AppContext, tmp_path: Path
) -> None:
    leaf = _cert(tmp_path, "leaf")
    ca = _cert(tmp_path, "ingress-ca")
    encoded = base64.b64encode((leaf + ca).encode()).decode()
    runner = FakeRunner()
    runner.ok(
        [
            "kubectl",
            "get",
            "secret",
            "router-certs-default",
            "-n",
            "openshift-ingress",
            "-o",
            "json",
        ],
        stdout='{"data":{"tls.crt":"' + encoded + '"}}',
    )
    app_ctx.runner = runner

    fetched = ingress_ca.fetch_cluster_ca(app_ctx)

    assert fetched is not None
    assert ingress_ca.fingerprint(fetched) == ingress_ca.fingerprint(ca)


def test_install_imports_when_the_keychain_does_not_trust_the_ca(
    app_ctx: AppContext, tmp_path: Path
) -> None:
    ca = _cert(tmp_path, "ingress-ca")
    encoded = base64.b64encode(ca.encode()).decode()
    runner = FakeRunner()
    runner.ok(
        [
            "kubectl",
            "get",
            "secret",
            "router-certs-default",
            "-n",
            "openshift-ingress",
            "-o",
            "json",
        ],
        stdout='{"data":{"tls.crt":"' + encoded + '"}}',
    )
    runner.fail("security verify-cert")
    runner.fail("security find-certificate")
    runner.ok("sudo -n true")
    runner.ok("sudo -n security add-trusted-cert")
    # The second verify, after import, succeeds. FakeRunner returns the first
    # matching rule, so the post-import check is the same failure. Drive the
    # success by registering verify only as a failure and asserting the import
    # command; trust is then reported from add-trusted-cert's success plus a
    # dedicated status call below.
    app_ctx.runner = runner

    result = ingress_ca.install_result(app_ctx, system="Darwin")

    assert app_ctx.paths.ingress_ca.is_file()
    assert runner.called("sudo -n security add-trusted-cert")
    # verify-cert is still failing in this runner, so install must not claim trust.
    assert result.status == "needs_user_action"
    assert result.trusted is False
    assert (
        "not trusted yet" in app_ctx.console.stderr or "not trusted yet" in app_ctx.console.stdout
    )


def _router_secret(runner: FakeRunner, ca: str) -> None:
    encoded = base64.b64encode(ca.encode()).decode()
    runner.ok(
        [
            "kubectl",
            "get",
            "secret",
            "router-certs-default",
            "-n",
            "openshift-ingress",
            "-o",
            "json",
        ],
        stdout='{"data":{"tls.crt":"' + encoded + '"}}',
    )


def test_install_never_prompts_when_sudo_needs_a_password(
    app_ctx: AppContext, tmp_path: Path
) -> None:
    """A captured sudo prompt hangs deploy, so the probe is the only sudo call."""
    runner = FakeRunner()
    _router_secret(runner, _cert(tmp_path, "ingress-ca"))
    runner.fail("security verify-cert")
    runner.fail("sudo -n true", stderr="sudo: a password is required")
    app_ctx.runner = runner

    result = ingress_ca.install_result(app_ctx, system="Darwin")

    assert result.status == "needs_user_action"
    assert result.trusted is False
    assert any("sudo security add-trusted-cert" in message for message in result.messages)
    sudo_calls = [command for command in runner.commands if command.startswith("sudo")]
    assert sudo_calls == ["sudo -n true"]
    assert app_ctx.paths.ingress_ca.is_file()
    assert "sudo security add-trusted-cert" in app_ctx.console.stderr


def test_install_removes_each_old_ca_by_hash_when_sudo_is_passwordless(
    app_ctx: AppContext, tmp_path: Path
) -> None:
    """``delete-certificate -c`` is ambiguous once two old CAs exist."""
    old = ["A" * 40, "B" * 40]
    listing = "".join(f"SHA-256 hash: {'C' * 64}\nSHA-1 hash: {sha1}\n" for sha1 in old)
    runner = FakeRunner()
    _router_secret(runner, _cert(tmp_path, "ingress-ca"))
    runner.ok("security verify-cert")
    runner.ok("security find-certificate", stdout=listing)
    runner.ok("sudo -n true")
    runner.ok("sudo -n security delete-certificate")
    runner.ok("sudo -n security add-trusted-cert")
    app_ctx.runner = runner

    result = ingress_ca.install_result(app_ctx, system="Darwin")

    assert result.status == "imported"
    assert result.trusted is True
    sudo_calls = [command for command in runner.commands if command.startswith("sudo")]
    assert all(command.startswith("sudo -n ") for command in sudo_calls)
    for sha1 in old:
        assert any(f"delete-certificate -Z {sha1}" in command for command in sudo_calls)
    assert "Ingress CA trusted" in app_ctx.console.stdout


def test_install_reports_when_the_ca_is_already_trusted(
    app_ctx: AppContext, tmp_path: Path
) -> None:
    ca = _cert(tmp_path, "ingress-ca")
    app_ctx.paths.ingress_ca.parent.mkdir(parents=True)
    app_ctx.paths.ingress_ca.write_text(ca, encoding="utf-8")
    encoded = base64.b64encode(ca.encode()).decode()
    runner = FakeRunner()
    runner.ok(
        [
            "kubectl",
            "get",
            "secret",
            "router-certs-default",
            "-n",
            "openshift-ingress",
            "-o",
            "json",
        ],
        stdout='{"data":{"tls.crt":"' + encoded + '"}}',
    )
    runner.ok("security verify-cert")
    app_ctx.runner = runner

    result = ingress_ca.install_result(app_ctx, system="Darwin")
    assert result.status == "already_trusted"
    assert result.trusted is True
    assert not runner.called("sudo")
    assert "Ingress CA is already trusted" in app_ctx.console.stdout


def test_install_result_reports_when_ca_installation_is_disabled(app_ctx: AppContext) -> None:
    app_ctx.config.set("trust.install_ca", False)

    result = ingress_ca.install_result(app_ctx)

    assert result.status == "disabled"
    assert result.trusted is False
    assert "trust.install_ca" in result.messages[0]
    assert app_ctx.runner.calls == []


def test_install_result_reports_when_cluster_ca_is_unavailable(
    app_ctx: AppContext, monkeypatch
) -> None:
    monkeypatch.setattr(ingress_ca.ssh_mod, "detect_ssh_key", lambda _path: None)
    app_ctx.runner.fail("kubectl get secret")

    result = ingress_ca.install_result(app_ctx)

    assert result.status == "unavailable"
    assert result.trusted is False
    assert result.messages == ("The current ingress CA could not be trusted.",)


def test_status_names_an_untrusted_saved_ca(app_ctx: AppContext, tmp_path: Path) -> None:
    ca = _cert(tmp_path, "ingress-ca")
    app_ctx.paths.ingress_ca.parent.mkdir(parents=True)
    app_ctx.paths.ingress_ca.write_text(ca, encoding="utf-8")
    app_ctx.runner = FakeRunner().fail("security verify-cert")

    described = ingress_ca.describe(app_ctx, system="Darwin")

    assert described["system_trust"] == "not trusted"
    assert described["browser_trust"] == "not trusted"
    assert described["ingress_ca_file"] == str(app_ctx.paths.ingress_ca)


def test_install_trusts_the_cluster_ca_when_mkcert_is_missing(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    """A missing mkcert binary must not abort before the CRC CA import.

    ``SubprocessRunner`` raises ``PrerequisiteError`` for a command that is
    not on PATH. Deploy used to call ``mkcert`` first, so that error stopped
    the checklist. The cluster CA import is the only path now.
    """
    from aap_demo.core.errors import PrerequisiteError

    ca = _cert(tmp_path, "ingress-ca")
    encoded = base64.b64encode(ca.encode()).decode()
    runner = FakeRunner()
    runner.register("mkcert", PrerequisiteError("required command not found: mkcert"))
    runner.ok(
        [
            "kubectl",
            "get",
            "secret",
            "router-certs-default",
            "-n",
            "openshift-ingress",
            "-o",
            "json",
        ],
        stdout='{"data":{"tls.crt":"' + encoded + '"}}',
    )
    runner.ok("sudo -n true")
    runner.ok("sudo -n cp")
    runner.ok("sudo -n update-ca-trust")
    app_ctx.runner = runner
    _linux_host(app_ctx, tmp_path, monkeypatch, certutil=False)

    assert ingress_ca.install(app_ctx, system="Linux") is True
    assert not runner.called("mkcert")
    assert runner.called(["sudo", "-n", "cp"])
    assert runner.called(["sudo", "-n", "update-ca-trust"])
    assert app_ctx.paths.ingress_ca.read_text(encoding="utf-8") == ca
    assert "kubectl apply" not in " ".join(runner.commands)


class _Nss:
    """certutil against in-memory databases, keyed by the ``sql:`` target."""

    def __init__(self, runner: FakeRunner, *, accept_import: bool = True) -> None:
        self.databases: dict = {}
        self.flags = "C,,"
        self.created: list = []
        self.accept_import = accept_import
        runner.register("certutil", self._run)

    def _run(self, argv: list) -> CompletedCommand:
        target = argv[argv.index("-d") + 1]
        if "-N" in argv:
            self.created.append(target)
        elif "-L" in argv and "-n" not in argv:
            listed = (
                f"{ingress_ca.NSS_NICKNAME}    {self.flags}\n" if target in self.databases else ""
            )
            return CompletedCommand(argv=argv, returncode=0, stdout=listed)
        elif "-L" in argv and target in self.databases:
            return CompletedCommand(argv=argv, returncode=0, stdout=self.databases[target])
        elif "-D" in argv and target in self.databases:
            del self.databases[target]
        elif "-A" in argv and self.accept_import:
            self.databases[target] = Path(argv[argv.index("-i") + 1]).read_text(encoding="utf-8")
            self.flags = argv[argv.index("-t") + 1]
        else:
            return CompletedCommand(argv=argv, returncode=1)
        return CompletedCommand(argv=argv, returncode=0)


def _linux_host(
    app_ctx: AppContext, tmp_path: Path, monkeypatch, *, certutil: bool = True
) -> tuple:
    """An isolated home and RHEL-style anchor directory. Returns (home, anchor)."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    app_ctx.env = {**app_ctx.env, "HOME": str(home)}
    anchor = tmp_path / "anchors" / "crc-ingress-ca.crt"
    anchor.parent.mkdir(exist_ok=True)
    monkeypatch.setattr(ingress_ca, "RHEL_ANCHOR", anchor)
    monkeypatch.setattr(ingress_ca, "DEBIAN_ANCHOR", tmp_path / "absent" / "crc-ingress-ca.crt")
    monkeypatch.setattr(
        ingress_ca.shutil, "which", lambda name: "/usr/bin/certutil" if certutil else None
    )
    return home, anchor


def _nss_database(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "cert9.db").touch()
    return path


def _saved(app_ctx: AppContext, pem: str) -> None:
    app_ctx.paths.ingress_ca.parent.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.ingress_ca.write_text(pem, encoding="utf-8")


def test_recreated_cluster_replaces_a_stale_ca_in_every_browser_database(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    old, new = _cert(tmp_path, "old-ca"), _cert(tmp_path, "new-ca")
    home, anchor = _linux_host(app_ctx, tmp_path, monkeypatch)
    chromium = home / ".local" / "share" / "pki" / "nssdb"
    _nss_database(chromium)
    profile = home / ".mozilla" / "firefox" / "abc.default"
    profile.mkdir(parents=True)
    (profile / "cert9.db").touch()
    (home / ".mozilla" / "firefox" / "not-a-profile").mkdir()
    anchor.write_text(old, encoding="utf-8")
    _saved(app_ctx, old)
    runner = FakeRunner()
    _router_secret(runner, new)
    runner.ok("sudo -n")
    nss = _Nss(runner)
    nss.databases = {f"sql:{chromium}": old, f"sql:{profile}": old}
    app_ctx.runner = runner

    assert ingress_ca.install(app_ctx, system="Linux") is True

    assert nss.databases == {f"sql:{chromium}": new, f"sql:{profile}": new}
    assert runner.called(["sudo", "-n", "cp"])


def test_system_trust_does_not_hide_a_stale_browser_database(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    old, new = _cert(tmp_path, "old-ca"), _cert(tmp_path, "new-ca")
    home, anchor = _linux_host(app_ctx, tmp_path, monkeypatch)
    database = home / ".pki" / "nssdb"
    _nss_database(database)
    anchor.write_text(new, encoding="utf-8")
    _saved(app_ctx, new)
    runner = FakeRunner()
    _router_secret(runner, new)
    nss = _Nss(runner)
    nss.databases = {f"sql:{database}": old}
    app_ctx.runner = runner

    assert ingress_ca.describe(app_ctx, system="Linux")["browser_trust"] == "not trusted"
    assert ingress_ca.describe(app_ctx, system="Linux")["system_trust"] == "trusted"
    assert ingress_ca.install(app_ctx, system="Linux") is True

    assert nss.databases == {f"sql:{database}": new}
    assert not runner.called("sudo")
    described = ingress_ca.describe(app_ctx, system="Linux")
    assert described["browser_trust"] == "trusted (Chrome/Firefox NSS)"


def test_linux_never_prompts_for_sudo_and_still_updates_the_browser(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    ca = _cert(tmp_path, "ca")
    home, anchor = _linux_host(app_ctx, tmp_path, monkeypatch)
    database = home / ".pki" / "nssdb"
    _nss_database(database)
    runner = FakeRunner()
    _router_secret(runner, ca)
    runner.fail("sudo -n true", stderr="sudo: a password is required")
    nss = _Nss(runner)
    app_ctx.runner = runner

    assert ingress_ca.install(app_ctx, system="Linux") is False

    assert [c for c in runner.commands if c.startswith("sudo")] == ["sudo -n true"]
    assert nss.databases == {f"sql:{database}": ca}
    ca_arg = shlex.quote(str(app_ctx.paths.ingress_ca))
    assert f"sudo cp {ca_arg} {anchor} && sudo update-ca-trust" in (app_ctx.console.stderr)
    assert "On this Mac" not in app_ctx.console.stderr


def test_missing_certutil_with_a_browser_database_is_not_reported_as_trusted(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    ca = _cert(tmp_path, "ca")
    home, anchor = _linux_host(app_ctx, tmp_path, monkeypatch, certutil=False)
    _nss_database(home / ".pki" / "nssdb")
    anchor.write_text(ca, encoding="utf-8")
    runner = FakeRunner()
    _router_secret(runner, ca)
    app_ctx.runner = runner

    assert ingress_ca.install(app_ctx, system="Linux") is False

    assert "Install nss-tools" in app_ctx.console.stderr
    assert ingress_ca.describe(app_ctx, system="Linux")["browser_trust"].startswith("unknown")


def test_a_machine_without_a_browser_only_needs_system_trust(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    ca = _cert(tmp_path, "ca")
    _, anchor = _linux_host(app_ctx, tmp_path, monkeypatch, certutil=False)
    anchor.write_text(ca, encoding="utf-8")
    _saved(app_ctx, ca)
    runner = FakeRunner()
    _router_secret(runner, ca)
    app_ctx.runner = runner

    assert ingress_ca.install(app_ctx, system="Linux") is True

    assert "Ingress CA is already trusted" in app_ctx.console.stdout
    assert app_ctx.console.stderr == ""
    assert ingress_ca.describe(app_ctx, system="Linux")["browser_trust"].startswith("unknown")


def test_first_browser_database_is_created_before_the_import(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    ca = _cert(tmp_path, "ca")
    home, anchor = _linux_host(app_ctx, tmp_path, monkeypatch)
    anchor.write_text(ca, encoding="utf-8")
    runner = FakeRunner()
    _router_secret(runner, ca)
    nss = _Nss(runner)
    app_ctx.runner = runner

    assert ingress_ca.install(app_ctx, system="Linux") is True

    target = f"sql:{home / '.pki' / 'nssdb'}"
    assert nss.created == [target]
    assert nss.databases == {target: ca}


def test_an_empty_default_directory_is_initialized(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    ca = _cert(tmp_path, "ca")
    home, anchor = _linux_host(app_ctx, tmp_path, monkeypatch)
    (home / ".pki" / "nssdb").mkdir(parents=True)
    anchor.write_text(ca, encoding="utf-8")
    runner = FakeRunner()
    _router_secret(runner, ca)
    nss = _Nss(runner)
    app_ctx.runner = runner

    assert ingress_ca.install(app_ctx, system="Linux") is True

    assert nss.created == [f"sql:{home / '.pki' / 'nssdb'}"]


@pytest.mark.parametrize("flags", [",,", "T,,"])
def test_the_right_certificate_without_server_ca_trust_is_repaired(
    app_ctx: AppContext, tmp_path: Path, monkeypatch, flags: str
) -> None:
    ca = _cert(tmp_path, "ca")
    home, anchor = _linux_host(app_ctx, tmp_path, monkeypatch)
    database = home / ".pki" / "nssdb"
    _nss_database(database)
    anchor.write_text(ca, encoding="utf-8")
    _saved(app_ctx, ca)
    runner = FakeRunner()
    _router_secret(runner, ca)
    nss = _Nss(runner)
    nss.databases = {f"sql:{database}": ca}
    nss.flags = flags
    app_ctx.runner = runner

    assert ingress_ca.describe(app_ctx, system="Linux")["browser_trust"] == "not trusted"
    assert ingress_ca.install(app_ctx, system="Linux") is True

    assert nss.flags == "C,,"


def test_printed_browser_commands_quote_paths_with_spaces(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    ca = _cert(tmp_path, "ca")
    home, anchor = _linux_host(app_ctx, tmp_path, monkeypatch)
    profile = home / ".mozilla" / "firefox" / "my profile"
    _nss_database(profile)
    anchor.write_text(ca, encoding="utf-8")
    runner = FakeRunner()
    _router_secret(runner, ca)
    _Nss(runner, accept_import=False)
    app_ctx.runner = runner

    assert ingress_ca.install(app_ctx, system="Linux") is False

    assert f"certutil -d {shlex.quote(f'sql:{profile}')} -A" in app_ctx.console.stderr


def test_a_failed_browser_import_is_a_warning_with_the_command(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    ca = _cert(tmp_path, "ca")
    home, anchor = _linux_host(app_ctx, tmp_path, monkeypatch)
    database = home / ".pki" / "nssdb"
    _nss_database(database)
    anchor.write_text(ca, encoding="utf-8")
    runner = FakeRunner()
    _router_secret(runner, ca)
    _Nss(runner, accept_import=False)
    app_ctx.runner = runner

    assert ingress_ca.install(app_ctx, system="Linux") is False

    assert f"certutil -d {shlex.quote(f'sql:{database}')} -A" in app_ctx.console.stderr
    assert "Ingress CA trusted" not in app_ctx.console.stdout


# --- Windows: the current user's Root store ---------------------------------

CU = ingress_ca.WINDOWS_CERTUTIL


class _WindowsRoot:
    """certutil against a fake Root store: thumbprint -> subject CN."""

    def __init__(self, user=None, machine=None, *, accept: bool = True) -> None:
        self.user = dict(user or {})
        self.machine = dict(machine or {})
        self.accept = accept
        self.calls = []

    def run(self, argv, **kwargs):
        argv = list(argv)
        self.calls.append((argv, kwargs.get("timeout")))
        assert argv[0] == CU, argv
        scope, rest = (self.user, argv[2:]) if argv[1] == "-user" else (self.machine, argv[1:])
        verb, _store, target = rest
        if verb == "-addstore":
            if not self.accept:
                return CompletedCommand(argv=argv, returncode=1)
            pem = Path(target).read_text(encoding="utf-8")
            scope[ingress_ca._thumbprint(pem)] = "ingress-ca"
            return CompletedCommand(argv=argv, returncode=0)
        if verb == "-delstore":
            scope.pop(target, None)
            return CompletedCommand(argv=argv, returncode=0)
        matches = [(t, s) for t, s in scope.items() if target in (t, s)]
        if not matches:
            return CompletedCommand(argv=argv, returncode=17)
        blocks = "".join(
            f"================ Certificate {i} ================\n"
            f"Subject: CN={subject}\n"
            f"Cert Hash(sha1): {' '.join(t[j : j + 2] for j in range(0, 40, 2))}\n"
            for i, (t, subject) in enumerate(matches)
        )
        return CompletedCommand(argv=argv, returncode=0, stdout="Root\n" + blocks)

    def ran(self, *verb: str) -> list:
        return [
            (argv, timeout)
            for argv, timeout in self.calls
            if list(argv[1 : 1 + len(verb)]) == list(verb)
        ]


def _windows(app_ctx: AppContext, store: _WindowsRoot, monkeypatch, *, interactive: bool, pem: str):
    app_ctx.runner = store
    monkeypatch.setattr(ingress_ca.prompts, "can_ask", lambda env: interactive)
    monkeypatch.setattr(ingress_ca, "fetch_cluster_ca", lambda ctx: pem)


def test_windows_reads_trust_from_the_user_or_machine_root_store(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    ca = _cert(tmp_path, "ingress-ca")
    path = app_ctx.paths.ingress_ca
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(ca, encoding="utf-8")
    thumb = ingress_ca._thumbprint(ca)

    for store, expected in (
        (_WindowsRoot(user={thumb: "ingress-ca"}), True),
        (_WindowsRoot(machine={thumb: "ingress-ca"}), True),
        (_WindowsRoot(), False),
    ):
        _windows(app_ctx, store, monkeypatch, interactive=False, pem=ca)
        assert ingress_ca.system_trusts(app_ctx, path, system="Windows") is expected


def test_windows_never_opens_the_confirm_dialog_without_a_terminal(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    store = _WindowsRoot()
    _windows(app_ctx, store, monkeypatch, interactive=False, pem=_cert(tmp_path, "ingress-ca"))

    assert ingress_ca.install(app_ctx, system="Windows") is False
    assert store.ran("-user", "-addstore") == []
    assert f"& '{ingress_ca.WINDOWS_CERTUTIL}' -user -addstore Root" in app_ctx.console.stderr
    assert "nss-tools" not in app_ctx.console.stderr
    assert "no known CA trust directory" not in app_ctx.console.stderr


def test_windows_adds_the_ca_and_removes_only_older_ingress_cas(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    old, unrelated = "ab" * 20, "cd" * 20
    store = _WindowsRoot(user={old: "ingress-ca", unrelated: "ingress-ca-something-else"})
    ca = _cert(tmp_path, "ingress-ca")
    _windows(app_ctx, store, monkeypatch, interactive=True, pem=ca)

    assert ingress_ca.install(app_ctx, system="Windows") is True

    [(_, timeout)] = store.ran("-user", "-addstore")
    assert timeout == ingress_ca.WINDOWS_CONFIRM_TIMEOUT
    assert [argv[-1] for argv, _ in store.ran("-user", "-delstore")] == [old]
    assert set(store.user) == {ingress_ca._thumbprint(ca), unrelated}


def test_windows_declined_dialog_is_a_warning_with_the_command(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    store = _WindowsRoot(accept=False)
    _windows(app_ctx, store, monkeypatch, interactive=True, pem=_cert(tmp_path, "ingress-ca"))

    assert ingress_ca.install(app_ctx, system="Windows") is False
    assert "Windows did not add it" in app_ctx.console.stderr
    assert store.ran("-user", "-delstore") == []


def test_windows_status_names_the_windows_store(
    app_ctx: AppContext, tmp_path: Path, monkeypatch
) -> None:
    ca = _cert(tmp_path, "ingress-ca")
    path = app_ctx.paths.ingress_ca
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(ca, encoding="utf-8")
    store = _WindowsRoot(user={ingress_ca._thumbprint(ca): "ingress-ca"})
    _windows(app_ctx, store, monkeypatch, interactive=False, pem=ca)

    status = ingress_ca.describe(app_ctx, system="Windows")
    assert status["system_trust"] == "trusted"
    assert status["browser_trust"] == "trusted (Windows certificate store)"


@pytest.mark.parametrize("trusted", [True, False])
def test_trust_step_only_checks_off_a_trusted_ca(app_ctx: AppContext, monkeypatch, trusted) -> None:
    monkeypatch.setattr(ingress_ca, "install", lambda ctx, **_kw: trusted)
    app_ctx.console.tasks([ingress_ca.TRUST_STEP, "Next"])
    assert ingress_ca.trust_step(app_ctx) is trusted
    task = app_ctx.console._tasks[0]
    assert (task.state == "done") is trusted


def test_every_system_has_a_complete_trust_store() -> None:
    assert set(ingress_ca.TRUST_STORES) >= {"Darwin", "Linux", "Windows"}
    assert ingress_ca._store("FreeBSD") is ingress_ca.TRUST_STORES["Linux"]


def _pending_mac(app_ctx, monkeypatch, tmp_path):
    monkeypatch.setattr(ingress_ca.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(ingress_ca, "_interactive_terminal", lambda: True)
    app_ctx.env = {}
    ca = _cert(tmp_path, "ingress-ca")
    app_ctx.paths.ingress_ca.parent.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.ingress_ca.write_text(ca, encoding="utf-8")
    app_ctx.runner = FakeRunner()
    _router_secret(app_ctx.runner, ca)
    return ca


@pytest.mark.parametrize(
    ("approve", "exit_code", "results", "delays"),
    [
        (False, 0, [], []),
        (True, 1, [], []),
        (True, 0, [True], []),
        (True, 0, [False, True], [0.25]),
        (True, 0, [False, False, False, True], [0.25, 0.5, 1.0]),
        (True, 0, [False] * 4, [0.25, 0.5, 1.0]),
    ],
)
def test_keychain_offer_requires_consent_and_verification(
    app_ctx, monkeypatch, tmp_path, approve, exit_code, results, delays
):
    ca = _pending_mac(app_ctx, monkeypatch, tmp_path)
    monkeypatch.setattr(ingress_ca.prompts, "confirm", lambda question: approve)
    sleeps = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    checks = [False, *results]

    def verify(ctx, path):
        assert path.read_text(encoding="utf-8") == ca
        return checks.pop(0)

    monkeypatch.setattr(ingress_ca, "system_trusts", verify)
    run = app_ctx.runner.run
    calls = []

    def record(argv, **kwargs):
        if argv[0] == "/usr/bin/sudo":
            assert kwargs == {"capture": False}
            assert Path(argv[-1]).read_text(encoding="utf-8") == ca
            calls.append(argv)
            return CompletedCommand((), exit_code)
        return run(argv, **kwargs)

    monkeypatch.setattr(app_ctx.runner, "run", record)
    ingress_ca.offer_macos_trust(app_ctx)
    assert len(calls) == int(approve)
    assert not checks
    assert sleeps == delays
    assert ("CA trusted in" in app_ctx.console.stdout) == any(results)
    assert ("Retry with" in app_ctx.console.stderr) == (approve and not any(results))


def test_keychain_offer_lets_ctrl_c_cancel(app_ctx, monkeypatch, tmp_path):
    _pending_mac(app_ctx, monkeypatch, tmp_path)
    monkeypatch.setattr(ingress_ca.prompts, "confirm", lambda question: True)
    monkeypatch.setattr(ingress_ca, "system_trusts", lambda *_args: False)

    def cancel(argv, **kwargs):
        del argv, kwargs
        raise KeyboardInterrupt

    monkeypatch.setattr(app_ctx.runner, "run", cancel)
    with pytest.raises(KeyboardInterrupt):
        ingress_ca.offer_macos_trust(app_ctx)
    assert "Retry with" not in app_ctx.console.stderr


@pytest.mark.parametrize(
    "mode", ["ci", "pipe", "quiet", "yes", "json", "yaml", "disabled", "linux"]
)
def test_keychain_offer_skips_unattended_runs(app_ctx, monkeypatch, tmp_path, mode):
    _pending_mac(app_ctx, monkeypatch, tmp_path)
    app_ctx.env = {"CI": "true"} if mode == "ci" else {"AAP_DEMO_INTERACTIVE": "1"}
    app_ctx.assume_yes = mode == "yes"
    app_ctx.console.quiet = mode == "quiet"
    app_ctx.output = mode if mode in ("json", "yaml") else "rich"
    if mode == "disabled":
        app_ctx.config.set("trust.install_ca", False)
    if mode == "pipe":
        monkeypatch.setattr(ingress_ca, "_interactive_terminal", lambda: False)
    if mode == "linux":
        monkeypatch.setattr(ingress_ca.platform, "system", lambda: "Linux")
    ingress_ca.offer_macos_trust(app_ctx)
    assert not app_ctx.runner.calls


def test_keychain_offer_refuses_a_changed_certificate(app_ctx, monkeypatch, tmp_path):
    _pending_mac(app_ctx, monkeypatch, tmp_path)
    app_ctx.paths.ingress_ca.write_text("changed", encoding="utf-8")
    app_ctx.runner.fail("security verify-cert")
    ingress_ca.offer_macos_trust(app_ctx)
    assert "changed" in app_ctx.console.stderr
    assert not app_ctx.runner.called("/usr/bin/sudo")


def test_windows_manual_import_uses_powershell_literals(monkeypatch):
    exe = r"C:\Windows Tools\System32\certutil.exe"
    monkeypatch.setattr(ingress_ca, "WINDOWS_CERTUTIL", exe)
    path = Path("O'Brien $demo & files") / "ca.crt"
    escaped = str(path).replace("'", "''")
    assert ingress_ca._windows_add_command(path) == f"& '{exe}' -user -addstore Root '{escaped}'"
