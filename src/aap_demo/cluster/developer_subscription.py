"""Opt-in developer subscription lookup through the local AAP gateway."""

from __future__ import annotations

import getpass
import http.client
import json
import shutil
import sys
import warnings
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, Optional, Union

from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, PrerequisiteError
from aap_demo.core.output import is_structured
from aap_demo.core.secrets import SecretStore

LOGIN = "redhat-subscription-login"
CLEAR = "aap-demo config --clear-credentials"
INDIVIDUAL = "Red Hat Developer Subscription for Individuals"


def _login_store_hint(error: Exception) -> str:
    if sys.platform == "darwin" and "(-50" in str(error):
        return (
            "macOS Keychain returned Security error -50. Use Python 3.13 or earlier for native "
            "credential-store access; see docs/adr/048-developer-subscription.md for details."
        )
    if type(error).__name__ != "KeyringLocked":
        return "Unlock the credential store and try again."
    if sys.platform.startswith("linux"):
        if shutil.which("seahorse"):
            return (
                "Unlock the Linux Secret Service keyring with Passwords and Keys (Seahorse), "
                "or see the Subscription guide for CLI instructions."
            )
        return (
            "Unlock the Linux Secret Service keyring, or see the Subscription guide "
            "for CLI instructions."
        )
    if sys.platform == "darwin":
        return "Unlock your login keychain in Keychain Access, then try again."
    if sys.platform.startswith("win"):
        return "Sign in to Windows and unlock Credential Manager, then try again."
    return "Unlock the native credential store and try again."


@contextmanager
def _login_store(ctx: AppContext) -> Iterator[SecretStore]:
    # Backends can echo input in exception messages. Report only our own guidance.
    try:
        yield ctx.secrets.native()
    except PrerequisiteError:
        raise
    except Exception as exc:
        raise AapDemoError(
            "Could not access the Red Hat subscription login in the OS credential store.",
            hint=_login_store_hint(exc),
        ) from None


def clear_login(ctx: AppContext) -> None:
    with _login_store(ctx) as store:
        store.delete(LOGIN)


def _read_login(ctx: AppContext, read: Callable[[str], str]) -> Optional[Dict[str, str]]:
    if (
        ctx.assume_yes
        or ctx.quiet
        or is_structured(ctx.output)
        or not (sys.stdin.isatty() and sys.stdout.isatty())
    ):
        ctx.console.warn(
            "No saved Red Hat login. Run deploy --auto-attach-subscription in a terminal."
        )
        return None
    ctx.console.note("AAP keeps this login for subscription lookup and renewal.")
    ctx.console.note(
        "After a matching lookup, aap-demo saves the login in your OS credential store."
    )
    try:
        user = read("Red Hat username (Enter to skip): ").strip()
        if not user:
            return None
        # getpass can otherwise fall back to reading a password with echo enabled.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Red Hat password: ")
    except (EOFError, OSError, getpass.GetPassWarning):
        ctx.console.warn("Subscription skipped. A hidden password prompt was unavailable.")
        return None
    if not password:
        return None
    return {"subscriptions_username": user, "subscriptions_password": password}


def _saved_login(raw: str) -> Dict[str, str]:
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
    fields = {"subscriptions_username", "subscriptions_password"}
    if isinstance(value, dict) and value.keys() == fields:
        if all(isinstance(v, str) and v for v in value.values()):
            return value
    raise AapDemoError(f"The saved Red Hat login is unreadable. Run {CLEAR} and try again.")


def _developer_id(item: Any) -> Optional[Union[str, int]]:
    if not isinstance(item, dict) or item.get("valid_key") is not True:
        return None
    if item.get("product_name") != "Red Hat Ansible Automation Platform":
        return None
    # Username/password lookup can label even an Individuals subscription "enterprise".
    if item.get("license_type") != "developer" and item.get("subscription_name") != INDIVIDUAL:
        return None
    sub_id = item.get("subscription_id")
    if isinstance(sub_id, str) and sub_id.strip():
        return sub_id
    if type(sub_id) is int and sub_id > 0:
        return sub_id
    return None


def attach(ctx: AppContext, *, call: Callable[..., Any], read: Callable[[str], str]) -> None:
    try:
        with _login_store(ctx) as store:
            raw = store.get(LOGIN)
        login = _saved_login(raw) if raw is not None else _read_login(ctx, read)
        if login is None:
            return
        try:
            status, options = call(endpoint="subscriptions/", body=json.dumps(login).encode())
        except (OSError, http.client.HTTPException):
            ctx.console.warn("Developer subscription lookup failed due to a network error.")
            return
        if status != 200 or not isinstance(options, list):
            ctx.console.warn(f"AAP subscription lookup failed (HTTP {status}).")
            if raw is not None:
                ctx.console.note(f"To replace the saved login, run {CLEAR}.")
            return
        ids = {sub_id for item in options if (sub_id := _developer_id(item)) is not None}
        if len(ids) != 1:
            ctx.console.warn(
                "AAP must return exactly one eligible developer subscription. "
                "Choose a subscription in AAP Settings > Subscription or use a manifest."
            )
            return
        if raw is None:
            try:
                with _login_store(ctx) as store:
                    store.set(LOGIN, json.dumps(login))
            except AapDemoError:
                # A successful lookup already gave AAP the credentials. A local
                # keyring outage must not prevent attaching the selected license.
                ctx.console.warn("Could not save the Red Hat login locally.")
                ctx.console.note(
                    "Use config --clear-credentials after the credential store is available."
                )
    except AapDemoError as exc:
        ctx.console.warn(" ".join(filter(None, (exc.message, exc.hint))))
        return

    (sub_id,) = ids
    try:
        status, result = call(
            endpoint="attach/", body=json.dumps({"subscription_id": sub_id}).encode()
        )
    except (OSError, http.client.HTTPException):
        ctx.console.warn("Developer subscription attachment failed due to a network error.")
        return
    if status == 200 and _developer_id(result) == sub_id:
        ctx.console.checkpoint("Developer subscription attached.")
    else:
        ctx.console.warn(f"Could not confirm developer subscription attachment (HTTP {status}).")
