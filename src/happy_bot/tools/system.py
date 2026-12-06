"""Desktop and system control tools: sound, media, network, displays, appearance,
settings, clipboard, notifications, session actions and generic DBus calls.

Each tool wraps the command-line program the desktop already ships for that
job (``wpctl``, ``nmcli``, ``bluetoothctl``, ``kscreen-doctor``,
``plasma-apply-colorscheme``, ``kwriteconfig6``, ``notify-send``, ``qdbus6``,
``busctl``, ``loginctl``, ``systemctl``) and runs it as the user with a
timeout. A missing program is reported as a tool failure that names it.

Risk: everything here is ``change`` except

- the read tools (volume, Wi-Fi list, display list, colour scheme list);
- ``session_action`` for logout, restart and shutdown, which are ``danger``
  because open applications lose unsaved work;
- ``dbus_call`` on the system bus with a method that is not an obvious query,
  which is ``danger`` because system services can change the OS;
- ``write_kde_setting`` aimed at a system path.

``configure_displays`` refuses a request that would leave no display enabled. ``set_display_mode`` changes
one display's scale, mode (only one the display offers) or rotation and reads it back; undo restores the
previous ones (``undo_journal`` kind ``display_mode``).

Changes to the volume, colour scheme, a KDE setting and the clipboard record
the previous value in ``undo_journal`` so they can be undone
(``tools/undo.py``).

The clipboard is set through Klipper; when that fails in a Wayland session it is set with ``wl-copy``
(``desktop_context.set_wayland_clipboard``), and the text it held is read the same two ways for undo.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from typing import Any

from .. import desktop_context, undo_journal
from ..desktop_context import run_command
from ..shell_risk import SYSTEM_PATHS
from ..tool_storage import checked_kde_file
from .registry import RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, object_schema

SINK = "@DEFAULT_AUDIO_SINK@"
MEDIA_ACTIONS = {"play_pause": "PlayPause", "play": "Play", "pause": "Pause", "stop": "Stop",
                 "next": "Next", "previous": "Previous"}
SESSION_ACTIONS = ("lock", "suspend", "logout", "restart", "shutdown")



def _run(command: list[str], timeout: float = 20.0) -> str:
    """Run a program; return stdout, or raise ``ToolFailure`` with its error."""
    if not shutil.which(command[0]):
        raise ToolFailure(f"the '{command[0]}' command is not installed")
    result = run_command(command, timeout=timeout)
    if not result["ok"]:
        raise ToolFailure((result["stderr"] or result["stdout"]).strip() or f"{command[0]} failed")
    return result["stdout"].strip()


def _text(arguments: dict[str, Any], name: str, required: bool = True) -> str:
    value = arguments.get(name)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ToolFailure(f"'{name}' is required and must be text")
    return value


def volume_state() -> tuple[int | None, bool]:
    """The output volume in percent (None if unreadable) and whether it is muted."""
    output = _run(["wpctl", "get-volume", SINK])
    match = re.search(r"([0-9.]+)", output)
    return (round(float(match.group(1)) * 100) if match else None), "MUTED" in output


def get_volume(arguments: dict[str, Any]) -> str:
    percent, muted = volume_state()
    if percent is None:
        raise ToolFailure("there is no audio output to read the volume of")
    return f"Volume {percent}%" + (", muted" if muted else "")


def set_volume(arguments: dict[str, Any]) -> str:
    percent, mute = arguments.get("percent"), arguments.get("mute")
    if percent is None and mute is None:
        raise ToolFailure("give 'percent' (0 to 150), 'mute' (true or false), or both")
    if percent is not None and (isinstance(percent, bool) or not isinstance(percent, (int, float))
                                or not 0 <= percent <= 150):
        raise ToolFailure("'percent' must be a number from 0 to 150")
    if mute is not None and not isinstance(mute, bool):
        raise ToolFailure("'mute' must be true or false")
    previous, was_muted = volume_state()
    if percent is not None:
        _run(["wpctl", "set-volume", SINK, f"{percent / 100:.2f}"])
    if mute is not None:
        _run(["wpctl", "set-mute", SINK, "1" if mute else "0"])
    if previous is not None:
        undo_journal.record("volume", f"Changed the volume from {previous}%{' (muted)' if was_muted else ''}",
                            {"percent": previous, "mute": was_muted})
    return get_volume({})


def media_control(arguments: dict[str, Any]) -> str:
    action = arguments.get("action")
    if action not in MEDIA_ACTIONS:
        raise ToolFailure(f"'action' must be one of: {', '.join(MEDIA_ACTIONS)}")
    names = [line.split()[0] for line in _run(["busctl", "--user", "list", "--no-legend"]).splitlines()
             if line.startswith("org.mpris.MediaPlayer2.")]
    if not names:
        raise ToolFailure("no media player is running")
    wanted = _text(arguments, "player", required=False).lower()
    chosen = [name for name in names if wanted in name.lower()] if wanted else names[:1]
    if not chosen:
        raise ToolFailure(f"no running player matches '{wanted}'. Running: {', '.join(names)}")
    _run(["busctl", "--user", "call", chosen[0], "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player",
          MEDIA_ACTIONS[action]])
    return f"Sent {action} to {chosen[0].removeprefix('org.mpris.MediaPlayer2.')}."


def list_wifi_networks(arguments: dict[str, Any]) -> str:
    if _run(["nmcli", "-t", "-f", "WIFI", "radio"]) != "enabled":
        return "Wi-Fi is turned off. Use set_radio to turn it on."
    rows = _run(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list"], timeout=30.0)
    lines = []
    for row in rows.splitlines():
        in_use, ssid, signal, security = (row.replace("\\:", "\x00").split(":") + ["", "", "", ""])[:4]
        if ssid:
            lines.append(f"{'* ' if in_use.strip() else '  '}{ssid.replace(chr(0), ':')}  signal {signal}%  {security or 'open'}")
    return "\n".join(lines) or "No Wi-Fi networks are in range."


def connect_wifi(arguments: dict[str, Any]) -> str:
    ssid = _text(arguments, "ssid")
    command = ["nmcli", "device", "wifi", "connect", ssid]
    password = _text(arguments, "password", required=False)
    if password:
        command += ["password", password]
    return _run(command, timeout=60.0) or f"Connected to {ssid}."


def set_radio(arguments: dict[str, Any]) -> str:
    radio, enabled = arguments.get("radio"), arguments.get("enabled")
    if radio not in ("wifi", "bluetooth") or not isinstance(enabled, bool):
        raise ToolFailure("'radio' must be 'wifi' or 'bluetooth' and 'enabled' true or false")
    if radio == "wifi":
        _run(["nmcli", "radio", "wifi", "on" if enabled else "off"])
    else:
        _run(["bluetoothctl", "power", "on" if enabled else "off"])
    return f"{'Wi-Fi' if radio == 'wifi' else 'Bluetooth'} turned {'on' if enabled else 'off'}."


def _outputs() -> list[dict[str, Any]]:
    try:
        return json.loads(_run(["kscreen-doctor", "-j"]))["outputs"]
    except (ValueError, KeyError) as error:
        raise ToolFailure(f"could not read the display configuration: {error}") from error


def list_displays(arguments: dict[str, Any]) -> str:
    lines = []
    for output in _outputs():
        if not output.get("connected"):
            continue
        size = output.get("size") or {}
        # The mode in use carries the refresh rate; four significant digits keep 59.94 and round 143.98 to 144.
        mode = next((mode for mode in output.get("modes") or [] if mode.get("id") == output.get("currentModeId")), {})
        refresh = f", {float(mode['refreshRate']):.4g} Hz" if mode.get("refreshRate") else ""
        lines.append(f"{output['name']}: {'on' if output.get('enabled') else 'off'}, "
                     f"{size.get('width', '?')}x{size.get('height', '?')}{refresh}, scale {output.get('scale', 1)}"
                     + (", primary" if output.get("priority") == 1 else ""))
    return "\n".join(lines) or "No displays are connected."


def configure_displays(arguments: dict[str, Any]) -> str:
    enable, disable = arguments.get("enable") or [], arguments.get("disable") or []
    if not isinstance(enable, list) or not isinstance(disable, list) or not (enable or disable):
        raise ToolFailure("give 'enable' and/or 'disable' as lists of display names from list_displays")
    connected = {output["name"]: bool(output.get("enabled")) for output in _outputs() if output.get("connected")}
    unknown = [name for name in [*enable, *disable] if name not in connected]
    if unknown:
        raise ToolFailure(f"unknown display {unknown[0]!r}. Connected: {', '.join(connected)}")
    after = {name: (name in enable) or (state and name not in disable) for name, state in connected.items()}
    if not any(after.values()):
        raise ToolFailure("that would turn every display off; at least one must stay on")
    _run(["kscreen-doctor", *[f"output.{name}.enable" for name in enable],
          *[f"output.{name}.disable" for name in disable if name not in enable]], timeout=30.0)
    return "Displays now: " + ", ".join(f"{name} {'on' if state else 'off'}" for name, state in after.items())


ROTATIONS = {"normal": 1, "left": 2, "inverted": 4, "right": 8}  # kscreen-doctor's rotation numbers
SCALE_RANGE = (0.5, 3.0)


def _mode_text(mode: dict[str, Any]) -> str:
    size = mode.get("size") or {}
    return f"{size.get('width')}x{size.get('height')}@{round(float(mode.get('refreshRate') or 0))}"


def _display(name: str) -> dict[str, Any]:
    outputs = [output for output in _outputs() if output.get("connected")]
    found = next((output for output in outputs if output["name"] == name or (not name and len(outputs) == 1)), None)
    if found is None:
        raise ToolFailure(f"say which display: {', '.join(output['name'] for output in outputs)}")
    return found


def _display_state(output: dict[str, Any]) -> dict[str, Any]:
    mode = next((item for item in output.get("modes", []) if str(item.get("id")) == str(output.get("currentModeId"))), {})
    rotation = next((word for word, number in ROTATIONS.items() if number == output.get("rotation")), "normal")
    return {"display": output["name"], "scale": float(output.get("scale") or 1), "mode": _mode_text(mode) if mode else "",
            "rotation": rotation}


def set_display_mode(arguments: dict[str, Any]) -> str:
    """Scale, resolution and refresh rate, or rotation of one display (``kscreen-doctor``), as the Display page does."""
    output = _display(str(arguments.get("display") or ""))
    name, before, steps = output["name"], _display_state(output), []
    scale = arguments.get("scale")
    if scale is not None:
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not SCALE_RANGE[0] <= scale <= SCALE_RANGE[1]:
            raise ToolFailure(f"scale is a number from {SCALE_RANGE[0]} to {SCALE_RANGE[1]}, such as 1.25 for 125%")
        steps.append(f"output.{name}.scale.{round(float(scale), 2):g}")
    resolution = str(arguments.get("resolution") or "").strip().lower().replace(" ", "")
    refresh = arguments.get("refresh_rate")
    if resolution or refresh is not None:
        size = resolution or before["mode"].split("@")[0]
        modes = [mode for mode in output.get("modes", []) if _mode_text(mode).split("@")[0] == size]
        if refresh is not None:
            modes = [mode for mode in modes if abs(float(mode.get("refreshRate") or 0) - float(refresh)) < 1]
        if not modes:
            offered = sorted({_mode_text(mode) for mode in output.get("modes", [])})
            raise ToolFailure(f"{name} has no mode {size}{'@' + str(refresh) if refresh is not None else ''}. "
                              f"It offers: {', '.join(offered)}")
        best = max(modes, key=lambda mode: float(mode.get("refreshRate") or 0))
        steps.append(f"output.{name}.mode.{best['id']}")
    rotation = arguments.get("rotation")
    if rotation is not None:
        if rotation not in ROTATIONS:
            raise ToolFailure("rotation is one of " + ", ".join(ROTATIONS))
        steps.append(f"output.{name}.rotation.{rotation}")
    if not steps:
        raise ToolFailure("say what to change: scale, resolution, refresh_rate or rotation")
    _run(["kscreen-doctor", *steps], timeout=30.0)
    after = _display_state(_display(name))
    undo_journal.record("display_mode", f"Changed display {name} from {before['mode']}, scale {before['scale']:g}, "
                        f"{before['rotation']}", before)
    return (f"Display {name} is now {after['mode']}, scale {after['scale']:g}, rotation {after['rotation']} "
            f"(was {before['mode']}, scale {before['scale']:g}, {before['rotation']}).")


def restore_display_mode(data: dict[str, Any]) -> str:
    """Undo of ``set_display_mode`` (tools/undo.py)."""
    size, _, refresh = str(data.get("mode") or "").partition("@")
    return set_display_mode({"display": data["display"], "scale": data["scale"], "rotation": data["rotation"],
                             **({"resolution": size, "refresh_rate": float(refresh)} if size and refresh else {})})


def _color_schemes() -> tuple[list[str], str]:
    names, current = [], ""
    for line in _run(["plasma-apply-colorscheme", "--list-schemes"]).splitlines():
        match = re.match(r"^\s*\*\s+(\S+)(.*)$", line)
        if match:
            names.append(match.group(1))
            if "current" in match.group(2):
                current = match.group(1)
    return names, current


def list_color_schemes(arguments: dict[str, Any]) -> str:
    names, current = _color_schemes()
    return f"Current: {current}\nAvailable: {', '.join(names)}"


def set_color_scheme(arguments: dict[str, Any]) -> str:
    wanted = _text(arguments, "scheme").strip()
    names, current = _color_schemes()
    matches = [name for name in names if name.lower() == wanted.lower()]
    if not matches:
        raise ToolFailure(f"no colour scheme named '{wanted}'. Available: {', '.join(names)}")
    if matches[0] == current:
        return f"The colour scheme is already {current}."
    _run(["plasma-apply-colorscheme", matches[0]])
    undo_journal.record("color_scheme", f"Changed the colour scheme from {current} to {matches[0]}", {"scheme": current})
    return f"Colour scheme changed from {current} to {matches[0]}."


def classify_kde_setting(arguments: dict[str, Any]) -> tuple[str, str]:
    target = str(arguments.get("file") or "")
    if target.startswith("/") and any(target == root or target.startswith(root + "/") for root in SYSTEM_PATHS):
        return RISK_DANGER, f"{target} is a system location"
    return RISK_CHANGE, ""


def write_kde_setting(arguments: dict[str, Any]) -> str:
    file, group, key = (_text(arguments, name) for name in ("file", "group", "key"))
    value = arguments.get("value")
    if not isinstance(value, (str, int, float, bool)):
        raise ToolFailure("'value' is required")
    text = str(value).lower() if isinstance(value, bool) else str(value)
    checked_kde_file(file)
    previous = read_kde_value(file, group, key)
    _run(["kwriteconfig6", "--file", file, "--group", group, "--key", key, text])
    undo_journal.record("kde_setting", f"Set [{group}] {key} in {file}",
                        {"file": file, "group": group, "key": key, "previous": previous})
    return f"Set [{group}] {key} = {text} in {file}. Some applications apply it only after a restart."


# What kreadconfig6 prints for a key that is not set. A program argument cannot hold a null byte (the
# earlier "\x00unset\x00" made every read fail), so it is text no real setting holds.
_UNSET = "__happy_bot_unset_5c1e__"


def read_kde_value(file: str, group: str, key: str) -> str | None:
    """A KDE setting's current value, or None when it is not set (or cannot be read)."""
    if not shutil.which("kreadconfig6"):
        return None
    result = run_command(["kreadconfig6", "--file", file, "--group", group, "--key", key, "--default", _UNSET], timeout=5)
    value = result["stdout"].rstrip("\n") if result["ok"] else _UNSET
    return None if value == _UNSET else value


