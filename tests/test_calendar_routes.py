"""Tests for src/happy_bot/calendar_routes.py: the date and time page's events and world clocks. The calendar
server is replaced (``pim_tools.events_between``) and the settings live in memory; nothing is sent anywhere."""

from __future__ import annotations

import datetime
import unittest
from types import SimpleNamespace
from unittest import mock

from happy_bot import calendar_routes, ui_settings
from happy_bot.dav_client import DavError


class FakeServer(SimpleNamespace):
    def update_ui(self, changes):
        self.settings["ui"] = ui_settings.merge_ui(self.settings["ui"], changes)
        ui_settings.validate_ui(self.settings["ui"])
        return self.settings


def server(dav: bool = True) -> FakeServer:
    return FakeServer(settings={"ui": ui_settings.validate_ui({}), "pim": {"dav": {"url": "https://dav.example"}} if dav else {}})


class EventsTests(unittest.TestCase):
    def test_events_of_a_day_in_time_order_with_their_ids(self) -> None:
        here = datetime.datetime(2026, 11, 30, 9, 30).astimezone()
        found = [{"summary": "Dentist", "start": here, "end": here + datetime.timedelta(hours=1), "all_day": False,
                  "location": "Main St", "href": "https://dav.example/cal/1.ics"},
                 {"summary": "", "start": datetime.date(2026, 11, 30), "end": datetime.date(2026, 12, 1), "all_day": True,
                  "location": None, "href": "https://dav.example/cal/2.ics"}]
        with mock.patch.object(calendar_routes.pim_tools, "events_between", return_value=found) as read:
            status, reply = calendar_routes.events(server(), {"start": ["2026-11-30"], "days": ["7"]}, {})
        self.assertEqual(status, 200)
        start, end = read.call_args[0][1:]
        self.assertEqual((start.date(), (end - start).days), (datetime.date(2026, 11, 30), 7))
        self.assertEqual([event["title"] for event in reply["events"]], ["Dentist", "(no title)"])
        self.assertEqual(reply["events"][0]["id"], "/cal/1.ics")
        self.assertTrue(reply["events"][0]["start"].startswith("2026-11-30T09:30"))
        self.assertEqual((reply["events"][1]["start"], reply["events"][1]["all_day"]), ("2026-11-30", True))

    def test_without_a_calendar_it_says_so_and_bad_requests_are_refused(self) -> None:
        self.assertEqual(calendar_routes.events(server(dav=False), {}, {})[1], {"ok": True, "set_up": False, "events": []})
        self.assertEqual(calendar_routes.events(server(), {"start": ["next week"]}, {})[0], 400)
        self.assertEqual(calendar_routes.events(server(), {"days": ["400"]}, {})[0], 400)
        with mock.patch.object(calendar_routes.pim_tools, "events_between", side_effect=DavError("401 Unauthorized")):
            status, reply = calendar_routes.events(server(), {}, {})
        self.assertEqual((status, reply["code"]), (502, "unreachable"))


class ClockTests(unittest.TestCase):
    def test_cities_are_added_once_up_to_the_limit_and_removed(self) -> None:
        srv = server()
        status, reply = calendar_routes.change_clocks(srv, {}, {"place": "tokyo"})
        self.assertEqual(status, 200)
        self.assertEqual([(clock["zone"], clock["label"]) for clock in reply["clocks"]], [("Asia/Tokyo", "Tokyo")])
        self.assertRegex(reply["clocks"][0]["time"], r"^\d\d:\d\d$")
        calendar_routes.change_clocks(srv, {}, {"place": "Tokyo"})  # already there: once
        self.assertEqual(srv.settings["ui"]["clock_zones"], ["Asia/Tokyo"])
        self.assertEqual(calendar_routes.change_clocks(srv, {}, {"place": "Atlantis"})[0], 400)
        for city in ("new york", "london", "sydney"):
            self.assertEqual(calendar_routes.change_clocks(srv, {}, {"place": city})[0], 200)
        self.assertEqual(calendar_routes.change_clocks(srv, {}, {"place": "paris"})[0], 400)  # four at most
        reply = calendar_routes.change_clocks(srv, {}, {"remove": "Europe/London"})[1]
        self.assertEqual([clock["label"] for clock in reply["clocks"]], ["Tokyo", "New York", "Sydney"])

    def test_the_setting_accepts_only_real_time_zones(self) -> None:
        with self.assertRaises(ValueError):
            ui_settings.validate_ui({"clock_zones": ["Mars/Olympus"]})
        self.assertEqual(ui_settings.validate_ui({"clock_zones": ["Asia/Tokyo"]})["clock_zones"], ["Asia/Tokyo"])


if __name__ == "__main__":
    unittest.main()
