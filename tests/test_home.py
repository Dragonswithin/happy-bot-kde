"""Tests for Home Assistant (home_assistant.py, tools/home.py, home_routes.py) against a fake Home Assistant.

The fake answers the REST API (``/api/``, ``/api/config``, ``/api/states``, ``/api/template`` for areas
and ``/api/services``) with a token check. It checks finding devices in the user's words ("living room
lights", "upstairs temperature"), that turning lights off calls the right service for each, that locks,
garage doors and changing many devices at once are ``danger``, that a wrong token is reported plainly,
and that connecting saves the address and token (never sent back), adds Home Assistant's own MCP server
only when asked (each call approved) and never replaces a user's own server of that name.
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import home_assistant, home_routes, settings as settings_store  # noqa: E402
from happy_bot.tools import home  # noqa: E402
from happy_bot.tools.registry import RISK_CHANGE, RISK_DANGER, ToolFailure, ToolRegistry  # noqa: E402

TOKEN = "long-lived-token"
STATES = [
    ("light.living_room_lamp", "Lamp", "Living Room", "on", {"brightness": 128}),
    ("light.living_room_ceiling", "Ceiling", "Living Room", "on", {}),
    ("light.kitchen", "Kitchen light", "Kitchen", "off", {}),
    ("sensor.upstairs_temperature", "Upstairs temperature", "Upstairs", "21.5",
     {"device_class": "temperature", "unit_of_measurement": "°C"}),
    ("sensor.upstairs_humidity", "Upstairs humidity", "Upstairs", "40", {"device_class": "humidity", "unit_of_measurement": "%"}),
    ("lock.front_door", "Front door", "Hall", "locked", {}),
    ("cover.garage_door", "Garage door", "Garage", "closed", {"device_class": "garage"}),
    ("cover.office_blinds", "Office blinds", "Office", "open", {"device_class": "blind"}),
]


class FakeHome(BaseHTTPRequestHandler):
    calls: list = []
    states: dict = {}

    def log_message(self, *args):
        pass

    def _reply(self, code, body):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorised(self):
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self._reply(401, {"message": "Unauthorized"})
            return False
        return True

    def do_GET(self):
        if not self._authorised():
            return
        if self.path == "/api/":
            self._reply(200, {"message": "API running."})
        elif self.path == "/api/config":
            self._reply(200, {"location_name": "Hively Home", "version": "2026.11.3"})
        elif self.path == "/api/states":
            self._reply(200, [{"entity_id": entity_id, "state": FakeHome.states[entity_id],
                               "attributes": {"friendly_name": name, **attributes}}
                              for entity_id, name, _area, _state, attributes in STATES])
        else:
            self._reply(404, {})

    def do_POST(self):
        if not self._authorised():
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/template":
            self._reply(200, "".join(f"{entity_id}\t{area}\n" for entity_id, _name, area, _s, _a in STATES))
        elif self.path.startswith("/api/services/"):
            domain, service = self.path.split("/")[3:5]
            FakeHome.calls.append((domain, service, body))
            if service in ("turn_off", "turn_on"):
                FakeHome.states[body["entity_id"]] = service.removeprefix("turn_")
            self._reply(200, [])
        else:
            self._reply(404, {})


class HomeCase(unittest.TestCase):
    def setUp(self):
        FakeHome.calls = []
        FakeHome.states = {entity_id: state for entity_id, _n, _a, state, _x in STATES}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHome)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.stored = settings_store.validate_settings({"home": {"url": self.url, "token": TOKEN}})
        self.tools = ToolRegistry(home.home_tools(lambda: self.stored))


class Finding(HomeCase):
    def test_devices_are_found_in_the_users_words(self):
        entities = home_assistant.client(self.stored).entities()
        names = lambda words: sorted(entity.entity_id for entity in home_assistant.find(entities, words))  # noqa: E731
        self.assertEqual(names("living room lights"), ["light.living_room_ceiling", "light.living_room_lamp"])
        self.assertEqual(names("what's the temperature upstairs"), ["sensor.upstairs_temperature"])
        self.assertEqual(names("lock.front_door"), ["lock.front_door"])
        self.assertEqual(names("garage door"), ["cover.garage_door"])
        self.assertIn("Upstairs temperature (sensor.upstairs_temperature, Upstairs): 21.5 °C",
                      home.home_state({"name": "upstairs temperature"}, lambda: self.stored))

    def test_a_wrong_token_is_said_plainly(self):
        with self.assertRaisesRegex(home_assistant.HomeError, "did not accept the access token"):
            home_assistant.HomeAssistant(self.url, "wrong").check()


class Control(HomeCase):
    def test_lights_are_turned_off_one_service_call_each(self):
        self.assertEqual(self.tools.assess("home_control", {"name": "living room lights", "action": "off"})[0], RISK_CHANGE)
        reply = home.home_control({"name": "living room lights", "action": "off"}, lambda: self.stored)
        self.assertEqual(sorted(call[2]["entity_id"] for call in FakeHome.calls),
                         ["light.living_room_ceiling", "light.living_room_lamp"])
        self.assertEqual({call[:2] for call in FakeHome.calls}, {("light", "turn_off")})
        self.assertIn("Done for 2 devices", reply)
        self.assertIn("Lamp (light.living_room_lamp, Living Room): off", reply)
        home.home_control({"name": "kitchen light", "action": "brightness", "value": 40}, lambda: self.stored)
        self.assertEqual(FakeHome.calls[-1], ("light", "turn_on", {"entity_id": "light.kitchen", "brightness_pct": 40.0}))
        with self.assertRaisesRegex(ToolFailure, "from 0 to 100"):
            home.home_control({"name": "kitchen light", "action": "brightness", "value": 400}, lambda: self.stored)
        with self.assertRaisesRegex(ToolFailure, "cannot unlock"):
            home.home_control({"name": "kitchen light", "action": "unlock"}, lambda: self.stored)

    def test_security_devices_and_many_at_once_ask_first(self):
        risk, _summary, detail = self.tools.assess("home_control", {"name": "front door", "action": "unlock"})
        self.assertEqual((risk, "security devices always ask first" in detail), (RISK_DANGER, True))
        self.assertEqual(self.tools.assess("home_control", {"name": "garage door", "action": "open"})[0], RISK_DANGER)
        self.assertEqual(self.tools.assess("home_control", {"name": "office blinds", "action": "open"})[0], RISK_CHANGE)
        with unittest.mock.patch.object(home, "MANY", 1):
            self.assertEqual(self.tools.assess("home_control", {"name": "living room lights", "action": "off"})[0],
                             RISK_DANGER)

    def test_the_tools_need_a_connected_home(self):
        self.assertEqual(home.home_tools(lambda: settings_store.validate_settings({})), [])


class Routes(HomeCase):
    def server_with(self, stored):
        return SimpleNamespace(settings=stored, mutate_settings=lambda change: change(stored),
                               home_job=home_routes.HomeAssistantJob(), unit_dir=Path("/units"))

    def test_connecting_saves_and_adds_its_own_tools_only_when_asked(self):
        stored = settings_store.validate_settings({})
        server = self.server_with(stored)
        status, reply = home_routes.connect(server, {}, {"url": self.url, "token": "wrong"})
        self.assertEqual((status, "did not accept" in reply["error"]), (400, True))
        status, reply = home_routes.connect(server, {}, {"url": self.url + "/", "token": TOKEN, "mcp": True})
        self.assertEqual((status, reply["name"], reply["ready"], reply["mcp"]), (200, "Hively Home", True, True))
        self.assertNotIn("token", reply)
        entry = stored["tool_servers"]["home-assistant"]
        self.assertEqual((entry["url"], entry["on_demand"], entry["approve_each_call"]),
                         (f"{self.url}/api/mcp", True, True))
        self.assertEqual(settings_store.redacted(stored)["home"]["token"], None)
        # Saving again with the token left out keeps it, and mcp false removes Home Assistant's tools.
        status, reply = home_routes.connect(server, {}, {"url": self.url, "token": None, "mcp": False})
        self.assertEqual((status, stored["home"]["token"], reply["mcp"]), (200, TOKEN, False))
        self.assertNotIn("home-assistant", stored["tool_servers"])
        status, reply = home_routes.remove(server, {}, {})
        self.assertEqual((stored["home"], reply["ready"]), ({"url": "", "token": ""}, False))

    def test_a_users_own_server_of_that_name_is_kept(self):
        mine = {"command": "my-ha-tools", "args": [], "env": {}, "enabled": True, "read_only": False, "tools": None,
                "url": "", "headers": {}, "on_demand": False, "approve_each_call": False, "description": "mine"}
        stored = settings_store.validate_settings({"tool_servers": {"home-assistant": mine}})
        server = self.server_with(stored)
        home_routes.connect(server, {}, {"url": self.url, "token": TOKEN, "mcp": True})
        home_routes.remove(server, {}, {})
        self.assertEqual(stored["tool_servers"]["home-assistant"]["command"], "my-ha-tools")


if __name__ == "__main__":
    unittest.main()