def write_clipboard(text: str) -> None:
    try:
        _run(["qdbus6", "org.kde.klipper", "/klipper", "org.kde.klipper.klipper.setClipboardContents", text])
    except ToolFailure:
        if not os.environ.get("WAYLAND_DISPLAY"):
            raise
        try:
            desktop_context.set_wayland_clipboard(text)
        except RuntimeError as error:
            raise ToolFailure(str(error)) from error


def set_clipboard(arguments: dict[str, Any]) -> str:
    text = _text(arguments, "text")
    previous = run_command(["qdbus6", "org.kde.klipper", "/klipper", "org.kde.klipper.klipper.getClipboardContents"],
                           timeout=5) if shutil.which("qdbus6") else {"ok": False}
    prior_text = previous["stdout"].removesuffix("\n") if previous["ok"] else None
    if prior_text is None and os.environ.get("WAYLAND_DISPLAY"):
        prior_text = desktop_context.wayland_clipboard_text()
    write_clipboard(text)
    if prior_text is not None:
        undo_journal.record("clipboard", "Replaced the clipboard", {"text": prior_text})
    return f"Clipboard set ({len(text)} characters)."


def send_notification(arguments: dict[str, Any]) -> str:
    title = _text(arguments, "title")
    _run(["notify-send", "--app-name=Happy Bot", "--", title, _text(arguments, "body", required=False)])
    return "Notification shown."


