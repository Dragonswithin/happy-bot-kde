"""System info for Happy Bot's System info view: live readings, short history, programs, stopping one.

The start screen's optional "System info" button opens a view meant to replace System Monitor for
everyday use (SystemInfoView.qml). This module gives it its data, read from ``/proc``, ``/sys`` and,
for NVIDIA graphics, ``nvidia-smi``, all with the user's own permissions:

- ``History`` keeps the last ``HISTORY_SAMPLES`` seconds of the readings the mascot's sampler
  already takes once a second (``system_sensors.SensorSampler``: CPU load and temperature, available
  memory, network speeds); the daemon feeds it from the same tick, so the graphs cost no extra
  sampling. It lives in memory only.
- ``overview(history)``: the processor (model, cores, load now and over time, temperature, load
  averages), memory and swap, each graphics card (AMD/Intel through sysfs: busy share, video and
  shared memory, temperature; NVIDIA through ``nvidia-smi``), each real disk's space (a ZFS pool,
  whose mount source is a pool name rather than a ``/dev`` path, is listed by that name with its
  layout and health from ``zpool`` and ``/proc/spl/kstat/zfs``), the network
  link carrying the default route and its speeds, the battery (charge, charging, time left), and
  how long the computer has been on. A part that cannot be read is left out or ``None``.
- ``Programs.top(sort)``: the running programs using the most CPU (their share of all cores between
  this look and the previous one, like System Monitor) or memory (resident), with name, pid, user and
  whether they are the user's own. The first look after a pause has no CPU share yet (0).
- ``stop(pid)``: asks one of the user's own programs to quit (``SIGTERM``, as closing it would),
  refusing other users' programs, Happy Bot's own daemon, and the desktop's shell and window manager
  (``PROTECTED``), whose loss would take the desktop down.

Every function is quick (milliseconds) and safe to call from request threads.
"""

from __future__ import annotations

import collections
import os
import platform
import pwd
import re
import shutil
import signal
import subprocess
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from . import system_sensors

