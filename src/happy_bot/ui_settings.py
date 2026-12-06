"""Happy Bot's look and feel, kept once in the daemon's settings: the ``ui`` settings.

Happy Bot runs as an app (the floating Happy Bot, ``app_control``) and, optionally, as a panel
widget: two copies of the same widget, which Plasma would give separate settings. Its settings
belong to the app: these live in the daemon's settings (``settings.py`` stores them, under ``ui``),
the app's Appearance page and the setup wizard's Web search step change them (``POST /ui``) and both copies read them (``GET /health``),
so the panel's popup looks and behaves like the app's. Only what concerns the panel widget alone
(search bar or icon, the bar's width) and the daemon's address stay with each copy in Plasma.

``UI_DEFAULTS`` lists every key with its default; ``UI_RANGES`` the whole-number ranges::

    "ui": {
      "robot_mascot": true,      # the robot picture instead of the wand, on the panel and in replies
      "robot_style": "pip",       # which robot wears the mascot's expressions
      "mascot_nudges": true,      # offer help with battery, disk, updates or a pending restart
      "mascot_animations": true,  # animate the robot's idle movements and activity poses
      "robot_sounds": false,       # legacy alias for event_sounds.open.enabled
      "sounds_follow_mascot": true, # change all event themes when choosing a different robot
      "event_sounds": {...},       # independent enabled flag and robot theme per event
      "popup_width": 30,          # the popup's size, in grid units: width 20 to 70,
      "popup_height": 26,         #   height 12 to 50
      "floating_docked": false,   # tuck the shortcut into a tab on the nearest edge of the screen (top and bottom too)
      "floating_size": 100,       # size of the floating shortcut as a percent of its theme size, 50 to 200
      "floating_opacity": 40,     # how visible the floating Happy Bot is while not in use, 15 to 100 percent
      "search_bookmarks": false,  # search results include browser bookmarks (browsers.py)
      "search_history": false,    # ... and recently visited websites; both read on this computer only
      "panel_popup_x": -1, "panel_popup_y": -1,       # from the panel screen’s top left
      "floating_popup_x": -1, "floating_popup_y": -1, # from the shortcut screen’s top left
      "web_pins": [],             # homepages chosen to always appear on the web start page
      "web_hidden": [],           # homepages excluded from its frequent sites
      "floating_x": -1,           # its place, logical pixels from the screen's top left;
      "floating_y": -1,           #   -1 = near the bottom right
      "start_screen": ["files", "web", "calculate", "help", "calendar"],  # Home's buttons, in order (START_BUTTONS:
                                  #   "files" Find a file, "web" Search the web, "calculate" Calculate
                                  #   (sums, conversions, dates, characters), "help" Help with the app
                                  #   in use, "calendar" the date and time (the calendar page), "quick"
                                  #   Quick settings (volume, Wi-Fi, Bluetooth... and the power buttons),
                                  #   "system" System info, "tasks" Tasks, "pictures" Make a
                                  #   picture (added when picture making is set up), "fix" Fix selected
                                  #   text (the shortcut's page, for a finger), off unless added;
                                  #   "mascot" an extra card with Happy Bot's picture, which does nothing
                                  #   yet, off unless added);
                                  #   [] shows none
      "start_grid": [4, 4],       # Home's grid, [columns, rows], each 1-MAX_GRID (cards keep one size:
                                  #   a smaller grid makes Home narrower or shorter)
      "start_field": True,        # Home's input box as a card on its grid (place in start_screen_places
                                  #   as "field"); False hides it until the user types
      "start_model_picker": True, # the model choice beside the input box on Home (chats always show it)
      "start_greeting": True,     # the start screen's greeting (Happy Bot's picture and "How can I
                                  #   help?"); hidden or shown again in edit mode
      "start_screen_places": {},  # where each Home button sits: its id to
                                  #   [column, row, columns, rows], wholly inside "start_grid" plus one
                                  #   row for the input box, which does not count against it, gaps
                                  #   allowed ({"calendar": [0, 0, 2, 2]}; "field" is the input box);
                                  #   a button without one goes to the first free spot. Set in Home's
                                  #   edit mode (hold a button down, StartTiles.qml)
      "clock_zones": [],          # the calendar page's world clocks: up to MAX_CLOCK_ZONES time zone names
                                  #   ("Asia/Tokyo"), added by city name there (calendar_routes.py)
      "imported": []              # which copies ("panel", "app") have handed over their old Plasma
    }                             #   settings, so each does that only once (widget main.qml)

Files are no longer searched while the user types (only in the "Find a file" finder, with fixed
timings), so the old ``instant_*`` settings are gone: ``RETIRED_UI_KEYS`` are dropped from stored
settings instead of being refused as unknown.

Desktop notifications (``ask_stream.notify_finished``, ``happy-bot ask --notify``) show the same
picture as the panel: ``assistant_icon`` names the wand or, with ``robot_mascot`` on, the mascot's
installed theme icon. Pip shares the application icon. Other robots have named icons of their own.

The hotkey belongs to the app too, but it is a desktop shortcut of the app's own copy (set on its
Keyboard Shortcuts page), so it is not kept here.
"""

