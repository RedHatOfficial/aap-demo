"""Let CRI-O on the CRC VM pull images from the AAP registry route (ADR-049).

Job pods can use an EE that lives in Private Automation Hub, whose registry is
served on the gateway route. The image is pulled by CRI-O on the VM, not by a
pod, so neither the CoreDNS rewrite nor the AO ``hostAliases`` apply. Two
things stop the pull:

* ``*.nip.io`` resolves to ``127.0.0.1`` on the VM, which is the VM itself, so
  the connection is refused. ``/etc/hosts`` pins the route host to the ingress
  router instead.
* CRI-O does not trust the MicroShift ingress CA (``x509: certificate signed by
  unknown authority``). The CA goes into ``/etc/containers/certs.d/<host>/``,
  which CRI-O reads per registry, so verification stays on and the trust covers
  this one host only.

Both steps are idempotent. A VM that is already configured is left alone.
"""

from __future__ import annotations

from typing import Optional

from aap_demo.cluster import ingress_ca
from aap_demo.core.context import AppContext
from aap_demo.exec import kubectl
from aap_demo.exec import ssh as ssh_mod

ROUTER_SERVICE = "router-internal-default"
ROUTER_NAMESPACE = "openshift-ingress"
NIPIO_ROUTE_DOMAIN = "apps.127.0.0.1.nip.io"
CERTS_DIR = "/etc/containers/certs.d"
HOSTS_FILE = "/etc/hosts"

CHANGED = "CHANGED"
UNCHANGED = "UNCHANGED"

# awk programs run on the VM. ``h`` is the route host, ``ip`` the router address.
_AWK_COUNT_CURRENT = "$1==ip { for (i=2;i<=NF;i++) if ($i==h) n++ } END { print n+0 }"
_AWK_COUNT_ALL = "{ for (i=2;i<=NF;i++) if ($i==h) { n++; break } } END { print n+0 }"
_AWK_DROP_HOST = "{ for (i=2;i<=NF;i++) if ($i==h) next } 1"


def route_host(namespace: str) -> str:
    """The gateway route host, which also serves Hub's container registry."""
    return f"aap-{namespace}.{NIPIO_ROUTE_DOMAIN}"


def router_ip(ctx: AppContext) -> str:
    return kubectl.jsonpath(
        ctx.runner,
        "svc",
        ROUTER_SERVICE,
        "-n",
        ROUTER_NAMESPACE,
        path="{.spec.clusterIP}",
    )


def render_script(host: str, ip: str, ca_pem: Optional[str]) -> str:
    """Shell run as root on the VM. Prints ``CHANGED`` or ``UNCHANGED``.

    The host's ``/etc/hosts`` entry is rewritten when it is missing, wrong, or
    duplicated: the router ClusterIP changes whenever the cluster is recreated.
    ``/etc/hosts`` is rewritten in place so its inode survives.
    """
    lines = [
        "set -e",
        f"host={host}",
        f"ip={ip}",
        "changed=0",
        # Exactly one line names the host, and it carries the current address.
        f'matching=$(awk -v h="$host" -v ip="$ip" \'{_AWK_COUNT_CURRENT}\' {HOSTS_FILE})',
        f"total=$(awk -v h=\"$host\" '{_AWK_COUNT_ALL}' {HOSTS_FILE})",
        'if [ "$matching" != 1 ] || [ "$total" != 1 ]; then',
        "  tmp=$(mktemp)",
        f'  awk -v h="$host" \'{_AWK_DROP_HOST}\' {HOSTS_FILE} >"$tmp"',
        '  echo "$ip $host" >>"$tmp"',
        f'  cat "$tmp" >{HOSTS_FILE}',
        '  rm -f "$tmp"',
        "  changed=1",
        "fi",
    ]
    if ca_pem:
        body = ca_pem if ca_pem.endswith("\n") else ca_pem + "\n"
        lines += [
            f'dir={CERTS_DIR}/"$host"',
            'mkdir -p "$dir"',
            "ca=$(mktemp)",
            "cat >\"$ca\" <<'AAP_DEMO_CA_EOF'",
            body + "AAP_DEMO_CA_EOF",
            'if ! cmp -s "$ca" "$dir/ca.crt"; then',
            '  install -m 644 "$ca" "$dir/ca.crt"',
            "  changed=1",
            "fi",
            'rm -f "$ca"',
        ]
    lines += [
        f'if [ "$changed" = 1 ]; then echo {CHANGED}; else echo {UNCHANGED}; fi',
        "",
    ]
    return "\n".join(lines)


def configure(ctx: AppContext) -> bool:
    """Pin the route host and trust the ingress CA on the VM.

    Never fatal: a VM that cannot be reached (or an ingress that does not
    exist yet) is a warning, because create and deploy do not need this to
    finish. Returns True when the VM is configured.
    """
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        return False
    ip = router_ip(ctx)
    if not ip:
        ctx.console.warn(
            "Ingress router not found; the VM cannot pull images from the AAP registry route yet"
        )
        return False
    host = route_host(ctx.namespace)
    ca_pem = ingress_ca.fetch_cluster_ca(ctx)
    if ca_pem is None:
        ctx.console.warn(
            "Ingress CA not found; the VM will not trust the AAP registry route until it exists"
        )
    result = ssh_mod.exec_remote(
        ctx.runner, key, "bash", "-c", render_script(host, ip, ca_pem), sudo=True
    )
    if not result.ok:
        ctx.console.warn(
            "Could not configure the VM for the AAP registry route "
            f"(is CRC running? port {ssh_mod.CRC_SSH_PORT} open?)"
        )
        return False
    verdict = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    if verdict == CHANGED:
        ctx.console.progress(f"VM can pull images from {host}")
    elif verdict != UNCHANGED:
        ctx.console.warn("Unexpected response configuring the VM for the AAP registry route")
        return False
    return ca_pem is not None


def check(ctx: AppContext) -> Optional[bool]:
    """Read-only: True when the VM has the pin and the CA, None without an SSH key.

    A VM that cannot be reached reports False, like one that is not configured.
    """
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(ctx.env))
    if key is None:
        return None
    host = route_host(ctx.namespace)
    ip = router_ip(ctx)
    script = (
        f'grep -qE "(^|[[:space:]]){host}([[:space:]]|$)" {HOSTS_FILE} '
        f"&& test -s {CERTS_DIR}/{host}/ca.crt"
    )
    if ip:
        script = (
            f'grep -qE "^{ip}[[:space:]].*{host}" {HOSTS_FILE} && test -s {CERTS_DIR}/{host}/ca.crt'
        )
    result = ssh_mod.exec_remote(ctx.runner, key, "bash", "-c", script, sudo=True)
    return bool(result.ok)
