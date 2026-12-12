"""Read kernel sensors and drive-reported SMART health in the user's desktop session."""
import html
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import smart_access
from .system_sensors import _read

UDISKS = "org.freedesktop.UDisks2"
ROOT = "/org/freedesktop/UDisks2"
UNITS = {"temp": ("°C", 1000), "fan": ("RPM", 1), "in": ("V", 1000), "curr": ("A", 1000),
         "power": ("W", 1000000), "energy": ("J", 1000000), "humidity": ("% RH", 1000),
         "freq": ("MHz", 1000000)}
SMART_INTERVAL = 60


def _number(path):
    try:
        return int(_read(path) or "")
    except ValueError:
        return None


def _temp(raw):
    # Drivers can encode unused limits as absolute zero or unsigned sentinel values.
    return raw / 1000 if raw is not None and -273150 < raw < 1000000 else None


def _row(key, device, label, value, unit, low=None, high=None, critical=None, alarm=""):
    quantity = "temperature" if unit == "°C" else "reading"
    if not alarm and value is not None:
        if critical is not None and value >= critical:
            alarm = "Critical " + quantity
        elif high is not None and value >= high:
            alarm = "High " + quantity
        elif low is not None and value <= low:
            alarm = "Low " + quantity
    return dict(id=key, device=device, label=label, value=value, unit=unit, low=low, high=high,
                critical=critical, alarm=alarm)


def sensor_profile(driver, label, unit, *, framework_desktop=False):
    """Readable channel names and advisory alert levels when firmware supplies neither upper limit."""
    if driver in ("coretemp", "k10temp", "zenpower") and unit == "°C":
        # Tctl may include a cooling offset. Never assign a generic CPU limit
        # to it, a chiplet, or an unidentified processor.
        names = {"tctl": "CPU cooling control", "tdie": "CPU die temperature"}
        return names.get(label.casefold(), "CPU temperature"), None
    if driver == "amdgpu":
        names = {"edge": "GPU edge temperature", "junction": "GPU hot spot", "mem": "GPU memory temperature",
                 "vddgfx": "Graphics core voltage", "vddnb": "Northbridge voltage", "PPT": "Chip power",
                 "sclk": "Graphics core clock", "mclk": "Graphics memory clock"}
        return names.get(label, ""), (85, 95) if label == "edge" and unit == "°C" else None
    if driver == "nvme" and unit == "°C":
        if label == "Composite":
            return "Overall SSD temperature", (75, 85)
        return "Internal SSD temperature", None
    if driver.startswith("mt") and "_phy" in driver and unit == "°C":
        return "Wi-Fi adapter temperature", (80, 90)
    if driver.startswith("r8169") and unit == "°C":
        return "Ethernet adapter temperature", (80, 90)
    if driver == "acpitz":
        return "Firmware thermal zone", None
    if driver == "cros_ec" and framework_desktop and unit == "°C":
        # Framework Dogwood thermal.dtsi and Desktop mainboard interface schematic (thermal sensor sheet).
        names = {"mainboard_power@4d": "Mainboard power sensor (UTH1)",
                 "mainboard_memory@4d": "Memory area, underside (QTH1)",
                 "mainboard_ambient@4d": "Board ambient near CPU core power, top side (QTH2)",
                 "cpu@4c": "APU temperature", "cpu_virtual@4c": "Filtered APU temperature for fan control"}
        if label in names:
            return names[label], None
    if driver == "cros_ec":
        if unit == "RPM":
            return "Cooling fan speed", None
        return label.split("@")[0].replace("_", " ").capitalize(), None
    if driver.startswith("ucsi_source_psy") and unit in ("V", "A"):
        return ("USB-C supply voltage" if unit == "V" else "USB-C supply current"), None
    return "", None


def composite_advisory(row, model):
    # Samsung's 990 PRO datasheet specifies 0–70 °C by SMART temperature for the 4 TB model.
    if re.fullmatch(r"(?:Samsung SSD )?990 PRO(?: with Heatsink)? 4TB", model or "", re.I):
        row["advisory_high"] = 70
        row["starting_limits"] = None


