"""Tests for Happy Bot's own calendar and contacts server (radicale_setup.py) and its routes (pim_routes.py).

Radicale itself is not run: its configuration and service are checked as text, ``set_up`` and ``share``
run with the install, the password hash, the service start and the first login faked, and the routes with a
fake ``set_up``. They check that the server listens on 127.0.0.1 over plain HTTP until the user shares it,
then on every address over HTTPS with the certificate Happy Bot itself trusts; that sharing needs a password
of at least eight characters; that setting up is refused while another calendar server is connected; and
that removing it forgets the account but keeps the calendars. ``DavClient`` refuses an unreadable
certificate, and ``pim.dav.certificate`` must be a full path.
"""

from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import pim_accounts, pim_routes, radicale_setup, settings as settings_store  # noqa: E402
from happy_bot.dav_client import DavClient, DavError  # noqa: E402
from happy_bot.feature_runtime import SetupError  # noqa: E402


def found_account(current, password, wait=0):
    base = radicale_setup.own_url(current)
    return {"url": base, "user": current["user"], "password": password,
            "calendars": [f"{base}{current['user']}/personal/"], "address_books": [f"{base}{current['user']}/contacts/"],
            "default_calendar": f"{base}{current['user']}/personal/",
            "certificate": str(radicale_setup.certificate_path()) if current.get("shared") else ""}


