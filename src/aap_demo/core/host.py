"""What this computer has to give a VM: CPUs, memory, and swap.

One code path for every platform. Each fact is read the same way everywhere it
can be; an operating system gets its own reader only where the common one does
not exist there. A value that cannot be read is 0, and callers treat 0 as
unknown rather than as a small host.
"""

from __future__ import annotations

import os
import platform
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

HostResources = Tuple[int, int]

MB = 1024 * 1024


def cpu_count() -> int:
    """Logical CPUs. ``os.cpu_count`` reads them on every platform."""
    return os.cpu_count() or 0


def _sysconf_memory_mb() -> int:
    """Physical memory through POSIX ``sysconf``: Linux and macOS."""
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return 0
    if pages <= 0 or page_size <= 0:
        return 0
    return pages * page_size // MB


def _windows_memory_mb() -> int:
    """Physical memory through ``GlobalMemoryStatusEx``; Windows has no ``sysconf``.

    ``ullTotalPhys`` leaves out memory the firmware or an integrated GPU keeps,
    so it can be lower than the installed RAM. It is what a Hyper-V VM can get.
    """
    import ctypes
    from ctypes import wintypes

    class MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatusEx()
    status.dwLength = ctypes.sizeof(MemoryStatusEx)
    try:
        ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return 0
    return int(status.ullTotalPhys) // MB if ok else 0


def _linux_swap_mb() -> int:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return 0
    for line in meminfo.read_text(encoding="utf-8").splitlines():
        if line.startswith("SwapTotal:"):
            return int(line.split()[1]) // 1024
    return 0


#: Where the common reader does not exist. Any other system uses ``sysconf``.
MEMORY_READERS: Dict[str, Callable[[], int]] = {"Windows": _windows_memory_mb}

#: Swap a VM can lean on. Only Linux: macOS manages its own, and Hyper-V
#: cannot page guest memory to the host's page file.
SWAP_READERS: Dict[str, Callable[[], int]] = {"Linux": _linux_swap_mb}


def memory_mb(system: Optional[str] = None) -> int:
    reader = MEMORY_READERS.get(system or platform.system(), _sysconf_memory_mb)
    return reader()


def swap_mb(system: Optional[str] = None) -> int:
    reader = SWAP_READERS.get(system or platform.system())
    return reader() if reader is not None else 0


def resources(system: Optional[str] = None) -> HostResources:
    """``(cpus, memory_mb)``. Either is 0 when it cannot be read."""
    return cpu_count(), memory_mb(system)


__all__ = [
    "MEMORY_READERS",
    "SWAP_READERS",
    "HostResources",
    "cpu_count",
    "memory_mb",
    "resources",
    "swap_mb",
]
