"""Fixture backends behind Happy Bot's real tool code in the simulated desktop.

A backend here is the piece of the system a production tool talks to: a program it runs (pacman, lsblk,
df, du, lpstat, fwupdmgr, nmcli, bluetoothctl, kscreen-doctor, systemctl, kdeconnect-cli, ping,
plasma-apply-colorscheme and the Plasma theme tools), the resolver and a socket, the files a folder
walk finds with their sizes and times, a D-Bus service (org.kde.keyboard for the
keyboard layouts, KWin's input devices, the KDE Connect daemon's devices), the hardware sensor report,
the desktop launcher entries, the wallpaper catalog, the daemon's settings store (routines, remembered
facts), its notification record and watcher, its action log and undo journal, or the Home Assistant
client. Each function below replaces that one piece with a fixture, through unittest.mock.patch where
the handler fetches it itself, and then calls the production handler in happy_bot.tools. The model
therefore reads the production text, receipts and refusals. No program is started and no service is
contacted. A patch lasts for one call.

World.read looks a tool up in BACKED and calls its function as backend(world, tool_name, arguments).
profiles_rows.py calls package_commands and software_search itself, because search_software runs
production code only for its "commands" operation and for a name none of its fixture rows has.
World.__init__ uses saved_routines to load the fixture routines. A refusal leaves
as the production ToolFailure, or as the ValueError of the routine validation; World.call reports
either as the fixture's failure and restores World.state.

Three helpers serve code outside the backends, so it agrees with the reads here: reachable_phone
picks the device a phone request means with the production rule and user_units gives each systemd
unit's state after the requests so far (both for profiles_actions.py), and mount_points says where each
drive is mounted, which World counts as folders.

Three backends record a change by what production did with it, so calls production treats as one
request are graded as one. routine_tool records the fields the saved routine holds differently
afterwards: a field sent with the value it already had, or with the value a new routine has anyway,
saves the same routine as leaving it out. input_tool records a pointer setting only when the device
did not have that value already. home_tool records the service Home Assistant was sent: "on" or "off"
for a cover is the same service as "open" or "close", and "on" for a scene is the one that activates it.

What each backend reads from World, and for a change writes back under the graded state key:

- package_commands and software_search (pacman, and catalogues that return nothing): nothing. The
  installed packages are fixed.
- color_scheme_tool (plasma-apply-colorscheme): state appearance.scheme.
- theme_tool (Plasma theme tools): state theme.<kind>.
- keyboard_tool (org.kde.keyboard D-Bus service): state keyboard.layout.
- input_tool (KWin input device D-Bus objects): state input.<device>.<setting>.
- drive_list (lsblk): state drive.<label>.action, through mount_points.
- disk_usage_tool (df, du): the same partitions, and for folder sizes the files World holds.
- network_check_tool (the resolver, ping and a socket): nothing. profiles_data.NETWORK_HOSTS is fixed.
- find_files_tool (the folder walk and each file's size and time): the files World holds, with the
  fixture's sizes and ages; a file written during the check is new.
- temperature_report (the hardware sensor report): World.readings["@thermal"].
- printer_report (lpstat): state printer.default and printjob.<job>.cancelled.
- firmware_report (fwupdmgr): nothing. One dock update is fixed.
- application_list (desktop launcher entries): nothing. profiles_data.APPLICATIONS is fixed.
- network_tool (nmcli, bluetoothctl): state radio.wifi, radio.bluetooth and network.ssid.
- display_tool (kscreen-doctor): state display.<connector>.enabled, resolution, refresh_rate, scale, rotation.
- phone_list and reachable_phone (kdeconnect-cli, the KDE Connect daemon): nothing. profiles_data.PHONES is fixed.
- service_list (systemctl --user): state service.<unit>.action, through user_units.
- activity_tool (action log, undo journal): state undone. profiles_data.ACTION_LOG is fixed, so the
  changes a model makes during a run are not added to it.
- wallpaper_picker (wallpaper catalog): state wallpaper.image.
- routine_tool (settings store): World.routines; state routine.<name>.<field> and routine.<name>.exists.
- memory_tool (settings store): World.facts; state memory.add and memory.forget.
- home_tool (Home Assistant client): World.home; state home.<device>.<power, brightness, temperature or action>.
- notification_tool (notification record and watcher): state desktop_notice.<id>.button, notice.title, notice.body.

World.state holds the graded changes. World.routines, World.facts and World.home are the records these
backends keep current so a later read shows an earlier change. The starting records (drives, displays,
Wi-Fi networks, home entities and so on) are in profiles_data.py.
"""