def _amd_die_advisory(row, cpuinfo):
    """Use AMD's published Tjmax only for a known die reading without upper limits."""
    if row["high"] is not None or row["critical"] is not None:
        return
    # The model number matters. Never infer this from the chassis or processor family.
    names = {line.partition(":")[2].strip() for line in (_read(cpuinfo) or "").splitlines()
             if line.partition(":")[0].strip() == "model name"}
    if len(names) != 1:
        return
    match = re.fullmatch(r"AMD Ryzen AI Max(\+ 395| 385)(?: (?:w/|with) Radeon .+)?", names.pop(), re.I)
    if match:
        # AMD product specifications linked in docs/USAGE.md. This is an
        # operating limit, not a critical trip point reported by the chip.
        row["advisory_high"] = 100
        row["cpu_model"] = "AMD Ryzen AI Max" + match[1]
        row["friendly"] += f' ({row["cpu_model"]}, Tjmax {row["advisory_high"]} °C)'


def sensors(root=Path("/sys"), proc_root=Path("/proc")):
    rows = []
    dmi = root / "class/dmi/id"
    framework_desktop = (_read(dmi / "sys_vendor") == "Framework"
                         and _read(dmi / "product_name") == "Desktop (AMD Ryzen AI Max 300 Series)")
    for chip in sorted((root / "class/hwmon").glob("hwmon*")):
        driver = _read(chip / "name") or chip.name
        device = (chip / "device").resolve()
        model = _read(device / "model")
        name = f"{model} ({device.name})" if model else driver
        serial = _read(device / "serial")
        origin = serial or str(device if (chip / "device").exists() else chip.resolve().parent)
        for path in sorted(chip.glob("*_input")):
            match = re.fullmatch(r"([a-z]+)(\d+)_input", path.name)
            if not match or match[1] not in UNITS:
                continue
            prefix = path.name[:-6]
            unit, scale = UNITS[match[1]]
            label = _read(chip / (prefix + "_label")) or prefix
            value = _number(path)
            fault = _number(chip / (prefix + "_fault")) == 1
            if value is None and not fault:
                continue
            value = None if fault else value / scale
            alarm = "Sensor fault" if fault else ""
            if not alarm and any(_number(p) == 1 for p in chip.glob(prefix + "_*alarm")):
                alarm = "Hardware alarm"
            limits = {}
            if unit == "°C":
                for key, suffix in (("high", "max"), ("critical", "crit"), ("low", "min")):
                    limits[key] = _temp(_number(chip / (prefix + "_" + suffix)))
                if limits["low"] is None:
                    limits["low"] = _temp(_number(chip / (prefix + "_lcrit")))
            key = f"hwmon:{origin}/{driver}/{prefix}"
            if driver == "nvme" and serial and prefix == "temp1" and label == "Composite":
                key = "temperature:nvme:" + serial
            row = _row(key, name, label, value, unit, **limits, alarm=alarm)
            row["friendly"], row["starting_limits"] = sensor_profile(driver, label, unit, framework_desktop=framework_desktop)
            if driver in ("k10temp", "zenpower") and label.casefold() == "tdie" and unit == "°C":
                _amd_die_advisory(row, proc_root / "cpuinfo")
            if driver == "nvme" and label == "Composite" and unit == "°C":
                composite_advisory(row, model)
            if unit != "°C":
                # A reported operating range (e.g. USB negotiated voltage) is not itself an alarm.
                for key, suffix in (("low", "min"), ("high", "max"), ("critical", "crit")):
                    raw = _number(chip / (prefix + "_" + suffix))
                    if raw is not None:
                        row[key] = raw / scale
            rows.append(row)
    for zone in sorted((root / "class/thermal").glob("thermal_zone*")):
        value = _temp(_number(zone / "temp"))
        if value is None:
            continue
        limits = {}
        for trip in zone.glob("trip_point_*_type"):
            kind = _read(trip)
            limit = _temp(_number(trip.with_name(trip.name.removesuffix("_type") + "_temp")))
            if kind in ("hot", "critical") and limit is not None:
                key = "high" if kind == "hot" else "critical"
                limits[key] = min(limits.get(key, limit), limit)
        row = _row("thermal:" + str((zone / "device").resolve() if (zone / "device").exists() else zone.resolve()), _read(zone / "type") or "Thermal zone", zone.name, value, "°C", **limits)
        row["friendly"], row["starting_limits"] = sensor_profile(row["device"], zone.name, "°C")
        rows.append(row)
    return rows


