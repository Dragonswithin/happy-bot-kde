"""Weather stations for KDE's Weather Report widget: find the one for a place name.

The widget (``org.kde.plasma.weather``) shows one station: a provider and that provider's station,
given as a "source" ``<provider>|weather|<station name>[|<station id>]``, such as
``bbcukmet|weather|Seattle, United States, US|5809844`` (tools/widgets.py writes it to the widget's
``WEATHER_GROUP`` settings). A town name alone does nothing, so tools/widgets.py ``add_widget`` asks here
first.

``find(place)`` runs ``weather_stations.qml`` with Qt's ``qml`` program (offscreen, at most
``TIMEOUT`` seconds). That script asks Plasma's own weather service which providers it has (BBC
Weather, NOAA, Environment Canada, the German Weather Service, wetter.com) and has each look the place
up; only the place name is sent, to those providers. ``parse`` turns the answers into stations, and
``best`` picks one automatically only when its name starts with the town asked for (only the town is
looked up; the rest of the place, a state or country, chooses between matches), preferring a national
service (``PREFERENCE``: they answer only for their own country, with official forecasts) over BBC's
worldwide list. When none fits, the widget is added without a station and its settings are opened so the
user chooses (the plan agreed with the maintainer on 2026-11-29). Callers skip the lookup when the user's
"local only" setting is on.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).with_name("weather_stations.qml")
QML_PROGRAMS = ("/usr/lib/qt6/bin/qml", "qml6", "qml")
TIMEOUT = 30
PREFERENCE = ("noaa", "envcan", "dwd", "bbcukmet", "wettercom")


def _qml() -> str:
    for program in QML_PROGRAMS:
        found = shutil.which(program)
        if found:
            return found
    return ""


def parse(answers: dict[str, str]) -> list[dict[str, str]]:
    """Each provider's answer as stations: ``{"provider", "name", "source"}``, in ``PREFERENCE`` order."""
    stations = []
    for provider in sorted(answers, key=lambda ion: PREFERENCE.index(ion) if ion in PREFERENCE else len(PREFERENCE)):
        parts = str(answers[provider]).split("|")
        if len(parts) < 5 or parts[1] != "valid":
            continue
        fields = parts[3:]
        index = 0
        while index + 1 < len(fields):
            if fields[index] != "place":
                index += 1
                continue
            name = fields[index + 1].strip()
            extra = fields[index + 3] if index + 3 < len(fields) and fields[index + 2] == "extra" else ""
            if name:
                stations.append({"provider": provider, "name": name,
                                 "source": "|".join([provider, "weather", name] + ([extra] if extra else []))})
            index += 4 if extra else 2
    return stations


def _town(text: str) -> str:
    return " ".join(text.split(",")[0].lower().split())


def best(place: str, stations: list[dict[str, str]]) -> dict[str, str] | None:
    """The station to use without asking: one whose name starts with the town asked for, preferring one
    that also names the rest of the place ("Portland, ME": a station naming ME), then ``PREFERENCE``."""
    town = _town(place)
    hints = {word for part in place.split(",")[1:] for word in part.lower().split()}
    matches = [station for station in stations if town and _town(station["name"]) == town]
    named = [station for station in matches
             if hints & {word for part in station["name"].lower().split(",")[1:] for word in part.split()}]
    return (named or matches or [None])[0]


def find(place: str) -> list[dict[str, str]]:
    """Stations for ``place`` from every provider Plasma has; [] when none or when the lookup cannot run."""
    program = _qml()
    if not program or not SCRIPT.is_file() or not place.strip():
        return []
    town = place.split(",")[0].replace("|", " ").strip()  # providers know "Seattle", not "Seattle, WA"
    try:
        result = subprocess.run([program, str(SCRIPT), "--", town], check=False, text=True,
                                capture_output=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL,
                                env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_FORCE_STDERR_LOGGING": "1"})
    except (OSError, subprocess.TimeoutExpired):
        return []
    for line in (result.stderr + "\n" + result.stdout).splitlines():
        marker = line.find("STATIONS ")
        if marker >= 0:
            try:
                found: Any = json.loads(line[marker + len("STATIONS "):])
            except ValueError:
                return []
            answers = found.get("answers") if isinstance(found, dict) else None
            return parse(answers) if isinstance(answers, dict) else []
    return []
