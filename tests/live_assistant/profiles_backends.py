"""Fixture backends behind Happy Bot's real tool code in the simulated desktop.

A backend here is the piece of the system a production tool talks to: a program it runs (pacman, lsblk,
lpstat, fwupdmgr, nmcli, bluetoothctl, kscreen-doctor, plasma-apply-colorscheme and the Plasma theme
tools), a D-Bus service (org.kde.keyboard for the keyboard layouts, KWin's input devices), the hardware
sensor report, the desktop launcher entries, the daemon's settings store (routines, remembered facts),
its notification record and watcher, or the Home Assistant client. Each function below replaces that
one piece with a fixture, through unittest.mock.patch where the handler fetches it itself, and then
calls the production handler in happy_bot.tools. The model therefore reads the production text,
receipts and refusals. No program is started and no service is contacted. A patch lasts for one call.

World.read looks a tool up in BACKED and calls its function as backend(world, tool_name, arguments).
World.read calls package_commands itself, because only the "commands" operation of search_software
runs production code. World.__init__ uses saved_routines to load the fixture routines. A refusal leaves
as the production ToolFailure, or as the ValueError of the routine validation; World.call reports
either as the fixture's failure and restores World.state.

What each backend reads from World, and for a change writes back under the graded state key:

- package_commands (pacman): nothing. The installed packages are fixed.
- color_scheme_tool (plasma-apply-colorscheme): state appearance.scheme.
- theme_tool (Plasma theme tools): state theme.<kind>.
- keyboard_tool (org.kde.keyboard D-Bus service): state keyboard.layout.
- input_tool (KWin input device D-Bus objects): state input.<device>.<setting>.
- drive_list (lsblk): state drive.<label>.action.
- temperature_report (the hardware sensor report): World.readings["@thermal"].
- printer_report (lpstat): state printer.default and printjob.<job>.cancelled.
- firmware_report (fwupdmgr): nothing. One dock update is fixed.
- application_list (desktop launcher entries): nothing. profiles_data.APPLICATIONS is fixed.
- network_tool (nmcli, bluetoothctl): state radio.wifi, radio.bluetooth and network.ssid.
- display_tool (kscreen-doctor): state display.<connector>.enabled, resolution, refresh_rate, scale, rotation.
- routine_tool (settings store): World.routines; state routine.<name>.<field> and routine.<name>.exists.
- memory_tool (settings store): World.facts; state memory.add and memory.forget.
- home_tool (Home Assistant client): World.home; state home.<device>.<power, brightness, temperature or action>.
- notification_tool (notification record and watcher): state desktop_notice.<id>.button, notice.title, notice.body.

One read is not production text: display_tool answers list_displays in the fixture's own wording,
which names each display's role, mode, refresh rate, scale and rotation. Turning displays on or off
and changing a mode do run the production handlers, over the same outputs.

World.state holds the graded changes. World.routines, World.facts and World.home are the records these
backends keep current so a later read shows an earlier change. The starting records (drives, displays,
Wi-Fi networks, home entities and so on) are in profiles_data.py.
"""

import copy
import json
from types import SimpleNamespace
from unittest.mock import patch

from happy_bot import notification_log, routines
from happy_bot.home_assistant import Entity
from happy_bot.tools import appearance, apps, devices, home, installed_software, notifications, software, system
from happy_bot.tools.memory import memory_tools
from happy_bot.tools.registry import ToolFailure
from happy_bot.tools.routine_tools import routine_tools
from .profiles_data import APPLICATIONS, DISPLAYS, DRIVES, FIXTURE_NOW, HOME, NOTIFICATIONS, PRINT_JOBS, WIFI_NETWORKS


def saved_routines(entries):
    # The schedule check would start systemd-analyze, and the fixture runs no program.
    with patch.object(routines.user_timers, "check_calendar", return_value=""):
        return routines.validate_routines(entries)


