"""Photo search through Immich: the connection check, searching by description and by people's names, the
thumbnails and the photos' own files (photo_library.py), the daemon routes (photo_routes.py), the chat tool
and its card (tools/photo_search.py), and Happy Bot's own Immich (immich_setup.py). Immich is a small fake
server on loopback answering like Immich 3.4.2; containers and systemd are faked; nothing is installed."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import immich_setup, photo_library, photo_routes, settings as settings_store  # noqa: E402
from happy_bot.feature_runtime import SetupError  # noqa: E402
from happy_bot.tools import photo_search  # noqa: E402

KEY = "good-key"
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 64


class FakeImmich(BaseHTTPRequestHandler):
    """Answers like Immich 3.4.2 for what Happy Bot asks; ``server.calls`` records each request."""

    def log_message(self, *args):
        pass

    def _send(self, code, value, kind="application/json"):
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"null")
        self.server.calls.append((method, self.path, body))
        path = self.path.split("?")[0]
        public = {"/api/server/version": {"major": 3, "minor": 4, "patch": 2},
                  "/api/server/features": {"smartSearch": self.server.smart, "facialRecognition": True}}
        if path in public:
            return self._send(200, public[path])
        if self.headers.get("x-api-key") != KEY:
            return self._send(401, {"message": "Invalid API key"})
        if path == "/api/api-keys/me":
            return self._send(200, {"name": "Happy Bot", "permissions": self.server.permissions})
        if path == "/api/search/person":
            return self._send(200, [{"id": "p-sarah", "name": "Sarah", "isHidden": False}]
                              if "name=Sarah" in self.path else [])
        if path in ("/api/search/smart", "/api/search/metadata"):
            items = [{"id": "a1", "originalFileName": "IMG_0001.jpg", "originalPath": "/data/library/admin/IMG_0001.jpg",
                      "localDateTime": "2025-07-04T10:00:00.000Z", "type": "IMAGE",
                      "exifInfo": {"city": "Seattle", "country": "USA"}, "people": [{"name": "Sarah"}]},
                     {"id": "a2", "originalFileName": "rex.mp4", "originalPath": "/home/user/Pictures/rex.mp4",
                      "localDateTime": "2024-01-02T10:00:00.000Z", "type": "VIDEO", "exifInfo": {}, "people": []}]
            return self._send(200, {"assets": {"items": items, "total": 2}, "albums": {"items": []}})
        if path.endswith("/thumbnail"):
            return self._send(200, JPEG, "image/jpeg")
        return self._send(404, {"message": "not found"})

    def do_GET(self):  # noqa: N802
        self._handle("GET")

    def do_POST(self):  # noqa: N802
        self._handle("POST")


class FakeImmichCase(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeImmich)
        server.calls, server.smart = [], True
        server.permissions = ["asset.read", "asset.view", "person.read"]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.immich = server
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.library = Path(folder.name) / "library"
        (self.library / "library/admin").mkdir(parents=True)
        (self.library / "library/admin/IMG_0001.jpg").write_bytes(JPEG)
        self.settings = settings_store.validate_settings({"photos": {"enabled": True, "url": self.url, "api_key": KEY,
                                                                     "library_folder": str(self.library)}})


class CheckAndSearchTest(FakeImmichCase):
    def test_a_working_key_passes_and_each_problem_says_what_to_do(self):
        self.assertEqual(photo_library.check(self.url, KEY)["version"], "3.4.2")
        with self.assertRaisesRegex(photo_library.PhotoError, "did not accept"):
            photo_library.check(self.url, "wrong")
        self.immich.permissions = ["asset.read"]
        with self.assertRaisesRegex(photo_library.PhotoError, "asset.view, person.read"):
            photo_library.check(self.url, KEY)
        self.immich.permissions = ["all"]
        self.immich.smart = False
        with self.assertRaisesRegex(photo_library.PhotoError, "Smart Search is turned off"):
            photo_library.check(self.url, KEY)
        with self.assertRaisesRegex(photo_library.PhotoError, "did not answer"):
            photo_library.check("http://127.0.0.1:9", KEY)

    def test_names_narrow_to_people_and_the_rest_is_a_description(self):
        hits = photo_library.search(self.settings, "Sarah at the beach", 5)
        smart = [body for method, path, body in self.immich.calls if path == "/api/search/smart"][-1]
        self.assertEqual((smart["query"], smart["personIds"]), ("at the beach", ["p-sarah"]))
        self.assertEqual(hits[0]["place"], "Seattle, USA")
        self.assertEqual(hits[0]["people"], ["Sarah"])
        self.assertTrue(hits[0]["thumbnail"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(hits[0]["immich_url"], f"{self.url}/photos/a1")
        self.assertEqual(hits[0]["location"], str(self.library / "library/admin/IMG_0001.jpg"))  # /data mapped
        self.assertEqual(hits[1]["location"], "")  # not on this computer
        self.assertTrue(hits[1]["video"])
        photo_library.search(self.settings, "photos of Sarah", 5)  # only a name: her newest photos
        self.assertEqual(self.immich.calls[-3][1], "/api/search/metadata")
        self.assertEqual(photo_library.search(self.settings, "dog", 5)[0]["id"], "a1")
        self.assertEqual([body for method, path, body in self.immich.calls if path == "/api/search/smart"][-1]["query"], "dog")

    def test_the_routes_never_fail_find_a_file_and_never_return_the_key(self):
        server = SimpleNamespace(settings=self.settings)
        code, reply = photo_routes.search(server, {"q": ["dog"]}, {})
        self.assertEqual((code, len(reply["hits"])), (200, 2))
        server.settings = {**self.settings, "photos": {**self.settings["photos"], "url": "http://127.0.0.1:9"}}
        code, reply = photo_routes.search(server, {"q": ["dog"]}, {})
        self.assertEqual((code, reply["hits"]), (200, []))
        self.assertIn("did not answer", reply["problem"])
        self.assertIsNone(settings_store.redacted(self.settings)["photos"]["api_key"])

    def test_the_chat_tool_lists_photos_for_the_ai_and_draws_them_for_the_user(self):
        tool = photo_search.photo_search_tools(lambda: self.settings)[0]
        text = tool.handler({"query": "dog"})
        listed = json.loads(text)["photos"]
        self.assertEqual(listed[0], {"id": "a1", "file": "IMG_0001.jpg", "taken": "2025-07-04", "place": "Seattle, USA",
                                     "people": ["Sarah"], "video": False})
        self.assertNotIn("base64", text)  # the AI never gets the pictures
        card = photo_search.photo_card(text)
        self.assertEqual((card["kind"], len(card["photos"])), ("photos", 2))
        self.assertTrue(card["photos"][0]["thumbnail"].startswith("data:image/jpeg"))
        self.assertEqual(photo_search.photo_search_tools(lambda: settings_store.default_settings()), [])

    def test_an_own_immich_counts_as_the_users_own_server(self):
        from happy_bot import network
        self.assertIn(network.origin(self.url), network.own_server_origins(self.settings))


class ImmichSetupTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        patches = [mock.patch.dict("os.environ", {"XDG_DATA_HOME": str(self.root / "data")}),
                   mock.patch.object(immich_setup, "compose_command", return_value=["docker", "compose"]),
                   mock.patch.object(immich_setup, "readiness", return_value={"ok": True, "compose": True, "problem": ""}),
                   mock.patch.object(immich_setup, "_start"), mock.patch.object(immich_setup, "_wait"),
                   mock.patch.object(immich_setup.user_timers, "systemctl", return_value=(True, ""))]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.pictures = self.root / "Pictures"
        self.pictures.mkdir()

    def test_set_up_installs_creates_the_account_key_and_library_and_returns_the_settings(self):
        steps = []

        def api(address, method, path, body=None, token=""):
            steps.append(path)
            return {"/auth/admin-sign-up": {"id": "u1"}, "/auth/login": {"accessToken": "t"},
                    "/api-keys": {"secret": "new-key"}, "/libraries": {"id": "l1"}}.get(path)

        with mock.patch.object(immich_setup, "_compose", return_value="") as compose, \
                mock.patch.object(immich_setup, "_api", side_effect=api):
            photos = immich_setup.set_up(Path(self.root / "units"), settings_store.default_settings(), "me@example.org",
                                         "Me", "longpassword", [str(self.pictures)])
        self.assertEqual(steps, ["/auth/admin-sign-up", "/auth/login", "/api-keys", "/libraries", "/libraries/l1/scan"])
        self.assertEqual(photos["api_key"], "new-key")
        self.assertTrue(photos["url"].startswith("http://127.0.0.1:"))
        folder = Path(immich_setup.state()["folder"])
        compose_file = (folder / "compose.yaml").read_text()
        self.assertIn(f'"{self.pictures}:{self.pictures}:ro"', compose_file)  # read in place, read-only
        self.assertIn("127.0.0.1:", compose_file)
        self.assertIn("happy-bot-immich-server", compose_file)  # never the user's own Immich's names
        self.assertEqual(oct((folder / ".env").stat().st_mode & 0o777), "0o600")
        self.assertIn("pull", compose.call_args_list[0].args)
        with self.assertRaisesRegex(SetupError, "already set up"):
            immich_setup.set_up(Path(self.root / "units"), settings_store.default_settings(), "me@example.org",
                                "Me", "longpassword", [])
        for bad in (("no-at-sign", "Me", "longpassword"), ("me@example.org", "Me", "short")):
            with self.assertRaises(SetupError):
                immich_setup.set_up(Path(self.root / "units"), {}, *bad, [])

    def test_a_weekly_update_backs_up_first_and_puts_the_old_version_back_if_the_new_one_fails(self):
        folder = self.root / "immich"
        (folder / "backups").mkdir(parents=True)
        (folder / ".env").write_text(immich_setup.env_text(folder, "pw", "v3.4.2"))
        immich_setup._save_state({"folder": str(folder), "port": 2290, "compose": ["docker", "compose"],
                                  "version": "v3.4.2", "updated": 0})
        with mock.patch.object(immich_setup, "_latest", return_value="v3.5.0"), \
                mock.patch.object(immich_setup, "_compose", return_value="-- dump"):
            message = immich_setup.update(self.root / "units")
        self.assertIn("updated to v3.5.0", message)
        self.assertIn("IMMICH_VERSION=v3.5.0", (folder / ".env").read_text())
        self.assertEqual(len(list((folder / "backups").glob("*.sql.gz"))), 1)
        with mock.patch.object(immich_setup, "_latest", return_value="v3.6.0"), \
                mock.patch.object(immich_setup, "_compose", return_value="-- dump"), \
                mock.patch.object(immich_setup, "_wait", side_effect=SetupError("did not start")):
            message = immich_setup.update(self.root / "units", force=True)
        self.assertIn("v3.5.0 was put back", message)
        self.assertIn("IMMICH_VERSION=v3.5.0", (folder / ".env").read_text())
        self.assertEqual(immich_setup.state()["version"], "v3.5.0")
        self.assertIn("checked this week", immich_setup.update(self.root / "units"))
        self.assertTrue(immich_setup._newer("v3.10.0", "v3.9.9"))


if __name__ == "__main__":
    unittest.main()
