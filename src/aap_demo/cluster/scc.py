"""SCC grants for every service account in the namespace.

Ports ``_grant_sccs``. Two implementations, kept
because they are not equivalent: ``oc adm policy add-scc-to-group`` and a
``kubectl`` fallback that creates a ClusterRoleBinding named
``system:openshift:scc:<scc>:<ns>``. ``diagnose`` already has to recognize
both, so collapsing them here would silently change
what a fresh deploy leaves behind on a machine without ``oc``.

*Three* shapes have to be recognized, though, not two — see
:func:`shared_binding_name` for the one a live MicroShift 4.22 cluster
actually produces, which bash knows nothing about.

Both grants are attempted even when the first fails, matching bash: it sets
``_rc=1`` and keeps going rather than returning early, so a user who is
missing only ``privileged`` still gets ``anyuid`` and sees both fix hints.
"""

from __future__ import annotations

import platform
import shutil
from typing import Callable, List, Optional

from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError

#: The two SCCs, in the order bash grants them.
#: Per ADR-012, in single-node MicroShift local development environments,
#: both anyuid and privileged are required at the namespace ServiceAccount
#: level for AAP operator and OLM bundle unpack init containers.
SCCS = ("anyuid", "privileged")


def group_for(namespace: str) -> str:
    return f"system:serviceaccounts:{namespace}"


def binding_name(scc: str, namespace: str) -> str:
    """The fallback path's ClusterRoleBinding name."""
    return f"system:openshift:scc:{scc}:{namespace}"


def _grant_with_oc(ctx: AppContext, namespace: str, oc: str) -> List[str]:
    failed: List[str] = []
    for scc in SCCS:
        result = ctx.runner.run(
            [oc, "adm", "policy", "add-scc-to-group", scc, group_for(namespace)]
        )
        if result.ok:
            continue
        failed.append(scc)
        ctx.console.failure(f"Failed to grant {scc} SCC to namespace {namespace}")
        # Bash captures stderr into stdout (``2>&1``) and echoes it verbatim.
        detail = (result.stderr or result.stdout or "").strip()
        ctx.console.out(f"  oc output: {detail}")
        ctx.console.out(
            f"  Fix manually: oc adm policy add-scc-to-group {scc} {group_for(namespace)}"
        )
    return failed


def _grant_with_kubectl(ctx: AppContext, namespace: str) -> List[str]:
    ctx.console.out("  'oc' not found — granting SCCs via kubectl...")
    failed: List[str] = []
    for scc in SCCS:
        name = binding_name(scc, namespace)
        if ctx.runner.run(["kubectl", "get", "clusterrolebinding", name]).ok:
            continue
        created = ctx.runner.run(
            [
                "kubectl",
                "create",
                "clusterrolebinding",
                name,
                f"--clusterrole=system:openshift:scc:{scc}",
                f"--group={group_for(namespace)}",
            ]
        )
        if not created.ok:
            failed.append(scc)
            ctx.console.failure(f"Failed to create ClusterRoleBinding for {scc} SCC")
    return failed


def _failed_grants(
    ctx: AppContext,
    namespace: Optional[str],
    which: Callable[[str], Optional[str]],
) -> List[str]:
    ns = namespace or ctx.namespace
    oc = which("oc")
    if oc is not None:
        return _grant_with_oc(ctx, ns, oc)
    return _grant_with_kubectl(ctx, ns)


def grant_namespace_sccs(
    ctx: AppContext,
    namespace: Optional[str] = None,
    *,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> bool:
    """Ports ``_grant_sccs`` — returns False where bash returned ``_rc=1``."""
    return not _failed_grants(ctx, namespace, which)


def require_namespace_sccs(
    ctx: AppContext,
    namespace: Optional[str] = None,
    *,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> None:
    """Grant both SCCs, then stop when one was refused.

    Both grants are still attempted. The error names every SCC that failed.
    """
    failed = _failed_grants(ctx, namespace, which)
    if not failed:
        return
    ns = namespace or ctx.namespace
    names = " and ".join(failed)
    raise AapDemoError(
        f"Failed to grant {names} SCC to namespace {ns}",
        hint="Run the command printed above, then retry.",
    )


def oc_env_path(
    ctx: AppContext, *, which: Callable[[str], Optional[str]] = shutil.which
) -> Optional[str]:
    """Ports the ``crc oc-env`` PATH prepend in ``setup_namespace``.

    Ask for a known format so CRC can return its bundled client path without
    detecting the shell that launched aap-demo.
    """
    if which("oc") is not None or which("crc") is None:
        return None
    if platform.system() == "Windows":
        shell, assignment, separator = "powershell", "$Env:PATH", ";"
    else:
        shell, assignment, separator = "bash", "export PATH", ":"
    result = ctx.runner.run(["crc", "oc-env", "--shell", shell])
    if not result.ok:
        return None
    for line in result.stdout.splitlines():
        name, _, value = line.partition("=")
        if name.strip() != assignment:
            continue
        candidate = value.strip().strip('"').partition(separator)[0]
        if candidate:
            return candidate
    return None


def shared_binding_name(scc: str) -> str:
    """The name a modern ``oc adm policy add-scc-to-group`` actually creates.

    Found on a live MicroShift 4.22 cluster during live validation, and it
    is a *third* shape neither bash's grant paths nor ``cmd_diagnose``'s two
    detections know about. ``oc`` no longer edits the SCC object's ``groups``
    list (``kubectl get scc anyuid -o jsonpath='{.groups}'`` still reports only
    ``system:cluster-admins`` after a successful grant). Instead it appends the
    group to the subjects of one cluster-wide ClusterRoleBinding per SCC::

        system:openshift:scc:anyuid -> [system:serviceaccounts:<ns>, …]

    which is neither ``.groups`` nor the per-namespace
    ``system:openshift:scc:<scc>:<ns>`` the kubectl fallback creates.
    A ``diagnose`` that checks only the first two reports a
    false "SCCs not granted" on this cluster.
    """
    return f"system:openshift:scc:{scc}"


def grant_present(ctx: AppContext, scc: str, namespace: Optional[str] = None) -> bool:
    """True when the group holds ``scc`` by *any* of the three grant shapes."""
    import json

    ns = namespace or ctx.namespace
    group = group_for(ns)

    groups = ctx.runner.run(["kubectl", "get", "scc", scc, "-o", "jsonpath={.groups}"])
    if groups.ok and group in groups.stdout:
        return True

    if ctx.runner.run(["kubectl", "get", "clusterrolebinding", binding_name(scc, ns)]).ok:
        return True

    shared = ctx.runner.run(
        ["kubectl", "get", "clusterrolebinding", shared_binding_name(scc), "-o", "json"]
    )
    if not shared.ok:
        return False
    try:
        document = json.loads(shared.stdout or "{}")
    except ValueError:
        return False
    return any(subject.get("name") == group for subject in (document.get("subjects") or []))


__all__: List[str] = [
    "SCCS",
    "binding_name",
    "grant_namespace_sccs",
    "require_namespace_sccs",
    "grant_present",
    "group_for",
    "oc_env_path",
    "shared_binding_name",
]
