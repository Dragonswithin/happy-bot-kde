"""Tests for setting up Home Assistant for the user (homeassistant_setup.py) and its token exchange
(home_assistant.py ``long_lived_token``), with a fake Home Assistant.

The fake answers onboarding (or 404 once onboarded), the token endpoint, the login flow and the websocket.
A new Home Assistant gets its owner and finishes every onboarding step; a home kept from before is signed
in to with the user's password, and a wrong one is refused plainly. The configuration listens on 127.0.0.1
only, and the service uses the host network with the home mounted at /config. The route refuses a short
password and another connected Home Assistant. No container runs.
"""

from __future__ import annotations

import base64
import json
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import home_assistant, home_routes, homeassistant_setup, settings as settings_store  # noqa: E402
from happy_bot.feature_runtime import SetupError  # noqa: E402


class FakeHome(BaseHTTPRequestHandler):
    onboarded = False
    password = ""
    posted: list = []

    def log_message(self, *args):
        pass

    def _reply(self, code, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/onboarding":
            if FakeHome.onboarded:
                return self._reply(404, {})
            return self._reply(200, [{"step": step, "done": False} for step in ("user", "core_config", "analytics", "integration")])
        self._reply(404, {})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        FakeHome.posted.append(self.path)
        if self.path == "/api/onboarding/users":
            FakeHome.password = json.loads(raw)["password"]
            return self._reply(200, {"auth_code": "code-1"})
        if self.path == "/auth/token":
            form = parse_qs(raw.decode())
            return self._reply(200, {"access_token": f"access-{form['code'][0]}", "token_type": "Bearer"})
        if self.path == "/auth/login_flow":
            return self._reply(200, {"flow_id": "f1", "type": "form"})
        if self.path == "/auth/login_flow/f1":
            body = json.loads(raw)
            if body["password"] != FakeHome.password:
                return self._reply(200, {"type": "form", "errors": {"base": "invalid_auth"}})
            return self._reply(200, {"type": "create_entry", "result": "code-2"})
        if self.path.startswith("/api/onboarding/"):
            return self._reply(200, {})
        self._reply(404, {})


def websocket_server(expected_access: str, issued: str):
    """A one-connection websocket that does Home Assistant's auth and long-lived token exchange."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def send(connection, message):
        payload = json.dumps(message).encode()
        size = bytes([len(payload)]) if len(payload) < 126 else bytes([126]) + struct.pack(">H", len(payload))
        connection.sendall(bytes([0x81]) + size + payload)

    def receive(connection):
        first, second = connection.recv(2)
        size = second & 0x7F
        if size == 126:
            size = struct.unpack(">H", connection.recv(2))[0]
        mask = connection.recv(4)
        data = b""
        while len(data) < size:
            data += connection.recv(size - len(data))
        return json.loads(bytes(byte ^ mask[i % 4] for i, byte in enumerate(data)))

    def serve():
        connection, _ = listener.accept()
        with connection:
            request = b""
            while b"\r\n\r\n" not in request:
                request += connection.recv(1)
            key = [line.split(b": ")[1] for line in request.split(b"\r\n") if line.startswith(b"Sec-WebSocket-Key")][0]
            accept = base64.b64encode(__import__("hashlib").sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                               b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            send(connection, {"type": "auth_required"})
            auth = receive(connection)
            if auth.get("access_token") != expected_access:
                send(connection, {"type": "auth_invalid"})
                return
            send(connection, {"type": "auth_ok"})
            listed = receive(connection)  # Happy Bot's old token, if any, is replaced
            send(connection, {"id": listed["id"], "type": "result", "success": listed["type"] == "auth/refresh_tokens",
                              "result": [{"id": "old-1", "type": "long_lived_access_token", "client_name": "Happy Bot"},
                                         {"id": "app-2", "type": "long_lived_access_token", "client_name": "Phone"}]})
            deleted = receive(connection)
            send(connection, {"id": deleted["id"], "type": "result",
                              "success": deleted.get("refresh_token_id") == "old-1", "result": None})
            ask = receive(connection)
            send(connection, {"id": ask["id"], "type": "result", "success": ask["type"] == "auth/long_lived_access_token",
                              "result": issued})

    threading.Thread(target=serve, daemon=True).start()
    return f"http://127.0.0.1:{listener.getsockname()[1]}", listener


class Onboarding(unittest.TestCase):
    def setUp(self):
        FakeHome.onboarded, FakeHome.password, FakeHome.posted = False, "", []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHome)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.tokens = []
        for patcher in (mock.patch.object(homeassistant_setup.home_assistant, "long_lived_token",
                                          side_effect=lambda base, access: self.tokens.append(access) or "long-lived"),
                        mock.patch.object(homeassistant_setup, "keep_local")):  # tested in KeepLocal
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_new_home_gets_its_owner_and_a_kept_one_is_signed_in_to(self):
        self.assertEqual(homeassistant_setup.onboard(self.base, "ken", "secret-pass", wait=5), "long-lived")
        self.assertEqual(FakeHome.posted, ["/api/onboarding/users", "/auth/token", "/api/onboarding/core_config",
                                           "/api/onboarding/analytics", "/api/onboarding/integration"])
        self.assertEqual(self.tokens, ["access-code-1"])
        FakeHome.onboarded, FakeHome.posted = True, []
        with self.assertRaisesRegex(SetupError, "did not accept that password"):
            homeassistant_setup.onboard(self.base, "ken", "wrong-pass", wait=5)
        self.assertEqual(homeassistant_setup.onboard(self.base, "ken", "secret-pass", wait=5), "long-lived")
        self.assertEqual(self.tokens[-1], "access-code-2")
        self.assertNotIn("/api/onboarding/users", FakeHome.posted)


class KeepLocal(unittest.TestCase):
    """Home Assistant 2026.11 reverts unconfirmed web settings to every address after five minutes."""

    def run_with(self, configs):
        calls = []

        class Session:
            def __init__(self, url, access):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def call(self, kind, **fields):
                calls.append(kind)
                return configs.pop(0) if kind == "http/config" else None

        folder = Path(tempfile.mkdtemp())
        (folder / "configuration.yaml").write_text(homeassistant_setup.configuration_text(8123))
        with mock.patch.object(homeassistant_setup.home_assistant, "WebSocketSession", Session), \
                mock.patch.object(homeassistant_setup, "_wait_for_onboarding"), \
                mock.patch.object(homeassistant_setup, "folder", return_value=folder), \
                mock.patch.object(homeassistant_setup.time, "sleep"):
            homeassistant_setup.keep_local("http://127.0.0.1:8123", "access", wait=1)
        return calls, (folder / "configuration.yaml").read_text()

    def test_the_trial_is_confirmed_repaired_or_refused(self):
        local = {"server_host": ["127.0.0.1"], "server_port": 8123, "error": None}
        everywhere = {"server_port": 8123}
        calls, config = self.run_with([{"stable": everywhere, "pending": local, "active_config_type": "pending"},
                                       {"stable": local}])
        self.assertEqual(calls, ["http/config", "http/config/promote", "http/config"])
        self.assertNotIn("server_host", config)  # Home Assistant no longer reads it, so it is taken out
        calls, _config = self.run_with([{"stable": everywhere, "pending": None, "active_config_type": "stable"},
                                        {"stable": local}])
        self.assertEqual(calls, ["http/config", "http/config/configure", "http/config/promote", "http/config"])
        calls, _config = self.run_with([{"stable": local}, {"stable": local}])
        self.assertEqual(calls, ["http/config", "http/config"])
        with self.assertRaisesRegex(SetupError, "this computer only"):
            self.run_with([{"stable": everywhere, "pending": local, "active_config_type": "pending"},
                           {"stable": everywhere}])


class TokenExchange(unittest.TestCase):
    def test_the_websocket_hands_back_a_long_lived_token(self):
        address, listener = websocket_server("access-1", "long-lived-xyz")
        self.addCleanup(listener.close)
        self.assertEqual(home_assistant.long_lived_token(address, "access-1"), "long-lived-xyz")
        address, listener = websocket_server("access-1", "never")
        self.addCleanup(listener.close)
        with self.assertRaisesRegex(home_assistant.HomeError, "did not accept the sign-in"):
            home_assistant.long_lived_token(address, "wrong")
        with self.assertRaisesRegex(home_assistant.HomeError, "on this computer"):
            home_assistant.long_lived_token("https://ha.example.org", "x")


class Files(unittest.TestCase):
    def test_this_computer_only_and_the_service(self):
        config = homeassistant_setup.configuration_text(8124)
        self.assertIn("server_host: 127.0.0.1", config)
        self.assertIn("server_port: 8124", config)
        unit = homeassistant_setup.unit_text("/usr/bin/docker", "ghcr.io/home-assistant/home-assistant@sha256:ab",
                                             Path("/data/ha"))
        self.assertIn("--network=host", unit)
        self.assertIn('-v "/data/ha:/config:Z"', unit)
        self.assertIn("X-HappyBot=yes", unit)
        with self.assertRaisesRegex(SetupError, "at least 8"):
            homeassistant_setup.set_up(Path("/units"), "short")


class KeptHome(unittest.TestCase):
    def test_a_kept_home_comes_back_on_its_own_port(self):
        """Home Assistant stores its port, so a setup over a kept home must use the same one."""
        folder = Path(tempfile.mkdtemp()) / "homeassistant"
        folder.mkdir()
        with mock.patch.object(homeassistant_setup, "folder", return_value=folder), \
                mock.patch.object(homeassistant_setup.user_timers, "systemctl", return_value=(True, "")):
            homeassistant_setup._save_state({"port": 8123, "user": "ken", "version": "sha256:ab", "engine": "/usr/bin/docker"})
            homeassistant_setup.remove(Path(tempfile.mkdtemp()))
            self.assertFalse(homeassistant_setup.is_set_up())
            self.assertEqual(homeassistant_setup.state()["kept_port"], 8123)
            seen = {}
            with mock.patch.object(homeassistant_setup, "container_engine", return_value="/usr/bin/docker"), \
                    mock.patch.object(homeassistant_setup, "_pull", return_value="sha256:cd"), \
                    mock.patch.object(homeassistant_setup, "_start"), \
                    mock.patch.object(homeassistant_setup, "_free_port", return_value=8124), \
                    mock.patch.object(homeassistant_setup, "onboard", side_effect=lambda base, user, pw: seen.setdefault("base", base) and "t"):
                home = homeassistant_setup.set_up(Path("/units"), "long-enough")
        self.assertEqual((seen["base"], home["url"]), ("http://127.0.0.1:8123", "http://127.0.0.1:8123"))


class Routes(unittest.TestCase):
    def test_the_route_checks_the_password_and_another_home(self):
        stored = settings_store.validate_settings({})
        server = SimpleNamespace(settings=stored, mutate_settings=lambda change: change(stored),
                                 home_job=home_routes.HomeAssistantJob(), unit_dir=Path("/units"))
        status, reply = home_routes.set_up_own(server, {}, {"password": "short"})
        self.assertEqual((status, "at least 8" in reply["error"]), (400, True))
        done = threading.Event()

        def fake_set_up(unit_dir, password, progress):
            progress("Downloading Home Assistant (about 2 GB)")
            done.set()
            return {"url": "http://127.0.0.1:8123", "token": "long-lived"}

        server.home_job.start(server, "long-enough", fake_set_up)
        done.wait(5)
        deadline = time.monotonic() + 5
        while server.home_job.status()["state"] == "working" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(stored["home"], {"url": "http://127.0.0.1:8123", "token": "long-lived"})
        stored["home"] = {"url": "https://other.example.org", "token": "t"}
        status, reply = home_routes.set_up_own(server, {}, {"password": "long-enough"})
        self.assertEqual((status, "Disconnect" in reply["error"]), (400, True))


if __name__ == "__main__":
    unittest.main()
