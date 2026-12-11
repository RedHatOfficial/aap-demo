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
import os
import tempfile
from pathlib import Path
from typing import Any, Dict

import yaml

from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError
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
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as tmp:
        tmp.write(raw_text)
        tmp_path = tmp.name
    try:
        result = runner.run(["kubectl", "config", "view"], env={"KUBECONFIG": tmp_path})
    finally:
        Path(tmp_path).unlink(missing_ok=True)
    if not result.ok:
        raise AapDemoError(
            "Extracted kubeconfig is invalid",
            hint="OpenShift Local may still be initializing. Wait and retry.",
        )


def write_private(destination: Path, text: str) -> Path:
    """Write ``text`` to ``destination`` so it is never world-readable.

    Ports bash's ``mktemp`` + ``chmod 600`` + ``mv``:
    the file is created 0600 *before* any content is written and then renamed
    into place, so cluster-admin credentials never exist at the process umask,
    not even for the instant between ``write_text`` and ``chmod``.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates the file 0600 (O_EXCL, mode 0600) — there is no moment
    # at which it exists at the process umask.
    fd, tmp_name = tempfile.mkstemp(dir=str(destination.parent), prefix=".kubeconfig.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp_name, 0o600)  # explicit, and a no-op on POSIX
        os.replace(tmp_name, destination)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return destination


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


def default_kubeconfig_file(home: Path) -> Path:
    """The file ``oc`` and ``kubectl`` read when ``KUBECONFIG`` is unset."""
    return home / ".kube" / "config"


def sync_local_context(ctx: AppContext, key: Path) -> Path:
    """Refresh the managed oc login and select the demo context in the user's files."""
    managed = ctx.paths.kubeconfig
    selected = ctx.kubeconfig
    home = Path(ctx.env.get("HOME") or Path.home())
    default = default_kubeconfig_file(home)
    shared = [default]
    if selected != managed:
        shared.append(selected)
    if managed.is_symlink():
        shared.append(managed)

    text = _fetch(ctx.runner, key)
    fresh = yaml.safe_load(text)
    updates = {managed.resolve(): text}
    # Resolve aliases and check every shared file before replacing any of them.
    for target in dict.fromkeys(path.resolve() for path in shared):
        updates[target] = _merged_context(fresh, target)
    for target, content in updates.items():
        try:
            write_private(target, content)
        except OSError as exc:
            raise AapDemoError(f"Could not save kubeconfig {target}", hint=str(exc)) from exc
    return default


def activate_context(source: Path, target: Path) -> Path:
    """Install the ``aap-demo`` context into ``target`` and make it current.

    Other clusters, users, and contexts in ``target`` stay. A previous
    ``aap-demo`` entry is replaced, because the client certificate changes
    every time the cluster is recreated.
    """
    fresh = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(fresh, dict):
        raise AapDemoError("Extracted kubeconfig is invalid")
    return write_private(target.resolve(), _merged_context(fresh, target))


def _merged_context(fresh: Dict[str, Any], target: Path) -> str:
    existing: Dict[str, Any] = {}
    if target.exists():
        try:
            loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise AapDemoError(
                f"Cannot read {target}",
                hint="Fix that kubeconfig, or move it aside and run aap-demo kubeconfig again.",
            ) from exc
        if loaded is not None and not isinstance(loaded, dict):
            raise AapDemoError(f"Invalid kubeconfig {target}: expected a mapping")
        existing = loaded or {}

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
