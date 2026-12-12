"""Kubeconfig extraction and renaming, ported from ``cmd_kubeconfig``.

Bash performs the rename — the generic ``microshift``/``user`` names CRC ships
collide across clusters, so it renames them to a unique ``aap-demo`` context —
via a dozen individual ``kubectl config ...`` subcommands run against a
scratch ``KUBECONFIG``, including two uses of process substitution to decode
embedded cert/key data. This port does the equivalent
rewrite as a single in-memory dict edit (PyYAML is already a base dependency
for the config layer) instead: same outcome — one cluster/context/user named
``aap-demo`` — with no dependency on shell process substitution and far fewer
subprocess calls. Unlike bash, it keeps the cluster's CA and leaves TLS
verification on. ``kubectl config view`` is still
invoked once, against the raw extracted file, to validate it parses as a real
kubeconfig before rewriting it, mirroring bash's own validation step.
"""

from __future__ import annotations

import copy
import ctypes
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Mapping, Union

import yaml

from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError
from aap_demo.core.paths import kubeconfig_env_value
from aap_demo.exec import ssh as ssh_mod

CONTEXT_NAME = "aap-demo"
REMOTE_KUBECONFIG_PATH = "/var/lib/microshift/resources/kubeadmin/kubeconfig"


def extract_raw(runner: Any, key: Path) -> str:
    """Ports ``_infra_crc_get_kubeconfig`` (includes/infra-crc.sh:111).

    Bash falls back to copying a previously-saved aap-demo kubeconfig, then
    to CRC's own machine kubeconfig, if the SSH ``cat`` fails. Those
    fallbacks exist for when SSH itself is unavailable but an earlier
    extraction already succeeded; ``sync()``'s caller already requires the
    cluster to be running, so that fallback chain is not reproduced here.
    """
    result = ssh_mod.exec_remote(runner, key, "cat", REMOTE_KUBECONFIG_PATH, sudo=True)
    if not result.ok or not result.stdout.strip():
        raise AapDemoError(
            "Failed to extract kubeconfig",
            hint="OpenShift Local may still be initializing. Wait and retry.",
        )
    return result.stdout


def _rename(raw: Dict[str, Any]) -> Dict[str, Any]:
    data = copy.deepcopy(raw)
    clusters = data.get("clusters") or []
    contexts = data.get("contexts") or []
    users = data.get("users") or []

    if clusters:
        # Only the server and the CA are kept, so a proxy-url or tls-server-name
        # can't survive. The API certificate verifies against this CA for the
        # server name MicroShift writes here, so the name stays as it is.
        cluster_entry = clusters[0]
        cluster = cluster_entry.get("cluster") or {}
        authority = cluster.get("certificate-authority-data")
        if not authority:
            raise AapDemoError(
                "Extracted kubeconfig has no cluster CA",
                hint="OpenShift Local may still be initializing. Wait and retry.",
            )
        cluster_entry["name"] = CONTEXT_NAME
        cluster_entry["cluster"] = {
            "server": cluster.get("server"),
            "certificate-authority-data": authority,
        }
    if users:
        users[0]["name"] = CONTEXT_NAME
    if contexts:
        context_entry = contexts[0]
        context_entry["name"] = CONTEXT_NAME
        context_body = context_entry.setdefault("context", {})
        context_body["cluster"] = CONTEXT_NAME
        context_body["user"] = CONTEXT_NAME

    data["clusters"] = clusters
    data["contexts"] = contexts
    data["users"] = users
    data["current-context"] = CONTEXT_NAME
    return data


def _validate(runner: Any, raw_text: str) -> None:
    """Mirrors bash's ``KUBECONFIG=$tmp kubectl config view`` validation step."""
    with tempfile.TemporaryDirectory(prefix="aap-demo-kubeconfig-") as directory:
        path = write_private(Path(directory) / "kubeconfig", raw_text)
        result = runner.run(
            ["kubectl", "config", "view"], env={"KUBECONFIG": kubeconfig_env_value(path)}
        )
    if not result.ok:
        raise AapDemoError(
            "Extracted kubeconfig is invalid",
            hint="OpenShift Local may still be initializing. Wait and retry.",
        )