from __future__ import annotations

import zoneinfo
from typing import Any

from . import web_preferences
from .icon_activity import NUDGE_KINDS

SOUND_EVENTS = ("open", "error", "complete", "alarm", "reminder", "attention", "mic_ready", "mic_done", "background", "nudge")
DEFAULT_ENABLED_SOUNDS = ("alarm", "reminder", "attention", "mic_ready")


def _default_sounds(theme: str, enabled: tuple[str, ...] = DEFAULT_ENABLED_SOUNDS) -> dict[str, dict[str, Any]]:
    return {event: {"enabled": event in enabled, "theme": theme} for event in SOUND_EVENTS}


UI_DEFAULTS: dict[str, Any] = {
    "robot_mascot": True, "robot_style": "pip", "mascot_animations": True, "robot_sounds": False, "mascot_nudges": True,
    "notify_temperature": True, "notify_smart": True, "sensor_rules": {},
    **{f"nudge_{kind}": True for kind in NUDGE_KINDS},
    "sounds_follow_mascot": True, "event_sounds": _default_sounds("pip"),
    "popup_width": 30, "popup_height": 26, "search_bookmarks": False, "search_history": False,
    "panel_popup_x": -1, "panel_popup_y": -1,
    "floating_popup_x": -1, "floating_popup_y": -1,
    "web_pins": [], "web_hidden": [],
    "floating_docked": False, "floating_size": 100, "floating_opacity": 40, "floating_x": -1, "floating_y": -1,
    "storage_setup_complete": False, "first_run_skipped": False, "imported": [], "start_screen": ["files", "web", "calculate", "help", "calendar"],
    "start_screen_places": {}, "start_greeting": True, "start_field": True, "start_model_picker": True,
    "start_grid": [4, 4], "clock_zones": [],
}
START_BUTTONS = ("files", "web", "calculate", "help", "calendar", "quick", "system", "tasks", "pictures", "fix",
                 "mascot")
# Home's input box has a place on the grid too, shown by "start_field" rather than listed in "start_screen".
HOME_CARDS = (*START_BUTTONS, "field")
MAX_CLOCK_ZONES = 4
MAX_GRID = 4  # Home's grid is at most 4 × 4 cells (StartTiles.qml `largestGrid`); a button fits inside it
ROBOT_STYLES = ("pip", "rivet", "orbit", "watt", "pixel", "sprig", "nixie", "sprocket", "sonar", "dotty")
UI_RANGES: dict[str, tuple[int, int]] = {
    "popup_width": (20, 70), "popup_height": (12, 50), "floating_opacity": (15, 100), "floating_size": (50, 200),
    "panel_popup_x": (-1, 100_000), "panel_popup_y": (-1, 100_000),
    "floating_popup_x": (-1, 100_000), "floating_popup_y": (-1, 100_000),
    "floating_x": (-1, 100_000), "floating_y": (-1, 100_000),
}
SOUND_THEMES = (*ROBOT_STYLES, "wand")
WAND_ICON = "tools-wizard"
MASCOT_ICON = "io.github.dragonswithin.happybot"
# "start_screen_sizes" lived briefly on 2026-11-30, before buttons had places ("start_screen_places").
RETIRED_UI_KEYS = ("instant_search", "instant_min_chars", "instant_delay_ms", "instant_results", "start_screen_sizes")
COPIES = ("panel", "app")


