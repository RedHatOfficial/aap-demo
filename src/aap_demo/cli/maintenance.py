"""Standalone host and cluster maintenance commands."""

from __future__ import annotations

import argparse
import re
import shutil

from aap_demo.addons.ao import wiring
from aap_demo.addons.common.kube import read_object
from aap_demo.cluster import coredns, ingress_ca, subscription
from aap_demo.core import prompts
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, UsageError
from aap_demo.core.output import render
from aap_demo.exec import ssh


def trust_ca(ctx: AppContext, args: argparse.Namespace) -> int:
    if not ctx.config.get("trust.install_ca"):
        raise UsageError("Certificate trust is disabled. Enable trust.install_ca to repair it.")
    if not ingress_ca.install(ctx):
        raise AapDemoError(
            "Ingress CA repair did not finish.",
            hint="Check the router certificate and the trust-store messages above.",
        )
    result = ingress_ca.describe(ctx)
    render(
        ctx.console,
        result,
        output=ctx.output,
        text=lambda: "\n".join(f"{k}: {v}" for k, v in result.items()),
    )
    return 0


def wire(ctx: AppContext, args: argparse.Namespace) -> int:
    # A failed Kubernetes request must not be mistaken for an empty cluster.
    read_object(ctx, "namespace", ctx.namespace)
    route = read_object(ctx, "route", "aap", namespace=ctx.namespace)
    if route:
        subscription.ensure(
            ctx,
            route=route["spec"]["host"],
            password=wiring._secret(ctx, "aap-admin-password", ctx.namespace),
            auto_attach_subscription=args.auto_attach_subscription,
        )
    if ctx.config.get("crc.preset") == "microshift" and coredns.needs_configuration(
        coredns.read_corefile(ctx)
    ):
        if not coredns.configure(ctx):
            raise AapDemoError("Could not restore the MicroShift route DNS rewrite.")
    session = wiring.wire(ctx, ctx.namespace)
    # Product Demos keeps its existing installer and wiring boundary.
    enabled = ctx.config.get("addons.enabled", [])
    if any(n.startswith(("product-demo-", "product-demos")) for n in enabled):
        from aap_demo.addons import shell

        env = shell._legacy_environment(ctx)
        env.update(ctx.kube_env())
        shell._wire(ctx, env)
    result = {"ao": "configured" if session else "absent", "aap": "present" if route else "absent"}
    render(
        ctx.console,
        result,
        output=ctx.output,
        text=lambda: f"Addon wiring complete. AAP {result['aap']}, AO {result['ao']}.",
    )
    return 0


def _crc_setting(ctx: AppContext, name: str) -> str:
    r = ctx.runner.run(["crc", "config", "get", name])
    raw = (r.stdout + "\n" + r.stderr).strip()
    if f"Configuration property '{name}' is not set" in raw:
        return ""
    match = re.search(rf"^{re.escape(name)}\s*:\s*(\d+)\s*$", raw, re.M)
    if not r.ok or not match:
        raise AapDemoError(f"Cannot read CRC {name}.")
    return match[1]


def storage(ctx: AppContext, args: argparse.Namespace) -> int:
    disk = int(ctx.config.get("crc.disk_gb"))
    pv = int(ctx.config.get("crc.pv_size_gb"))
    change = args.disk is not None
    if change:
        disk = args.disk
        pv = args.pv if args.pv is not None else pv
    elif (
        not ctx.quiet
        and not ctx.assume_yes
        and ctx.output not in {"json", "yaml"}
        and prompts.can_ask(ctx.env)
    ):
        try:
            disk = int(input(f"CRC disk in GB [{disk}]: ").strip() or disk)
            pv = int(input(f"Persistent volume pool in GB [{pv}]: ").strip() or pv)
        except ValueError as exc:
            raise UsageError("Storage sizes must be whole numbers.") from exc
        change = True
    if change:
        if not 15 <= pv < disk or disk < 31:
            raise UsageError(
                "CRC requires at least 31 GB of disk and 15 GB of PV storage. "
                "The PV pool must be smaller than the disk."
            )
        ctx.config.set("crc.disk_gb", disk)
        ctx.config.set("crc.pv_size_gb", pv)
        settings = {"disk-size": disk, "persistent-volume-size": pv} if shutil.which("crc") else {}
        previous = {name: _crc_setting(ctx, name) for name in settings}
        applied = []
        try:
            for name, value in settings.items():
                if previous[name] == str(value):
                    continue
                if not ctx.runner.run(["crc", "config", "set", name, str(value)]).ok:
                    raise AapDemoError(f"CRC rejected {name}={value}.")
                applied.append(name)
            ctx.config.save()
        except (AapDemoError, OSError):
            for name in reversed(applied):
                old = previous[name]
                argv = ["set", name, old] if old else ["unset", name]
                if not ctx.runner.run(["crc", "config", *argv]).ok:
                    ctx.console.warn(f"Could not restore CRC {name}. Check crc config view.")
            raise
    exists = ssh.crc_machines_dir(ctx.env).is_dir()
    message = f"CRC disk: {disk} GB\nPersistent volume pool: {pv} GB"
    if exists:
        message += "\nThe current VM keeps its disk. Saved sizes take effect on the next create."
    render(
        ctx.console,
        {"disk_gb": disk, "pv_size_gb": pv, "existing_vm": exists},
        output=ctx.output,
        text=lambda: message,
    )
    return 0
