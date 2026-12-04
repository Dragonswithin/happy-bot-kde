"""Local inventory and deletion, using a temporary store and an isolated model service."""
import hashlib
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import isolation
from happy_bot import installed_models as installed, local_chat


class InstalledModelsTests(unittest.TestCase):
    def test_deletes_one_copy_after_rechecking_its_identity(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "models/manifests/registry.ollama.ai/library/old/latest"
            manifest.parent.mkdir(parents=True)
            original = hashlib.sha256(b"distribution manifest").hexdigest()
            engine_digest = original
            raw = json.dumps({"config": {"size": 1}, "layers": [{"size": 99}, {
                "size": 1, "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
                "digest": "sha256:" + original}]}).encode()
            manifest.write_bytes(raw)
            deleted = []

            class Engine(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.end_headers()
                    result = {"models": [{"name": "old:latest", "digest": engine_digest, "size": 101}]}
                    self.wfile.write(json.dumps(result).encode())

                def do_DELETE(self):
                    deleted.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                    manifest.unlink()
                    self.send_response(200)
                    self.end_headers()

                def log_message(self, *args):
                    pass

            with ThreadingHTTPServer(("127.0.0.1", 0), Engine) as engine:
                threading.Thread(target=engine.serve_forever, daemon=True).start()
                self.addCleanup(engine.shutdown)
                url = f"http://127.0.0.1:{engine.server_port}"
                external = "http://127.0.0.1:4321"
                models = {"router": {"model":"old", "base_url":url + "/v1", "chat_router":True},
                          "alias": {"model":"old:latest", "base_url":url + "/v1"},
                          "other": {"model":"old", "base_url":external + "/v1"}}
                settings = dict(models=models, model_order=list(models), active_model="router")
                server = SimpleNamespace(unit_dir=root, state=SimpleNamespace(port=1), settings=settings,
                    local_chat_setup=local_chat.StarterJob(), download_storage=SimpleNamespace(lock=threading.Lock(), running=False),
                    engine_tuning=Mock(status=lambda: {"state":"idle"}), conversations=Mock(busy=lambda: False),
                    mutate_settings=lambda fn: fn(settings))
                with (patch.object(local_chat, "endpoint", return_value=url),
                      patch.object(local_chat, "root", return_value=root),
                      patch.object(local_chat, "answering", return_value=True),
                      patch.object(installed.model_discovery, "discover_local", return_value=[])):
                    row, = installed.inventory(server)
                    self.assertEqual((row["model"], row["size"], row["router"]), ("old:latest", 101, True))
                    with self.assertRaisesRegex(local_chat.SetupError, "changed"):
                        installed.delete(server, {**row, "digest":"different"})
                    engine_digest = "unrelated"
                    with self.assertRaisesRegex(local_chat.SetupError, "changed"):
                        installed.delete(server, row)
                    engine_digest = original
                    self.assertEqual(deleted, [])
                    self.assertTrue(installed.delete(server, row)["chat_ready"])
                    self.assertEqual(deleted, [("/api/delete", {"model":"old:latest"})])
                    self.assertEqual(installed.inventory(server), [])
                    self.assertEqual(list(models), ["other"])
                    self.assertEqual(settings["active_model"], "other")
                    self.assertEqual(settings["model_order"], ["other"])
