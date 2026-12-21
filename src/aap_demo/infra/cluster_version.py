"""The OpenShift or MicroShift version the connected cluster reports.

``crc status`` describes the OpenShift Local VM on this machine, which is not
always the cluster the kubeconfig points at: CRC can be stopped, out of date,
or simply a different cluster. Version decisions (the minimum check, the
operator catalog index) read the cluster itself first and use ``crc status``
only when the cluster does not answer.
"""

from __future__ import annotations

import re
from typing import Any

from aap_demo.exec import kubectl

_VERSION_RE = re.compile(r"\d+\.\d+(?:\.\d+)?")


def _version(text: str) -> str:
    match = _VERSION_RE.match(text.strip())
    return match.group(0) if match else ""


def cluster_version(runner: Any) -> str:
    """``4.22.24`` from the connected cluster, or empty when it does not say.

    MicroShift publishes ``kube-public/microshift-version``; OpenShift has the
    ``clusterversion/version`` resource, which MicroShift lacks.
    """
    microshift = kubectl.jsonpath(
        runner, "configmap", "microshift-version", "-n", "kube-public", path="{.data.version}"
    )
    if _version(microshift):
        return _version(microshift)
    return _version(
        kubectl.jsonpath(runner, "clusterversion", "version", path="{.status.desired.version}")
    )


def installed_version(runner: Any) -> str:
    """The cluster's version, falling back to ``crc status`` when the cluster is silent."""
    from aap_demo.infra import crc as infra_crc

    return cluster_version(runner) or infra_crc.openshift_version(runner)


__all__ = ["cluster_version", "installed_version"]
