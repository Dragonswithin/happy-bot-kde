"""Plasma widget tools (src/happy_bot/tools/widgets.py) and weather station lookup (src/happy_bot/weather_stations.py).

A fake Plasma shell stands in for ``evaluateScript``: it keeps desktops, panels and widget settings, and
answers the scripts the tools send (state, addWidget, writeConfig/readConfig, remove,
showConfigurationInterface). The weather lookup's provider answers are canned; nothing reaches Plasma or a
weather service. Covered: finding a widget by a word, adding to a desktop or panel, the weather widget's
station (found, not found: settings opened; local only: never looked up), settings checks and read-back,
removal as a danger, and undo."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import undo_journal, weather_stations  # noqa: E402
from happy_bot.tools import undo, widgets  # noqa: E402
from happy_bot.tools.registry import RISK_DANGER, ToolFailure  # noqa: E402

KNOWN = ["org.kde.plasma.weather", "org.kde.plasma.analogclock", "org.kde.plasma.digitalclock", "org.kde.plasma.notes"]
ANSWERS = {
    "noaa": "noaa|valid|single|place|Seattle, Seattle-Tacoma International Airport, WA",
    "bbcukmet": "bbcukmet|valid|multiple|place|Seattle, United States, US|extra|5809844|place|Seattle-Tacoma "
                "International Airport, United States, US|extra|5809876",
    "dwd": "dwd|invalid|single|Seattle",
}


class FakePlasma:
    def __init__(self):
        self.next_id = 300
        self.desktops = [{"id": 1, "screen": 0, "location": "desktop", "widgets": []}]
        self.panels = [{"id": 2, "screen": 0, "location": "bottom", "widgets": [{"id": 3, "type": "org.kde.plasma.kickoff"}]}]
        self.config: dict[int, dict[str, object]] = {}
        self.opened: list[int] = []
        self.scripts: list[str] = []

    def widget(self, script):
        found = re.search(r"if \(x\.id == (\d+)\)", script)
        return int(found.group(1)) if found else None

    def __call__(self, script: str) -> str:
        self.scripts.append(script)
        if script == widgets._STATE:
            return json.dumps({"known": KNOWN, "desktops": self.desktops, "panels": self.panels})
        added = re.search(r"var c = (.*); var w = c\.addWidget\((\"[^\"]+\")\)", script)
        if added:
            plugin = json.loads(added.group(2))
            panel = re.search(r"p\.id == (\d+)", added.group(1))
            holder = next(item for item in self.panels if item["id"] == int(panel.group(1))) if panel else self.desktops[0]
            self.next_id += 1
            holder["widgets"].append({"id": self.next_id, "type": plugin})
            return json.dumps(self.next_id)
        widget_id = self.widget(script)
        settings = self.config.setdefault(widget_id, {}) if widget_id else {}
        for groups, key, value in re.findall(r"w\.currentConfigGroup = (\[[^\]]*\]); w\.writeConfig\((\"[^\"]*\"), ([^)]*)\);", script):
            settings["/".join(json.loads(groups) + [json.loads(key)])] = json.loads(value)
        if "readConfig" in script:
            names = ["/".join(json.loads(groups) + [json.loads(key)]) for groups, key in
                     re.findall(r"w\.currentConfigGroup = (\[[^\]]*\]); out\[\"[^\"]*\"\] = w\.readConfig\((\"[^\"]*\")\);", script)]
            return json.dumps({name: settings.get(name, "") for name in names})
        if "w.remove()" in script:
            for holder in self.desktops + self.panels:
                holder["widgets"] = [item for item in holder["widgets"] if item["id"] != widget_id]
        if "showConfigurationInterface" in script:
            self.opened.append(widget_id)
        return ""


class WidgetTest(unittest.TestCase):
    def setUp(self):
        self.plasma = FakePlasma()
        for patcher in (mock.patch.object(widgets, "_evaluate", self.plasma),
                        mock.patch.object(widgets, "_names", return_value={"org.kde.plasma.notes": "Sticky Note"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_widget_is_found_by_a_word_and_ambiguity_is_explained(self):
        names = {"org.kde.plasma.notes": "Sticky Note"}
        self.assertEqual(widgets.resolve("weather", KNOWN, names), "org.kde.plasma.weather")
        self.assertEqual(widgets.resolve("sticky note", KNOWN, names), "org.kde.plasma.notes")
        self.assertEqual(widgets.resolve("org.kde.plasma.analogclock", KNOWN, names), "org.kde.plasma.analogclock")
        with self.assertRaisesRegex(ToolFailure, "several widgets match 'clock'"):
            widgets.resolve("clock", KNOWN, names)
        with self.assertRaisesRegex(ToolFailure, "no widget matching"):
            widgets.resolve("aquarium", KNOWN, names)

    def test_listing_shows_what_is_where_and_what_can_be_added(self):
        text = widgets.list_widgets({"filter": "note"})
        self.assertIn("On panel 2 (bottom edge): org.kde.plasma.kickoff (id 3)", text)
        self.assertIn("Plasma can add 1 widget matching 'note': Sticky Note (org.kde.plasma.notes)", text)

    def test_the_weather_widget_gets_its_station_from_kdes_providers(self):
        with mock.patch.object(weather_stations, "find", return_value=weather_stations.parse(ANSWERS)) as find:
            result = widgets.add_widget({"widget": "weather", "place": "Seattle, WA"})
        find.assert_called_once_with("Seattle, WA")
        self.assertIn("Added org.kde.plasma.weather to the desktop of screen 0 (widget id 301)", result)
        self.assertIn("Its location is Seattle, Seattle-Tacoma International Airport, WA (noaa)", result)
        self.assertEqual(self.plasma.config[301], {
            "WeatherStation/provider": "noaa",
            "WeatherStation/placeInfo": "noaa|weather|Seattle, Seattle-Tacoma International Airport, WA",
            "WeatherStation/placeDisplayName": "Seattle, Seattle-Tacoma International Airport, WA",
            "WeatherStation/source": ""})
        self.assertEqual(self.plasma.opened, [])

    def test_no_clear_station_or_local_only_opens_the_widgets_settings(self):
        with mock.patch.object(weather_stations, "find", return_value=weather_stations.parse(ANSWERS)):
            result = widgets.add_widget({"widget": "weather", "place": "Tacoma"})
        self.assertIn("No weather station clearly matches 'Tacoma'", result)
        self.assertEqual(self.plasma.opened, [301])
        with mock.patch.object(weather_stations, "find") as find:
            result = widgets.add_widget({"widget": "weather", "place": "Seattle"}, local_only=True)
        find.assert_not_called()
        self.assertIn("\"local only\" setting is on", result)
        self.assertEqual(self.plasma.opened, [301, 302])

    def test_a_panel_settings_and_removal(self):
        result = widgets.add_widget({"widget": "analogclock", "panel": "2", "settings": {"General/showSecondHand": True}})
        self.assertIn("to panel 2 (bottom edge) (widget id 301)", result)
        self.assertEqual(self.plasma.config[301], {"General/showSecondHand": True})
        changed = widgets.configure_widget({"id": 301, "settings": {"General/showTimezone": True}, "open_settings": True})
        self.assertIn("Set General/showTimezone = True. Its settings window is open", changed)
        for bad in ({"../x": 1}, {"General/key": [1]}):
            with self.assertRaisesRegex(ToolFailure, "invalid setting"):
                widgets.configure_widget({"id": 301, "settings": bad})
        with self.assertRaisesRegex(ToolFailure, "only for the weather widget"):
            widgets.configure_widget({"id": 301, "place": "Seattle"})
        with self.assertRaisesRegex(ToolFailure, "no panel 9"):
            widgets.add_widget({"widget": "notes", "panel": "9"})
        self.assertEqual(widgets.remove_widget({"id": 301}), "Removed org.kde.plasma.analogclock from panel 2 (bottom edge).")
        remove = next(tool for tool in widgets.widget_tools() if tool.name == "remove_widget")
        self.assertEqual(remove.risk, RISK_DANGER)

    def test_adding_can_be_undone(self):
        widgets.add_widget({"widget": "notes"})
        entry = undo_journal.pending()[0]
        self.assertEqual((entry["kind"], entry["data"]), ("widget_added", {"id": 301}))
        self.assertEqual(undo.classify_undo({})[0], RISK_DANGER)  # its settings would go with it
        self.assertIn("Removed org.kde.plasma.notes", undo.undo_change({}))
        self.assertEqual(self.plasma.desktops[0]["widgets"], [])


class StationTest(unittest.TestCase):
    def test_answers_become_stations_in_preference_order(self):
        stations = weather_stations.parse(ANSWERS)
        self.assertEqual([station["source"] for station in stations], [
            "noaa|weather|Seattle, Seattle-Tacoma International Airport, WA",
            "bbcukmet|weather|Seattle, United States, US|5809844",
            "bbcukmet|weather|Seattle-Tacoma International Airport, United States, US|5809876"])

    def test_the_best_station_names_the_town_and_the_rest_of_the_place(self):
        stations = weather_stations.parse({
            "noaa": "noaa|valid|multiple|place|Portland, Portland International Jetport, ME|place|Portland, Portland "
                    "International Airport, OR"})
        self.assertIn(", OR", weather_stations.best("Portland, OR", stations)["name"])
        self.assertIn(", ME", weather_stations.best("Portland, ME", stations)["name"])
        self.assertIn(", ME", weather_stations.best("Portland", stations)["name"])  # the first, without a hint
        self.assertIsNone(weather_stations.best("Salem", stations))

    def test_the_lookup_sends_only_the_town(self):
        line = "qml: STATIONS " + json.dumps({"providers": {}, "answers": ANSWERS})
        completed = mock.Mock(stdout="", stderr="noise\n" + line + "\n")
        with mock.patch.object(weather_stations, "_qml", return_value="/usr/bin/qml"), \
                mock.patch("subprocess.run", return_value=completed) as run:
            stations = weather_stations.find("Seattle, WA")
        self.assertEqual(run.call_args.args[0][-2:], ["--", "Seattle"])
        self.assertEqual(len(stations), 3)


if __name__ == "__main__":
    unittest.main()
