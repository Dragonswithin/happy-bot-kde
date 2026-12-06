"""Widget tools: see, add, set up and remove Plasma widgets on the desktop and the panels.

KDE ships many widgets with Plasma itself (a weather report, clocks, notes, system monitors, a
calculator, ...). Most are compiled plugins (``/usr/lib/qt6/plugins/plasma/applets``), not folders in
``/usr/share/plasma/plasmoids``, so a model that looked only there decided the weather widget was
missing and tried to install a package it made up with sudo (2026-11-29). These tools ask the running
Plasma shell instead, through the same scripting interface as tools/panels.py (``panels._evaluate``):

- ``list_widgets`` (``read``): the widgets Plasma can add (``knownWidgetTypes``: plugin ids, with each
  packaged widget's own name from its ``metadata.json``), optionally filtered by a word, and what is
  on the desktop of each screen and on each panel, with widget ids.
- ``add_widget`` (``change``): add one by plugin id or a word from it ("weather", "analogclock") to a
  screen's desktop or a panel. For the Weather Report widget, ``place`` sets its location (``WEATHER_GROUP``):
  weather_stations.py finds the station through KDE's own weather providers (never when the user's
  "local only" setting is on); when no station fits, the widget is added and its settings are opened
  so the user picks one. Undo removes the widget again (``undo_journal`` kind ``widget_added``).
- ``configure_widget`` (``change``): set entries of a widget's own settings
  (``{"Group/key": value}``, as its configuration schema names them), set a weather widget's
  ``place``, or open its settings window (``open_settings``).
- ``remove_widget`` (``danger``: its settings, such as a note's text, go with it).

Scripts are built from ``json.dumps`` of checked values only, never from the model's text directly.
Each script blocks for at most ``panels.TIMEOUT`` seconds. After a change the widget is read back, so a
change that did not take is reported as a failure.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .. import undo_journal, weather_stations
from .panels import _evaluate
from .registry import RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, object_schema

WEATHER = "org.kde.plasma.weather"
# The Weather Report widget's station (its schema, main.xml, Plasma 6.8): ``provider`` and ``placeInfo`` say
# which station; ``placeDisplayName`` is what its settings show. Given a legacy ``<provider>|weather|...``
# source as ``placeInfo``, the widget fetches the forecast and rewrites both in its own form (checked
# 2026-11-29); the older ``source`` setting alone is read only when the widget loads, so it is cleared.
WEATHER_GROUP = "WeatherStation"
_SETTING_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_ .-]*(/[A-Za-z0-9][A-Za-z0-9_ .-]*)*$")  # "Group/key"
_STATE = """
function describe(c, where) {
    return {id: c.id, screen: c.screen, location: where || c.location,
            widgets: c.widgets().map(function (w) { return {id: w.id, type: w.type}; })};
}
var desktopsNow = desktopsForActivity(currentActivity()).map(function (d) { return describe(d, "desktop"); });
print(JSON.stringify({known: knownWidgetTypes, desktops: desktopsNow, panels: panels().map(function (p) { return describe(p); })}));
"""


def _json(script: str) -> Any:
    answer = _evaluate(script)
    try:
        return json.loads(answer or "null")
    except ValueError as error:
        raise ToolFailure("the Plasma shell's answer could not be read: " + answer[:200]) from error


def state() -> dict[str, Any]:
    found = _json(_STATE)
    if not isinstance(found, dict):
        raise ToolFailure("the Plasma shell did not describe its widgets")
    return found


def _names() -> dict[str, str]:
    """Readable names of packaged widgets (``metadata.json`` ``KPlugin.Name``), by plugin id."""
    roots = [Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")]
    roots += [Path(folder) for folder in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if folder]
    names: dict[str, str] = {}
    for root in roots:
        try:
            folders = list((root / "plasma" / "plasmoids").iterdir())
        except OSError:
            continue
        for folder in folders:
            try:
                plugin = json.loads((folder / "metadata.json").read_text(encoding="utf-8")).get("KPlugin") or {}
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(plugin.get("Name"), str):
                names.setdefault(folder.name, plugin["Name"])
    return names


def _label(plugin: str, names: dict[str, str]) -> str:
    return f"{names[plugin]} ({plugin})" if plugin in names else plugin


def resolve(wanted: str, known: list[str], names: dict[str, str]) -> str:
    """The plugin id meant by ``wanted``: an exact id, else the one whose id or name contains it."""
    wanted = wanted.strip()
    if wanted in known:
        return wanted
    word = wanted.lower().replace(" ", "")
    exact = [plugin for plugin in known if plugin.lower().rsplit(".", 1)[-1] == word]
    found = exact or [plugin for plugin in known
                      if word and (word in plugin.lower() or word in names.get(plugin, "").lower().replace(" ", ""))]
    if len(found) == 1:
        return found[0]
    if not found:
        raise ToolFailure(f"Plasma has no widget matching {wanted!r}; list_widgets shows the ones it can add")
    raise ToolFailure(f"several widgets match {wanted!r}: " + ", ".join(_label(plugin, names) for plugin in found[:12])
                      + ". Give the exact id.")


def _containers(now: dict[str, Any]) -> list[dict[str, Any]]:
    return [*now.get("desktops", []), *now.get("panels", [])]


def _find(now: dict[str, Any], widget_id: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    for container in _containers(now):
        for widget in container["widgets"]:
            if str(widget["id"]) == str(widget_id):
                return container, widget
    raise ToolFailure(f"there is no widget {widget_id}; list_widgets shows them")


def _where(container: dict[str, Any]) -> str:
    if container["location"] == "desktop":
        return f"the desktop of screen {container['screen']}"
    return f"panel {container['id']} ({container['location']} edge)"


def list_widgets(arguments: dict[str, Any]) -> str:
    now, names = state(), _names()
    word = str(arguments.get("filter") or "").strip().lower()
    known = sorted(plugin for plugin in now.get("known", [])
                   if not word or word in plugin.lower() or word in names.get(plugin, "").lower())
    lines = []
    for container in _containers(now):
        shown = ", ".join(f"{widget['type']} (id {widget['id']})" for widget in container["widgets"]) or "nothing"
        lines.append(f"On {_where(container)}: {shown}")
    lines.append(f"Plasma can add {len(known)} widget{'s' if len(known) != 1 else ''}"
                 + (f" matching {word!r}" if word else "") + ": " + ", ".join(_label(plugin, names) for plugin in known))
    return "\n".join(lines)


def _script_widget(widget_id: int) -> str:
    """JavaScript that finds widget ``widget_id`` as ``w`` (or prints "missing")."""
    return ("var w = null; desktopsForActivity(currentActivity()).concat(panels()).forEach(function (c) { "
            "c.widgets().forEach(function (x) { if (x.id == %d) w = x; }); });" % int(widget_id))


def _write_settings(widget_id: int, settings: dict[str, Any]) -> None:
    writes = []
    for name, value in settings.items():
        *groups, key = name.split("/")
        writes.append("w.currentConfigGroup = %s; w.writeConfig(%s, %s);" % (
            json.dumps(groups or ["General"]), json.dumps(key), json.dumps(value)))
    _evaluate(_script_widget(widget_id) + " if (w) { " + " ".join(writes) + " w.reloadConfig(); print('ok'); }")


def _read_settings(widget_id: int, names: list[str]) -> dict[str, Any]:
    reads = []
    for name in names:
        *groups, key = name.split("/")
        reads.append("w.currentConfigGroup = %s; out[%s] = w.readConfig(%s);" % (
            json.dumps(groups or ["General"]), json.dumps(name), json.dumps(key)))
    found = _json(_script_widget(widget_id) + " var out = {}; if (w) { " + " ".join(reads) + " } print(JSON.stringify(out));")
    return found if isinstance(found, dict) else {}


def _open_settings(widget_id: int) -> None:
    _evaluate(_script_widget(widget_id) + " if (w) w.showConfigurationInterface();")


def _checked_settings(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ToolFailure("settings must be an object of \"Group/key\": value")
    for name, item in value.items():
        if not _SETTING_NAME.match(name) or not isinstance(item, (str, int, float, bool)):
            raise ToolFailure(f"invalid setting {name!r}: names are \"Group/key\", values text, numbers or true/false")
    return value


def _place_weather(widget_id: int, place: str, local_only: bool) -> str:
    """Set a weather widget's station for ``place``; what happened, in words."""
    if local_only:
        _open_settings(widget_id)
        return ("The \"local only\" setting is on, so no weather service was asked about the place; "
                "its settings are open for the user to choose a location.")
    stations = weather_stations.find(place)
    station = weather_stations.best(place, stations)
    if station is None:
        _open_settings(widget_id)
        found = "; ".join(item["name"] for item in stations[:5])
        return (f"No weather station clearly matches {place!r}" + (f" (found: {found})" if found else "")
                + "; its settings are open for the user to choose a location.")
    _write_settings(widget_id, {f"{WEATHER_GROUP}/provider": station["provider"],
                                f"{WEATHER_GROUP}/placeInfo": station["source"],
                                f"{WEATHER_GROUP}/placeDisplayName": station["name"], f"{WEATHER_GROUP}/source": ""})
    if _read_settings(widget_id, [f"{WEATHER_GROUP}/provider"]).get(f"{WEATHER_GROUP}/provider") != station["provider"]:
        raise ToolFailure("Plasma did not keep the weather station")
    return f"Its location is {station['name']} ({station['provider']})."


