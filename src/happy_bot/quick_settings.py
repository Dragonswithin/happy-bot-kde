"""The start screen's quick settings and power buttons (QuickSettings.qml): the computer's state at a glance,
changed with one click. Asked for by the maintainer on 2026-11-30, so the panel's system tray is needed less.

``read`` gathers each state on its own, so one that cannot be read (no battery, no adjustable backlight, no
Bluetooth adapter) is ``None`` and the others still show:

- ``volume``: ``{"percent", "muted"}`` (``wpctl``, tools/system.py ``volume_state``);
- ``brightness``: ``{"percent"}`` (PowerDevil over DBus, tools/power.py ``brightness_percent``);
- ``wifi``: ``{"on", "network"}`` and ``bluetooth``: ``{"on"}`` (``nmcli``, ``bluetoothctl``);
- ``dnd``: ``{"on"}``, whether the desktop holds notifications back (``org.freedesktop.Notifications``
  ``Inhibited``, so a Do Not Disturb set in Plasma counts too);
- ``night_light``: ``{"on"}``; ``power_profile``: ``{"current", "choices"}`` (``powerprofilesctl``);
- ``keyboard``: ``{"layouts": [{"short", "name"}], "current"}`` (index into the layouts);
- ``battery``: ``{"percent", "state"}`` of the first battery (``upower``).

``change(setting, value)`` changes one through the same built-in tool the AI uses (``CHANGES`` maps each to
the tool and its arguments), run through the tool registry, so tools the user switched off stay off and each
tool keeps its own undo step. The click is the user's consent to that one change, as for an instant command
(quick_commands.py), and it is written to the action log (``permissions.append_audit``). Do Not Disturb turned
on here lasts until it is turned off, at most the tool's 24 hours.

``session(action, confirmed)`` is a power button: lock, sleep, log out, restart or shut down (tools/system.py
``session_action``). Log out, restart and shut down close every application, so they need ``confirmed``
(the page asks "Are you sure?" in place first) and are refused without it.

Routes, merged into the daemon's ``ROUTES``: ``GET /quick-settings`` (``read``), ``POST /quick-settings``
``{"setting", "value"}`` (``change``, then the new state) and ``POST /quick-settings/session``
``{"action", "confirmed"}``. Each reading or change runs a command or DBus call and blocks the request a
moment; nothing is sent anywhere.
"""

from __future__ import annotations

import re
import shutil
import time
from typing import TYPE_CHECKING, Any, Callable

from .desktop_context import run_command

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
DND_MINUTES = 1440  # Do Not Disturb from here lasts until turned off, at most the tool's limit


class QuickSettingsError(ValueError):
    """A change or power button that cannot be done; the message says why, for the user."""


def _output(command: list[str]) -> str:
    if not shutil.which(command[0]):
        raise QuickSettingsError(f"{command[0]} is not installed")
    result = run_command(command, timeout=10)
    if not result["ok"]:
        raise QuickSettingsError((result["stderr"] or result["stdout"]).strip() or f"{command[0]} failed")
    return result["stdout"].strip()


def _volume() -> dict[str, Any]:
    from .tools.system import volume_state
    percent, muted = volume_state()
    return {"percent": percent, "muted": muted}


def _brightness() -> dict[str, Any]:
    from .tools.power import brightness_percent
    return {"percent": brightness_percent()}


