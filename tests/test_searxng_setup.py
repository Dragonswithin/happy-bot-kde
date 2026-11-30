"""Tests for Happy Bot's own SearXNG (``searxng_setup``) and the SearXNG search tool (``web_search_server``).

``web_search_server`` is asked to search a small fake SearXNG served on 127.0.0.1 by this test, so the
real JSON request and reply handling run. ``searxng_setup`` runs with the container engine, systemctl,
downloads and the health check faked: what is checked is the private settings it writes, the user
service it describes (127.0.0.1 only, read-only settings, no ownership changes), and how setting up,
updating (including putting the previous version back when the new one fails its test) and removing
change its state. Nothing is installed or started.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import searxng_setup, web_search_server  # noqa: E402
from happy_bot.feature_runtime import SetupError  # noqa: E402


class FakeSearxng(BaseHTTPRequestHandler):
    json_allowed = True

    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        if not FakeSearxng.json_allowed:
            self.send_response(403)
            self.end_headers()
            return
        results = [{"title": "KDE Plasma", "url": "https://kde.org/plasma-desktop/", "content": "A  desktop"},
                   {"title": "Not a page", "url": "javascript:alert(1)", "content": ""},
                   {"title": "KDE", "url": "https://kde.org/", "content": "Community"}]
        body = json.dumps({"query": self.path, "results": results}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


class WebSearchServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeSearxng)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.address = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def tearDown(self) -> None:
        FakeSearxng.json_allowed = True

    def test_results_are_web_pages_only_within_the_limit(self) -> None:
        found = web_search_server.search(self.address, "  kde   plasma ", 5)
        self.assertEqual([item["url"] for item in found], ["https://kde.org/plasma-desktop/", "https://kde.org/"])
        self.assertEqual(found[0]["snippet"], "A desktop")
        self.assertEqual(len(web_search_server.search(self.address, "kde", 1)), 1)
        self.assertEqual(web_search_server.search(self.address, "   "), [])

    def test_the_tool_answers_with_links_and_explains_failures(self) -> None:
        listed = web_search_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, self.address)
        self.assertEqual(listed["result"]["tools"][0]["name"], "search")
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search", "arguments": {"query": "kde"}}}
        reply = web_search_server.handle(call, self.address)["result"]
        self.assertEqual(reply["structuredContent"]["results"][0]["title"], "KDE Plasma")
        FakeSearxng.json_allowed = False
        refused = web_search_server.handle(call, self.address)["result"]
        self.assertTrue(refused["isError"])
        self.assertIn("formats", refused["content"][0]["text"])
        gone = web_search_server.handle(call, "http://127.0.0.1:9")["result"]
        self.assertIn("could not be reached", gone["content"][0]["text"])
        self.assertIsNone(web_search_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, self.address))


class SearxngSetupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.units = root / "units"
        patches = [mock.patch.object(searxng_setup.feature_runtime, "folder", return_value=root / "features"),
                   mock.patch.object(searxng_setup.user_timers, "systemctl", return_value=(True, "")),
                   mock.patch.object(searxng_setup, "_healthy")]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.systemctl = searxng_setup.user_timers.systemctl
        self.healthy = searxng_setup._healthy

    def unit(self) -> str:
        return (self.units / searxng_setup.UNIT).read_text()

    def test_settings_keep_it_private_and_allow_json(self) -> None:
        direct = searxng_setup.settings_text("abc", 18000, container=False)
        for line in ('secret_key: "abc"', 'bind_address: "127.0.0.1"', "port: 18000", "limiter: false",
                     "public_instance: false", "image_proxy: false", "formats: [html, json]"):
            self.assertIn(line, direct)
        # In a container it listens inside the container only; the host publishes 127.0.0.1 alone.
        self.assertIn('bind_address: "0.0.0.0"', searxng_setup.settings_text("abc", 18000, container=True))

    def test_an_optional_contact_turns_on_the_engines_that_ask_for_one(self) -> None:
        self.assertEqual(searxng_setup.contact_url(""), "")
        self.assertEqual(searxng_setup.contact_url(" me@example.org "), "mailto:me@example.org")
        self.assertEqual(searxng_setup.contact_url("https://example.org/me"), "https://example.org/me")
        for bad in ("me", "x@y", 'a"b@example.org', "me@example.org\nserver:", "two words@example.org", "x" * 300):
            with self.assertRaises(SetupError):
                searxng_setup.contact_url(bad)
        without = searxng_setup.settings_text("k", 1, container=False)
        self.assertIn("remove: [torch, ahmia, wikipedia, wikidata, openstreetmap]", without)
        self.assertNotIn("contact_url", without)
        with_contact = searxng_setup.settings_text("k", 1, container=False, contact="mailto:me@example.org")
        self.assertIn("remove: [torch, ahmia]", with_contact)
        self.assertIn('contact_url: "mailto:me@example.org"', with_contact)

    def test_container_setup_runs_the_pinned_image_on_this_computer_only(self) -> None:
        with mock.patch.object(searxng_setup, "container_engine", return_value="/usr/bin/podman"), \
                mock.patch.object(searxng_setup, "_pull", return_value=searxng_setup.IMAGE_DIGEST) as pull:
            address = searxng_setup.set_up(self.units)
        current = searxng_setup.state()
        self.assertEqual((current["method"], current["version"], address),
                         ("container", searxng_setup.IMAGE_DIGEST, f"http://127.0.0.1:{current['port']}"))
        pull.assert_called_once_with("/usr/bin/podman", f"{searxng_setup.IMAGE}@{searxng_setup.IMAGE_DIGEST}")
        unit = self.unit()
        self.assertIn(f"-p 127.0.0.1:{current['port']}:8080", unit)
        self.assertIn("-e FORCE_OWNERSHIP=false", unit)
        self.assertIn(":/etc/searxng:ro,Z", unit)
        self.assertIn("X-HappyBot=yes", unit)
        self.assertIn("PartOf=app-io.github.dragonswithin.happybot.service", unit)
        settings = searxng_setup.folder() / "config" / "settings.yml"
        self.assertIn(current["secret"], settings.read_text())
        self.assertEqual(oct(searxng_setup.folder().stat().st_mode & 0o777), "0o700")
        self.assertEqual(oct((searxng_setup.folder() / "state.json").stat().st_mode & 0o777), "0o600")
        self.healthy.assert_called_once_with(current["port"])
        self.systemctl.assert_any_call("enable", searxng_setup.UNIT)
        self.assertEqual(current["contact"], "")
        # Setting up again repairs it with the same port and key; a contact given then is kept after.
        with mock.patch.object(searxng_setup, "container_engine", return_value="/usr/bin/podman"), \
                mock.patch.object(searxng_setup, "_pull", return_value=searxng_setup.IMAGE_DIGEST):
            searxng_setup.set_up(self.units, contact="me@example.org")
            searxng_setup.set_up(self.units)
        self.assertEqual(searxng_setup.state()["contact"], "mailto:me@example.org")
        self.assertIn("contact_url", settings.read_text())
        # Setting up again repairs it with the same port and key.
        with mock.patch.object(searxng_setup, "container_engine", return_value="/usr/bin/podman"), \
                mock.patch.object(searxng_setup, "_pull", return_value=searxng_setup.IMAGE_DIGEST):
            searxng_setup.set_up(self.units)
        self.assertEqual(searxng_setup.state()["secret"], current["secret"])
        self.assertEqual(searxng_setup.state()["port"], current["port"])

    def test_python_setup_runs_the_pinned_source_listening_on_loopback(self) -> None:
        with mock.patch.object(searxng_setup, "container_engine", return_value=""), \
                mock.patch.object(searxng_setup.feature_runtime, "installer_supported", return_value=True), \
                mock.patch.object(searxng_setup, "_install_source") as install:
            searxng_setup.set_up(self.units)
        current = searxng_setup.state()
        self.assertEqual((current["method"], current["version"]), ("python", searxng_setup.SOURCE_COMMIT))
        install.assert_called_once()
        self.assertEqual(install.call_args.args[:3], (searxng_setup.SOURCE_COMMIT, searxng_setup.SOURCE_SIZE,
                                                      searxng_setup.SOURCE_SHA256))
        unit = self.unit()
        self.assertIn("-m searx.webapp", unit)
        self.assertIn("SEARXNG_SETTINGS_PATH=", unit)
        settings = searxng_setup.folder() / "config" / "settings.yml"
        self.assertIn('bind_address: "127.0.0.1"', settings.read_text())
        self.assertEqual(oct(settings.stat().st_mode & 0o777), "0o600")

    def test_the_source_install_unpacks_safely_and_records_its_version(self) -> None:
        import io
        import tarfile

        def archive(top: str, files: dict[str, bytes]) -> bytes:
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
                for name, data in files.items():
                    info = tarfile.TarInfo(f"{top}/{name}")
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            return buffer.getvalue()

        good = archive("searxng-abc", {"searx/__init__.py": b"", "requirements.txt": b"", "requirements-server.txt": b""})
        searxng_setup.folder().mkdir(parents=True)
        commit = "a" * 40
        with mock.patch.object(searxng_setup.feature_runtime, "download",
                               side_effect=lambda url, target, size, digest: target.write_bytes(good)), \
                mock.patch.object(searxng_setup.feature_runtime, "uv", return_value="/usr/bin/uv"), \
                mock.patch.object(searxng_setup.subprocess, "run",
                                  side_effect=lambda command, **_: Path(command[-1]).mkdir(parents=True)
                                  if command[2] == "venv" else None) as run:
            searxng_setup._install_source(commit, len(good), "digest", lambda message: None)
        source = searxng_setup.folder() / f"source-{commit}"
        self.assertIn('VERSION_STRING = "aaaaaaaaaaaa"', (source / "searx" / "version_frozen.py").read_text())
        self.assertTrue((searxng_setup.folder() / f"env-{commit}" / ".ready").exists())
        self.assertIn("--only-binary", run.call_args_list[-1].args[0])  # wheels only: no compiler needed
        not_searxng = archive("other", {"README": b"x"})
        with mock.patch.object(searxng_setup.feature_runtime, "download",
                               side_effect=lambda url, target, size, digest: target.write_bytes(not_searxng)):
            with self.assertRaisesRegex(SetupError, "not what was expected"):
                searxng_setup._install_source("b" * 40, len(not_searxng), "digest", lambda message: None)

    def test_without_a_way_to_run_it_setup_says_what_to_install(self) -> None:
        with mock.patch.object(searxng_setup, "container_engine", return_value=""), \
                mock.patch.object(searxng_setup.feature_runtime, "installer_supported", return_value=False):
            with self.assertRaisesRegex(SetupError, "Podman or Docker"):
                searxng_setup.set_up(self.units)

    def test_updates_move_forward_or_put_the_previous_version_back(self) -> None:
        with mock.patch.object(searxng_setup, "container_engine", return_value="/usr/bin/podman"), \
                mock.patch.object(searxng_setup, "_pull", return_value=searxng_setup.IMAGE_DIGEST):
            searxng_setup.set_up(self.units)
        self.assertIn("recently", searxng_setup.update(self.units))
        newer = "sha256:" + "1" * 64
        with mock.patch.object(searxng_setup, "_pull", return_value=searxng_setup.IMAGE_DIGEST):
            self.assertIn("up to date", searxng_setup.update(self.units, force=True))
        # The newer image fails its test search: the previous one is running again and kept.
        self.healthy.side_effect = [SetupError("no results"), None]
        with mock.patch.object(searxng_setup, "_pull", return_value=newer), \
                mock.patch.object(searxng_setup.subprocess, "run"):
            message = searxng_setup.update(self.units, force=True)
        self.assertIn("previous one is kept", message)
        self.assertEqual(searxng_setup.state()["version"], searxng_setup.IMAGE_DIGEST)
        self.assertIn(searxng_setup.IMAGE_DIGEST, self.unit())
        # The newer image works: it is used from now on.
        self.healthy.side_effect = None
        with mock.patch.object(searxng_setup, "_pull", return_value=newer), \
                mock.patch.object(searxng_setup.subprocess, "run") as run:
            self.assertEqual(searxng_setup.update(self.units, force=True), "SearXNG was updated.")
        self.assertEqual(searxng_setup.state()["version"], newer)
        self.assertIn(newer, self.unit())
        run.assert_any_call(["/usr/bin/podman", "image", "rm", f"{searxng_setup.IMAGE}@{searxng_setup.IMAGE_DIGEST}"],
                            capture_output=True, timeout=60, check=False)

    def test_remove_deletes_its_service_and_files_only(self) -> None:
        with mock.patch.object(searxng_setup, "container_engine", return_value="/usr/bin/podman"), \
                mock.patch.object(searxng_setup, "_pull", return_value=searxng_setup.IMAGE_DIGEST):
            searxng_setup.set_up(self.units)
        other = self.units / "someone-else.service"
        other.write_text("[Unit]\n")
        with mock.patch.object(searxng_setup.subprocess, "run") as run:
            searxng_setup.remove(self.units)
        self.assertFalse((self.units / searxng_setup.UNIT).exists())
        self.assertFalse(searxng_setup.folder().exists())
        self.assertTrue(other.exists())
        run.assert_any_call(["/usr/bin/podman", "rm", "-f", searxng_setup.CONTAINER], capture_output=True,
                            timeout=60, check=False)
        # The latest tag an update check pulled would otherwise keep the image on disk.
        run.assert_any_call(["/usr/bin/podman", "image", "rm", f"{searxng_setup.IMAGE}:latest"], capture_output=True,
                            timeout=60, check=False)
        self.assertEqual(searxng_setup.update(self.units), "Happy Bot's SearXNG is not set up.")


if __name__ == "__main__":
    unittest.main()