def write_private(destination: Path, text: str) -> Path:
    """Protect new credentials before writing them and replace the file atomically."""
    if destination.is_symlink():
        raise AapDemoError(
            f"Refusing to replace symlinked kubeconfig: {destination}",
            hint="Choose an explicit, resolved kubeconfig path.",
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates the file 0600 (O_EXCL, mode 0600) — there is no moment
    # at which it exists at the process umask.
    fd, tmp_name = tempfile.mkstemp(dir=str(destination.parent), prefix=".kubeconfig.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _prepare_windows_acl(Path(tmp_name), destination)
            handle.write(text)
        os.chmod(tmp_name, 0o600)  # explicit, and a no-op on POSIX
        os.replace(tmp_name, destination)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return destination


def _prepare_windows_acl(temporary: Path, destination: Path) -> None:
    """Set permissions before writing data and retain an existing file's DACL."""
    if os.name != "nt":
        return
    windows_dll = ctypes.windll  # type: ignore[attr-defined]
    advapi32 = windows_dll.advapi32
    kernel32 = windows_dll.kernel32
    dacl_security_information = 0x00000004
    security_descriptor = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    existing = destination.exists()
    if existing:
        result = advapi32.GetNamedSecurityInfoW(
            ctypes.c_wchar_p(str(destination)),
            1,
            dacl_security_information,
            None,
            None,
            ctypes.byref(dacl),
            None,
            ctypes.byref(security_descriptor),
        )
        if result:
            raise OSError(result, f"GetNamedSecurityInfoW failed for {destination}")
    elif not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        ctypes.c_wchar_p("D:P(A;;FA;;;OW)(A;;FA;;;SY)"),
        1,
        ctypes.byref(security_descriptor),
        None,
    ):
        raise ctypes.WinError()  # type: ignore[attr-defined]
    try:
        if not existing:
            present, defaulted = ctypes.c_int(), ctypes.c_int()
            if not advapi32.GetSecurityDescriptorDacl(
                security_descriptor,
                ctypes.byref(present),
                ctypes.byref(dacl),
                ctypes.byref(defaulted),
            ):
                raise ctypes.WinError()  # type: ignore[attr-defined]
        control, revision = ctypes.c_uint16(), ctypes.c_uint32()
        if not advapi32.GetSecurityDescriptorControl(
            security_descriptor, ctypes.byref(control), ctypes.byref(revision)
        ):
            raise ctypes.WinError()  # type: ignore[attr-defined]
        flags = dacl_security_information | (0x80000000 if control.value & 0x1000 else 0)
        result = advapi32.SetNamedSecurityInfoW(
            ctypes.c_wchar_p(str(temporary)), 1, ctypes.c_uint32(flags), None, None, dacl, None
        )
        if result:
            raise OSError(result, f"SetNamedSecurityInfoW failed for {temporary}")
    finally:
        kernel32.LocalFree(security_descriptor)


def render(raw_text: str) -> str:
    """The VM's kubeconfig as the ``aap-demo`` file this tool writes everywhere."""
    try:
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise AapDemoError("Extracted kubeconfig is invalid", hint=str(exc)) from exc
    if not isinstance(parsed, dict):
        raise AapDemoError("Extracted kubeconfig is invalid")
    return yaml.safe_dump(_rename(parsed), sort_keys=False)


def _fetch(runner: Any, key: Path, *, validate: bool = True) -> str:
    raw_text = extract_raw(runner, key)

    if validate:
        _validate(runner, raw_text)
    return render(raw_text)


def sync(runner: Any, *, key: Path, destination: Path, validate: bool = True) -> Path:
    """Ports ``cmd_kubeconfig``. Returns ``destination``."""
    return write_private(destination, _fetch(runner, key, validate=validate))


def default_kubeconfig_file(env: Union[Mapping[str, str], Path]) -> Path:
    """Match client-go's home-directory precedence for the default config."""
    if isinstance(env, Path):
        return env / ".kube" / "config"
    home = env.get("HOME")
    if os.name == "nt":
        drive = (
            env.get("HOMEDRIVE", "") + env.get("HOMEPATH", "")
            if env.get("HOMEDRIVE") and env.get("HOMEPATH")
            else None
        )
        profile = env.get("USERPROFILE")
        for candidate in (home, drive, profile):
            if candidate and (Path(candidate) / ".kube" / "config").is_file():
                return Path(candidate) / ".kube" / "config"
        candidates = [Path(value) for value in (home, profile, drive) if value]
        for directory in candidates:
            if directory.is_dir() and os.access(directory, os.W_OK):
                return directory / ".kube" / "config"
        home = (
            str(next((p for p in candidates if p.exists()), candidates[0])) if candidates else None
        )
    return Path(home or Path.home()) / ".kube" / "config"


def sync_local_context(ctx: AppContext, key: Path) -> Path:
    """Refresh the managed login and merge the context into the selected file."""
    managed = ctx.paths.kubeconfig
    selected = ctx.kubeconfig
    default = default_kubeconfig_file(ctx.env).resolve()
    shared = [selected] if selected != managed else []
    if managed.is_symlink():
        shared.append(managed)
    if default not in {path.resolve() for path in ctx.kubeconfig_files[1:]}:
        shared.append(default)
    text = _fetch(ctx.runner, key)
    fresh = yaml.safe_load(text)
    updates = {managed.resolve(): text}
    # Parse each shared file before replacing any file.
    for target in dict.fromkeys(path.resolve() for path in shared):
        updates[target] = _merged_context(fresh, target)
    for target, content in updates.items():
        try:
            write_private(target, content)
        except OSError as exc:
            raise AapDemoError(f"Could not save kubeconfig {target}", hint=str(exc)) from exc
    return managed


def materialize_current_context(ctx: AppContext, destination: Path) -> Path:
    """Write the merged current context as one private kubeconfig file."""
    select = [f"--context={ctx.kube_context}"] if ctx.kube_context else []
    result = ctx.runner.run(
        ["kubectl", "config", "view", *select, "--minify", "--flatten", "--raw"],
        env=ctx.kube_env(),
    )
    if not result.ok or not result.stdout.strip():
        raise AapDemoError(
            "Could not materialize the current kubeconfig context",
            hint=result.stderr.strip() or None,
        )
    return write_private(destination, result.stdout)


def activate_context(source: Path, target: Path) -> Path:
    """Install the ``aap-demo`` context into ``target`` and make it current.

    Other clusters, users, and contexts in ``target`` stay. A previous
    ``aap-demo`` entry is replaced, because the client certificate changes
    every time the cluster is recreated.
    """
    fresh = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(fresh, dict):
        raise AapDemoError("Extracted kubeconfig is invalid")
    target = target.resolve()
    return write_private(target, _merged_context(fresh, target))


def _merged_context(fresh: Dict[str, Any], target: Path) -> str:
    existing: Dict[str, Any] = {}
    if target.exists():
        try:
            # Windows PowerShell redirection can produce BOM-marked UTF-16.
            # PyYAML detects the encoding when given bytes, as kubectl does.
            loaded = yaml.safe_load(target.read_bytes())
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise AapDemoError(
                f"Cannot read {target}",
                hint="Fix that kubeconfig, or move it aside and run aap-demo kubeconfig again.",
            ) from exc
        if loaded is not None:
            if not isinstance(loaded, dict):
                raise AapDemoError(f"Cannot read {target}: expected a kubeconfig mapping")
            existing = loaded

    for key in ("clusters", "contexts", "users"):
        current = existing.get(key)
        if current is None:
            current = []
        if not isinstance(current, list) or any(not isinstance(entry, dict) for entry in current):
            raise AapDemoError(f"Invalid kubeconfig {target}: expected a list of {key}")
        kept = [entry for entry in current if entry.get("name") != CONTEXT_NAME]
        incoming = [entry for entry in (fresh.get(key) or []) if isinstance(entry, dict)]
        existing[key] = kept + incoming

    existing["apiVersion"] = existing.get("apiVersion") or "v1"
    existing["kind"] = existing.get("kind") or "Config"
    existing["current-context"] = CONTEXT_NAME
    return yaml.safe_dump(existing, sort_keys=False)