def package_commands(world, n, a):
    """The commands an installed package provides, from pacman's package and file lists."""
    commands = {("pacman", "-Q"): "vectorlab-bin 3.2\ninkscape 1.4.2",
                ("pacman", "-Qlq", "--", "vectorlab-bin"): "/usr/bin/vectorlab",
                ("pacman", "-Qlq", "--", "inkscape"): "/usr/bin/inkscape"}

    def package_query(command, timeout):
        return {"ok": tuple(command) in commands, "stdout": commands.get(tuple(command), "")}

    with patch.object(installed_software, "installed_applications", return_value=[]), \
            patch.object(installed_software.shutil, "which", side_effect=lambda n: n if n == "pacman" else None), \
            patch.object(installed_software, "run_command", side_effect=package_query):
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
        world.state[f"input.{model}.{properties[prop]}"] = value

    with patch.object(appearance, "_dbus_devices", return_value=inventory), \
            patch.object(appearance.session_dbus, "set_property", side_effect=set_property):
        return getattr(appearance, n)(a)


def drive_list(world, n, a):
    """The block devices lsblk reports, after the mount, unmount and eject requests so far."""
    disks = []
    for label, disk, partition, size, transport, removable, mount in DRIVES:
        action = world.state.get(f"drive.{label}.action")
        if action == "eject":
            continue
        if action == "mount":
            mount = f"/media/{label}"
        elif action == "unmount":
            mount = None
        disks.append({"type": "disk", "path": disk, "size": size, "tran": transport, "rm": removable,
                      "children": [{"type": "part", "path": partition, "label": label, "size": size,
                                    "fstype": "ext4", "mountpoints": [mount]}]})
    with patch.object(devices, "run_checked", return_value=json.dumps({"blockdevices": disks})):
        return devices.list_drives(a)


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
    """Displays as kscreen-doctor reports them, behind the production enable, disable and mode changes."""
    state = world.state

    def outputs():
        found = []
        for name, (_, modes) in DISPLAYS.items():
            current = (state[f"display.{name}.resolution"], state[f"display.{name}.refresh_rate"])
            found.append({
                "name": name, "connected": True, "enabled": state[f"display.{name}.enabled"],
                "scale": state.get(f"display.{name}.scale", 1), "currentModeId": modes.index(current),
                "rotation": system.ROTATIONS[state.get(f"display.{name}.rotation", "normal")],
                "modes": [{"id": number, "refreshRate": rate,
                           "size": dict(zip(("width", "height"), map(int, size.split("x"))))}
                          for number, (size, rate) in enumerate(modes)]})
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
                state[key + "resolution"], state[key + "refresh_rate"] = DISPLAYS[name][1][int(value[0])]
        return ""

    if n == "list_displays":
        rows = []
        for name, (role, _) in DISPLAYS.items():
            if not state[f"display.{name}.enabled"]:
                rows.append(f"{name} {role}, disabled")
                continue
            rotation = state.get(f"display.{name}.rotation", "normal")
            rows.append(f"{name} {role}, enabled, {state[f'display.{name}.resolution']} "
                        f"{state[f'display.{name}.refresh_rate']} Hz, scale {state.get(f'display.{name}.scale', 1):g}"
                        + (f", rotated {rotation}" if rotation != "normal" else ""))
        return "\n".join(rows)
    with patch.object(system, "_outputs", side_effect=outputs), patch.object(system, "_run", side_effect=kscreen), \
            patch.object(system.undo_journal, "record"):
        return getattr(system, n)(a)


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
            # The grading contract: the fields the request gave, and whether the routine is enabled.
            for key in {"enabled", *a} - {"name"}:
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
            # Recorded as the request put it, under the device the words resolved to.
            action = a["action"].strip().lower()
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
    "temperatures": temperature_report,
    "printers": printer_report,
    "firmware_updates": firmware_report,
    "list_applications": application_list,
    **dict.fromkeys(("list_wifi_networks", "connect_wifi", "set_radio"), network_tool),
    **dict.fromkeys(("list_displays", "configure_displays", "set_display_mode"), display_tool),
    **dict.fromkeys(("list_routines", "save_routine", "delete_routine"), routine_tool),
    **dict.fromkeys(("recall", "remember", "forget"), memory_tool),
    **dict.fromkeys(("home_devices", "home_state", "home_control"), home_tool),
    **dict.fromkeys(("recent_notifications", "open_notification"), notification_tool),
}
