"""A model on the user's own server ("Use my own server"): finding its API address from what the user
typed (own_server.py), counting it as private wherever it is (network.py), and asking before an
unencrypted internet address is saved (model_setup.py). Model services and name lookups are faked;
nothing is contacted."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import model_setup, network, own_server  # noqa: E402
from happy_bot.providers import ProviderError  # noqa: E402
from happy_bot.settings import SettingsError, validate_settings  # noqa: E402
from test_model_setup import FakeDaemon  # noqa: E402


def resolving(*addresses):
    return lambda host, port: [(2, 1, 6, "", (address, 0)) for address in addresses]


class AddressTest(unittest.TestCase):
    def test_what_the_user_types_becomes_the_addresses_to_try(self):
        self.assertEqual(own_server.candidates("192.168.1.50:11434"),
                         ["https://192.168.1.50:11434/v1", "https://192.168.1.50:11434",
                          "http://192.168.1.50:11434/v1", "http://192.168.1.50:11434"])
        self.assertEqual(own_server.candidates("http://nas.local:8080/api/v1/"), ["http://nas.local:8080/api/v1"])
        self.assertEqual(own_server.candidates("https://ai.example.com"), ["https://ai.example.com/v1", "https://ai.example.com"])
        for bad in ("", "two words", "http://user@host"):
            with self.assertRaises(own_server.ServerError):
                own_server.candidates(bad)

    def test_only_plain_http_to_the_internet_counts_as_unencrypted(self):
        unencrypted = network.plain_internet_address
        self.assertFalse(unencrypted("http://192.168.1.50:11434/v1"))
        self.assertFalse(unencrypted("http://100.101.102.103:11434/v1"))  # Tailscale
        self.assertFalse(unencrypted("http://nas.local/v1"))
        self.assertFalse(unencrypted("http://homelab/v1"))
        self.assertFalse(unencrypted("https://203.0.113.9/v1"))
        self.assertTrue(unencrypted("http://8.8.8.8/v1"))
        self.assertTrue(unencrypted("http://ai.example.com/v1", resolve=resolving("93.184.216.34")))
        self.assertFalse(unencrypted("http://ai.example.com/v1", resolve=resolving("192.168.1.9")))
        self.assertTrue(unencrypted("http://ai.example.com/v1", resolve=mock.Mock(side_effect=OSError("unknown"))))


class ProbeTest(unittest.TestCase):
    def test_the_first_address_that_lists_models_is_used(self):
        def answers(url, key, timeout):
            if url != "http://192.168.1.50:11434/v1":
                raise ProviderError(f"Could not reach a model service at {url}: [Errno 111] Connection refused")
            return [{"id": "qwen3:14b"}, {"id": "llama3.3:70b"}]

        with mock.patch.object(own_server, "list_models", side_effect=answers):
            found = own_server.probe("192.168.1.50:11434")
        self.assertEqual(found, {"base_url": "http://192.168.1.50:11434/v1", "models": ["llama3.3:70b", "qwen3:14b"],
                                 "unencrypted": False})

    def test_failures_say_what_to_check(self):
        for reason, advice in (("[Errno 111] Connection refused", "OLLAMA_HOST"),
                               ("HTTP 401 Unauthorized", "API key"),
                               ("timed out", "VPN"),
                               ("[Errno -2] Name or service not known", "spelling")):
            with mock.patch.object(own_server, "list_models", side_effect=ProviderError(reason)), \
                    self.assertRaisesRegex(own_server.ServerError, advice):
                own_server.probe("server:1234")

    def test_local_only_lets_the_probe_reach_the_server_asked_for(self):
        seen = []

        def reach(url, key, timeout):
            network.check_destination(url)  # what urlopen checks first
            seen.append(url)
            return [{"id": "m"}]

        token = network.local_only.set(lambda: True)
        try:
            with mock.patch.object(own_server, "list_models", side_effect=reach):
                own_server.probe("http://10.0.0.5:8000/v1")
            with self.assertRaises(URLError):  # afterwards it is not let through until saved as the user's own
                network.check_destination("http://10.0.0.5:8000/v1/models")
        finally:
            network.local_only.reset(token)
        self.assertEqual(seen, ["http://10.0.0.5:8000/v1"])


class PrivateModelTest(unittest.TestCase):
    def test_an_own_server_counts_as_private_wherever_it_is(self):
        self.assertTrue(network.is_private_model({"base_url": "http://127.0.0.1:11434/v1"}))
        self.assertTrue(network.is_private_model({"base_url": "https://ai.example.com/v1", "own_server": True}))
        self.assertFalse(network.is_private_model({"base_url": "https://api.example.com/v1"}))
        settings = validate_settings({"models": {"lab": {"provider": "openai_compatible", "base_url": "https://ai.example.com/v1",
                                                          "model": "m", "own_server": True}}})
        self.assertEqual(network.own_server_origins(settings), {("https", "ai.example.com", 443)})
        with self.assertRaises(SettingsError):
            validate_settings({"models": {"lab": {"provider": "openai_compatible", "base_url": "https://a/v1",
                                                  "model": "m", "own_server": "yes"}}})
        token = network.own_servers.set(lambda: network.own_server_origins(settings))
        local = network.local_only.set(lambda: True)
        try:
            network.check_destination("https://ai.example.com/v1/chat/completions")  # allowed: the user's own
            with self.assertRaises(URLError):
                network.check_destination("https://api.example.com/v1/chat/completions")
        finally:
            network.local_only.reset(local)
            network.own_servers.reset(token)


class AddOwnServerTest(unittest.TestCase):
    passing = [{"check": "answers", "status": "pass", "detail": "ready"}]

    def use(self, daemon, body):
        with mock.patch.object(model_setup, "list_models", return_value=[{"id": body["model"], "context_window": 32768}]), \
                mock.patch.object(model_setup.model_discovery, "sees_pictures", return_value=None), \
                mock.patch.object(model_setup.model_check, "run", return_value=self.passing):
            return model_setup.use(daemon, body)

    def test_an_own_server_is_added_under_local_only_and_marked(self):
        daemon = FakeDaemon({"agent": {"local_only": True}})
        result = self.use(daemon, {"base_url": "http://192.168.1.50:11434/v1", "model": "qwen3:14b", "own_server": True})
        self.assertTrue(result["ok"], result)
        self.assertTrue(daemon.settings["models"][result["name"]]["own_server"])
        refused = self.use(daemon, {"base_url": "http://192.168.1.50:11434/v1", "model": "other"})  # not marked as own
        self.assertIn("Local only", refused["error"])

    def test_unencrypted_internet_asks_first(self):
        daemon = FakeDaemon()
        body = {"base_url": "http://8.8.8.8:11434/v1", "model": "m", "own_server": True}
        asked = self.use(daemon, body)
        self.assertEqual((asked["ok"], asked.get("confirm")), (False, "unencrypted"))
        self.assertEqual(daemon.settings["models"], {})
        self.assertTrue(self.use(daemon, {**body, "allow_unencrypted": True})["ok"])


if __name__ == "__main__":
    unittest.main()