def adjusted(row, rules):
    rule = rules.get(row["id"], {})
    mode = rule.get("mode", "recommended")
    raw = row["value"]
    limits = {key: row.get(key) for key in ("low", "high", "critical")}
    starter = row.get("starting_limits")
    suggested = bool(starter and limits["high"] is None and limits["critical"] is None
                     and (limits["low"] is None or limits["low"] <= starter[0]))
    if suggested:
        limits.update(high=starter[0], critical=starter[1])
    result = dict(row, raw=raw, recommended=limits, mode=mode, suggested=suggested, note=rule.get("note", ""))
    if suggested and mode == "recommended":
        result.update(_row(row["id"], row["device"], row["label"], raw, row["unit"], **limits, alarm=row["alarm"]))
    if mode == "ignore":
        result.update(value=None, alarm="", low=None, high=None, critical=None)
    elif mode == "custom":
        value = None if raw is None else raw + (rule.get("offset") or 0)
        result.update(_row(row["id"], row["device"], row["label"], value, row["unit"],
                           **{key: rule.get(key) for key in limits},
                           alarm="Sensor fault" if raw is None and row["alarm"] else ""))
    names = [row.get("friendly"), row["label"], result["note"]]
    result["display_name"] = " · ".join(dict.fromkeys(name for name in names if name))
    return result


def _json(command):
    try:
        result = subprocess.run(command, capture_output=True, timeout=4, stdin=subprocess.DEVNULL)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def _bus(path, interface, method, *args):
    data = _json(["busctl", "--system", "--allow-interactive-authorization=no", "--json=short",
                  "call", UDISKS, path, interface, method, *args]).get("data")
    return data[0] if data and isinstance(data[0], dict) else {}


def _values(props):
    return {key: prop["data"] for key, prop in props.items()}