class UiSettingsError(ValueError):
    """A ``ui`` value is not acceptable; the message says which and why."""


def _sound_edits(previous: dict[str, Any], edits: Any) -> Any:
    """Apply per-field edits without losing another event's choices. Validation follows the merge."""
    if not isinstance(edits, dict):
        return edits
    sounds = previous.copy()
    for event, fields in edits.items():
        sounds[event] = {**sounds.get(event, {}), **fields} if isinstance(fields, dict) else fields
    return sounds


def _appearance_sound_theme(ui: dict[str, Any]) -> str:
    return ui["robot_style"] if ui["robot_mascot"] else "wand"


def merge_ui(current: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Merge an incremental /ui edit, including robot changes and partial event edits, in order."""
    merged = {**current, **changes}
    if isinstance(changes.get("sensor_rules"), dict):
        edits = changes["sensor_rules"]
        rules = dict(current.get("sensor_rules", {}))
        for key, rule in edits.items():
            if rule is None:
                rules.pop(key, None)
            else:
                rules[key] = rule
        merged["sensor_rules"] = rules
    sounds = current["event_sounds"]
    theme = _appearance_sound_theme(merged)
    if merged["sounds_follow_mascot"] is True and theme != _appearance_sound_theme(current):
        sounds = {event: {**fields, "theme": theme} for event, fields in sounds.items()}
    if "robot_sounds" in changes:
        sounds = _sound_edits(sounds, {"open": {"enabled": changes["robot_sounds"]}})
    merged["event_sounds"] = _sound_edits(sounds, changes.get("event_sounds", {}))
    return merged


def validate_ui(raw: Any) -> dict[str, Any]:
    """A complete, checked ``ui`` group: missing keys get their defaults, unknown ones are refused."""
    if not isinstance(raw, dict):
        raise UiSettingsError("'ui' must be an object")
    raw = {key: value for key, value in raw.items() if key not in RETIRED_UI_KEYS}
    unknown = sorted(set(raw) - set(UI_DEFAULTS))
    if unknown:
        raise UiSettingsError(f"'ui': unknown setting '{unknown[0]}'")
    ui = {**UI_DEFAULTS, **raw}
    for key, default in UI_DEFAULTS.items():
        value = ui[key]
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise UiSettingsError(f"'ui': '{key}' must be true or false")
        elif isinstance(default, int):
            low, high = UI_RANGES[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise UiSettingsError(f"'ui': '{key}' must be a whole number from {low} to {high}")
    rules = ui["sensor_rules"]
    if not isinstance(rules, dict):
        raise UiSettingsError("Sensor settings must be an object")
    for key, rule in rules.items():
        if not isinstance(key, str) or not key or not isinstance(rule, dict):
            raise UiSettingsError("Invalid sensor setting")
        if key.startswith("smart:"):
            if (set(rule) != {"enabled", "error_step"} or type(rule["enabled"]) is not bool
                    or type(rule["error_step"]) is not int or rule["error_step"] < 1):
                raise UiSettingsError("Choose a positive whole number of new SMART errors")
            continue
        note = rule.get("note", "")
        if not isinstance(note, str) or len(note) > 160 or any(ord(ch) < 32 for ch in note):
            raise UiSettingsError("Use a single line of up to 160 characters for the sensor note")
        rule = {field: value for field, value in rule.items() if field != "note"}
        if rule in ({"mode": "ignore"}, {"mode": "recommended"}):
            continue
        if rule.get("mode") != "custom" or set(rule) - {"mode", "low", "high", "critical", "offset"}:
            raise UiSettingsError("Choose a valid sensor alert mode")
        for field in ("low", "high", "critical", "offset"):
            value = rule.get(field)
            if value is not None and (type(value) not in (float, int) or not -1e12 <= value <= 1e12):
                raise UiSettingsError("Enter a finite number for each sensor adjustment")
        limits = [rule[field] for field in ("low", "high", "critical") if rule.get(field) is not None]
        if any(left > right for left, right in zip(limits, limits[1:])):
            raise UiSettingsError("The high limit must be at least the low limit, and critical must be at least high")
    if ui["robot_style"] not in ROBOT_STYLES:
        raise UiSettingsError(f"'ui': 'robot_style' must be one of {', '.join(ROBOT_STYLES)}")
    # Older installations had a greeting switch and a robot, but no per-event preferences.
    enabled = DEFAULT_ENABLED_SOUNDS
    if "robot_sounds" in raw:
        if "event_sounds" not in raw:
            enabled = ()
        if ui["robot_sounds"]:
            enabled = (*enabled, "open")
    sounds = _sound_edits(_default_sounds(_appearance_sound_theme(ui), enabled), raw.get("event_sounds", {}))
    if not isinstance(sounds, dict) or sounds.keys() != set(SOUND_EVENTS):
        raise UiSettingsError("'ui': 'event_sounds' must map known sound events to their settings")
    for event, fields in sounds.items():
        if (not isinstance(fields, dict) or fields.keys() != {"enabled", "theme"}
                or not isinstance(fields["enabled"], bool) or fields["theme"] not in SOUND_THEMES):
            raise UiSettingsError(f"'ui': sound '{event}' needs an enabled switch and a known sound theme")
    ui["event_sounds"] = sounds
    ui["robot_sounds"] = sounds["open"]["enabled"]
    buttons = ui["start_screen"]
    if (not isinstance(buttons, list) or any(item not in START_BUTTONS for item in buttons)
            or len(set(buttons)) != len(buttons)):
        raise UiSettingsError(f"'ui': 'start_screen' must list some of {', '.join(START_BUTTONS)}, each once")
    grid = ui["start_grid"]
    if (not isinstance(grid, list) or len(grid) != 2
            or any(isinstance(cells, bool) or not isinstance(cells, int) or not 1 <= cells <= MAX_GRID for cells in grid)):
        raise UiSettingsError(f"'ui': 'start_grid' must be [columns, rows], each 1-{MAX_GRID}")
    columns, rows = grid
    places = ui["start_screen_places"]
    if not isinstance(places, dict) or any(
            button not in HOME_CARDS or not isinstance(place, list) or len(place) != 4
            or any(isinstance(cells, bool) or not isinstance(cells, int) for cells in place)
            or not 1 <= place[2] <= columns or not 1 <= place[3] <= rows
            # The input box does not count against the grid: while it shows there is one row more.
            or not 0 <= place[0] <= columns - place[2] or not 0 <= place[1] <= rows + 1 - place[3]
            or (button == "field" and place[3] != 1)
            for button, place in places.items()):
        raise UiSettingsError(f"'ui': 'start_screen_places' must map Home's buttons to [column, row, columns, rows] "
                              f"inside its {columns} × {rows} grid (and the input box's row), the input box one row tall")
    zones = ui["clock_zones"]
    if (not isinstance(zones, list) or len(zones) > MAX_CLOCK_ZONES or len(set(zones)) != len(zones)
            or any(not isinstance(zone, str) or zone not in zoneinfo.available_timezones() for zone in zones)):
        raise UiSettingsError(f"'ui': 'clock_zones' must list up to {MAX_CLOCK_ZONES} time zone names, each once")
    imported = ui["imported"]
    if not isinstance(imported, list) or any(item not in COPIES for item in imported):
        raise UiSettingsError(f"'ui': 'imported' may only list {', '.join(COPIES)}")
    try:
        pins, hidden = web_preferences.site_list(ui["web_pins"]), web_preferences.site_list(ui["web_hidden"])
    except ValueError as error:
        raise UiSettingsError(f"'ui': invalid web site preferences: {error}") from error
    if pins.keys() & hidden.keys():
        raise UiSettingsError("'ui': a site cannot be both pinned and hidden")
    return {**ui, "imported": sorted(set(imported)), "start_screen": list(buttons),
            "start_screen_places": {button: list(place) for button, place in places.items()}, "start_grid": list(grid),
            "web_pins": list(pins.values()), "web_hidden": list(hidden.values())}


def robot_theme_icon(style: str) -> str:
    """The base hicolor icon used for one robot's notifications and tray poses."""
    return f"{MASCOT_ICON}-{style}" if style in ROBOT_STYLES and style != "pip" else MASCOT_ICON


def assistant_icon(ui: Any) -> str:
    """The theme icon name for the assistant outside the widget."""
    if isinstance(ui, dict) and ui.get("robot_mascot") is True:
        return robot_theme_icon(ui.get("robot_style", "pip"))
    return WAND_ICON