import copy
import json
import posixpath
import socket
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from time import localtime, strftime
from types import SimpleNamespace
from unittest.mock import patch

from happy_bot import notification_log, routines, wallpaper_catalog
from happy_bot.home_assistant import Entity
from happy_bot.tools import (appearance, apps, developer, devices, documents, home, installed_software, notifications,
                             observe, phone, software, system, undo)
from happy_bot.tools.memory import memory_tools
from happy_bot.tools.registry import ToolFailure
from happy_bot.tools.routine_tools import routine_tools
from .profiles_data import (ACTION_LOG, APPLICATIONS, DISPLAYS, DRIVES, FILES, FILE_AGES_DAYS, FILE_AGE_DAYS,
                            FILE_SIZES_MIB, FIXTURE_NOW, HOME, INSTALLED_APPLICATIONS, NETWORK_HOSTS, NOTIFICATIONS, PHONES,
                            PACKAGES, PRINT_JOBS, SERVICES, TIMERS, UNDOABLE, WALLPAPERS, WIFI_NETWORKS)


def saved_routines(entries):
    # The schedule check would start systemd-analyze, and the fixture runs no program.
    with patch.object(routines.user_timers, "check_calendar", return_value=""):
        return routines.validate_routines(entries)


@contextmanager
def pacman_packages():
    """pacman's package and file lists, the one package database installed_software finds on this desktop."""
    commands = {("pacman", "-Q"): "\n".join(f"{package} {version}" for package, version in PACKAGES)}
    for package, _ in PACKAGES:
        files = ["/usr/bin/" + package.removesuffix("-bin")]
        files += [f"/usr/share/applications/{ident}.desktop" for _, _, _, ident, owner, _ in INSTALLED_APPLICATIONS
                  if owner == package]
        commands["pacman", "-Qlq", "--", package] = "\n".join(files)

    def package_query(command, timeout):
        return {"ok": tuple(command) in commands, "stdout": commands.get(tuple(command), "")}

    with patch.object(installed_software, "installed_applications", return_value=[]), \
            patch.object(installed_software.shutil, "which", side_effect=lambda n: n if n == "pacman" else None), \
            patch.object(installed_software, "run_command", side_effect=package_query):
        yield


def package_commands(world, n, a):
    """The commands an installed package provides, from pacman's package and file lists."""
    with pacman_packages():
        return software.search_software(a)


def software_search(world, n, a):
    """search_software for a name no catalogue row has: production's report when every catalogue returns nothing.

    Only pacman's own list can still hold the name, so the report is the production sentence for a package that
    is not installed, then each catalogue with nothing under it."""
    with pacman_packages(), patch.object(software, "_catalogue_search", return_value=("", "")):
        return software.search_software(a)


def color_scheme_tool(world, n, a):
    """The colour schemes plasma-apply-colorscheme lists and applies."""
    names = ["Breeze", "BreezeDark", "Pine Dusk (custom low glare)"]
    current = world.state.get("appearance.scheme", "Breeze")

    def apply_scheme(command):
        world.state["appearance.scheme"] = command[1]
        return ""

    with patch.object(system, "_color_schemes", return_value=(names, current)), \
            patch.object(system, "_run", side_effect=apply_scheme), patch.object(system.undo_journal, "record"):
        return getattr(system, n)(a)


def theme_tool(world, n, a):
    """The installed global, cursor, Plasma and icon themes and the one in use."""
    themes = {"cursor": [("Breeze", "breeze"), ("SnowPoint", "snowpoint")],
              "global": [("Breeze Dark", "org.kde.breezedark.desktop")],
              "plasma": [("Breeze", "default")], "icons": [("Breeze", "breeze"), ("PaperBirch", "paper-birch")]}
    descriptions = {"snowpoint": "High contrast cursor theme", "breeze": "Breeze pointer theme"}

    def installed(kind):
        options = themes[kind]
        active = world.state.get(f"theme.{kind}", options[0][0])
        return options, dict(options)[active]

    def apply_theme(command):
        kind = a["kind"]
        labels = {ident: label for label, ident in themes[kind]}
        world.state[f"theme.{kind}"] = labels[command[-1]]
        return ""

    with patch.object(appearance, "ICON_CHANGER_PATHS", (str(__file__),)), \
            patch.object(appearance, "_themes", side_effect=installed), \
            patch.object(appearance, "_cursor_description", side_effect=descriptions.get), \
            patch.object(appearance, "run_checked", side_effect=apply_theme), \
            patch.object(appearance.undo_journal, "record"):
        return getattr(appearance, n)(a)