def drive_health():
    objects = _bus(ROOT, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
    devices = {}
    for obj in objects.values():
        if UDISKS + ".Block" in obj and UDISKS + ".Partition" not in obj:
            block = _values(obj[UDISKS + ".Block"])
            devices[block["Drive"]] = os.fsdecode(bytes(block["Device"]).rstrip(b"\0"))
    # Keep physical disks visible when UDisks is absent or has no object for them.
    connected = set(devices.values())
    for disk in Path("/sys/block").glob("*"):
        block = "/dev/" + disk.name
        if (disk / "device").exists() and block not in connected:
            path = str(disk.resolve())
            devices[path] = block
            objects[path] = {UDISKS + ".Drive": {"Model": {"data": _read(disk / "device/model") or disk.name}}}
    links = smart_access.device_links()
    drives = []
    for path, obj in sorted(objects.items()):
        if UDISKS + ".Drive" not in obj:
            continue
        drive = _values(obj[UDISKS + ".Drive"])
        block = devices.get(path, "")
        label = drive.get("Model") or drive.get("Vendor") or "Disk"
        if block:
            label += f" ({Path(block).name})"
        link = links.get(block)
        unit = smart_access.unit_name(link) if link else None
        granted = bool(unit and smart_access.active(unit))
        access_note = ""
        updated = 0
        controller = UDISKS + ".NVMe.Controller"
        props = _values(obj.get(controller, obj.get(UDISKS + ".Drive.Ata", {})))
        known = bool(props.get("SmartUpdated")) and props.get("SmartEnabled", True)
        kelvin = props.get("SmartTemperature", 0)
        temp = round(kelvin - 273.15, 1) if known and kelvin > 0 else None
        high = critical = None
        issues = {}
        entries = None
        if known:
            for warning in props.get("SmartCriticalWarning", []):
                issues[warning.replace("_", " ")] = 1
            if props.get("SmartFailing"):
                issues["SMART failure predicted"] = 1
            for field, message in (("SmartNumAttributesFailing", "Failing attributes"),
                                   ("SmartNumBadSectors", "Bad sectors")):
                if props.get(field, 0) > 0:
                    issues[message] = props[field]
            status = props.get("SmartSelftestStatus", "")
            if "error" in status or "fatal" in status or "fail" in status:
                issues["Self-test " + status] = 1
            if controller in obj:
                attrs = _values(_bus(path, controller, "SmartGetAttributes", "a{sv}", "0"))
                if attrs.get("media_errors", 0):
                    issues["Media errors"] = attrs["media_errors"]
                entries = attrs.get("num_err_log_entries")
                if attrs.get("wctemp", 0) > 0:
                    high = round(attrs["wctemp"] - 273.15, 1)
                if attrs.get("cctemp", 0) > 0:
                    critical = round(attrs["cctemp"] - 273.15, 1)
        elif granted or (block and os.access(block, os.R_OK)):
            # Some USB bridges speak SAT but have no UDisks ATA interface. Do not wake sleeping disks.
            info = smart_access.reading(unit) if granted else _json(["smartctl", "-n", "standby", "-H", "-A", "-l", "error", "-j", block])
            passed = info.get("smart_status", {}).get("passed")
            known = isinstance(passed, bool)
            updated = info.get("local_time", {}).get("time_t", 0)
            if granted and not known:
                messages = info.get("smartctl", {}).get("messages", [])
                access_note = " ".join(m["string"] for m in messages if m.get("string")) or "Waiting for a SMART report."
            temperature = info.get("temperature", {})
            temp = temperature.get("current")
            high = temperature.get("op_limit_max")
            nvme = info.get("nvme_smart_health_information_log", {})
            if nvme.get("media_errors"):
                issues["Media errors"] = nvme["media_errors"]
            entries = nvme.get("num_err_log_entries", info.get("ata_smart_error_log", {}).get("summary", {}).get("count"))
            if passed is False:
                issues["SMART failure predicted"] = 1
            for attr in info.get("ata_smart_attributes", {}).get("table", []):
                if attr.get("id") in (5, 197, 198) and attr.get("raw", {}).get("value", 0) > 0:
                    issues[attr["name"].replace("_", " ")] = attr["raw"]["value"]
        temperature_id = ("temperature:nvme:" + drive["Serial"] if controller in obj and drive.get("Serial")
                          else "temperature:" + path)
        rotational = _number(Path("/sys/class/block") / Path(block).name / "queue/rotational") if block else None
        drives.append(dict(rotational=rotational, id=path, temperature_id=temperature_id, label=label, model=drive.get("Model", ""), known=known, temp=temp, issues=issues, error_entries=entries,
                           high=high, critical=critical, updated=updated or props.get("SmartUpdated", 0),
                           smart_link=link, access_granted=granted, access_note=access_note,
                           can_grant=bool(link and smart_access.SMARTCTL and not known and not granted)))
    return drives


def notify(title, message, urgency="critical"):
    try:
        return subprocess.run(["notify-send", "--app-name=Happy Bot", "--urgency=" + urgency, "--", title,
                               html.escape(message)], timeout=4, capture_output=True).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class HealthMonitor:
    def __init__(self, preferences):
        self.preferences = preferences
        self.latest = {"sensors": [], "drives": [], "sampled": False}
        self._raw_drives = []
        self._next_drive_check = 0
        self._warm_samples = {}
        self._sent = {}
        self._error_counts = {}

    def refresh_drives(self):
        self._next_drive_check = 0

    def snapshot(self):
        """Return one sample to the background sampler, reusing slower SMART reads between polls."""
        readings = sensors()
        now = time.monotonic()
        if now >= self._next_drive_check:
            self._raw_drives = drive_health()
            waiting = any(d.get("access_granted") and not d.get("known") for d in self._raw_drives)
            self._next_drive_check = now + (10 if waiting else SMART_INTERVAL)
        return {"readings": readings, "drives": self._raw_drives}

    def observe(self, readings, drives):
        prefs = self.preferences()
        rules = prefs.get("sensor_rules", {})
        channels = [adjusted(row, rules) for row in readings]
        by_id = {row["id"]: row for row in channels}
        reported_drives = []
        for drive in drives:
            item = dict(drive)
            if drive["temp"] is not None:
                key = drive.get("temperature_id", "temperature:" + drive["id"])
                row = by_id.get(key)
                if row is None:
                    raw = _row(key, drive["label"], "SMART", drive["temp"], "°C",
                                        high=drive["high"], critical=drive["critical"])
                    raw["friendly"] = "Drive temperature"
                    if drive.get("rotational") == 1:
                        raw["starting_limits"] = (50, 60)
                    elif drive.get("rotational") == 0:
                        raw["starting_limits"] = (70, 80)
                    composite_advisory(raw, drive.get("model"))
                    raw["smart_report_time"] = drive.get("updated", 0)
                    row = adjusted(raw, rules)
                    channels.append(row)
                item["temp"] = row["value"]
            reported_drives.append(item)
        warm_samples = {}
        now = time.monotonic()
        active = {}
        for row in channels:
            temperature = row["unit"] == "°C"
            enabled = prefs.get("notify_temperature", True) if temperature else row["mode"] == "custom"
            advisory = False
            if (enabled and row["mode"] == "recommended" and row.get("advisory_high") is not None
                    and row["value"] is not None and row["value"] > row["advisory_high"]):
                # SMART snapshots may reuse one cached report. Count elapsed time between fresh readings.
                smart = "smart_report_time" in row
                sample = row["smart_report_time"] if smart else now
                key = (row["id"], smart)
                start, previous = self._warm_samples.get(key, (sample, sample))
                max_gap = SMART_INTERVAL + 30 if smart else 30
                if sample < previous or sample - previous > max_gap:
                    start = sample
                if not smart or (sample and 0 <= time.time() - sample <= max_gap):
                    warm_samples[key] = (start, sample)
                    if sample - start >= 60 and not row["alarm"]:
                        advisory = True
                        row["alarm"] = f'Above {row["advisory_high"]} °C for one minute'
            if row["alarm"] and enabled:
                value = f' ({row["value"]:g} {row["unit"]})' if row["value"] is not None else ""
                title = "Temperature alert" if temperature else "Sensor alert"
                if advisory:
                    title = "CPU temperature advisory" if row.get("cpu_model") else "SSD temperature advisory"
                active[row["id"]] = (row["alarm"], title,
                                     f'{row["device"]} · {row["display_name"]}: {row["alarm"]}{value}',
                                     "normal" if advisory else "critical")
        self._warm_samples = warm_samples
        self.latest = {"sensors": channels, "drives": reported_drives, "sampled": True}
        for drive in drives:
            rule = rules.get("smart:" + drive["id"], {})
            enabled = prefs.get("notify_smart", True) and rule.get("enabled", True)
            temp_key = drive.get("temperature_id", "temperature:" + drive["id"])
            use_device_alarm = rules.get(temp_key, {}).get("mode", "recommended") == "recommended"
            for issue, count in drive["issues"].items():
                if enabled and (issue != "temperature" or use_device_alarm):
                    active[(drive["id"], issue)] = (count, "Drive health alert", f'{drive["label"]}: {issue} ({count})', "critical")
            count = drive["error_entries"]
            if count is not None:
                old = self._error_counts.get(drive["id"], count)
                if enabled and count - old >= rule.get("error_step", 1):
                    if notify("New drive error log entries", f'{drive["label"]}: {count - old} new'):
                        self._error_counts[drive["id"]] = count
                elif not enabled or count <= old or drive["id"] not in self._error_counts:
                    self._error_counts[drive["id"]] = count
        sent = {}
        for key, (state, title, message, urgency) in active.items():
            if self._sent.get(key) == state or notify(title, message, urgency):
                sent[key] = state
        self._sent = sent