def _wifi() -> dict[str, Any]:
    on = _output(["nmcli", "-t", "-f", "WIFI", "radio"]) == "enabled"
    network = ""
    for line in _output(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show", "--active"]).splitlines():
        name, _, kind = line.rpartition(":")
        if kind == "802-11-wireless":
            network = name.replace("\\:", ":")
            break
    return {"on": on, "network": network}


def _bluetooth() -> dict[str, Any]:
    shown = _output(["bluetoothctl", "show"])
    if "Powered:" not in shown:
        raise QuickSettingsError("no Bluetooth adapter")
    return {"on": bool(re.search(r"Powered:\s*yes", shown))}


def _dnd() -> dict[str, Any]:
    from . import session_dbus
    state = session_dbus.properties("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                                    "org.freedesktop.Notifications")
    return {"on": bool(state.get("Inhibited"))}


def _night_light() -> dict[str, Any]:
    from .tools.power import night_light_enabled
    return {"on": night_light_enabled()}


def _power_profile() -> dict[str, Any]:
    current = _output(["powerprofilesctl", "get"])
    choices = re.findall(r"^\*?\s*([a-z-]+):\s*$", _output(["powerprofilesctl", "list"]), re.M)
    return {"current": current, "choices": choices}


def _keyboard() -> dict[str, Any]:
    from .tools.appearance import _layouts
    layouts, current = _layouts()
    return {"layouts": [{"short": short + (f"-{variant}" if variant else ""), "name": name}
                        for short, variant, name in layouts], "current": current}


def _battery() -> dict[str, Any]:
    devices = [line.strip() for line in _output(["upower", "-e"]).splitlines() if "battery_" in line]
    if not devices:
        raise QuickSettingsError("no battery")
    fields = {key.strip(): value.strip() for key, _, value in
              (line.partition(":") for line in _output(["upower", "-i", devices[0]]).splitlines()) if value}
    percent = re.match(r"(\d+)", fields.get("percentage", ""))
    return {"percent": int(percent.group(1)) if percent else None, "state": fields.get("state", "")}


READERS: dict[str, Callable[[], dict[str, Any]]] = {
    "volume": _volume, "brightness": _brightness, "wifi": _wifi, "bluetooth": _bluetooth, "dnd": _dnd,
    "night_light": _night_light, "power_profile": _power_profile, "keyboard": _keyboard, "battery": _battery,
}


def read() -> dict[str, Any]:
    """Every state, each ``None`` when it cannot be read here."""
    state: dict[str, Any] = {}
    for name, reader in READERS.items():
        try:
            state[name] = reader()
        except Exception:  # noqa: BLE001 - one missing device or service must not hide the others
            state[name] = None
    return state


def _percent(value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise QuickSettingsError(f"choose a value from {low} to {high}")
    return round(value)


def _switch(value: Any) -> bool:
    if not isinstance(value, bool):
        raise QuickSettingsError("this is on or off")
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise QuickSettingsError("choose one from the list")
    return value.strip()


# setting -> (tool, value -> tool arguments)
CHANGES: dict[str, tuple[str, Callable[[Any], dict[str, Any]]]] = {
    "volume": ("set_volume", lambda value: {"percent": _percent(value, 0, 150)}),
    "mute": ("set_volume", lambda value: {"mute": _switch(value)}),
    "brightness": ("set_brightness", lambda value: {"percent": _percent(value, 1, 100)}),
    "wifi": ("set_radio", lambda value: {"radio": "wifi", "enabled": _switch(value)}),
    "bluetooth": ("set_radio", lambda value: {"radio": "bluetooth", "enabled": _switch(value)}),
    "dnd": ("do_not_disturb", lambda value: {"minutes": DND_MINUTES} if _switch(value) else {"off": True}),
    "night_light": ("set_night_light", lambda value: {"enabled": _switch(value)}),
    "power_profile": ("set_power_profile", lambda value: {"profile": _text(value)}),
    "keyboard": ("set_keyboard_layout", lambda value: {"layout": _text(value)}),
}
SESSION = {"lock", "suspend", "logout", "restart", "shutdown"}
NEEDS_CONFIRMING = {"logout", "restart", "shutdown"}


def _run_tool(server: "AssistantServer", tool: str, arguments: dict[str, Any], what: str) -> str:
    from .permissions import append_audit
    from .tools.catalog import builtin_tools
    from .tools.registry import ToolRegistry

    registry = ToolRegistry(builtin_tools(server.settings.get("agent")))
    if registry.get(tool) is None:
        raise QuickSettingsError("The tools for this are switched off in Happy Bot's settings.")
    ok, report = registry.run(tool, arguments)
    append_audit(server.runtime_dir, {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": tool,
                                      "risk": "change", "arguments": str(arguments)[:2000],
                                      "outcome": f"ran from {what}" if ok else f"failed from {what}"})
    if not ok:
        raise QuickSettingsError(report)
    return report


def change(server: "AssistantServer", setting: Any, value: Any) -> str:
    """Change one setting (``CHANGES``); returns the tool's report, or raises ``QuickSettingsError``."""
    if setting not in CHANGES:
        raise QuickSettingsError(f"setting must be one of {', '.join(CHANGES)}")
    tool, arguments = CHANGES[setting]
    return _run_tool(server, tool, arguments(value), "the quick settings")


def session(server: "AssistantServer", action: Any, confirmed: Any = False) -> str:
    """A power button (``SESSION``); those in ``NEEDS_CONFIRMING`` only with ``confirmed``."""
    if action not in SESSION:
        raise QuickSettingsError(f"action must be one of {', '.join(sorted(SESSION))}")
    if action in NEEDS_CONFIRMING and confirmed is not True:
        raise QuickSettingsError("This closes every application; confirm it first.")
    return _run_tool(server, "session_action", {"action": action}, "the power buttons")


def get_state(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, **read()}


def post_change(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        message = change(server, body.get("setting"), body.get("value"))
    except QuickSettingsError as error:
        return 400, {"ok": False, "error": str(error), "code": "invalid"}
    return 200, {"ok": True, "message": message, **read()}


def post_session(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        message = session(server, body.get("action"), body.get("confirmed"))
    except QuickSettingsError as error:
        return 400, {"ok": False, "error": str(error), "code": "invalid"}
    return 200, {"ok": True, "message": message}


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/quick-settings"): get_state,
    ("POST", "/quick-settings"): post_change,
    ("POST", "/quick-settings/session"): post_session,
}