def add_widget(arguments: dict[str, Any], local_only: bool = False) -> str:
    now, names = state(), _names()
    plugin = resolve(str(arguments.get("widget") or ""), now.get("known", []), names)
    panel = arguments.get("panel")
    if panel not in (None, ""):
        target = next((item for item in now.get("panels", []) if str(item["id"]) == str(panel)), None)
        if target is None:
            raise ToolFailure(f"there is no panel {panel}; list_panels shows them")
        container = "panels().filter(function (p) { return p.id == %d; })[0]" % int(target["id"])
    else:
        screen = arguments.get("screen", 0)
        if isinstance(screen, bool) or not isinstance(screen, int) or screen < 0:
            raise ToolFailure("screen must be a screen number (0 is the first)")
        if not any(item["screen"] == screen for item in now.get("desktops", [])):
            raise ToolFailure(f"there is no desktop on screen {screen}")
        container = f"desktopForScreen({screen})"
    added = _json(f"var c = {container}; var w = c.addWidget({json.dumps(plugin)}); print(JSON.stringify(w ? w.id : null));")
    if not isinstance(added, int):
        raise ToolFailure(f"Plasma did not add {plugin}")
    holder, _widget = _find(state(), added)
    undo_journal.record("widget_added", f"Added the {plugin} widget to {_where(holder)}", {"id": added})
    result = f"Added {_label(plugin, names)} to {_where(holder)} (widget id {added})."
    settings = _checked_settings(arguments.get("settings"))
    if settings:
        _write_settings(added, settings)
    place = str(arguments.get("place") or "").strip()
    if plugin == WEATHER:
        result += " " + (_place_weather(added, place, local_only) if place else
                         "No place was given; ask the user which town, then use configure_widget with place.")
    return result