def keyboard_tool(world, n, a):
    """The configured keyboard layouts and the active one, as KWin's keyboard service answers."""
    layouts = [("us", "", "English (US)"), ("de", "", "German"),
               ("es", "deadtilde", "Spanish (dead tilde)")]
    identifiers = [f"{short}-{variant}" if variant else short for short, variant, _ in layouts]

    def keyboard_call(service, path, interface, method, signature="", arguments=()):
        if method == "getLayoutsList":
            return (layouts,)
        if method == "getLayout":
            return (identifiers.index(world.state.get("keyboard.layout", "de")),)
        if method == "setLayout":
            world.state["keyboard.layout"] = identifiers[arguments[0]]
            return (True,)
        raise ValueError(f"Unknown keyboard method {method}")

    with patch.object(appearance.session_dbus, "call", side_effect=keyboard_call):
        return getattr(appearance, n)(a)


def input_tool(world, n, a):
    """The mouse and touchpad with their pointer settings, as KWin's input device service answers."""
    models = {"event1": "Pebble M350", "event2": "GlidePad"}
    properties = {"naturalScroll": "natural_scroll", "tapToClick": "tap_to_click",
                  "pointerAcceleration": "pointer_speed"}
    inventory = []
    for sysname, model in models.items():
        touchpad = model == "GlidePad"
        device = {"name": model, "sysname": sysname, "touchpad": touchpad}
        for prop, field in properties.items():
            if prop != "tapToClick" or touchpad:
                initial = {"naturalScroll": False, "tapToClick": True, "pointerAcceleration": 0.0}
                device[prop] = world.state.get(f"input.{model}.{field}", initial[prop])
        inventory.append(device)

    def set_property(service, path, interface, prop, signature, value):
        model = models[path.rsplit("/", 1)[1]]
        shown = next(device for device in inventory if device["name"] == model)
        if value != shown[prop]:  # A setting sent with the value it already has changes nothing.
            world.state[f"input.{model}.{properties[prop]}"] = value

    with patch.object(appearance, "_dbus_devices", return_value=inventory), \
            patch.object(appearance.session_dbus, "set_property", side_effect=set_property):
        return getattr(appearance, n)(a)


def mount_points(state):
    """Where each partition is mounted after the mount, unmount and eject requests so far; None when it is not."""
    found = {}
    for label, _, partition, _, _, _, mount, _ in DRIVES:
        action = state.get(f"drive.{label}.action")
        if action == "mount":
            mount = f"/media/{label}"
        elif action in ("unmount", "eject"):
            mount = None
        found[partition] = mount
    return found


def drive_list(world, n, a):
    """The block devices lsblk reports, after the mount, unmount and eject requests so far."""
    disks, mounts = {}, mount_points(world.state)
    for label, disk, partition, size, transport, removable, _, _ in DRIVES:
        if world.state.get(f"drive.{label}.action") == "eject":
            continue
        whole = disks.setdefault(disk, {"type": "disk", "path": disk, "size": 0, "tran": transport, "rm": removable,
                                        "children": []})
        whole["size"] += size
        whole["children"].append({"type": "part", "path": partition, "label": label, "size": f"{size}G",
                                  "fstype": "ext4", "mountpoints": [mounts[partition]]})
    for whole in disks.values():
        whole["size"] = f"{whole['size']}G"
    with patch.object(devices, "run_checked", return_value=json.dumps({"blockdevices": list(disks.values())})):
        return devices.list_drives(a)


def network_check_tool(world, n, a):
    """A host's address, whether it answers a ping and whether a port accepts a connection, as developer.network_check
    reports them from the resolver, ping and a socket."""
    def resolve(host, port):
        if host not in NETWORK_HOSTS:
            raise socket.gaierror(-2, "Name or service not known")
        return [(None, None, None, "", (NETWORK_HOSTS[host][0], 0))]

    def ping(command, timeout):
        answers = NETWORK_HOSTS[command[-1]][2]
        heard = ("3 packets transmitted, 3 received, 0% packet loss, time 2003ms\n"
                 "rtt min/avg/max/mdev = 0.412/0.447/0.502/0.039 ms")
        return {"ok": answers, "stdout": heard if answers else "3 packets transmitted, 0 received, 100% packet loss, time 2041ms",
                "stderr": ""}

    @contextmanager
    def connect(address, timeout):
        _, ports, answers = NETWORK_HOSTS[address[0]]
        if address[1] not in ports:
            raise ConnectionRefusedError(111, "Connection refused") if answers else TimeoutError("timed out")
        yield

    network = SimpleNamespace(getaddrinfo=resolve, gaierror=socket.gaierror, create_connection=connect)
    with patch.object(developer, "socket", network), patch.object(developer, "run_command", side_effect=ping):
        return developer.network_check(a)