def classify_session(arguments: dict[str, Any]) -> tuple[str, str]:
    action = arguments.get("action")
    if action in ("logout", "restart", "shutdown"):
        return RISK_DANGER, "open applications will close and may lose unsaved work"
    return RISK_CHANGE, ""


def session_action(arguments: dict[str, Any]) -> str:
    action = arguments.get("action")
    if action not in SESSION_ACTIONS:
        raise ToolFailure(f"'action' must be one of: {', '.join(SESSION_ACTIONS)}")
    if action == "lock":
        _run(["loginctl", "lock-session"])
    elif action == "suspend":
        _run(["systemctl", "suspend"])
    else:
        method = {"logout": "logout", "restart": "logoutAndReboot", "shutdown": "logoutAndShutdown"}[action]
        _run(["qdbus6", "org.kde.Shutdown", "/Shutdown", f"org.kde.Shutdown.{method}"])
    return f"Requested: {action}."


def classify_dbus(arguments: dict[str, Any]) -> tuple[str, str]:
    known = {
        ("session", "org.kde.KWin", "org.kde.KWin.showDesktop"),
        ("system", "org.freedesktop.login1", "org.freedesktop.login1.Manager.ListSessions"),
    }
    target = arguments.get("bus", "session"), arguments.get("service"), arguments.get("method")
    if target in known:
        return RISK_CHANGE, ""
    return RISK_DANGER, "the effects of this D-Bus method require one-time approval"


