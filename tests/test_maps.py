"""Tests for the maps tools (tools/maps.py) with the OpenStreetMap services faked.

``directions`` looks up only the two places asked about, routes between them with the chosen mode's
profile, answers distance in km and miles with the travel time, and links the route on openstreetmap.org;
``route_card`` reads that answer back into the card. Without a start it asks where from. Requests are
spaced for Nominatim's usage policy and name Happy Bot. Under Local only the maps tools are left out.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot.tools import catalog, maps  # noqa: E402
from happy_bot.tools.registry import ToolFailure  # noqa: E402

PLACES = {"Seattle": {"lat": "47.6", "lon": "-122.3", "display_name": "Seattle, King County, Washington, United States",
                      "type": "city"},
          "Portland": {"lat": "45.5", "lon": "-122.7", "display_name": "Portland, Multnomah County, Oregon, United States",
                       "type": "city"}}


class Directions(unittest.TestCase):
    def setUp(self):
        self.asked: list[str] = []

        def get(url):
            self.asked.append(url)
            if url.startswith(maps.NOMINATIM):
                return [place for name, place in PLACES.items() if name in url]
            return {"code": "Ok", "routes": [{"distance": 279000, "duration": 12300}]}

        patcher = mock.patch.object(maps, "_get", side_effect=get)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_route_with_time_distance_and_a_card(self):
        text = maps.directions({"destination": "Portland", "start": "Seattle", "mode": "cycle"})
        self.assertTrue(text.startswith("Cycling from Seattle, King County"))
        self.assertIn("279.0 km (173.4 mi), about 3 h 25 min without traffic", text)
        self.assertIn("routed-bike/route/v1/driving/-122.3,47.6;-122.7,45.5", self.asked[2])
        self.assertEqual(len(self.asked), 3)  # the two places asked about, then the route: nothing else
        card = maps.route_card(text)
        self.assertEqual((card["kind"], card["mode"], card["start"], card["end"], card["duration"]),
                         ("route", "cycle", "Seattle", "Portland", "3 h 25 min"))
        self.assertTrue(card["url"].startswith("https://www.openstreetmap.org/directions?engine=fossgis_osrm_bike"))
        self.assertIsNone(maps.route_card("something else"))

    def test_without_a_start_it_asks_where_from(self):
        with self.assertRaisesRegex(ToolFailure, "where from"):
            maps.directions({"destination": "Portland"})
        with self.assertRaisesRegex(ToolFailure, "'mode'"):
            maps.directions({"destination": "Portland", "start": "Seattle", "mode": "fly"})
        with self.assertRaisesRegex(ToolFailure, "no place called 'Atlantis'"):
            maps.directions({"destination": "Atlantis", "start": "Seattle"})
        self.assertIn("Portland, Multnomah County", maps.find_place({"query": "Portland"}))


class Service(unittest.TestCase):
    def test_requests_are_spaced_and_name_happy_bot(self):
        sent = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size):
                return b"[]"

        def opener(request, timeout, public):
            sent.append((request.get_header("User-agent"), public))
            return Response()

        sleeps = []
        maps._last[0] = 0.0
        with mock.patch.object(maps, "urlopen", side_effect=opener), \
                mock.patch.object(maps.time, "sleep", side_effect=sleeps.append), \
                mock.patch.object(maps.time, "monotonic", side_effect=[100.0, 100.0, 100.2, 100.2 + maps.SPACING]):
            maps._get(maps.NOMINATIM + "?q=a")
            maps._get(maps.NOMINATIM + "?q=b")
        self.assertEqual(sent, [(maps.USER_AGENT, True)] * 2)
        self.assertEqual([round(wait, 2) for wait in sleeps], [round(maps.SPACING - 0.2, 2)])

    def test_left_out_under_local_only(self):
        names = {tool.name for tool in catalog.builtin_tools({"local_only": True})}
        self.assertNotIn("directions", names)
        self.assertIn("directions", {tool.name for tool in catalog.builtin_tools({})})


if __name__ == "__main__":
    unittest.main()
