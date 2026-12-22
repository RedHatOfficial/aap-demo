"""Trust the MicroShift ingress CA on the machine running aap-demo.

Ports ``includes/ingress-ca-trust.sh``. CRC issues a new ``ingress-ca``
whenever the VM is recreated. A browser that still trusts the previous CA
reports the current ``*.apps.127.0.0.1.nip.io`` certificate as invalid even
though the leaf chains to the CA that is serving it.

The flow is the same on every system: fetch the CA, save it, and import it
when the saved one changed or is not trusted. Only the store differs; see
``TRUST_STORES``. macOS uses the System keychain (sudo). Linux needs the
system anchors (sudo) and the NSS databases Chrome, Chromium and Firefox read.
Windows uses the current user's Root store, which the browsers also read.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Literal, Optional, Tuple

from aap_demo.core import prompts
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError
from aap_demo.core.output import is_structured
from aap_demo.core.paths import user_home
from aap_demo.exec import ssh as ssh_mod

ROUTER_SECRET = "router-certs-default"
ROUTER_NAMESPACE = "openshift-ingress"
CA_COMMON_NAME = "ingress-ca"
SYSTEM_KEYCHAIN = "/Library/Keychains/System.keychain"
RHEL_ANCHOR = Path("/etc/pki/ca-trust/source/anchors/crc-ingress-ca.crt")
DEBIAN_ANCHOR = Path("/usr/local/share/ca-certificates/crc-ingress-ca.crt")
NSS_NICKNAME = "crc-ingress-ca"
_SHA1_LINE = re.compile(r"^SHA-1 hash: ([0-9A-Fa-f]{40})$", re.MULTILINE)
InstallStatus = Literal[
    "disabled", "unavailable", "already_trusted", "imported", "needs_user_action"
]
_PEM = re.compile(
    r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
    re.DOTALL,
)


@dataclass(frozen=True)
class InstallResult:
    """Machine-readable result of attempting to trust the current ingress CA."""

    status: InstallStatus
    trusted: bool
    messages: Tuple[str, ...] = ()


def pem_certificates(text: str) -> List[str]:
    return [match.group(0).strip() + "\n" for match in _PEM.finditer(text)]


def fingerprint(pem: str) -> str:
    """SHA-256 of the certificate's DER body, lowercase hex."""
    body = pem
    body = body.replace("-----BEGIN CERTIFICATE-----", "")
    body = body.replace("-----END CERTIFICATE-----", "")
    der = base64.b64decode("".join(body.split()))
    return hashlib.sha256(der).hexdigest()


def _enabled(ctx: AppContext) -> bool:
    return bool(ctx.config.get("trust.install_ca", True))


def fetch_cluster_ca(ctx: AppContext) -> Optional[str]:
    """The self-signed ingress CA, which is the last certificate in the router chain."""
    result = ctx.runner.run(
        [
            "kubectl",
            "get",
            "secret",
            ROUTER_SECRET,
            "-n",
            ROUTER_NAMESPACE,
            "-o",
            "json",
        ]
    )
    pems = _certs_from_secret(result.stdout if result.ok else "")
    if pems:
        return pems[-1]
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        return None
    remote = ssh_mod.exec_remote(
        ctx.runner,
        key,
        "cat",
        "/var/lib/microshift/certs/ingress-ca/ca.crt",
        sudo=True,
    )
    if not remote.ok:
        return None
    found = pem_certificates(remote.stdout)
    return found[-1] if found else None


def _certs_from_secret(raw: str) -> List[str]:
    if not raw.strip():
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return []
    encoded = str((payload.get("data") or {}).get("tls.crt") or "")
    if not encoded:
        return []
    try:
        text = base64.b64decode(encoded).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return []
    return pem_certificates(text)


def system_trusts(ctx: AppContext, path: Path, *, system: Optional[str] = None) -> bool:
    """True when the OS trust store accepts ``path`` for TLS."""
    kind = system or platform.system()
    return _store(kind).trusts(ctx, path, kind)


