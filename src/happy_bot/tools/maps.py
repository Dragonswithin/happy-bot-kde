"""Maps tools: finding places, and directions with travel time, from OpenStreetMap services.

- ``find_place`` (``read``): places matching a name or address, with their full address and a map link,
  from Nominatim (OpenStreetMap's place search).
- ``directions`` (``read``): the distance and travel time by car, on foot or by bike between two places,
  from the FOSSGIS routing service openstreetmap.org itself uses (``routing.openstreetmap.de``), and a
  route card (``route_card``, drawn by RouteCard.qml) whose button opens the route on openstreetmap.org
  in the user's browser.

Only the places asked about are sent, nothing else from the computer: there is no "where am I" lookup.
Without a ``start``, ``directions`` asks where from; when the user has told Happy Bot where they live
(a remembered fact, tools/memory.py), the AI passes that. Both services are public, free and run by
volunteers, so requests carry a ``USER_AGENT`` naming Happy Bot, at most one each ``SPACING`` seconds
(Nominatim's usage policy), and time out after ``TIMEOUT_SECONDS``. The tools are left out under the
user's "local only" setting (tools/catalog.py), like the weather.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from ..network import urlopen
from .registry import RISK_READ, Tool, ToolFailure, object_schema

NOMINATIM = "https://nominatim.openstreetmap.org/search"
ROUTER = "https://routing.openstreetmap.de/routed-{profile}/route/v1/driving/{start};{end}"
OSM_DIRECTIONS = "https://www.openstreetmap.org/directions"
USER_AGENT = "HappyBot/1.0 (KDE Plasma desktop assistant)"
TIMEOUT_SECONDS = 15
SPACING = 1.1
MODES = {"drive": ("car", "fossgis_osrm_car", "Driving"), "walk": ("foot", "fossgis_osrm_foot", "Walking"),
         "cycle": ("bike", "fossgis_osrm_bike", "Cycling")}
_lock = threading.Lock()
_last = [0.0]


def _get(url: str) -> Any:
    with _lock:
        wait = _last[0] + SPACING - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en"})
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS, public=True) as response:
            return json.loads(response.read(2_000_000))
    except (OSError, ValueError) as error:
        raise ToolFailure(f"the map service could not be reached: {error}") from error


def _places(query: str, limit: int) -> list[dict[str, Any]]:
    query = " ".join(str(query or "").split())
    if not query or len(query) > 200:
        raise ToolFailure("a place name or address is required")
    found = _get(f"{NOMINATIM}?{urllib.parse.urlencode({'q': query, 'format': 'jsonv2', 'limit': limit})}")
    return [item for item in found or [] if isinstance(item, dict) and item.get("lat") and item.get("lon")]


def _one(query: str) -> dict[str, Any]:
    found = _places(query, 1)
    if not found:
        raise ToolFailure(f"no place called '{query}' was found; add the town or country")
    return found[0]


def _map_link(place: dict[str, Any]) -> str:
    return f"https://www.openstreetmap.org/?mlat={place['lat']}&mlon={place['lon']}#map=16/{place['lat']}/{place['lon']}"


def find_place(arguments: dict[str, Any]) -> str:
    found = _places(str(arguments.get("query") or ""), 5)
    if not found:
        return f"No place matches '{arguments.get('query')}'."
    return "\n".join(f"- {item.get('display_name')} ({item.get('type', 'place')}): {_map_link(item)}" for item in found)


def _duration(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def directions(arguments: dict[str, Any]) -> str:
    destination = str(arguments.get("destination") or "").strip()
    start = str(arguments.get("start") or "").strip()
    if not destination:
        raise ToolFailure("'destination' is required")
    if not start:
        raise ToolFailure("where from? Ask the user where they are starting (or where they live) and pass it as 'start'")
    mode = str(arguments.get("mode") or "drive").lower()
    if mode not in MODES:
        raise ToolFailure(f"'mode' must be one of {', '.join(MODES)}")
    profile, engine, verb = MODES[mode]
    origin, target = _one(start), _one(destination)
    route = _get(ROUTER.format(profile=profile, start=f"{origin['lon']},{origin['lat']}",
                               end=f"{target['lon']},{target['lat']}") + "?overview=false")
    routes = (route or {}).get("routes") or []
    if (route or {}).get("code") != "Ok" or not routes:
        raise ToolFailure(f"no {mode} route was found from {origin['display_name']} to {target['display_name']}")
    metres, seconds = float(routes[0]["distance"]), float(routes[0]["duration"])
    link = f"{OSM_DIRECTIONS}?" + urllib.parse.urlencode(
        {"engine": engine, "route": f"{origin['lat']},{origin['lon']};{target['lat']},{target['lon']}"})
    return (f"{verb} from {origin['display_name']} to {target['display_name']}: {metres / 1000:.1f} km "
            f"({metres / 1609.344:.1f} mi), about {_duration(seconds)} without traffic.\nRoute: {link}")


_ROUTE = re.compile(r"^(?P<verb>Driving|Walking|Cycling) from (?P<start>.+) to (?P<end>.+): (?P<km>[\d.]+) km "
                    r"\((?P<mi>[\d.]+) mi\), about (?P<time>.+) without traffic\.\nRoute: (?P<url>https://\S+)$")


def route_card(text: str) -> dict[str, Any] | None:
    """The route card for a ``directions`` result (RouteCard.qml), read back from its text."""
    found = _ROUTE.match(text.strip())
    if not found:
        return None
    return {"kind": "route", "mode": {"Driving": "drive", "Walking": "walk", "Cycling": "cycle"}[found["verb"]],
            "start": found["start"].split(",")[0], "end": found["end"].split(",")[0], "km": found["km"],
            "miles": found["mi"], "duration": found["time"], "url": found["url"]}


def maps_tools() -> list[Tool]:
    place = {"type": "string", "description": "A place name or address, with the town or country when known"}
    return [
        Tool("find_place", "Find places by name or address on OpenStreetMap: the full address and a map link.",
             object_schema({"query": place}, ["query"]), RISK_READ, find_place,
             summarize=lambda a: f"Find {a.get('query', 'a place')} on the map"),
        Tool("directions", "Distance and travel time from one place to another by car, on foot or by bike, with a "
             "route the user can open on the map. Needs the start: ask the user if it is not known.",
             object_schema({"destination": place, "start": place,
                            "mode": {"type": "string", "enum": list(MODES), "description": "Default drive"}},
                           ["destination"]),
             RISK_READ, directions, card=route_card,
             summarize=lambda a: f"Directions to {a.get('destination', '?')}"),
    ]
