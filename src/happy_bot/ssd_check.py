"""Find the SSD volumes that could hold chat models and measure how fast each reads at random.

A chat model that keeps part of itself on disk (``ssd_offload`` in the starter catalog) is only as quick
as the drive's small random reads, so the storage screen offers this check before the user picks a folder.

``candidates`` reads ``lsblk`` and keeps mounted, writable volumes whose every backing disk is non-rotating
(a volume on device-mapper or several disks counts all of them); system mounts such as /boot and /var are
left out unless the models already live there. ``check`` (storage_routes.py ``POST /storage/ssds``) adds each
candidate's free space and its median speed over five passes of 2,048 direct 16 KiB reads, and marks the
fastest as recommended. ``current_is_ssd`` only identifies the medium and runs no test (setup_options.py).

``read_speed`` writes one temporary 64 MiB file of random bytes in the candidate folder (random so that
compression and sparse files cannot flatter the result), reads it with O_DIRECT to bypass the page cache,
and removes it; no existing file is opened. It blocks for a few seconds per drive, on the caller's thread.
One check runs at a time (``_check_lock``); a second request is refused rather than queued. A drive whose
filesystem refuses direct reads is listed with a problem instead of a speed.
"""
import json
import mmap
import os
from pathlib import Path
import random
import statistics
import subprocess
import tempfile
import threading
import time

from . import download_storage as storage

SAMPLE_BYTES = 64 * 1024**2
_check_lock = threading.Lock()


def read_speed(directory):
    block = 16384
    blocks = SAMPLE_BYTES // block
    # Random data avoids compression and sparse-file shortcuts. Direct reads bypass Linux's page cache.
    with tempfile.TemporaryFile(dir=directory) as sample:
        for _ in range(block * blocks // 1024**2):
            sample.write(os.urandom(1024**2))
        sample.flush()
        os.fsync(sample.fileno())
        fd = os.open(f"/proc/self/fd/{sample.fileno()}", os.O_RDONLY | os.O_DIRECT)
        try:
            with mmap.mmap(-1, block) as buffer:
                rng = random.Random(42)
                rates = []
                for _ in range(5):
                    order = rng.sample(range(blocks), 2048)
                    began = time.monotonic()
                    for index in order:
                        if os.preadv(fd, [buffer], index * block) != block:
                            raise OSError("Incomplete read")
                    rates.append(len(order) * block / (time.monotonic() - began) / 1e6)
                return round(statistics.median(rates), 1)
        finally:
            os.close(fd)


def candidates(devices, current_path):
    """Identify mounted volumes by their physical backing disks, including device-mapper stacks."""
    volumes = {}
    ssds = {}
    volume_ids = {}
    current_directory = storage._existing(current_path)
    current_mount = storage._mount(current_directory)[0]
    home_mount = storage._mount(Path.home())[0]
    system = ("/boot", "/efi", "/tmp", "/var", "/root", "/usr", "/opt")

    def visit(node, disk):
        for mount in node.get("mountpoints") or []:
            if mount and mount.startswith("/") and (mount == current_mount or not any(
                    mount == p or mount.startswith(p + "/") for p in system)):
                volumes.setdefault(mount, set()).add(disk["name"])
                volume_ids[mount] = node["name"]
        for child in node.get("children", []):
            visit(child, disk)

    for disk in devices:
        if disk["type"] != "disk" or disk["name"].startswith(("zram", "ram")):
            continue
        if disk["rota"] is False:
            ssds[disk["name"]] = (disk.get("model") or disk["name"]).strip()
        visit(disk, disk)

    represented = set()
    rows = []
    seen = set()
    for mount, disks in sorted(volumes.items(), key=lambda item: (item[0] != current_mount, item[0])):
        if not disks.issubset(ssds):
            continue
        current = mount == current_mount
        if current:
            directory = current_directory
        elif mount == home_mount:
            directory = Path.home()
        else:
            directory = Path(mount)
        if not os.access(directory, os.W_OK | os.X_OK):
            continue
        folder = directory / f"HappyBot-{os.getuid()}"
        if not current and (folder.is_symlink() or not storage.inspect(str(folder))["ok"]):
            continue
        identity = volume_ids[mount]
        if identity in seen:
            continue
        seen.add(identity)
        represented.update(disks)
        rows.append(dict(name=" + ".join(ssds[k] for k in sorted(disks)), mount=mount, current=current,
                         directory=directory, folder="" if current else str(folder)))
    rows.extend(dict(name=ssds[key], mount="", problem="No writable mounted volume") for key in ssds.keys() - represented)
    return rows


def block_devices():
    return json.loads(subprocess.check_output(
        ["lsblk", "--json", "-o", "NAME,TYPE,MODEL,ROTA,MOUNTPOINTS"], timeout=10))["blockdevices"]


def current_is_ssd(location):
    try:
        return any(row.get("current") for row in candidates(block_devices(), location))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return False


def check(server):
    if not _check_lock.acquire(blocking=False):
        raise ValueError("A drive check is already running.")
    try:
        location = storage.local_chat_folder(server.settings)
        devices = block_devices()
        rows = candidates(devices, location)
        for row in rows:
            directory = row.pop("directory", None)
            if directory is None:
                continue
            try:
                row["free"] = storage._free(directory)
                if row["free"] < SAMPLE_BYTES:
                    row["problem"] = "Too little space for the speed test"
                else:
                    row["mbps"] = read_speed(directory)
            except OSError:
                row["problem"] = "Direct read test unavailable"
        rows.sort(key=lambda row: (-row.get("mbps", 0), row["name"]))
        if rows and rows[0].get("mbps"):
            rows[0]["recommended"] = True
        return rows
    finally:
        _check_lock.release()