def file_size(world, path):
    """A fixture file's size in bytes: its text, or what the fixture says a file without modelled bytes weighs."""
    content = world.state.get("file." + path)
    return len(content.encode()) if content else FILE_SIZES_MIB.get(path, 1) * 1024 ** 2


def find_files_tool(world, n, a):
    """The files under a folder with their sizes and ages, as documents.find_files walks and lists them.

    A file's age comes from the fixture (FILE_AGES_DAYS), and a file a tool wrote during the check is new. The
    walk skips hidden folders as production's does. The clock is the desktop's, so the dates shown are too."""
    now = FIXTURE_NOW.timestamp()

    class Found(str):
        """A fixture file as find_files asks about it: its path, its suffix, its size and when it last changed."""

        @property
        def suffix(self):
            return posixpath.splitext(self)[1]

        def stat(self):
            written = self in world.created or world.state.get("file." + self) != FILES.get(str(self))
            age = 0 if written else FILE_AGES_DAYS.get(str(self), FILE_AGE_DAYS)
            return SimpleNamespace(st_size=file_size(world, self), st_mtime=now - age * 86400)

    def folder(value, name):
        if not isinstance(value, str) or not value.strip():
            raise ToolFailure(f"'{name}' is required and must be a path")
        if not world.exists(value):
            raise ToolFailure(f"{value} does not exist")
        return value

    def walk(top):
        for name in world.directory_entries(top):
            path = posixpath.join(top, name)
            if not world.is_directory(path):
                yield Found(path)
            elif not name.startswith("."):
                yield from walk(path)

    clock = SimpleNamespace(time=lambda: now, strftime=strftime, localtime=localtime)
    with patch.object(documents, "_existing", side_effect=folder), patch.object(documents, "_walk", side_effect=walk), \
            patch.object(documents, "time", clock):
        return documents.find_files(a)