HISTORY_SAMPLES = 300  # seconds of graph
REAL_FILESYSTEMS = {"ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "vfat", "exfat", "ntfs", "ntfs3", "zfs", "bcachefs"}
PROTECTED = {"plasmashell", "kwin_wayland", "kwin_x11", "ksmserver", "systemd", "Xwayland", "startplasma-wayland",
             "plasma_session", "kded6", "dbus-daemon", "pipewire", "wireplumber"}
PROGRAMS_LISTED = 25
ZFS_KSTAT = Path("/proc/spl/kstat/zfs")
ZFS_SECTIONS = {"logs", "cache", "spares", "special", "dedup"}


class StopError(RuntimeError):
    """The program was not stopped; the message says why."""


class History:
    """The last ``HISTORY_SAMPLES`` readings, fed once a second by the daemon's sensor sampler."""

    def __init__(self, size: int = HISTORY_SAMPLES) -> None:
        self._lock = threading.Lock()
        self._samples: collections.deque[dict[str, Any]] = collections.deque(maxlen=size)
        self._hardware = collections.deque(maxlen=size)
        self._last_disk_counters: dict[str, int] = {}

    def hardware(self, gpus: list[dict[str, Any]], disk_counters: dict[str, int]) -> dict[str, Any]:
        """Track GPU load and disk throughput during live overview polling."""
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._hardware[-1][0] if self._hardware else None
            if elapsed is None or elapsed >= 0.75:
                if elapsed is not None and elapsed > 5:
                    self._hardware.clear()
                    elapsed = None
                rates = {disk: (count - self._last_disk_counters[disk]) / elapsed
                         for disk, count in disk_counters.items()
                         if elapsed and disk in self._last_disk_counters and count >= self._last_disk_counters[disk]}
                self._last_disk_counters = disk_counters
                loads = {gpu["id"]: gpu["busy_percent"] for gpu in gpus}
                self._hardware.append((now, loads, rates, time.time()))
            return {
                "hardware_times": [sample[3] for sample in self._hardware],
                "gpu": {gpu["id"]: [loads.get(gpu["id"]) for _, loads, _, _ in self._hardware] for gpu in gpus},
                "disk": [sum(rates.values()) if rates else None for _, _, rates, _ in self._hardware],
                "disk_by_device": {disk: [rates.get(disk) for _, _, rates, _ in self._hardware] for disk in disk_counters},
            }

    def add(self, readings: dict[str, Any]) -> None:
        sample = {key: readings.get(key) for key in ("cpu_percent", "cpu_c", "high_c", "available_memory_percent",
                                                     "receive_bytes_per_second", "send_bytes_per_second")}
        with self._lock:
            self._samples.append({"time": time.time(), **sample})

    def samples(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._samples)

    def clear(self) -> None:
        with self._lock:
            self._samples.clear()
            self._hardware.clear()
            self._last_disk_counters.clear()


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _number(path: Path) -> int | None:
    value = _text(path)
    return int(value) if re.fullmatch(r"-?\d+", value) else None


def memory_info() -> dict[str, int]:
    values = {}
    for line in _text(Path("/proc/meminfo")).splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            values[key] = int(parts[0]) * 1024
    return values


@lru_cache(maxsize=1)
def cpu_model() -> str:
    for line in _text(Path("/proc/cpuinfo")).splitlines():
        if line.startswith("model name"):
            return line.partition(":")[2].strip()
    return ""


_gpu_names: dict[str, str] = {}


def _gpu_name(device: Path) -> str:
    slot = os.path.basename(os.path.realpath(device))
    if slot not in _gpu_names:
        name = ""
        if shutil.which("lspci"):
            try:
                out = subprocess.run(["lspci", "-mm", "-s", slot], capture_output=True, text=True, timeout=3).stdout
                fields = re.findall(r'"([^"]*)"', out)
                name = fields[2] if len(fields) > 2 else ""
            except (OSError, subprocess.TimeoutExpired):
                pass
        # "Strix Halo [Radeon Graphics / Radeon 8050S Graphics / Radeon 8060S Graphics]": the marketing name
        # is the last one in the brackets; the code name before them means little to people.
        marketed = re.search(r"\[([^\]]*)\]", name)
        _gpu_names[slot] = (marketed.group(1).split("/")[-1].strip() if marketed else name.strip()) or "Graphics"
    return _gpu_names[slot]


def gpu_info(sys_root: Path = Path("/sys"), *, for_setup: bool = False) -> list[dict[str, Any]]:
    found = []
    for card in sorted((sys_root / "class/drm").glob("card[0-9]*")):
        if not card.name[4:].isdigit():
            continue
        device = card / "device"
        busy = _number(device / "gpu_busy_percent")
        if busy is None and not (for_setup and (device / "mem_info_vram_total").is_file()):
            continue
        temperature = None
        for hwmon in (device / "hwmon").glob("hwmon*"):
            milli = _number(hwmon / "temp1_input")
            temperature = milli / 1000 if milli is not None else temperature
        found.append({"id": "drm:" + card.name, "name": _gpu_name(device), "driver": (device / "driver").resolve().name,
                      "busy_percent": busy, "temp_c": temperature,
                      "memory_used": _number(device / "mem_info_vram_used"),
                      "memory_total": _number(device / "mem_info_vram_total"),
                      "shared_used": _number(device / "mem_info_gtt_used"),
                      "shared_total": _number(device / "mem_info_gtt_total")})
    if shutil.which("nvidia-smi"):
        try:
            fields = "uuid,name,utilization.gpu,temperature.gpu,memory.used,memory.total"
            if for_setup:
                fields += ",compute_cap,driver_version"
            out = subprocess.run(["nvidia-smi", "--query-gpu=" + fields, "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=3).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        for line in out.splitlines():
            parts = [part.strip() for part in line.split(",")]
            if len(parts) in (6, 8) and all(part.isdigit() for part in parts[4:6]):
                found.append({"id": parts[0], "name": parts[1], "driver": "nvidia",
                              "busy_percent": float(parts[2]) if parts[2].isdigit() else None,
                              "temp_c": float(parts[3]) if parts[3].isdigit() else None,
                              "memory_used": int(float(parts[4])) * 1024**2,
                              "memory_total": int(float(parts[5])) * 1024**2, "shared_used": None, "shared_total": None})
                if for_setup and len(parts) == 8:
                    found[-1].update(compute_cap=parts[6], driver_version=parts[7])
    return found


@lru_cache(maxsize=8)
def _zfs_layout(pool: str) -> str:
    """A pool's layout such as "RAIDZ1 · 4 drives", from ``zpool list -v`` (no root needed).

    Cached per pool because the layout only changes when drives are added or replaced; health is
    read fresh each time from ``ZFS_KSTAT`` instead. Empty when ``zpool`` is missing or fails.
    """
    zpool = shutil.which("zpool")
    if not zpool:
        return ""
    try:
        listing = subprocess.run([zpool, "list", "-H", "-v", "-o", "name", pool], capture_output=True,
                                 text=True, timeout=2, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    groups, drives, section = [], 0, ""
    for line in listing.splitlines()[1:]:
        name = line.strip()
        if name in ZFS_SECTIONS:
            section = name
        elif re.fullmatch(r"(mirror|raidz[123]?|draid[123]?)[-:].*", name):
            groups.append(name.split("-")[0].split(":")[0].upper())
        elif name and not section:
            drives += 1
    kinds = sorted(set(groups)) or ["stripe"]
    return f"{' + '.join(kinds)} · {drives} drive{'s' if drives != 1 else ''}"


def _zfs_disk(source: str, mount: str, usage: Any, kstat: Path | None = None) -> dict[str, Any]:
    """One mounted ZFS dataset, described by its pool: e.g. "ZFS RAIDZ1 · 4 drives · ONLINE"."""
    pool = source.split("/")[0]
    layout = _zfs_layout(pool)
    summary = " · ".join(part for part in ("ZFS " + layout if layout else "ZFS",
                                           _text((kstat or ZFS_KSTAT) / pool / "state")) if part)
    return {"mount": mount, "device": source, "filesystem": "zfs", "total": usage.total,
            "used": usage.total - usage.free, "label": pool, "model": summary, "raid": ""}


def _disks(mounts: Path = Path("/proc/mounts")) -> list[dict[str, Any]]:
    disks, seen = [], set()
    labels = {}
    for link in Path("/dev/disk/by-label").glob("*"):
        # udev escapes unsafe bytes in label symlink names (e.g. a space as \x20).
        decoded = re.sub(rb"\\x([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m[1].decode()), os.fsencode(link.name))
        labels[link.resolve()] = decoded.decode(errors="replace")
    for line in _text(mounts).splitlines():
        parts = line.split()
        # ZFS mounts name their dataset (e.g. "tank/media") instead of a /dev path.
        zfs = len(parts) >= 3 and parts[2] == "zfs" and not parts[0].startswith("/dev/")
        if len(parts) < 3 or parts[2] not in REAL_FILESYSTEMS or not (parts[0].startswith("/dev/") or zfs):
            continue
        mount = parts[1].replace("\\040", " ")
        if parts[0] in seen or mount.startswith(("/snap", "/boot", "/efi", "/var/lib/docker")):
            continue
        try:
            usage = shutil.disk_usage(mount)
        except OSError:
            continue
        seen.add(parts[0])
        if zfs:
            disks.append(_zfs_disk(parts[0], mount, usage))
            continue
        device = Path(parts[0]).resolve()
        block = (Path("/sys/class/block") / device.name).resolve()
        parent = block.parent if (block / "partition").exists() else block
        disks.append({"mount": mount, "device": parts[0], "filesystem": parts[2], "total": usage.total,
                      "used": usage.total - usage.free, "label": labels.get(device, ""),
                      "model": _text(parent / "device/model") or _text(parent / "device/name"),
                      "raid": _text(parent / "md/level")})
    return disks


def _hardware_inventory(sys_root: Path = Path("/sys")) -> dict[str, Any]:
    dmi = sys_root / "class/dmi/id"
    drives = []
    for block in sorted((sys_root / "block").glob("*")):
        device = block / "device"
        if not device.exists() or block.name.startswith("sr"):
            continue
        sectors = _number(block / "size")
        if not sectors:
            continue
        drives.append({
            "device": "/dev/" + block.name,
            "model": _text(device / "model") or _text(device / "name"),
            "total": sectors * 512,
            "rotational": _number(block / "queue/rotational"),
        })
    graphics = [
        _gpu_name(card / "device")
        for card in sorted((sys_root / "class/drm").glob("card*"))
        if re.fullmatch(r"card[0-9]+", card.name) and (card / "device").exists()
    ]
    return {
        "manufacturer": _text(dmi / "sys_vendor"),
        "model": _text(dmi / "product_name"),
        "board": _text(dmi / "board_name"),
        "firmware": _text(dmi / "bios_version"),
        "drives": drives,
        "graphics": graphics,
    }


def _zfs_counters(dataset: str, kstat: Path | None = None) -> int | None:
    """Bytes read plus written by one ZFS dataset, from its pool's ``objset-*`` kstats."""
    for objset in ((kstat or ZFS_KSTAT) / dataset.split("/")[0]).glob("objset-*"):
        fields = dict(line.split()[::2] for line in _text(objset).splitlines() if len(line.split()) == 3)
        if fields.get("dataset_name") == dataset and fields.get("nread", "").isdigit():
            return int(fields["nread"]) + int(fields.get("nwritten", "0"))
    return None


def _disk_counters(disks: list[dict[str, Any]], path: Path = Path("/proc/diskstats"),
                   kstat: Path | None = None) -> dict[str, int]:
    """Read plus written bytes for the block devices (or ZFS datasets) behind the displayed mounts."""
    counters = {}
    for disk in disks:
        if disk.get("filesystem") == "zfs" and (count := _zfs_counters(disk["device"], kstat)) is not None:
            counters[disk["device"]] = count
    devices = {Path(disk["device"]).resolve().name: disk["device"] for disk in disks if disk.get("filesystem") != "zfs"}
    for line in _text(path).splitlines():
        fields = line.split()
        if len(fields) >= 10 and fields[2] in devices and fields[5].isdigit() and fields[9].isdigit():
            # Linux diskstats always counts in 512-byte sectors.
            counters[devices[fields[2]]] = (int(fields[5]) + int(fields[9])) * 512
    return counters


def batteries(sys_root: Path = Path("/sys")) -> Iterator[dict[str, Any]]:
    """Present system batteries from sysfs; peripherals have their own charge indicator."""
    for supply in sorted((sys_root / "class/power_supply").glob("*")):
        if _text(supply / "type") != "Battery" or _text(supply / "scope") == "Device" or _number(supply / "present") == 0:
            continue
        percent = _number(supply / "capacity")
        if percent is not None and not 0 <= percent <= 100:
            percent = None
        status = _text(supply / "status")
        energy, power = _number(supply / "energy_now"), _number(supply / "power_now")
        full = _number(supply / "energy_full")
        hours = None
        if power and energy is not None:
            hours = (full - energy) / power if status == "Charging" and full else energy / power
        yield {"percent": percent, "status": status, "hours_left": round(hours, 1) if hours else None}


def _network() -> dict[str, Any]:
    interface = system_sensors.default_interface(_text(Path("/proc/net/route")) or None,
                                                 _text(Path("/proc/net/ipv6_route")) or None)
    return {"interface": interface or ""}


def _operating_system() -> dict[str, str]:
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        release = {}
    return {
        "name": release.get("PRETTY_NAME") or release.get("NAME") or platform.system(),
        "logo": release.get("LOGO") or (f"distributor-logo-{release['ID']}" if release.get("ID") else ""),
        "version": release.get("VERSION") or release.get("VERSION_ID", ""),
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "desktop": os.environ.get("XDG_CURRENT_DESKTOP", "").replace(":", " · "),
        "session": os.environ.get("XDG_SESSION_TYPE", ""),
    }


@lru_cache(maxsize=1)
def _last_restart() -> str:
    """Describe the previous boot's ending only when trusted journal entries identify it."""
    try:
        journal = subprocess.run(
            ["journalctl", "--boot=-1", "--lines=160", "--output=cat", "--no-pager", "--quiet",
             "_PID=1", "+", "_SYSTEMD_UNIT=systemd-logind.service", "+", "_TRANSPORT=kernel"],
            capture_output=True, text=True, errors="replace", timeout=1, check=True,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"

    for message in reversed(journal.stdout.casefold().splitlines()):
        if "kernel panic - not syncing:" in message:
            return "kernel_panic"
        if message.startswith(("reboot: restarting system", "reboot: system restart", "restarting system.")) or message in {
            "reached target reboot.", "reached target system reboot.", "the system will reboot now!",
            "the system is rebooting.", "rebooting.",
        }:
            return "reboot"
        if message.startswith(("reboot: power down", "powering off.")) or message in {
            "reached target power-off.", "reached target system power off.", "the system will power off now!",
            "the system is powering down.",
        }:
            return "poweroff"
    return "unknown"


def overview(history: History) -> dict[str, Any]:
    """Everything the System info view shows at the top (see the module docstring)."""
    samples = history.samples()
    latest = samples[-1] if samples else {}
    memory = memory_info()
    total, available = memory.get("MemTotal", 0), memory.get("MemAvailable", 0)
    load = _text(Path("/proc/loadavg")).split()[:3]
    uptime = _text(Path("/proc/uptime")).split()
    gpus, disks = gpu_info(), _disks()
    hardware = history.hardware(gpus, _disk_counters(disks))
    return {
        "cpu": {"model": cpu_model(), "cores": os.cpu_count() or 0, "percent": latest.get("cpu_percent"),
                "temp_c": latest.get("cpu_c"), "high_c": latest.get("high_c"),
                "load": [float(value) for value in load] if len(load) == 3 else []},
        "memory": {"total": total, "used": total - available, "swap_total": memory.get("SwapTotal", 0),
                   "swap_used": memory.get("SwapTotal", 0) - memory.get("SwapFree", 0)},
        "os": _operating_system(),
        "hardware": _hardware_inventory(),
        "gpus": gpus,
        "disks": disks,
        "network": {**_network(), "receive_bps": latest.get("receive_bytes_per_second"),
                    "send_bps": latest.get("send_bytes_per_second")},
        "battery": next((battery for battery in batteries() if battery["percent"] is not None), None),
        "uptime_seconds": float(uptime[0]) if uptime else None,
        "last_restart": _last_restart(),
        "history": {
            **hardware,
            "times": [sample["time"] for sample in samples],
            "cpu": [sample["cpu_percent"] for sample in samples],
            "memory": [None if sample["available_memory_percent"] is None else 100 - sample["available_memory_percent"]
                       for sample in samples],
            "receive": [sample["receive_bytes_per_second"] for sample in samples],
            "send": [sample["send_bytes_per_second"] for sample in samples],
            "temp": [sample["cpu_c"] for sample in samples],
        },
    }


class Programs:
    """The busiest programs; remembers each one's CPU time from the previous look to work out its share."""

    def __init__(self, proc_root: Path = Path("/proc")) -> None:
        self.proc = proc_root
        self._lock = threading.Lock()
        self._previous: dict[int, int] = {}
        self._previous_time = 0.0
        self._sample: list[dict[str, Any]] = []
        self._ticks = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        self._page = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
        self._users: dict[int, str] = {}

    def _user(self, uid: int) -> str:
        if uid not in self._users:
            try:
                self._users[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                self._users[uid] = str(uid)
        return self._users[uid]

    def _read(self) -> list[dict[str, Any]]:
        found = []
        for entry in self.proc.iterdir():
            if not entry.name.isdigit():
                continue
            stat = _text(entry / "stat")
            close = stat.rfind(")")
            if close < 0:
                continue
            fields = stat[close + 2:].split()
            if len(fields) < 22 or fields[0] == "Z":
                continue
            statm = _text(entry / "statm").split()
            uid = _owner(entry)
            if uid is None:
                continue
            cmdline = _text(entry / "cmdline").split("\0")[0]
            name = os.path.basename(cmdline) if cmdline and not cmdline.startswith("[") else stat[stat.find("(") + 1:close]
            found.append({"pid": int(entry.name), "name": name or stat[stat.find("(") + 1:close],
                          "cpu_ticks": int(fields[11]) + int(fields[12]),
                          "memory": int(statm[1]) * self._page if len(statm) > 1 else 0,
                          "uid": uid})
        return found

    def top(self, sort: str = "cpu", limit: int = PROGRAMS_LISTED, *, descending: bool | None = None) -> list[dict[str, Any]]:
        """Sort programs by CPU usage, resident memory, or username before applying the row limit."""
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._previous_time
            # Sorting or two open views can request the same sample in quick succession.
            if not self._sample or not 0 <= elapsed < 0.5:
                self._sample = self._read()
                cores = os.cpu_count() or 1
                fresh = 0 < elapsed < 30
                for item in self._sample:
                    before = self._previous.get(item["pid"])
                    used = item["cpu_ticks"] - before if fresh and before is not None else 0
                    item["cpu_percent"] = round(max(0, used) / self._ticks / elapsed / cores * 100, 1) if fresh else 0.0
                    item["user"] = self._user(item["uid"])
                self._previous = {item["pid"]: item["cpu_ticks"] for item in self._sample}
                self._previous_time = now
            keys = {
                "cpu": lambda item: (item["cpu_percent"], item["memory"], -item["pid"]),
                "memory": lambda item: (item["memory"], item["cpu_percent"], -item["pid"]),
                "user": lambda item: (item["user"].casefold(), item["name"].casefold(), item["pid"]),
            }
            reverse = sort != "user" if descending is None else descending
            ranked = sorted(self._sample, key=keys.get(sort, keys["cpu"]), reverse=reverse)[:limit]
        mine = os.getuid()
        return [{"pid": item["pid"], "name": item["name"], "cpu_percent": item["cpu_percent"], "memory": item["memory"],
                 "user": item["user"], "mine": item["uid"] == mine,
                 "protected": item["name"] in PROTECTED} for item in ranked]


def _owner(entry: Path) -> int | None:
    """The real user id of the process at ``entry`` (its status file's owner can be root for a program
    with extra capabilities, such as KWin)."""
    for line in _text(entry / "status").splitlines():
        if line.startswith("Uid:"):
            parts = line.split()
            return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    return None


def stop(pid: int, proc_root: Path = Path("/proc")) -> str:
    """Ask the user's own program ``pid`` to quit (see the module docstring); raises ``StopError``."""
    entry = proc_root / str(pid)
    uid = _owner(entry)
    if uid is None:
        raise StopError("That program is no longer running.")
    stat = _text(entry / "stat")
    name = stat[stat.find("(") + 1:stat.rfind(")")] if "(" in stat else str(pid)
    cmdline = _text(entry / "cmdline").split("\0")[0]
    shown = os.path.basename(cmdline) if cmdline else name
    if uid != os.getuid():
        raise StopError(f"{shown} belongs to another user ({uid}), so Happy Bot cannot stop it.")
    if pid == os.getpid() or name in PROTECTED or shown in PROTECTED:
        raise StopError(f"{shown} keeps the desktop or Happy Bot running, so it is not stopped from here.")
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError as error:
        raise StopError(f"{shown} has already stopped.") from error
    except PermissionError as error:
        raise StopError(f"{shown} may not be stopped by you.") from error
    return f"Asked {shown} to quit."