def configure_widget(arguments: dict[str, Any], local_only: bool = False) -> str:
    container, widget = _find(state(), arguments.get("id"))
    widget_id = int(widget["id"])
    settings = _checked_settings(arguments.get("settings"))
    done = []
    if settings:
        _write_settings(widget_id, settings)
        after = _read_settings(widget_id, list(settings))
        missed = [name for name, value in settings.items() if str(after.get(name)) != str(value).lower()
                  and str(after.get(name)) != str(value)]
        if missed:
            raise ToolFailure("Plasma did not keep: " + ", ".join(missed))
        done.append("Set " + ", ".join(f"{name} = {value}" for name, value in settings.items()) + ".")
    place = str(arguments.get("place") or "").strip()
    if place:
        if widget["type"] != WEATHER:
            raise ToolFailure("place is only for the weather widget (org.kde.plasma.weather)")
        done.append(_place_weather(widget_id, place, local_only))
    if arguments.get("open_settings") is True and not any("settings are open" in item for item in done):
        _open_settings(widget_id)
        done.append("Its settings window is open for the user.")
    if not done:
        raise ToolFailure("say what to change: settings, place (weather) or open_settings")
    return f"{widget['type']} on {_where(container)}: " + " ".join(done)


def remove_widget(arguments: dict[str, Any]) -> str:
    container, widget = _find(state(), arguments.get("id"))
    _evaluate(_script_widget(int(widget["id"])) + " if (w) w.remove();")
    try:
        _find(state(), widget["id"])
    except ToolFailure:
        return f"Removed {widget['type']} from {_where(container)}."
    raise ToolFailure("Plasma did not remove the widget")