def disk_usage_tool(world, n, a):
    """Free space as df reports it and folder sizes as du reports them, behind the production disk_usage."""
    block, mebibyte, gibibyte = 4096, 1024 ** 2, 1024 ** 3
    mounts = mount_points(world.state)
    # mount point: partition, bytes in all, bytes in use
    mounted = {mounts[partition]: (partition, size * gibibyte, used * gibibyte)
               for _, _, partition, size, _, _, _, used in DRIVES if mounts[partition]}

    class Located(str):
        """A fixture path that can say, as the handler asks, whether it is a folder."""

        def is_dir(self):
            return world.is_directory(self)

    def located(arguments, name="path"):
        if not str(arguments.get(name) or "").strip():
            raise ToolFailure(f"'{name}' is required and must be a path")
        return Located(arguments[name])

    def taken(path):
        """The bytes du counts for a file or folder: whole blocks, and nothing that lies on another partition."""
        if path in mounted:
            return mounted[path][2]  # A whole partition: what df calls used, files the fixture lacks included.
        if not world.is_directory(path):
            content = world.state.get("file." + path)
            return -(-file_size(world, path) // block) * block
        inside = (posixpath.join(path, name) for name in world.directory_entries(path))
        return block + sum(taken(child) for child in inside if child not in mounted)

    def run(command, timeout=5.0):
        path = command[-1]
        if not world.exists(path):
            missing = f"df: {path}" if command[0] == "df" else f"du: cannot access '{path}'"
            return {"ok": False, "returncode": 1, "stdout": "", "stderr": missing + ": No such file or directory\n"}
        if command[0] == "df":
            # The partition mounted nearest above the path holds it; "/" is above everything.
            mount = max((point for point in mounted if (path + "/").startswith(point.rstrip("/") + "/")), key=len)
            partition, size, used = mounted[mount]
            row = f"{partition} ext4 {size} {used} {size - used} {round(100 * used / size)}% {mount}"
            listing = "Filesystem Type 1-blocks Used Available Capacity Mounted on\n" + row + "\n"
        else:
            folders = [child for name in world.directory_entries(path)
                       if world.is_directory(child := posixpath.join(path, name)) and child not in mounted]
            listing = "".join(f"{taken(folder)}\t{folder}\n" for folder in [*folders, path])
        return {"ok": True, "returncode": 0, "stdout": listing, "stderr": ""}

    with patch.object(observe, "_path_argument", side_effect=located), \
            patch.object(observe.desktop_context, "run_command", side_effect=run):
        return observe.disk_usage(a)


def temperature_report(world, n, a):
    """The monitored sensors: the seeded CPU reading and two fixed disks."""
    rows = [("CPU", "Package", world.readings["@thermal"], None),
            ("Atlas SSD", "Composite", 62, 78), ("Drift SSD", "Composite", 47, None)]
    return devices.monitored_temperatures({"sensors": [
        {"device": device, "display_name": label, "unit": "°C", "mode": "monitor",
         "value": value, "high": warning, "critical": None, "low": None}
        for device, label, value, warning in rows]})


def printer_report(world, n, a):
    """The printers and waiting jobs lpstat reports, after a new default and cancelled jobs."""
    default = world.state.get("printer.default", "Cedar Laser")
    listing = f"Default printer: {default}.\nCedar Laser: ready.\nPhoto Ink: paused (paper jam)."
    jobs = [f"{ident}  user  8192  Mon 08 Apr 2030\n    Status: {status}" for ident, status in PRINT_JOBS.items()
            if not world.state.get(f"printjob.{ident}.cancelled")]
    replies = {("-p", "-d"): listing, ("-l", "-o"): "\n".join(jobs)}

    def lpstat(command, timeout):
        return {"ok": True, "stdout": replies[tuple(command[1:])], "stderr": ""}

    with patch.object(devices.shutil, "which", return_value="lpstat"), \
            patch.object(devices, "run_command", side_effect=lpstat):
        return devices.printers(a)


def firmware_report(world, n, a):
    """The one firmware update fwupdmgr offers."""
    device = {"Name": "Dock 4", "Version": "2.13", "Flags": ["require-ac"],
              "Releases": [{"Version": "2.17"}]}
    reply = {"ok": True, "returncode": 0, "stdout": json.dumps({"Devices": [device]})}
    with patch.object(software.shutil, "which", return_value="fwupdmgr"), \
            patch.object(software, "run_command", return_value=reply):
        return software.firmware_updates(a)


def application_list(world, n, a):
    """The launchable applications, from the fixture's desktop entries."""
    with patch.object(apps, "installed_applications", return_value=APPLICATIONS):
        return apps.list_applications(a)


def network_tool(world, n, a):
    """Wi-Fi and both radios, through the production wrappers around nmcli and bluetoothctl."""
    state = world.state

    def run(command, timeout=20.0):
        if command[0] == "bluetoothctl":
            state["radio.bluetooth"] = command[2] == "on"
        elif command[1:3] == ["radio", "wifi"]:
            state["radio.wifi"] = command[3] == "on"
        elif command[-1] == "radio":
            return "enabled" if state.get("radio.wifi", True) else "disabled"
        elif command[1:4] == ["device", "wifi", "connect"]:
            if not state.get("radio.wifi", True):
                raise ToolFailure("Error: Wi-Fi is turned off. Use set_radio to turn it on.")
            if command[4] not in [name for name, _, _ in WIFI_NETWORKS]:
                raise ToolFailure(f"Error: No network with SSID '{command[4]}' found.")
            state["network.ssid"] = command[4]
        else:
            return "\n".join(f"{'*' if name == state.get('network.ssid') else ' '}:{name}:{signal}:{security}"
                             for name, signal, security in WIFI_NETWORKS)
        return ""

    with patch.object(system, "_run", side_effect=run):
        return getattr(system, n)(a)


def display_tool(world, n, a):
    """Displays as kscreen-doctor reports them, behind the production list and the enable, disable and mode changes."""
    state = world.state

    def outputs():
        found, lit = [], 0
        for name, modes in DISPLAYS.items():
            key = f"display.{name}."
            enabled = state[key + "enabled"]
            lit += enabled
            current = modes.index((state[key + "resolution"], state[key + "refresh_rate"]))
            sizes = [dict(zip(("width", "height"), map(int, size.split("x")))) for size, _ in modes]
            scale = state.get(key + "scale", 1)
            found.append({
                "name": name, "connected": True, "enabled": enabled,
                # KScreen numbers the displays that are on from 1, the primary first, and gives 0 to one that is off.
                "priority": lit if enabled else 0,
                # Mode ids are strings in kscreen-doctor's JSON, and a whole scale has no fraction.
                "size": sizes[current], "currentModeId": str(current),
                "scale": int(scale) if float(scale).is_integer() else scale,
                "rotation": system.ROTATIONS[state.get(key + "rotation", "normal")],
                "modes": [{"id": str(number), "refreshRate": rate, "size": sizes[number]}
                          for number, (_, rate) in enumerate(modes)]})
        return found

    def kscreen(command, timeout=20.0):
        for step in command[1:]:
            _, name, change, *value = step.split(".", 3)
            key = f"display.{name}."
            if change in ("enable", "disable"):
                state[key + "enabled"] = change == "enable"
            elif change == "scale":
                state[key + "scale"] = float(value[0])
            elif change == "rotation":
                state[key + "rotation"] = value[0]
            else:
                state[key + "resolution"], state[key + "refresh_rate"] = DISPLAYS[name][int(value[0])]
        return ""

    with patch.object(system, "_outputs", side_effect=outputs), patch.object(system, "_run", side_effect=kscreen), \
            patch.object(system.undo_journal, "record"):
        return getattr(system, n)(a)


@contextmanager
def kde_connect():
    """KDE Connect as the phone tools reach it: kdeconnect-cli's device lists and each device's D-Bus properties."""
    devices_by_id = {ident: (name, *rest) for name, (ident, *rest) in PHONES.items()}

    def cli(arguments, timeout=30.0):
        # --list-available leaves out a paired device that is offline; --list-devices names every device.
        everything = {"--list-devices": True, "--list-available": False}[arguments[0]]
        return "\n".join(f"{ident} {name}" for ident, (name, _, reachable, _) in devices_by_id.items()
                         if reachable or everything)

    def properties(service, path, interface):
        ident, _, plugin = path.removeprefix(phone.DEVICE_PATH.format("")).partition("/")
        name, kind, reachable, battery = devices_by_id[ident]
        if not plugin:
            return {"name": name, "type": kind, "isPaired": True, "isReachable": reachable}
        if battery is None:
            # The daemon has no battery object for a device that is offline or reports no charge.
            raise phone.session_dbus.DBusError(f"No such object path '{path}'")
        return {"hasBattery": True, "charge": battery, "isCharging": False}

    with patch.object(phone, "_cli", side_effect=cli), \
            patch.object(phone.session_dbus, "properties", side_effect=properties):
        yield


def phone_list(world, n, a):
    """Every paired phone and tablet, reachable or offline, from the production device list."""
    with kde_connect():
        return phone.list_devices(a)


def reachable_phone(a):
    """The name of the reachable device a phone request means, chosen as the production tools choose it."""
    with kde_connect():
        return phone.choose_device(a)["name"]


def user_units(state):
    """Each user unit's state and main PID after the start, stop and restart requests so far."""
    found = {}
    for number, (unit, (status, pid)) in enumerate(SERVICES.items()):
        action = state.get(f"service.{unit}.action")
        if action == "stop":
            status, pid = "inactive", None
        elif action == "restart" or (action == "start" and pid is None):
            # A started service is a new process. A timer has none.
            status, pid = "active", 9200 + number if unit.endswith(".service") else None
        found[unit] = (status, pid)
    return found


def service_list(world, n, a):
    """The user's services and timers as systemctl --user lists them, behind the production service report."""
    units = user_units(world.state)
    columns = {"failed": ("failed", "failed"), "active": ("active", "running"), "inactive": ("inactive", "dead")}
    names = [unit for unit in units if unit.endswith(".service")]
    width = max(map(len, names))
    rows = []
    for unit in names:
        active, sub = columns[units[unit][0]]
        description = unit.removesuffix(".service").replace("-", " ").capitalize()
        # systemctl marks a failed unit with a dot and pads the columns.
        rows.append(f"{'●' if active == 'failed' else ' '} {unit:<{width}} loaded {active:<8} {sub:<7} {description}")
    timers = []
    for unit, (service, clock) in TIMERS.items():
        due = datetime.combine(FIXTURE_NOW.date(), time.fromisoformat(clock))
        # systemd counts in microseconds since the epoch. A timer that is not waiting has no next run.
        timers.append({"next": round(due.timestamp() * 1_000_000) if units[unit][0] == "active" else None,
                       "last": round((due - timedelta(days=1)).timestamp() * 1_000_000),
                       "unit": unit, "activates": service})
    replies = {"list-units": "\n".join(rows).strip(), "list-timers": json.dumps(timers)}

    def listed(command, timeout=20.0):
        return replies[command[2]]

    def answered(command, timeout=5.0):
        return {"ok": True, "returncode": 0, "stdout": replies[command[2]], "stderr": ""}

    with patch.object(developer, "run_checked", side_effect=listed), \
            patch.object(developer, "run_command", side_effect=answered):
        return developer.user_services(a)


def activity_tool(world, n, a):
    """The assistant's action log and undo journal, behind the production activity list and usage count."""
    def stamp(clock):
        # The gate's timestamp, in the fixture's time zone (CDT, as current_time says).
        return f"{FIXTURE_NOW:%Y-%m-%d}T{clock}-0500"

    records = []
    for clock, tool, arguments, decision, *error in ACTION_LOG:
        record = {"time": stamp(clock), "tool": tool, "risk": world.tools[tool].risk, "outcome": decision,
                  "arguments": json.dumps(arguments, ensure_ascii=False)}
        records.append(record)
        if error:
            # A call that was let through and then failed has a second line with its error.
            records.append({**record, "outcome": "failed", "error": error[0]})
    pending = [{"id": ident, "time": stamp(clock), "summary": summary}
               for ident, (clock, summary, _) in UNDOABLE.items() if world.state.get("undone") != ident]
    with patch.object(undo, "_action_log", return_value=records), \
            patch.object(undo.undo_journal, "pending", return_value=pending):
        return getattr(undo, n)(a)


def wallpaper_picker(world, n, a):
    """The wallpapers the picker offers, with the picture that was set marked as the one in use."""
    shown = world.state.get("wallpaper.image")
    entries = [{"name": name, "target": target, "preview": target, "current": target == shown}
               for name, target in WALLPAPERS]
    with patch.object(wallpaper_catalog, "choices", return_value=entries):
        return appearance.wallpaper_choices(a)


def routine_tool(world, n, a):
    """The production routine tools over the fixture's saved routines."""
    def update(mutate):
        settings = {"routines": copy.deepcopy(world.routines)}
        mutate(settings)
        stored = saved_routines(settings["routines"])
        name = str(a.get("name") or "").strip()
        if n == "delete_routine":
            world.state[f"routine.{name}.exists"] = False
        else:
            # The grading contract: whether a new routine is enabled, and each field the request gave that the
            # saved routine now holds differently. A new routine is compared with one that has only a request.
            created = name not in world.routines
            before = world.routines.get(name) or {**saved_routines({name: {"request": "-"}})[name], "request": None}
            for key in {"enabled", *a} - {"name"}:
                if stored[name][key] != before[key] or (created and key == "enabled"):
                    world.state[f"routine.{name}.{key}"] = stored[name][key]
        world.routines = stored
        return {"routines": stored}

    tools = {tool.name: tool for tool in routine_tools(lambda: {"routines": world.routines}, update)}
    return tools[n].handler(a)


def memory_tool(world, n, a):
    """The production remembered-facts tools over the fixture's facts."""
    def update(mutate):
        settings = {"agent": {"remembered_facts": list(world.facts)}}
        mutate(settings)
        facts = settings["agent"]["remembered_facts"]
        if len(facts) != len(world.facts):
            world.state["memory.add" if n == "remember" else "memory.forget"] = a["fact" if n == "remember" else "about"]
        world.facts = facts

    tools = {tool.name: tool for tool in memory_tools(lambda: {"agent": {"remembered_facts": world.facts}}, update)}
    return tools[n].handler(a)


def home_tool(world, n, a):
    """The production Home Assistant tools over a client whose entities keep the commands sent to them."""
    names = {entity_id: name for entity_id, name, *_ in HOME}
    settled = {"turn_off": "off", "open_cover": "open", "close_cover": "closed", "stop_cover": "stopped",
               "lock": "locked", "unlock": "unlocked", "media_play": "playing", "media_pause": "paused"}
    opposite = {"on": "off", "off": "on", "open": "closed", "closed": "open", "playing": "paused", "paused": "playing"}

    class Client:
        def entities(self):
            return [Entity(entity_id, name, area, *world.home[entity_id]) for entity_id, name, area, _, _ in HOME]

        def call(self, domain, service, data):
            entity = world.home[data["entity_id"]]
            if service == "turn_on":
                entity[0] = f"{FIXTURE_NOW:%Y-%m-%dT%H:%M:%S}" if domain == "scene" else "on"
                if "brightness_pct" in data:
                    entity[1]["brightness"] = round(data["brightness_pct"] * 255 / 100)
            elif service == "set_temperature":
                entity[1]["temperature"] = f"{data['temperature']:g}"
            else:
                entity[0] = opposite.get(entity[0], "on") if service == "toggle" else settled[service]
            if entity[0] == "off":
                entity[1].pop("brightness", None)  # Home Assistant reports no brightness for a light that is off.
            # Recorded as the request put it, under the device the words resolved to. Production sends one
            # service for "on" and "open" on a cover, for "off" and "close", and for "on" and "scene" on a scene.
            action = a["action"].strip().lower()
            action = {("cover", "on"): "open", ("cover", "off"): "close", ("scene", "on"): "scene"}.get(
                (domain, action), action)
            kind = "power" if action in ("on", "off") else action if action in ("brightness", "temperature") else "action"
            value = a["value"] if kind in ("brightness", "temperature") else action
            world.state[f"home.{names[data['entity_id']]}.{kind}"] = value

    with patch.object(home.home_assistant, "client", return_value=Client()):
        return getattr(home, n)(a, dict)


def notification_tool(world, n, a):
    """The production notification tools over the daemon's record of the fixture's notifications."""
    entries = []
    for ident, (app, summary, clock, buttons, dismissed) in NOTIFICATIONS.items():
        hour, minute = map(int, clock.split(":"))
        entries.append({"id": ident, "app": app, "desktop_entry": "", "summary": summary, "body": "",
                        "time": FIXTURE_NOW.replace(hour=hour, minute=minute).timestamp(),
                        "actions": [("default", ""), *((label.lower(), label) for label in buttons)],
                        # A notification the assistant opened has left the screen.
                        "closed": dismissed or f"desktop_notice.{ident}.button" in world.state})
    if "notice.title" in world.state:
        entries.append({"id": "n45", "app": "Happy Bot", "desktop_entry": "", "summary": world.state["notice.title"],
                        "body": world.state.get("notice.body", ""), "time": FIXTURE_NOW.timestamp(),
                        "actions": [], "closed": False})

    def press(entry, key):
        if entry["closed"]:
            raise notifications.notification_watcher.WatcherError("that notification is no longer shown")
        world.state[f"desktop_notice.{entry['id']}.button"] = dict(entry["actions"])[key] or "default"

    log = SimpleNamespace(entries=lambda since: entries, away_period=lambda: None,
                          find=lambda ident: next((entry for entry in entries if entry["id"] == ident), None))
    with patch.object(notification_log, "current", return_value=log), \
            patch.object(notifications.notification_watcher, "press", side_effect=press):
        return getattr(notifications, n)(a)


# Each tool that runs production code, by the backend that answers it. A change is listed with the read it must show in.
BACKED = {
    **dict.fromkeys(("list_color_schemes", "set_color_scheme"), color_scheme_tool),
    **dict.fromkeys(("list_themes", "set_theme"), theme_tool),
    **dict.fromkeys(("keyboard_layouts", "set_keyboard_layout"), keyboard_tool),
    **dict.fromkeys(("input_devices", "set_input_device"), input_tool),
    "list_drives": drive_list,
    "disk_usage": disk_usage_tool,
    "find_files": find_files_tool,
    "network_check": network_check_tool,
    "temperatures": temperature_report,
    "printers": printer_report,
    "firmware_updates": firmware_report,
    "list_applications": application_list,
    **dict.fromkeys(("list_wifi_networks", "connect_wifi", "set_radio"), network_tool),
    **dict.fromkeys(("list_displays", "configure_displays", "set_display_mode"), display_tool),
    "list_phone_devices": phone_list,
    "user_services": service_list,
    **dict.fromkeys(("recent_activity", "tool_usage"), activity_tool),
    "wallpaper_choices": wallpaper_picker,
    **dict.fromkeys(("list_routines", "save_routine", "delete_routine"), routine_tool),
    **dict.fromkeys(("recall", "remember", "forget"), memory_tool),
    **dict.fromkeys(("home_devices", "home_state", "home_control"), home_tool),
    **dict.fromkeys(("recent_notifications", "open_notification"), notification_tool),
}