def _macos_trusts(ctx: AppContext, path: Path, _system: str) -> bool:
    result = ctx.runner.run(["security", "verify-cert", "-p", "ssl", "-c", str(path)])
    return bool(result.ok)


def _linux_trusts(_ctx: AppContext, path: Path, _system: str) -> bool:
    for candidate in (RHEL_ANCHOR, DEBIAN_ANCHOR):
        if not candidate.is_file():
            continue
        try:
            return fingerprint(candidate.read_text(encoding="utf-8")) == fingerprint(
                path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return False
    return False


def _certutil_available(system: str) -> bool:
    """Windows ships an unrelated ``certutil``, so only Linux counts."""
    return system == "Linux" and shutil.which("certutil") is not None


def _default_nss_database(ctx: AppContext) -> Path:
    return user_home(ctx.env) / ".pki" / "nssdb"


def _nss_databases(ctx: AppContext) -> List[Path]:
    """Chromium's databases and every Firefox profile on this machine."""
    home = user_home(ctx.env)
    found = [
        candidate
        for candidate in (_default_nss_database(ctx), home / ".local" / "share" / "pki" / "nssdb")
        if (candidate / "cert9.db").is_file()
    ]
    firefox = home / ".mozilla" / "firefox"
    if firefox.is_dir():
        found.extend(
            profile for profile in sorted(firefox.iterdir()) if (profile / "cert9.db").is_file()
        )
    return found


def _nss_holds(ctx: AppContext, database: Path, expected: str) -> bool:
    """True when the nickname names only the expected CA and may issue server certs."""
    listed = ctx.runner.run(["certutil", "-d", f"sql:{database}", "-L", "-n", NSS_NICKNAME, "-a"])
    if not listed.ok:
        return False
    pems = pem_certificates(listed.stdout)
    if not pems or any(fingerprint(pem) != expected for pem in pems):
        return False
    table = ctx.runner.run(["certutil", "-d", f"sql:{database}", "-L"])
    for line in table.stdout.splitlines() if table.ok else []:
        fields = line.split()
        if len(fields) == 2 and fields[0] == NSS_NICKNAME:
            # In the first field, only C trusts a CA to issue server certificates.
            return "C" in fields[1].split(",")[0]
    return False


def _browser_trust(ctx: AppContext, path: Path, *, system: str) -> str:
    """Status wording. Trust is reported only after every database was read."""
    databases = _nss_databases(ctx)
    if not _certutil_available(system):
        return "unknown (install nss-tools to check Chrome and Firefox)"
    if not databases:
        return "unknown (no Chrome or Firefox certificate database found)"
    expected = fingerprint(path.read_text(encoding="utf-8"))
    if all(_nss_holds(ctx, database, expected) for database in databases):
        return "trusted (Chrome/Firefox NSS)"
    return "not trusted"


def _linux_trust_complete(ctx: AppContext, path: Path, *, system: str) -> bool:
    if not system_trusts(ctx, path, system=system):
        return False
    if _certutil_available(system):
        return _browser_trust(ctx, path, system=system).startswith("trusted")
    # No certutil and no browser database is a machine without a browser.
    return not _nss_databases(ctx)


TRUST_STEP = "Trusting the ingress certificate"


def trust_step(ctx: AppContext, *, system: Optional[str] = None) -> bool:
    """The trust step create and deploy share. A CA that is not trusted is not shown as done."""
    ctx.console.step(TRUST_STEP)
    trusted = install(ctx, system=system)
    if trusted:
        ctx.console.checkpoint("Ingress certificate is trusted locally")
    else:
        ctx.console.cancel_step()
    return trusted


def install(ctx: AppContext, *, system: Optional[str] = None) -> bool:
    """Import the cluster ingress CA into the OS trust store.

    The CA is the one CRC already issued for the router. Bash deploy trusts
    that same certificate in ``install_ingress_ca_trust`` and leaves the
    router secret alone.

    Returns True when that CA is trusted. A missing router secret is quiet:
    create can run this before ingress exists, and deploy will try again.
    The caller owns the checklist step; see :func:`trust_step`.
    """
    return install_result(ctx, system=system).trusted


def install_result(ctx: AppContext, *, system: Optional[str] = None) -> InstallResult:
    """Trust the current ingress CA and return the outcome for CLI reporting."""
    if not _enabled(ctx):
        return InstallResult(
            status="disabled",
            trusted=False,
            messages=("Ingress CA installation is disabled by trust.install_ca.",),
        )
    pem = fetch_cluster_ca(ctx)
    if pem is None:
        return InstallResult(
            status="unavailable",
            trusted=False,
            messages=("The current ingress CA could not be trusted.",),
        )
    destination = ctx.paths.ingress_ca
    destination.parent.mkdir(parents=True, exist_ok=True)
    current = fingerprint(pem)
    if destination.is_file():
        try:
            saved = fingerprint(destination.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            saved = ""
    else:
        saved = ""
    destination.write_text(pem, encoding="utf-8")
    destination.chmod(0o644)
    kind = system or platform.system()
    store = _store(kind)
    if saved == current and store.complete(ctx, destination, kind):
        ctx.console.out("Ingress CA is already trusted")
        return InstallResult(status="already_trusted", trusted=True)
    ctx.console.progress("Importing the ingress CA")
    problems = store.import_(ctx, destination, kind)
    if not problems:
        ctx.console.progress("Ingress CA trusted")
        message = "Quit the browser and reopen the AAP URL if it still warns."
        ctx.console.note(message)
        return InstallResult(status="imported", trusted=True, messages=(message,))
    for problem in problems:
        ctx.console.warn(f"Ingress CA saved but not trusted yet. {problem}")
    return InstallResult(status="needs_user_action", trusted=False, messages=tuple(problems))


def _interactive_terminal() -> bool:
    return all(s and s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr))


def _verify_macos_import(ctx: AppContext, cert: Path) -> bool:
    """Allow time for Keychain trust to become visible without repeating sudo."""
    for delay in (0, 0.25, 0.5, 1.0):
        if delay:
            time.sleep(delay)
        if system_trusts(ctx, cert):
            return True
    return False


def offer_macos_trust(ctx: AppContext) -> None:
    """Called by the CLI only after AAP is ready and live output has stopped."""
    if (
        platform.system() != "Darwin"
        or not _enabled(ctx)
        or ctx.quiet
        or ctx.assume_yes
        or is_structured(ctx.output)
        or ctx.env.get("CI")
        or not _interactive_terminal()
    ):
        return
    try:
        path = ctx.paths.ingress_ca
        if not path.is_file() or system_trusts(ctx, path):
            return
        # The VM or saved file may have changed during a long deployment.
        pem = fetch_cluster_ca(ctx)
        if not pem or path.read_text(encoding="utf-8") != pem:
            ctx.console.warn("Ingress CA unavailable or changed. Check with aap-demo trust-ca.")
            return
        ctx.console.out(f"Cluster ingress CA (SHA-256) {fingerprint(pem)}")
        if not prompts.confirm(
            "Trust this CA for all users in the macOS System Keychain? "
            "Administrator approval required [y/N] "
        ):
            return
        # Use only the certificate just shown. Let sudo own the terminal directly.
        with tempfile.TemporaryDirectory() as folder:
            cert = Path(folder) / "ingress-ca.crt"
            cert.write_text(pem, encoding="utf-8")
            result = ctx.runner.run(
                [
                    "/usr/bin/sudo",
                    "/usr/bin/security",
                    "add-trusted-cert",
                    "-d",
                    "-r",
                    "trustRoot",
                    "-k",
                    SYSTEM_KEYCHAIN,
                    str(cert),
                ],
                capture=False,
            )
            if result.ok and _verify_macos_import(ctx, cert):
                ctx.console.success("Ingress CA trusted in the macOS System Keychain")
                return
    except (AapDemoError, OSError, ValueError):
        pass
    ctx.console.warn("Could not confirm Keychain trust. Retry with aap-demo trust-ca.")


def _import_darwin(ctx: AppContext, path: Path, _system: str) -> List[str]:
    if _import_macos(ctx, path):
        return []
    ca = shlex.quote(str(path))
    return [
        "From a terminal in this Mac's desktop session, approve it with: "
        f"sudo security add-trusted-cert -d -r trustRoot -k {SYSTEM_KEYCHAIN} {ca}"
    ]


def _import_linux(ctx: AppContext, path: Path, system: str) -> List[str]:
    problems = [
        _import_linux_system(ctx, path, system=system),
        _import_nss(ctx, path, system=system),
    ]
    return [problem for problem in problems if problem]


def _import_macos(ctx: AppContext, path: Path) -> bool:
    """Replace the keychain's ingress CA when sudo needs no password.

    ``CommandRunner`` captures output and leaves stdin on the terminal, so a
    sudo password prompt would hang behind the checklist. ``sudo -n`` fails
    instead, and ``install`` then prints the command for the user to run.
    """
    if not ctx.runner.run(["sudo", "-n", "true"]).ok:
        return False
    # ``delete-certificate -c`` refuses a name that matches more than one
    # certificate, so each old CA is removed by its hash.
    listed = ctx.runner.run(
        ["security", "find-certificate", "-a", "-Z", "-c", CA_COMMON_NAME, SYSTEM_KEYCHAIN]
    )
    for sha1 in _SHA1_LINE.findall(listed.stdout if listed.ok else ""):
        ctx.runner.run(
            ["sudo", "-n", "security", "delete-certificate", "-Z", sha1, SYSTEM_KEYCHAIN]
        )
    added = ctx.runner.run(
        [
            "sudo",
            "-n",
            "security",
            "add-trusted-cert",
            "-d",
            "-r",
            "trustRoot",
            "-k",
            SYSTEM_KEYCHAIN,
            str(path),
        ]
    )
    return bool(added.ok) and system_trusts(ctx, path, system="Darwin")


def _import_linux_system(ctx: AppContext, path: Path, *, system: str) -> Optional[str]:
    """Update the system store with ``sudo -n``, or say which command to run."""
    if system_trusts(ctx, path, system=system):
        return None
    if RHEL_ANCHOR.parent.is_dir():
        anchor, update = RHEL_ANCHOR, "update-ca-trust"
    elif DEBIAN_ANCHOR.parent.is_dir():
        anchor, update = DEBIAN_ANCHOR, "update-ca-certificates"
    else:
        return "This system has no known CA trust directory. Add the file to its trust store."
    ca = shlex.quote(str(path))
    fix = f"For curl and other system tools, run: sudo cp {ca} {anchor} && sudo {update}"
    if not ctx.runner.run(["sudo", "-n", "true"]).ok:
        return fix
    if not ctx.runner.run(["sudo", "-n", "cp", str(path), str(anchor)]).ok:
        return fix
    return None if ctx.runner.run(["sudo", "-n", update]).ok else fix


def _import_nss(ctx: AppContext, path: Path, *, system: str) -> Optional[str]:
    """Replace a missing or stale CA in each browser database, then read it back."""
    databases = _nss_databases(ctx)
    if not _certutil_available(system):
        if not databases:
            return None
        return (
            "Chrome and Firefox need certutil. Install nss-tools "
            "(libnss3-tools on Debian and Ubuntu), then run aap-demo deploy again."
        )
    if not databases:
        database = _default_nss_database(ctx)
        database.mkdir(parents=True, exist_ok=True)
        created = ctx.runner.run(["certutil", "-d", f"sql:{database}", "-N", "--empty-password"])
        if not created.ok:
            return f"Could not create the browser certificate database in {database}."
        databases = [database]
    expected = fingerprint(path.read_text(encoding="utf-8"))
    failed = []
    for database in databases:
        if _nss_holds(ctx, database, expected):
            continue
        target = f"sql:{database}"
        ctx.runner.run(["certutil", "-d", target, "-D", "-n", NSS_NICKNAME])
        ctx.runner.run(
            ["certutil", "-d", target, "-A", "-t", "C,,", "-n", NSS_NICKNAME, "-i", str(path)]
        )
        if not _nss_holds(ctx, database, expected):
            failed.append(database)
    if not failed:
        return None
    ca = shlex.quote(str(path))
    commands = "; ".join(
        f"certutil -d {shlex.quote(f'sql:{database}')} -D -n {NSS_NICKNAME}; "
        f'certutil -d {shlex.quote(f"sql:{database}")} -A -t "C,," -n {NSS_NICKNAME} -i {ca}'
        for database in failed
    )
    return f"Quit the browser, then run: {commands}"


# ---------------------------------------------------------------------------
# Windows: the current user's Root store
# ---------------------------------------------------------------------------
#
# Chrome, Edge, and Firefox (enterprise roots, on by default) on Windows read
# the Windows store, so one import covers the browsers too. The current user's
# store needs no administrator. Windows always asks the user to confirm a new
# root there, so the import only runs when someone is at the terminal.

#: The certutil that ships with Windows. NSS's certutil, from Git or Firefox
#: tools, can also be on PATH and takes different arguments.
WINDOWS_CERTUTIL = str(
    Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "certutil.exe"
)
#: Long enough for the user to read and answer the Windows dialog.
WINDOWS_CONFIRM_TIMEOUT = 300
_CERTUTIL_BLOCK = re.compile(r"^=+ Certificate \d+ =+$", re.MULTILINE)
_CERTUTIL_SUBJECT = re.compile(r"^Subject:\s*CN=(.+?)\s*$", re.MULTILINE)
_CERTUTIL_HASH = re.compile(r"^Cert Hash\(sha1\):\s*([0-9A-Fa-f ]{40,59})\s*$", re.MULTILINE)


def _thumbprint(pem: str) -> str:
    """The SHA-1 hash Windows stores identify certificates by. Not used for security."""
    body = pem.replace("-----BEGIN CERTIFICATE-----", "").replace("-----END CERTIFICATE-----", "")
    der = base64.b64decode("".join(body.split()))
    return hashlib.sha1(der).hexdigest()  # noqa: S324 - an identifier, as Windows uses it


def _windows_add_command(path: Path) -> str:
    """The System32 certutil the importer runs, not whichever certutil is first on PATH."""
    # PowerShell single-quoted literals preserve dollar signs and backticks.
    executable = WINDOWS_CERTUTIL.replace("'", "''")
    certificate = str(path).replace("'", "''")
    return f"& '{executable}' -user -addstore Root '{certificate}'"


def _windows_trusts(ctx: AppContext, path: Path, _system: str) -> bool:
    """In the current user's or the machine's Root store. certutil exits 0 when it finds it."""
    try:
        thumbprint = _thumbprint(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return any(
        ctx.runner.run([WINDOWS_CERTUTIL, *scope, "-store", "Root", thumbprint]).ok
        for scope in (["-user"], [])
    )


def _windows_stale_cas(ctx: AppContext, keep: str) -> List[str]:
    """Thumbprints of earlier ``CN=ingress-ca`` roots in the current user's store."""
    listed = ctx.runner.run([WINDOWS_CERTUTIL, "-user", "-store", "Root", CA_COMMON_NAME])
    stale = []
    for block in _CERTUTIL_BLOCK.split(listed.stdout if listed.ok else ""):
        subject = _CERTUTIL_SUBJECT.search(block)
        found = _CERTUTIL_HASH.search(block)
        if subject is None or found is None or subject.group(1) != CA_COMMON_NAME:
            continue
        thumbprint = found.group(1).replace(" ", "").lower()
        if thumbprint != keep:
            stale.append(thumbprint)
    return stale


def _import_windows(ctx: AppContext, path: Path, system: str) -> List[str]:
    """Add the CA to the current user's Root store, then remove the ones it replaces."""
    command = _windows_add_command(path)
    if not prompts.can_ask(ctx.env):
        return [f"Run in PowerShell and choose Yes when Windows asks: {command}"]
    ctx.console.note("Windows will ask whether to install the ingress CA certificate. Choose Yes.")
    added = ctx.runner.run(
        [WINDOWS_CERTUTIL, "-user", "-addstore", "Root", str(path)],
        timeout=WINDOWS_CONFIRM_TIMEOUT,
    )
    if not added.ok or not _windows_trusts(ctx, path, system):
        return [f"Windows did not add it. Run in PowerShell and choose Yes: {command}"]
    current = _thumbprint(path.read_text(encoding="utf-8"))
    stale = _windows_stale_cas(ctx, current)
    if stale:
        ctx.console.note(
            f"Removing {len(stale)} ingress CA from earlier clusters. Windows asks for each one."
        )
    for thumbprint in stale:
        ctx.runner.run(
            [WINDOWS_CERTUTIL, "-user", "-delstore", "Root", thumbprint],
            timeout=WINDOWS_CONFIRM_TIMEOUT,
        )
    return []


# ---------------------------------------------------------------------------
# One flow, one store per operating system
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrustStore:
    """What differs between operating systems. Everything else is shared."""

    #: The OS store accepts the CA for TLS.
    trusts: Callable[[AppContext, Path, str], bool]
    #: Every store a browser here reads trusts it, so there is nothing to import.
    complete: Callable[[AppContext, Path, str], bool]
    #: Import it. Returns what the user still has to do; empty means trusted.
    import_: Callable[[AppContext, Path, str], List[str]]
    #: ``status`` wording for browser trust, given the system answer.
    browser: Callable[[AppContext, Path, str, bool], str]


def _same_as_system(label: str) -> Callable[[AppContext, Path, str, bool], str]:
    return lambda _ctx, _path, _system, trusted: label if trusted else "not trusted"


TRUST_STORES: Dict[str, TrustStore] = {
    "Darwin": TrustStore(
        trusts=_macos_trusts,
        complete=_macos_trusts,
        import_=_import_darwin,
        browser=_same_as_system("trusted (macOS keychain)"),
    ),
    "Linux": TrustStore(
        trusts=_linux_trusts,
        complete=lambda ctx, path, system: _linux_trust_complete(ctx, path, system=system),
        import_=_import_linux,
        browser=lambda ctx, path, system, _trusted: _browser_trust(ctx, path, system=system),
    ),
    "Windows": TrustStore(
        trusts=_windows_trusts,
        complete=_windows_trusts,
        import_=_import_windows,
        browser=_same_as_system("trusted (Windows certificate store)"),
    ),
}


def _store(system: str) -> TrustStore:
    """Other Unix systems use the Linux anchors and NSS, as before."""
    return TRUST_STORES.get(system, TRUST_STORES["Linux"])


def describe(ctx: AppContext, *, system: Optional[str] = None) -> dict:
    """Status fields for the TLS block. Missing file keeps the historical wording."""
    path = ctx.paths.ingress_ca
    if not path.is_file():
        return {
            "ingress_ca_file": "not saved",
            "browser_trust": "unknown (run aap-demo deploy or create)",
        }
    kind = system or platform.system()
    trusted = False
    try:
        trusted = system_trusts(ctx, path, system=kind)
    except OSError:
        trusted = False
    try:
        browser = _store(kind).browser(ctx, path, kind, trusted)
    except (OSError, ValueError):
        browser = "not trusted"
    return {
        "ingress_ca_file": str(path),
        "system_trust": "trusted" if trusted else "not trusted",
        "browser_trust": browser,
    }
