"""Home Assistant tools: the user's lights, switches, climate, scenes and sensors, from the bar.

Built each turn from the settings (``read_settings``), and only once the user's Home Assistant is
connected (home_assistant.py ``ready``; the setup wizard's Home Assistant step, home_routes.py). It is
the user's own server, so like their calendar it stays reachable under Local only, and every AI the user
chooses may use these tools (the maintainer's choice for Phase 19, kept here).

- ``home_devices`` (``read``): the devices and sensors, by area, or those the words name.
- ``home_state`` (``read``): the state of what the words name ("upstairs temperature").
- ``home_control`` (``change``): turn on or off, toggle, set brightness or temperature, open, close or
  stop a cover, play or pause, activate a scene, for every entity the words name. It is ``danger``
  (the user approves first) when it would lock or unlock, touch an alarm panel, open or close a garage
  door, gate or door (home_assistant.py ``is_security``), or change more than ``MANY`` devices at once.

Devices are named in the user's words and found by area, name and kind (home_assistant.py ``find``).
"""

from __future__ import annotations

from typing import Any, Callable

from .. import home_assistant
from ..home_assistant import Entity, HomeError
from .registry import RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, object_schema

MANY = 10
MAX_LISTED = 80
LISTED_DOMAINS = ("light", "switch", "fan", "climate", "cover", "lock", "scene", "media_player", "alarm_control_panel",
                  "sensor", "binary_sensor")
ACTIONS = ("on", "off", "toggle", "brightness", "temperature", "open", "close", "stop", "lock", "unlock", "scene",
           "play", "pause")
Settings = Callable[[], dict[str, Any]]


def _entities(read_settings: Settings) -> list[Entity]:
    try:
        return home_assistant.client(read_settings()).entities()
    except HomeError as error:
        raise ToolFailure(str(error)) from error


def _named(read_settings: Settings, words: str) -> list[Entity]:
    if not words.strip():
        raise ToolFailure("'name' is required: the device or room, such as 'living room lights'")
    found = home_assistant.find(_entities(read_settings), words)
    if not found:
        raise ToolFailure(f"nothing in Home Assistant matches '{words}'; use home_devices to see the names")
    return found


def home_devices(arguments: dict[str, Any], read_settings: Settings) -> str:
    words = str(arguments.get("words") or "").strip()
    entities = home_assistant.find(_entities(read_settings), words) if words else [
        entity for entity in _entities(read_settings) if entity.domain in LISTED_DOMAINS
        and (entity.domain != "sensor" or entity.attributes.get("device_class") in ("temperature", "humidity"))]
    if not entities:
        return "Nothing matches." if words else "Home Assistant has no lights, switches, climate, scenes or sensors."
    by_area: dict[str, list[Entity]] = {}
    for entity in sorted(entities, key=lambda item: (item.area or "~", item.name.lower()))[:MAX_LISTED]:
        by_area.setdefault(entity.area or "No area", []).append(entity)
    lines = []
    for area, members in by_area.items():
        lines.append(f"{area}:")
        lines += [f"  {home_assistant.describe(entity)}" for entity in members]
    if len(entities) > MAX_LISTED:
        lines.append(f"[{len(entities) - MAX_LISTED} more; give words to narrow]")
    return "\n".join(lines)


def home_state(arguments: dict[str, Any], read_settings: Settings) -> str:
    found = _named(read_settings, str(arguments.get("name") or ""))
    return "\n".join(home_assistant.describe(entity) for entity in found[:20])


def _service(entity: Entity, action: str, value: Any) -> tuple[str, str, dict[str, Any]]:
    """``(domain, service, extra data)`` for doing ``action`` to ``entity``; ToolFailure if it cannot."""
    domain = entity.domain
    if action in ("on", "off", "toggle"):
        if domain in ("sensor", "binary_sensor", "lock", "alarm_control_panel"):
            raise ToolFailure(f"{entity.name} cannot be turned {action}")
        if domain == "cover":
            return "cover", {"on": "open_cover", "off": "close_cover", "toggle": "toggle"}[action], {}
        if domain == "scene":
            return "scene", "turn_on", {}
        return domain, {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}[action], {}
    if action == "brightness" and domain == "light":
        return "light", "turn_on", {"brightness_pct": _number(value, 0, 100)}
    if action == "temperature" and domain == "climate":
        return "climate", "set_temperature", {"temperature": _number(value, -50, 100)}
    if action in ("open", "close", "stop") and domain == "cover":
        return "cover", f"{action}_cover", {}
    if action in ("lock", "unlock") and domain == "lock":
        return "lock", action, {}
    if action == "scene" and domain == "scene":
        return "scene", "turn_on", {}
    if action in ("play", "pause") and domain == "media_player":
        return "media_player", f"media_{action}", {}
    raise ToolFailure(f"{entity.name} ({domain}) cannot {action}")