def dbus_call(arguments: dict[str, Any]) -> str:
    bus = arguments.get("bus", "session")
    if bus not in ("session", "system"):
        raise ToolFailure("'bus' must be 'session' or 'system'")
    service, path, method = (_text(arguments, name) for name in ("service", "path", "method"))
    values = arguments.get("arguments") or []
    if not isinstance(values, list):
        raise ToolFailure("'arguments' must be a list")
    command = ["qdbus6", *(["--system"] if bus == "system" else []), service, path, method,
               *[str(value).lower() if isinstance(value, bool) else str(value) for value in values]]
    return _run(command) or "(the call returned nothing)"


def system_tools() -> list[Tool]:
    text = {"type": "string"}
    names = {"type": "array", "items": {"type": "string"}}

    def change(name, description, schema, handler, summary, classify=None) -> Tool:
        return Tool(name, description, schema, RISK_CHANGE, handler, classify=classify, summarize=summary)

    return [
        Tool("get_volume", "Current output volume and whether sound is muted.", object_schema(), RISK_READ, get_volume),
        change("set_volume", "Change the output volume or mute state. Supply only the fields the user asks to change.",
               object_schema({"percent": {"type": "number", "description": "0 to 150. Omit to keep the volume."},
                              "mute": {"type": "boolean", "description": "True mutes and false unmutes. "
                                       "Omit for a volume-only request to preserve the current mute state."}}),
               set_volume, lambda a: f"Set volume {a.get('percent', '')} mute={a.get('mute', '')}".strip()),
        change("media_control", "Control the media player running on this computer: play_pause, play, pause, stop, "
               "next, previous. A speaker or TV in a room of the home is a smart-home device: use home_control.",
               object_schema({"action": {"type": "string", "enum": list(MEDIA_ACTIONS)},
                              "player": {"type": "string", "description": "Part of the player name, if several run"}},
                             ["action"]), media_control, lambda a: f"Media: {a.get('action', '')}"),
        Tool("list_wifi_networks", "Wi-Fi networks in range with signal and security; the connected one is starred.",
             object_schema(), RISK_READ, list_wifi_networks),
        change("connect_wifi", "Connect to a Wi-Fi network by name. Give the password only for a network that "
               "has not been used before.", object_schema({"ssid": text, "password": text}, ["ssid"]),
               connect_wifi, lambda a: f"Connect to Wi-Fi {a.get('ssid', '')}"),
        change("set_radio", "Turn one radio, Wi-Fi or Bluetooth, on or off. Change only radios the user asks "
               "to switch. If asked to leave a radio on or off, skip it. Use two calls only when both "
               "radios are explicitly requested to change.",
               object_schema({"radio": {"type": "string", "enum": ["wifi", "bluetooth"]}, "enabled": {"type": "boolean"}},
                             ["radio", "enabled"]), set_radio,
               lambda a: f"Turn {a.get('radio', '')} {'on' if a.get('enabled') else 'off'}"),
        Tool("list_displays", "Connected displays: name, on or off, resolution, refresh rate, scale, which is primary.",
             object_schema(), RISK_READ, list_displays),
        change("configure_displays", "Turn displays on or off by name. To use only an external monitor, enable it "
               "and disable the others.", object_schema({"enable": names, "disable": names}), configure_displays,
               lambda a: f"Displays: enable {a.get('enable') or []}, disable {a.get('disable') or []}"),
        change("set_display_mode", "Change one display's scale (1.25 is 125%), resolution and refresh rate, or "
               "rotation, as the Display settings page does. list_displays names the displays.",
               object_schema({"display": text, "scale": {"type": "number"},
                              "resolution": {"type": "string", "description": "WIDTHxHEIGHT, such as 2560x1440"},
                              "refresh_rate": {"type": "number", "description": "Hz"},
                              "rotation": {"type": "string", "enum": list(ROTATIONS)}}, []), set_display_mode,
               lambda a: "Display " + ", ".join(f"{k} {v}" for k, v in a.items())),
        Tool("list_color_schemes", "The current Plasma colour scheme and the installed ones.", object_schema(),
             RISK_READ, list_color_schemes),
        change("set_color_scheme", "Switch the Plasma colour scheme, for example BreezeDark for dark mode or "
               "BreezeLight for light mode.", object_schema({"scheme": text}, ["scheme"]), set_color_scheme,
               lambda a: f"Colour scheme {a.get('scheme', '')}"),
        change("write_kde_setting", "Write one KDE configuration value outside the KDE settings schemas "
               "(kwriteconfig6). For a known desktop setting, use change_desktop_setting. Read an outside-schema "
               "key first with read_kde_setting.", object_schema({"file": text, "group": text, "key": text,
                                                   "value": {"type": ["string", "number", "boolean"]}},
                                                  ["file", "group", "key", "value"]), write_kde_setting,
               lambda a: f"Set {a.get('file', '')} [{a.get('group', '')}] {a.get('key', '')} = {a.get('value', '')}",
               classify_kde_setting),
        change("set_clipboard", "Put text on the clipboard.", object_schema({"text": text}, ["text"]), set_clipboard,
               lambda a: f"Set clipboard ({len(str(a.get('text', '')))} characters)"),
        change("send_notification", "Show a desktop notification.", object_schema({"title": text, "body": text}, ["title"]),
               send_notification, lambda a: f"Notify: {a.get('title', '')}"),
        change("session_action", "Lock the screen, suspend, log out, restart or shut down the computer.",
               object_schema({"action": {"type": "string", "enum": list(SESSION_ACTIONS)}}, ["action"]), session_action,
               lambda a: f"Session: {a.get('action', '')}", classify_session),
        change("dbus_call", "Call a D-Bus method on the session or system bus for desktop features no other tool "
               "covers. Copy the full interface-qualified method exactly when supplied, even when its interface "
               "repeats the service name.",
               object_schema({"bus": {"type": "string", "enum": ["session", "system"]}, "service": text, "path": text,
                              "method": {"type": "string", "description": "Complete interface and member, "
                                         "e.g. org.kde.KWin.showDesktop"},
                              "arguments": {"type": "array", "items": {}}}, ["service", "path", "method"]),
               dbus_call, lambda a: f"DBus {a.get('bus', 'session')}: {a.get('service', '')} {a.get('method', '')}",
               classify_dbus),
    ]
