"""Per-drive SMART polling delegated to transient systemd system units.

The distribution's smartctl reads the disk. Its arguments and output location are
fixed here; the request selects a drive from the inventory, never a command or path.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

SMARTCTL = next((p for p in ("/usr/sbin/smartctl", "/usr/bin/smartctl") if os.access(p, os.X_OK)), None)


def device_links():
    """Prefer drive WWNs to enclosure identities or kernel names that can be reassigned."""
    result = {}
    for entry in sorted(Path("/dev/disk/by-id").glob("*"), key=lambda p: (not p.name.startswith("wwn-"), p.name)):
        if (re.fullmatch(r"(?:wwn-|ata-|nvme-eui\.|nvme-uuid\.)[A-Za-z0-9._+-]+", entry.name)
                and not re.search(r"-part\d+$", entry.name) and entry.is_block_device()):
            result.setdefault(str(entry.resolve()), str(entry))
    return result


def unit_name(link):
    key = hashlib.sha256(link.encode()).hexdigest()[:24]
    return f"happy-bot-smart-{os.getuid()}-{key}"


def active(unit):
    return Path("/run/systemd/transient", unit + ".timer").exists()


def reading(unit):
    path = Path("/run", unit, "health.json")
    try:
        stat = path.stat()
        started = Path("/run/systemd/transient", unit + ".timer").stat().st_mtime_ns
        if stat.st_uid == 0 and stat.st_mtime_ns >= started and 0 <= time.time() - stat.st_mtime < 150:
            return json.loads(path.read_bytes())
    except (OSError, ValueError):
        pass
    return {}


def command(link, enable):
    name = unit_name(link)
    if not enable:
        return ["/usr/bin/systemctl", "--system", "stop", name + ".timer", name + ".service"]
    return ["/usr/bin/systemd-run", "--system", "--unit=" + name, "--collect", "--on-active=1s",
            "--on-unit-inactive=60s", "--timer-property=AccuracySec=1s",
            f"--timer-property=BindsTo=user@{os.getuid()}.service", f"--timer-property=After=user@{os.getuid()}.service",
            "--property=Type=oneshot", "--property=TimeoutStartSec=20s",
            "--property=RuntimeDirectory=" + name, "--property=RuntimeDirectoryMode=0750",
            "--property=RuntimeDirectoryPreserve=yes", f"--property=Group={os.getgid()}",
            "--property=UMask=0027", "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
            "--property=ProtectHome=yes", "--property=ConditionPathExists=" + link,
            # systemd opens StandardOutput before creating RuntimeDirectory. Redirect
            # after setup, inside the root-owned directory. All arguments are positional.
            "--expand-environment=no", "/bin/sh", "-c",
            'exec "$@" > "$RUNTIME_DIRECTORY/health.json"', "smart-read",
            SMARTCTL, "-n", "standby", "-H", "-A", "-l", "error", "-j", link]


def change(link, enable):
    if not SMARTCTL or link not in device_links().values():
        raise ValueError("The drive or smartctl is no longer available. Refresh the drive list.")
    name = unit_name(link)
    if active(name) == enable:
        return
    args = command(link, enable)
    # Use an existing non-interactive sudo grant when available. Otherwise systemd
    # requests authorization through the desktop's polkit agent for this operation.
    if Path("/usr/bin/sudo").exists() and subprocess.run(
        ["/usr/bin/sudo", "-n", "-l", "--", *args], capture_output=True, timeout=5
    ).returncode == 0:
        attempt = subprocess.run(["/usr/bin/sudo", "-n", "--", *args], stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=30)
        if attempt.returncode == 0 or active(name) == enable:
            return
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    if result.returncode and active(name) != enable:
        raise ValueError(result.stderr.strip() or "Administrator authorization was declined.")