def _number(value: Any, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise ToolFailure("'value' must be a number") from error
    if not low <= number <= high:
        raise ToolFailure(f"'value' must be from {low:g} to {high:g}")
    return number


def _action(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action") or "").strip().lower()
    if action not in ACTIONS:
        raise ToolFailure(f"'action' must be one of {', '.join(ACTIONS)}")
    return action


def home_control(arguments: dict[str, Any], read_settings: Settings) -> str:
    action = _action(arguments)
    found = _named(read_settings, str(arguments.get("name") or ""))
    calls = [(entity, *_service(entity, action, arguments.get("value"))) for entity in found]
    client = home_assistant.client(read_settings())
    try:
        for entity, domain, service, data in calls:
            client.call(domain, service, {"entity_id": entity.entity_id, **data})
        after = {entity.entity_id: entity for entity in client.entities()}
    except HomeError as error:
        raise ToolFailure(str(error)) from error
    lines = [f"Done for {len(calls)} device{'s' if len(calls) != 1 else ''}:"]
    lines += [f"  {home_assistant.describe(after.get(entity.entity_id, entity))}" for entity, *_rest in calls]
    return "\n".join(lines)


def classify_control(arguments: dict[str, Any], read_settings: Settings) -> tuple[str, str]:
    try:
        action = _action(arguments)
        found = _named(read_settings, str(arguments.get("name") or ""))
    except ToolFailure:
        return RISK_CHANGE, ""  # the call itself reports what is wrong, and changes nothing
    names = ", ".join(entity.name for entity in found[:12]) + (" and more" if len(found) > 12 else "")
    secure = [entity for entity in found if home_assistant.is_security(entity)]
    if secure:
        return RISK_DANGER, f"{action} {', '.join(entity.name for entity in secure)}: security devices always ask first"
    if len(found) > MANY:
        return RISK_DANGER, f"{action} {len(found)} devices at once: {names}"
    return RISK_CHANGE, ""


def home_tools(read_settings: Settings | None) -> list[Tool]:
    if read_settings is None or not home_assistant.ready(read_settings() or {}):
        return []
    name = {"type": "string", "description": "The device, room or both in the user's words, such as "
                                             "'living room lights' or 'upstairs temperature', or an entity id"}
    return [
        Tool("home_devices", "The user's Home Assistant devices and sensors by area (lights, switches, climate, "
             "covers, locks, scenes, media, temperature and humidity), or those the words name.",
             object_schema({"words": {"type": "string", "description": "Optional: an area or kind to narrow to"}}),
             RISK_READ, lambda a: home_devices(a, read_settings), summarize=lambda a: "Look at the home's devices"),
        Tool("home_state", "The current state of the home devices or sensors the words name, such as "
             "'upstairs temperature' or 'garage door'.",
             object_schema({"name": name}, ["name"]), RISK_READ, lambda a: home_state(a, read_settings),
             summarize=lambda a: f"Check {a.get('name', 'the home')}"),
        Tool("home_control", "Control the home devices the words name: on, off, toggle, brightness (value 0-100), "
             "temperature (value in the home's unit), open, close or stop (covers), lock or unlock, scene "
             "(activate), play or pause. Locks, alarms and garage doors always ask the user first.",
             object_schema({"name": name, "action": {"type": "string", "enum": list(ACTIONS)},
                            "value": {"type": "number"}}, ["name", "action"]),
             RISK_CHANGE, lambda a: home_control(a, read_settings),
             classify=lambda a: classify_control(a, read_settings),
             summarize=lambda a: f"{str(a.get('action', '')).capitalize()} {a.get('name', '')}"),
    ]