def remove_added(data: dict[str, Any]) -> str:
    """Undo of ``add_widget`` (tools/undo.py)."""
    return remove_widget({"id": data["id"]})


def widget_tools(local_only: bool = False) -> list[Tool]:
    settings = {"type": "object", "description": "Map exact case-sensitive setting names to values. A bare key "
                "uses General. Preserve a key supplied by the user verbatim. Use Group/key for an explicit group."}
    return [
        Tool("list_widgets", "List the Plasma widgets on the desktop and the panels (with ids), and the widgets Plasma "
             "can add: KDE ships many (weather report, clocks, notes, calculator, system monitors). Check here before "
             "installing anything for the desktop.",
             object_schema({"filter": {"type": "string", "description": "Only widgets whose id or name contains this"}}, []),
             RISK_READ, list_widgets, summarize=lambda a: "List the widgets"),
        Tool("add_widget", "Add a Plasma widget to a screen's desktop (default: the first screen) or a panel. For the "
             "weather widget give place (the user's town, with state or country when known) to set its location.",
             object_schema({
                 "widget": {"type": "string", "description": "Plugin ID from list_widgets or the widget's full name "
                            "(for example, 'Analog Clock'). Preserve qualifiers such as analog or digital."},
                 "screen": {"type": "integer", "description": "Screen number for the desktop, 0 is the first"},
                 "panel": {"type": "string", "description": "A panel id from list_panels, to add it there instead"},
                 "place": {"type": "string", "description": "Weather widget only: the town, e.g. \"Portland, OR\""},
                 "settings": settings,
             }, ["widget"]),
             RISK_CHANGE, lambda arguments: add_widget(arguments, local_only),
             summarize=lambda a: f"Add the {a.get('widget', '')} widget"),
        Tool("configure_widget", "Change a Plasma widget's settings, set a weather widget's place, or open its settings "
             "window for the user (open_settings).",
             object_schema({
                 "id": {"type": "integer", "description": "The widget id from list_widgets"},
                 "settings": settings,
                 "place": {"type": "string", "description": "Weather widget only: the town"},
                 "open_settings": {"type": "boolean"},
             }, ["id"]),
             RISK_CHANGE, lambda arguments: configure_widget(arguments, local_only),
             summarize=lambda a: f"Change widget {a.get('id')}"),
        Tool("remove_widget", "Remove a Plasma widget from the desktop or a panel; its settings go with it.",
             object_schema({"id": {"type": "integer", "description": "The widget id from list_widgets"}}, ["id"]),
             RISK_DANGER, remove_widget, summarize=lambda a: f"Remove widget {a.get('id')}"),
    ]
