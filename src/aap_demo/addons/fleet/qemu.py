"""Manage local QEMU guests with per-node disks, SSH keys, and NoCloud seeds."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import io
import json
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import yaml

from aap_demo.addons.common.controller import Controller
from aap_demo.core import prompts
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AddonError
from aap_demo.core.output import render

OWNER = "Managed by aap-demo host-QEMU Fleet"
INDEX = re.compile(r"(?:aap-fleet-)?node-([1-9][0-9]*)\Z")


def arch() -> str:
    name = platform.machine().lower()
    if name in ("arm64", "aarch64"):
        return "aarch64"
    if name in ("x86_64", "amd64"):
        return "x86_64"
    raise AddonError(f"Unsupported QEMU architecture {name}.")


def _requirements() -> tuple:
    try:
        filelock = importlib.import_module("filelock")
        psutil = importlib.import_module("psutil")
        pycdlib = importlib.import_module("pycdlib")
    except ImportError as exc:
        raise AddonError(
            "Host-QEMU Fleet needs the qemu extra.",
            hint="For pipx, run: pipx inject aap-demo psutil pycdlib filelock",
        ) from exc
    return filelock, psutil, pycdlib


def _digest(file: Path) -> str:
    checksum = hashlib.sha256()
    with file.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def _base(ctx: AppContext, root: Path, image: str) -> Path:
    path = root / "base.qcow2"
    if path.is_file() and not image:
        return path
    image = image or ctx.env.get("FLEET_IMAGE", "") or ctx.env.get("FLEET_IMAGE_URL", "")
    checksum = ctx.env.get("FLEET_IMAGE_SHA256", "").lower()
    if not image and not ctx.quiet and not ctx.assume_yes and prompts.can_ask(ctx.env):
        image = input("Local QCOW2 path or image URL (Enter for CentOS Stream 9): ").strip()
        default = True
    else:
        default = ctx.env.get("FLEET_DOWNLOAD_IMAGE", "").lower() == "true"
    if not image and default:
        cpu = arch()
        directory = f"https://cloud.centos.org/centos/9-stream/{cpu}/images/"
        name = f"CentOS-Stream-GenericCloud-9-latest.{cpu}.qcow2"
        listing = (
            urllib.request.urlopen(directory + "CHECKSUM", timeout=60).read(4_000_000).decode()
        )
        matches = re.findall(
            r"SHA256 \((CentOS-Stream-GenericCloud-9-[^/()\s]+\."
            + cpu
            + r"\.qcow2)\) = ([A-Fa-f0-9]{64})",
            listing,
        )
        if not matches:
            raise AddonError("CentOS did not publish a checksum for the Fleet image.")
        name, checksum = next(((n, h) for n, h in matches if n == name), sorted(matches)[-1])
        image = directory + name
    if not image:
        raise AddonError("Select a local QCOW2 with --image or set FLEET_DOWNLOAD_IMAGE=true.")
    if checksum and not re.fullmatch("[a-f0-9]{64}", checksum):
        raise AddonError("FLEET_IMAGE_SHA256 must be a SHA-256 digest.")
    cache = ctx.paths.addon_cache("fleet")
    cache.mkdir(parents=True, exist_ok=True)
    if image.startswith(("http://", "https://")):
        cached = cache / (hashlib.sha256(image.encode()).hexdigest() + ".qcow2")
        if not (cached.is_file() and checksum and _digest(cached) == checksum):
            try:
                with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
                    partial = Path(tmp.name)
                    with urllib.request.urlopen(image, timeout=90) as stream:
                        shutil.copyfileobj(stream, tmp)
                if checksum and _digest(partial) != checksum:
                    raise AddonError("Fleet image checksum mismatch.")
                partial.replace(cached)
            finally:
                if "partial" in locals():
                    partial.unlink(missing_ok=True)
        source = cached
    else:
        source = Path(image).expanduser().resolve()
        if not source.is_file() or (checksum and _digest(source) != checksum):
            raise AddonError("Local image is missing or its checksum does not match.")
    result = ctx.runner.run(["qemu-img", "info", "--output=json", str(source)])
    if not result.ok or json.loads(result.stdout).get("format") != "qcow2":
        raise AddonError("Fleet needs a QCOW2 cloud image.")
    if path.is_file():
        if _digest(source) != _digest(path):
            raise AddonError("This Fleet already has a different base disk. Use its saved image.")
    else:
        partial = root / "base.qcow2.tmp"
        shutil.copyfile(source, partial)
        partial.replace(path)
    return path


def _seed(module: Any, path: Path, name: str, public: str) -> None:
    iso = module.PyCdlib()
    iso.new(interchange_level=3, joliet=3, rock_ridge="1.09", vol_ident="cidata")
    texts = {
        "meta-data": yaml.safe_dump({"instance-id": name, "local-hostname": name}),
        "user-data": "#cloud-config\n"
        + yaml.safe_dump(
            {
                "users": [
                    {
                        "name": "ansible",
                        "sudo": "ALL=(ALL) NOPASSWD:ALL",
                        "ssh_authorized_keys": [public],
                    }
                ],
                "ssh_pwauth": False,
            }
        ),
    }
    for key, value in texts.items():
        raw = value.encode()
        iso.add_fp(
            io.BytesIO(raw),
            len(raw),
            iso_path="/" + key.replace("-", "_").upper() + ";1",
            rr_name=key,
            joliet_path="/" + key,
        )
    iso.write(str(path))
    iso.close()


def _port(ctx: AppContext, node: Path) -> int:
    meta = node / "meta"
    raw = ctx.env.get("FLEET_NODE_PORT_BASE", "2200")
    try:
        value = int(raw) + int(node.name[5:])
        if meta.is_file():
            for line in meta.read_text().splitlines():
                if line.startswith("PORT="):
                    value = int(line[5:])
                    break
        if not 1 <= value <= 65535:
            raise ValueError()
    except ValueError as exc:
        raise AddonError(f"Invalid SSH port for {node.name}.") from exc
    return value


def _legacy_node(node: Path) -> bool:
    meta = node / "meta"
    if not meta.is_file() or not (node / "disk.qcow2").is_file():
        return False
    values = dict(line.split("=", 1) for line in meta.read_text().splitlines() if "=" in line)
    return (
        values.get("HOSTNAME") == "aap-fleet-" + node.name and values.get("INDEX") == node.name[5:]
    )


def _node_paths(root: Path) -> list:
    return sorted(
        (
            p
            for p in root.glob("node-*")
            if INDEX.fullmatch(p.name)
            and p.is_dir()
            and not p.is_symlink()
            and ((p / "native").is_file() or _legacy_node(p))
        ),
        key=lambda p: int(p.name.split("-")[-1]),
    )


def _process(node: Path, psutil: Any) -> Any:
    pidfile = node / "qemu.pid"
    if not pidfile.is_file():
        return None
    try:
        process = psutil.Process(int(pidfile.read_text().strip()))
        args = process.cmdline()
        if process.status() == psutil.STATUS_ZOMBIE:
            return None
    except (ValueError, psutil.NoSuchProcess):
        return None
    except psutil.AccessDenied as exc:
        raise AddonError(f"Cannot verify the process for {node.name}.") from exc
    disk = str(node / "disk.qcow2")
    if not any(
        arg
        in ("file=" + disk + ",format=qcow2", "file=" + disk.replace(",", ",,") + ",format=qcow2")
        for arg in args
    ) or not Path(process.exe()).name.lower().startswith(("qemu-system-", "qemu-kvm")):
        raise AddonError(f"The saved PID for {node.name} belongs to another process.")
    return process


def _start(ctx: AppContext, node: Path, port: int, psutil: Any) -> None:
    if _process(node, psutil):
        return
    (node / "qemu.pid").unlink(missing_ok=True)
    cpu = arch()
    binary = shutil.which("qemu-system-" + cpu) or (
        "/usr/libexec/qemu-kvm" if Path("/usr/libexec/qemu-kvm").is_file() else ""
    )
    if not binary:
        raise AddonError(f"Install qemu-system-{cpu} and qemu-img on this host.")
    host = platform.system()
    accel = ctx.env.get("FLEET_QEMU_ACCEL") or {
        "Darwin": "hvf",
        "Linux": "kvm",
        "Windows": "whpx",
    }.get(host, "tcg")
    binary_path = Path(binary)
    machine = "virt" if cpu == "aarch64" else "q35"
    argv = [
        binary,
        "-accel",
        accel,
        "-M",
        machine,
        "-cpu",
        "max" if accel == "tcg" else ("qemu64" if accel == "whpx" else "host"),
        "-m",
        ctx.env.get("FLEET_NODE_MEM", "1024"),
        "-smp",
        ctx.env.get("FLEET_NODE_CPUS", "2"),
    ]
    if cpu == "aarch64":
        firmware = ctx.env.get("FLEET_QEMU_FIRMWARE", "")
        for path in (
            binary_path.resolve().parents[1] / "share/qemu/edk2-aarch64-code.fd",
            binary_path.parent / "share/edk2-aarch64-code.fd",
            Path("/usr/share/AAVMF/AAVMF_CODE.fd"),
            Path("/usr/share/edk2/aarch64/QEMU_EFI.fd"),
        ):
            if not firmware and path.is_file():
                firmware = str(path)
        if not firmware:
            raise AddonError("Set FLEET_QEMU_FIRMWARE to the AArch64 UEFI firmware.")
        argv.extend(["-bios", firmware])
    argv.extend(
        [
            "-drive",
            "file=" + str(node / "disk.qcow2").replace(",", ",,") + ",format=qcow2",
            "-drive",
            "file=" + str(node / "cloud-init.iso").replace(",", ",,") + ",format=raw,if=virtio",
            "-netdev",
            f"user,id=net0,hostfwd=tcp:0.0.0.0:{port}-:22",
            "-device",
            "virtio-net,netdev=net0",
            "-display",
            "none",
            "-serial",
            "file:" + str(node / "console.log"),
            "-pidfile",
            str(node / "qemu.pid"),
        ]
    )
    with (node / "qemu-error.log").open("ab") as log:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=host != "Windows",
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) if host == "Windows" else 0,
        )
    for _ in range(100):
        if proc.poll() is not None:
            raise AddonError(
                f"QEMU could not start {node.name}.", hint=f"See {node / 'qemu-error.log'}"
            )
        if (node / "qemu.pid").is_file() and _process(node, psutil):
            return
        time.sleep(0.1)
    proc.terminate()
    raise AddonError(f"QEMU did not create its PID file for {node.name}.")


def _inventory(
    ctx: AppContext, root: Path, nodes: list, *, remove: bool = False, purge: bool = False
) -> None:
    from aap_demo.cluster import preflight

    preflight.setup_kubeconfig(ctx)
    api = Controller(ctx)
    org = api.find("organizations", "Default")
    if not org:
        raise AddonError("Default AAP organization is missing.")
    inventory = api.find("inventories", "Fleet", organization=org["id"])
    if remove and not inventory:
        return
    if not inventory:
        inventory = api.request(
            "/inventories/",
            "POST",
            {"name": "Fleet", "organization": org["id"], "description": OWNER},
        )
    iid = inventory["id"]
    if not remove:
        machine = api.find("credential_types", "Machine")
        if not machine:
            raise AddonError("AAP Machine credential type missing.")
        cred = api.find("credentials", "Fleet SSH Key", organization=org["id"])
        if not cred:
            api.request(
                "/credentials/",
                "POST",
                {
                    "name": "Fleet SSH Key",
                    "description": OWNER,
                    "organization": org["id"],
                    "credential_type": machine["id"],
                    "inputs": {
                        "username": "ansible",
                        "ssh_key_data": (root / "ssh_key").read_text(),
                    },
                },
            )
    gateway = ctx.env.get("FLEET_HOST_GATEWAY_IP", "")
    if not gateway and not remove:
        if (root / "host_gateway_ip").is_file():
            gateway = (root / "host_gateway_ip").read_text().strip()
        else:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))
                gateway = probe.getsockname()[0]
    for node in nodes:
        index = int(node.name.split("-")[-1])
        name = f"aap-fleet-node-{index}"
        existing = api.find("hosts", name, inventory=iid)
        if existing and existing.get("description") != OWNER:
            legacy_vars = yaml.safe_load(existing.get("variables") or "{}")
            if not (
                _legacy_node(node)
                and not (node / "native").exists()
                and isinstance(legacy_vars, dict)
                and legacy_vars.get("ansible_user") == "ansible"
                and legacy_vars.get("ansible_port") == _port(ctx, node)
            ):
                raise AddonError(f"Refusing to change unrelated Controller host {name}.")
        if remove:
            if existing:
                api.request(f"/hosts/{existing['id']}/", "DELETE")
            continue
        api.ensure(
            "hosts",
            {
                "name": name,
                "inventory": iid,
                "enabled": True,
                "description": OWNER,
                "variables": yaml.safe_dump(
                    {
                        "ansible_user": "ansible",
                        "ansible_host": gateway,
                        "ansible_port": _port(ctx, node),
                    }
                ),
            },
            inventory=iid,
        )

    if purge and inventory.get("description") == OWNER:
        remaining = api.request(f"/inventories/{iid}/hosts/?page_size=1")
        if remaining.get("count") == 0:
            api.request(f"/inventories/{iid}/", "DELETE")
            credential = api.find("credentials", "Fleet SSH Key", organization=org["id"])
            if credential and credential.get("description") == OWNER:
                api.request(f"/credentials/{credential['id']}/", "DELETE")


def _stop(node: Path, psutil: Any) -> None:
    proc = _process(node, psutil)
    if proc is not None:
        proc.terminate()
        try:
            proc.wait(15)
        except psutil.TimeoutExpired:
            proc.kill()
            proc.wait(10)
    (node / "qemu.pid").unlink(missing_ok=True)


def run(ctx: AppContext, args: argparse.Namespace, action: str) -> int:
    locks, psutil, iso = _requirements()
    root = (ctx.paths.legacy_dir / "fleet").resolve()
    root.mkdir(parents=True, exist_ok=True)
    with locks.FileLock(str(root / ".native.lock"), timeout=30):
        nodes = _node_paths(root)
        if action == "list":
            rows = [
                {
                    "name": "aap-fleet-" + n.name,
                    "port": _port(ctx, n),
                    "running": bool(_process(n, psutil)),
                }
                for n in nodes
            ]
            render(
                ctx.console,
                rows,
                output=ctx.output,
                text=lambda: (
                    "\n".join(
                        f"{r['name']}  {r['port']}  {'running' if r['running'] else 'stopped'}"
                        for r in rows
                    )
                    or "No QEMU Fleet nodes."
                ),
            )
            return 0
        if action in ("remove", "disable", "destroy"):
            if action == "remove":
                target = args.name or "1"
                if target.isdecimal():
                    remove_count = int(target)
                    if remove_count < 1 or remove_count > len(nodes):
                        raise AddonError(
                            "Choose a removal count between 1 and the current node count."
                        )
                    nodes = nodes[-remove_count:]
                else:
                    match = INDEX.fullmatch(target)
                    if not match or (root / ("node-" + match[1])) not in nodes:
                        raise AddonError("Unknown host-QEMU Fleet node.")
                    nodes = [root / ("node-" + match[1])]
            registered = [
                n
                for n in nodes
                if (n / "registered").exists()
                or ((n / "meta").exists() and not (n / "native").exists())
            ]
            if registered:
                _inventory(
                    ctx, root, registered, remove=True, purge=action in {"destroy", "disable"}
                )
            for node in nodes:
                _stop(node, psutil)
                shutil.rmtree(node)
            if action in {"destroy", "disable"} and not any(root.glob("node-*")):
                (root / "base.qcow2").unlink(missing_ok=True)
            ctx.console.success(f"QEMU Fleet {action} completed.")
            return 0
        requested_count = getattr(args, "count", None)
        count = int(
            requested_count
            if requested_count is not None
            else (ctx.env.get("FLEET_NODE_COUNT", "2") if action == "enable" else 1)
        )
        if not 1 <= count <= 100:
            raise AddonError("Choose a Fleet node count between 1 and 100.")
        wait = int(ctx.env.get("FLEET_SSH_TIMEOUT", "120"))
        if wait < 0:
            raise AddonError("FLEET_SSH_TIMEOUT must be zero or a positive number of seconds.")
        base = _base(ctx, root, getattr(args, "image", "") or "")
        key = root / "ssh_key"
        if not key.exists():
            keygen = ctx.runner.run(
                ["ssh-keygen", "-t", "rsa", "-b", "3072", "-N", "", "-f", str(key)]
            )
            if not keygen.ok:
                raise AddonError("Could not generate Fleet SSH key.")
        public = (root / "ssh_key.pub").read_text().strip()
        selected = nodes if action == "enable" else []
        required = max(0, count - len(selected))
        for _ in range(required):
            index = next(i for i in range(1, 1001) if not (root / f"node-{i}").exists())
            node = root / f"node-{index}"
            node.mkdir()
            try:
                (node / "native").touch()
                disk = ctx.runner.run(
                    [
                        "qemu-img",
                        "create",
                        "-b",
                        str(base),
                        "-F",
                        "qcow2",
                        "-f",
                        "qcow2",
                        str(node / "disk.qcow2"),
                    ]
                )
                if not disk.ok:
                    raise AddonError("Could not create Fleet disk overlay.")
                _seed(iso, node / "cloud-init.iso", "aap-fleet-node-" + str(index), public)
            except Exception:
                shutil.rmtree(node)
                raise
            selected.append(node)
        for node in selected:
            index = int(node.name.split("-")[-1])
            _start(ctx, node, _port(ctx, node), psutil)
            pid = (node / "qemu.pid").read_text().strip()
            (node / "meta").write_text(
                f"INDEX={index}\nPORT={_port(ctx, node)}\nPID={pid}\n"
                f"HOSTNAME=aap-fleet-node-{index}\nSTATUS=running\n",
                encoding="utf-8",
            )
            if wait:
                deadline = time.monotonic() + wait
                while time.monotonic() < deadline:
                    try:
                        with socket.create_connection(
                            ("127.0.0.1", _port(ctx, node)), timeout=2
                        ) as sock:
                            if sock.recv(255).startswith(b"SSH-"):
                                break
                    except OSError:
                        pass
                    if not _process(node, psutil):
                        raise AddonError(f"{node.name} stopped before opening SSH.")
                    time.sleep(1)
                else:
                    raise AddonError(
                        f"Timed out waiting for SSH on {node.name}.",
                        hint=f"Inspect {node / 'console.log'} and rerun enable fleet.",
                    )
        if not getattr(args, "no_import", False):
            for node in selected:
                (node / "registered").touch()
            _inventory(ctx, root, selected)
        ctx.console.success(f"{len(selected)} QEMU Fleet node(s) started.")
        return 0