class ServerFiles(unittest.TestCase):
    def setUp(self):
        for name in ("state.json", "config", "users"):
            (radicale_setup.folder() / name).unlink(missing_ok=True)
        self.started = []
        for patcher in (mock.patch.object(radicale_setup.feature_runtime, "install_python_package",
                                          return_value=Path("/env/bin/python")),
                        mock.patch.object(radicale_setup.feature_runtime, "managed_python",
                                          return_value=Path("/env/bin/python")),
                        mock.patch.object(radicale_setup, "_hash", side_effect=lambda python, password: "$6$hash"),
                        mock.patch.object(radicale_setup, "_start", side_effect=lambda unit_dir, python: self.started.append(unit_dir)),
                        mock.patch.object(radicale_setup, "_make_certificate"),
                        mock.patch.object(radicale_setup, "account", side_effect=found_account)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_this_computer_only_until_shared(self):
        account = radicale_setup.set_up(Path("/units"))
        config = (radicale_setup.folder() / "config").read_text()
        self.assertIn("hosts = 127.0.0.1:", config)
        self.assertIn("ssl = False", config)
        self.assertIn("htpasswd_encryption = sha512", config)
        collections = json.loads(next(line for line in config.splitlines()
                                      if line.startswith("predefined_collections")).split("=", 1)[1])
        self.assertEqual({value["tag"] for value in collections.values()}, {"VCALENDAR", "VADDRESSBOOK"})
        self.assertTrue(account["url"].startswith("http://127.0.0.1:"))
        self.assertEqual(account["certificate"], "")
        self.assertGreaterEqual(len(account["password"]), 24)
        self.assertEqual((radicale_setup.folder() / "users").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.started, [Path("/units")])

        with self.assertRaisesRegex(SetupError, "at least 8"):
            radicale_setup.share(Path("/units"), True, "short")
        shared = radicale_setup.share(Path("/units"), True, "phone-password")
        config = (radicale_setup.folder() / "config").read_text()
        self.assertIn("hosts = 0.0.0.0:", config)
        self.assertIn("ssl = True", config)
        self.assertTrue(shared["url"].startswith("https://127.0.0.1:"))
        self.assertEqual(shared["certificate"], str(radicale_setup.certificate_path()))
        self.assertEqual(shared["password"], "phone-password")
        back = radicale_setup.share(Path("/units"), False, "phone-password")
        self.assertTrue(back["url"].startswith("http://127.0.0.1:"))
        self.assertIn("hosts = 127.0.0.1:", (radicale_setup.folder() / "config").read_text())

    def test_service_text(self):
        unit = radicale_setup.unit_text(Path("/env/bin/python"), Path("/data/config"))
        self.assertIn('ExecStart="/env/bin/python" -m radicale --config "/data/config"', unit)
        self.assertIn("X-HappyBot=yes", unit)
        self.assertIn("WantedBy=app-io.github.dragonswithin.happybot.service", unit)


class Routes(unittest.TestCase):
    def setUp(self):
        (radicale_setup.folder() / "state.json").unlink(missing_ok=True)
        self.stored = settings_store.validate_settings({})
        self.server = SimpleNamespace(settings=self.stored, mutate_settings=lambda change: change(self.stored),
                                      radicale_job=pim_routes.RadicaleJob(), unit_dir=Path("/units"))

    def wait_for_job(self):
        deadline = time.monotonic() + 5
        while self.server.radicale_job.status()["state"] == "working" and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.server.radicale_job.status()

    def fake_set_up(self, unit_dir, progress):
        progress("Installing Radicale")
        current = {"port": 5555, "user": "ken", "shared": False}
        radicale_setup._save_state(current)
        return found_account(current, "secret-password")

    def test_set_up_saves_the_account_and_remove_forgets_it(self):
        self.server.radicale_job.start(self.server, self.fake_set_up)
        self.assertEqual(self.wait_for_job()["state"], "done")
        self.assertEqual(self.stored["pim"]["dav"]["url"], "http://127.0.0.1:5555/")
        status, view = pim_routes.status(self.server, {}, {})
        self.assertTrue(view["radicale"]["in_use"])
        self.assertNotIn("password", view["dav"])
        with mock.patch.object(radicale_setup, "remove") as remove:
            status, view = pim_routes.radicale_remove(self.server, {}, {})
        remove.assert_called_once()
        self.assertEqual(self.stored["pim"]["dav"]["url"], "")

    def test_refused_while_another_server_is_connected(self):
        self.stored["pim"]["dav"] = {**pim_accounts.DEFAULTS["dav"], "url": "https://cloud.example.org", "user": "ken",
                                     "password": "x"}
        status, reply = pim_routes.radicale_start(self.server, {}, {})
        self.assertEqual(status, 400)
        self.assertIn("Disconnect", reply["error"])
        status, reply = pim_routes.radicale_share(self.server, {}, {"share": True, "password": "long-enough"})
        self.assertEqual(status, 400)

    def test_a_failed_set_up_is_reported(self):
        def broken(unit_dir, progress):
            raise SetupError("Could not install this feature.")
        self.server.radicale_job.start(self.server, broken)
        self.assertEqual(self.wait_for_job(), {"state": "failed", "step": "", "error": "Could not install this feature."})


class Certificates(unittest.TestCase):
    def test_an_unreadable_certificate_and_a_relative_path_are_refused(self):
        with self.assertRaisesRegex(DavError, "certificate file"):
            DavClient("https://127.0.0.1:1/", "ken", "x", "/nonexistent/certificate.pem")
        with self.assertRaisesRegex(pim_accounts.PimError, "full path"):
            pim_accounts.validate_pim({"dav": {"certificate": "certificate.pem"}})

    def test_the_certificate_stays_with_its_server(self):
        stored = settings_store.validate_settings({"pim": {"dav": {"url": "https://127.0.0.1:5555/", "user": "ken",
                                                                   "password": "x", "certificate": "/data/cert.pem"}}})
        server = SimpleNamespace(settings=stored)
        same = pim_routes._dav_account(server, {"url": "https://127.0.0.1:5555/", "user": "ken"})
        other = pim_routes._dav_account(server, {"url": "https://cloud.example.org", "user": "ken", "password": "y"})
        self.assertEqual((same["certificate"], other["certificate"]), ("/data/cert.pem", ""))


if __name__ == "__main__":
    unittest.main()
