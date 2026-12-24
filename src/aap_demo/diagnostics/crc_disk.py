"""The "CRC disk usage" section of ``aap-demo diagnose`` (issue #287).

Reports what ``~/.crc`` holds - total size, cache, logs, machines - whether
or not CRC is running, the free disk space under it, and the cached bundles
that no installed CRC, VM, or requested version uses. Read-only: it reports
and names the ``rm`` command; it never deletes anything itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Set, Tuple

from aap_demo.core.paths import display_path, user_home
from aap_demo.infra import crc as infra_crc
from aap_demo.infra import crc_disk as infra_disk
from aap_demo.infra import ocp_version


@dataclass
class DiskProbe:
    """What the section reads. Every field is injectable so tests stay off the real disk."""

    home: Path
    usage: Callable[[], infra_disk.DirUsage]
    free_bytes: Callable[[], Optional[int]]
    in_use: Callable[[], Optional[Set[str]]]
    dir_limit_bytes: int
    min_free_bytes: int

    @classmethod
    def live(cls, ctx: Any) -> "DiskProbe":
        home = user_home(ctx.env)

        def collect_in_use() -> Optional[Set[str]]:
            return infra_disk.in_use_versions(
                home,
                crc_version_output=infra_disk.crc_version_output(ctx.runner),
                requested=[infra_crc.requested_version(ctx), ocp_version.requested(ctx)],
            )

        return cls(
            home=home,
            usage=lambda: infra_disk.collect(home),
            free_bytes=lambda: infra_disk.free_disk_bytes(home),
            in_use=collect_in_use,
            dir_limit_bytes=infra_disk.dir_limit_bytes(ctx.env),
            min_free_bytes=infra_disk.min_free_bytes(ctx.env),
        )


@dataclass
class DiskFindings:
    """What the section reported, for tests and callers that want the facts."""

    exists: bool
    total_bytes: int
    unused: Tuple[infra_disk.BundleFile, ...] = ()
    over_limit: bool = False
    low_free: bool = False


def check(probe: DiskProbe, rec: Any) -> DiskFindings:
    """Fill the "CRC disk usage" section. Never raises; never deletes."""
    rec.start("CRC disk usage")
    usage = probe.usage()
    home = probe.home
    crc_dir = display_path(usage.crc_dir, home)
    if not usage.exists:
        rec.info(f"No {crc_dir} directory yet; nothing to measure")
        return DiskFindings(exists=False, total_bytes=0)

    rec.info(
        f"{crc_dir} uses {infra_disk.format_bytes(usage.total_bytes)}: "
        f"{infra_disk.format_bytes(usage.cache_bytes)} cache, "
        f"{infra_disk.format_bytes(usage.log_bytes)} logs, "
        f"{infra_disk.format_bytes(usage.machines_bytes)} machines"
    )

    over_limit = probe.dir_limit_bytes > 0 and usage.total_bytes > probe.dir_limit_bytes
    if over_limit:
        rec.warn(
            f"{crc_dir} is over the {infra_disk.format_bytes(probe.dir_limit_bytes)} "
            f"limit ({infra_disk.DIR_LIMIT_ENV})"
        )

    free = probe.free_bytes()
    low_free = probe.min_free_bytes > 0 and free is not None and free < probe.min_free_bytes
    if free is None:
        rec.info("Could not read the free disk space")
    elif low_free:
        rec.warn(
            f"Only {infra_disk.format_bytes(free)} free where {crc_dir} lives; "
            f"below the {infra_disk.format_bytes(probe.min_free_bytes)} floor "
            f"({infra_disk.MIN_FREE_ENV})"
        )
    else:
        rec.ok(f"{infra_disk.format_bytes(free)} free where {crc_dir} lives")

    unused = infra_disk.unused_bundles(usage, probe.in_use())
    for bundle in unused:
        rec.warn(
            f"Unused bundle {display_path(bundle.path, home)} "
            f"({infra_disk.format_bytes(bundle.bytes)}): no installed CRC, VM, or "
            "requested version uses it"
        )
    if unused:
        rec.info(
            "To free this space: "
            + infra_disk.remove_command([bundle.path for bundle in unused], home)
        )
    return DiskFindings(
        exists=True,
        total_bytes=usage.total_bytes,
        unused=unused,
        over_limit=over_limit,
        low_free=low_free,
    )
