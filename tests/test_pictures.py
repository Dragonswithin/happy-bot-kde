"""Making pictures: the ``pictures`` settings, family-safe, Local only and spending limits (pictures.py), each
kind of image service (picture_services.py) against one fake server on loopback that answers like the OpenAI
images API, Gemini, OpenRouter, AUTOMATIC1111 and ComfyUI, the chat tool and its card
(tools/picture_tools.py), the daemon routes (picture_routes.py) and Happy Bot's own generator's installer
(picture_setup.py, with downloads, systemd and the server faked). Nothing is downloaded or installed."""

from __future__ import annotations

import base64
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import (network, picture_catalog, picture_routes, picture_services, picture_sessions,  # noqa: E402
                       picture_setup, picture_updates, pictures, settings as settings_store, spend)
from happy_bot.feature_runtime import SetupError  # noqa: E402
from happy_bot.tools import picture_tools  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40
EDITED = b"\x89PNG\r\n\x1a\n" + b"\1" * 40
B64 = base64.b64encode(PNG).decode()
KEY = "good-key"


class FakeImages(BaseHTTPRequestHandler):
    """Answers like each image service for what Happy Bot asks; ``server.calls`` records each request."""

    def log_message(self, *args):
        pass

    def _send(self, value, code=200, kind="application/json"):
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.calls.append(("GET", self.path, None, dict(self.headers)))
        path = self.path.split("?")[0]
        if path == "/v1/models":
            return self._send({"data": [{"id": "sd-cpp-local"}]}) if self._authorised() else self._send({}, 401)
        if path.startswith("/v1beta/models/"):
            return self._send({"name": path}) if self.headers.get("x-goog-api-key") == KEY else self._send({}, 403)
        if path == "/object_info/CheckpointLoaderSimple":
            return self._send({"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["sdxl.safetensors"]]}}}})
        if path.startswith("/history/"):
            return self._send({"job-1": {"outputs": {"7": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}}}})
        if path == "/view":
            return self._send(PNG, kind="image/png")
        self._send({"error": {"message": "not faked"}}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        kind = self.headers.get("Content-Type", "")
        body = json.loads(raw) if kind.startswith("application/json") else raw
        self.server.calls.append(("POST", self.path, body, dict(self.headers)))
        path = self.path.split("?")[0]
        if path == "/v1/images/generations":
            if not self._authorised():
                return self._send({"error": {"message": "bad key"}}, 401)
            usage = {"input_tokens": 50, "output_tokens": 1056,
                     "input_tokens_details": {"text_tokens": 50, "image_tokens": 0},
                     "output_tokens_details": {"image_tokens": 1056, "text_tokens": 0}}
            return self._send({"data": [{"b64_json": B64}], "usage": usage})
        if path == "/v1/images/edits":
            return self._send({"data": [{"b64_json": base64.b64encode(EDITED).decode()}]})
        if ":generateContent" in path:
            return self._send({"candidates": [{"content": {"parts": [{"text": "here"}, {"inlineData": {"mimeType": "image/png", "data": B64}}]}}],
                               "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 1120,
                                                 "candidatesTokensDetails": [{"modality": "IMAGE", "tokenCount": 1120}]}})
        if path == "/api/v1/images":
            return self._send({"data": [{"b64_json": B64}], "usage": {"cost": 0.014}})
        if path in ("/sdapi/v1/txt2img", "/sdapi/v1/img2img"):
            return self._send({"images": [B64]})
        if path == "/upload/image":
            return self._send({"name": "uploaded.png"})
        if path == "/prompt":
            return self._send({"prompt_id": "job-1"})
        self._send({"error": "not faked"}, 404)

    def _authorised(self):
        return self.headers.get("Authorization") in (f"Bearer {KEY}", None) if not self.server.require_key \
            else self.headers.get("Authorization") == f"Bearer {KEY}"


class FakeCase(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeImages)
        server.calls, server.require_key = [], True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.fake = server
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for patcher in (mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.folder / "data")}),
                        mock.patch.object(picture_services.network, "urlopen", _local_open),
                        mock.patch.object(pictures, "pictures_folder", return_value=self.folder / "Pictures" / "Happy Bot")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def settings(self, **drawing):
        base = settings_store.default_settings()
        base["pictures"] = pictures.validate_pictures({"enabled": True, "service": "openai", "url": self.url,
                                                       "api_key": KEY, "own_server": True, **drawing})
        return base


class SettingsAndRulesTest(FakeCase):
    def test_settings_are_checked_and_the_key_never_goes_back_to_clients(self):
        self.assertEqual(settings_store.default_settings()["pictures"]["family_safe"], True)
        with self.assertRaisesRegex(pictures.PictureError, "service"):
            pictures.validate_pictures({"service": "dalle"})
        with self.assertRaisesRegex(pictures.PictureError, "address"):
            pictures.validate_pictures({"enabled": True, "url": ""})
        settings = self.settings()
        self.assertIsNone(settings_store.redacted(settings)["pictures"]["api_key"])
        self.assertIn(network.origin(self.url), network.own_server_origins(settings))
        self.assertNotIn(network.origin(self.url), network.own_server_origins(self.settings(own_server=False)))

    def test_family_safe_local_only_and_the_spending_limit(self):
        settings = self.settings()
        with self.assertRaisesRegex(pictures.PictureError, "Family-safe"):
            pictures.generate(settings, "a naked man on a beach")
        self.assertEqual(pictures.refusal("a chicken breast on a plate"), "")
        settings["pictures"]["family_safe"] = False
        self.assertEqual(len(pictures.generate(settings, "a naked man on a beach")), 1)  # an adult turned it off
        online = self.settings(own_server=False, monthly_cap=0.05, price=0.04)
        online["agent"]["local_only"] = True
        with self.assertRaisesRegex(pictures.PictureError, "Local only"):
            pictures.generate(online, "a cat")
        online["agent"]["local_only"] = False
        if True:  # the fake "online" service is on loopback; see FakeCase.setUp
            first = pictures.generate(online, "a cat")[0]
            self.assertEqual(first["cost"], 0.04)  # this "other" service reports no cost: the user's price
            pictures.generate(online, "a dog")
            with self.assertRaisesRegex(pictures.PictureError, "spending limit"):
                pictures.generate(online, "a bird")
        self.assertAlmostEqual(spend.month_cost(pictures.ledger_name(online["pictures"])), 0.08)

    def test_kept_pictures_are_found_saved_and_pruned(self):
        made = pictures.generate(self.settings(), "A red fox, reading a book!")[0]
        self.assertEqual(Path(made["file"]).read_bytes(), PNG)
        self.assertEqual(oct(Path(made["file"]).stat().st_mode & 0o777), "0o600")
        self.assertEqual(pictures.picture(made["id"])["prompt"], "A red fox, reading a book!")
        saved = pictures.save(made["id"])
        self.assertTrue(saved.endswith(f"a-red-fox-reading-a-book-{made['id'][:6]}.png"))
        with self.assertRaisesRegex(pictures.PictureError, "not a picture"):
            pictures.picture("../../etc/passwd")
        self.assertEqual(pictures.prune(30), 0)
        self.assertEqual(pictures.prune(1, now=time.time() + 2 * 86400), 1)
        with self.assertRaisesRegex(pictures.PictureError, "no longer kept"):
            pictures.picture(made["id"])
        self.assertTrue(Path(saved).is_file())  # the user's copy stays


def _local_open(request, *, timeout, public=False):
    """The fake services are on loopback, so an "online" one is reached without the public-address check."""
    from urllib.request import urlopen
    return urlopen(request, timeout=timeout)


class ServicesTest(FakeCase):
    def test_openai_images_api_generates_and_edits_with_pictures_made_or_attached(self):
        settings = self.settings()
        made = pictures.generate(settings, "a lighthouse", "wide")[0]
        generation = [c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1]
        self.assertEqual((generation[2]["size"], generation[2]["prompt"]), ("1536x1024", "a lighthouse" + pictures.NO_TEXT))
        self.assertNotIn("quality", generation[2])  # only OpenAI itself is asked for "medium"
        attached = self.folder / "cat.png"
        attached.write_bytes(PNG)
        edited = pictures.generate(settings, "make it night", "square", [made["id"], str(attached)])[0]
        self.assertEqual(Path(edited["file"]).read_bytes(), EDITED)
        upload = [c for c in self.fake.calls if c[1] == "/v1/images/edits"][-1][2]
        self.assertEqual(upload.count(b'name="image[]"'), 2)
        with self.assertRaisesRegex(pictures.PictureError, "not a PNG"):
            (self.folder / "notes.txt").write_text("hi")
            pictures.generate(settings, "edit", "square", [str(self.folder / "notes.txt")])

    def test_exact_costs_from_openai_google_and_openrouter(self):
        usage = {"input_tokens": 50, "output_tokens": 1056, "input_tokens_details": {"text_tokens": 50, "image_tokens": 0},
                 "output_tokens_details": {"image_tokens": 1056, "text_tokens": 0}}
        self.assertAlmostEqual(picture_services._openai_cost("gpt-image-2", usage), (50 * 5 + 1056 * 30) / 1e6)
        self.assertIsNone(picture_services._openai_cost("unknown-model", usage))
        self.assertTrue(picture_services.is_openai("https://api.openai.com/v1"))
        self.assertFalse(picture_services.is_openai(self.url))
        with mock.patch.object(picture_services, "is_openai", return_value=True):
            (_data, cost), = picture_services.make(self.settings(own_server=False)["pictures"], "a cat", (1024, 1024), [])
        asked = [c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]
        self.assertEqual((asked["quality"], asked["model"]), ("medium", "gpt-image-2"))
        self.assertAlmostEqual(cost, (50 * 5 + 1056 * 30) / 1e6)
        google = pictures.validate_pictures({"enabled": True, "service": "google", "url": self.url, "api_key": KEY,
                                             "own_server": False})
        (data, cost), = picture_services.make(google, "a cat", (1024, 1024), [])
        self.assertEqual(data, PNG)
        self.assertAlmostEqual(cost, (10 * 1.5 + 1120 * 30) / 1e6)
        call = [c for c in self.fake.calls if ":generateContent" in c[1]][-1]
        self.assertIn("gemini-nano-banana-2.1", call[1])
        self.assertEqual(call[2]["generationConfig"]["responseModalities"], ["IMAGE"])
        router = pictures.validate_pictures({"enabled": True, "service": "openrouter", "url": self.url + "/api",
                                             "api_key": KEY, "own_server": False})
        (_data, cost), = picture_services.make(router, "a cat", (1024, 1536), [EDITED])
        self.assertEqual(cost, 0.014)
        body = [c for c in self.fake.calls if c[1] == "/api/v1/images"][-1][2]
        self.assertEqual((body["aspect_ratio"], body["input_references"][0]["type"]), ("2:3", "image_url"))

    def test_automatic1111_and_comfyui(self):
        a1111 = pictures.validate_pictures({"enabled": True, "service": "automatic1111", "url": self.url})
        self.assertEqual(picture_services.make(a1111, "a cat", (512, 512), [PNG])[0][0], PNG)
        self.assertIn("init_images", [c for c in self.fake.calls if c[1] == "/sdapi/v1/img2img"][-1][2])
        comfy = pictures.validate_pictures({"enabled": True, "service": "comfyui", "url": self.url})
        self.assertEqual(picture_services.make(comfy, "a cat", (1024, 1024), [PNG])[0][0], PNG)
        graph = [c for c in self.fake.calls if c[1] == "/prompt"][-1][2]["prompt"]
        self.assertEqual(graph["1"]["inputs"]["ckpt_name"], "sdxl.safetensors")
        self.assertEqual((graph["8"]["inputs"]["image"], graph["5"]["inputs"]["denoise"]), ("uploaded.png", 0.6))

    def test_a_local_model_that_cannot_edit_says_so(self):
        local = pictures.validate_pictures({"enabled": True, "service": "local", "url": self.url, "api_key": KEY,
                                            "model": "z-image-turbo"})
        with self.assertRaisesRegex(pictures.PictureError, "cannot change pictures"):
            picture_services.make(local, "make it night", (1024, 1024), [PNG])
        with self.assertRaisesRegex(pictures.PictureError, "did not accept the key"):
            picture_services.check({**local, "api_key": "wrong"})


class PictureSettingsTest(FakeCase):
    def test_stray_text_is_kept_out_unless_the_description_asks_for_words(self):
        self.assertEqual(pictures.validate_pictures({})["quality"], "standard")
        self.assertEqual({k: pictures.DEFAULTS[k] for k in pictures.RECOMMENDED}, pictures.RECOMMENDED)
        settings = self.settings()
        pictures.generate(settings, "a robot waving")
        sent = [c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["prompt"]
        self.assertEqual(sent, "a robot waving" + pictures.NO_TEXT)
        # Whether words were asked for is a language model's reading (``lettering``), never a match on the prompt.
        made = pictures.generate(settings, 'a shop sign that says "Open"', lettering=True)[0]
        self.assertEqual([c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["prompt"],
                         'a shop sign that says "Open"')
        self.assertEqual(made["prompt"], 'a shop sign that says "Open"')  # kept as the user wrote it
        pictures.generate(settings, 'a shop sign that says "Open"')
        self.assertEqual([c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["prompt"],
                         'a shop sign that says "Open"' + pictures.NO_TEXT)
        self.assertEqual(pictures.NO_TEXT, ", with no text, letters, watermark or signature anywhere")  # the checked wording
        settings["pictures"]["avoid_text"] = False
        pictures.generate(settings, "a robot waving")
        self.assertEqual([c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["prompt"], "a robot waving")
        with self.assertRaisesRegex(pictures.PictureError, "quality"):
            pictures.validate_pictures({"quality": "ultra"})

    def test_a_model_that_paints_prompt_words_is_not_told_about_text(self):
        local = {"service": "local", "avoid_text": True}
        self.assertEqual(pictures.worded({**local, "model": "ernie-image-turbo"}, "a cliff road"), "a cliff road")
        self.assertEqual(pictures.worded({**local, "model": "flux2-klein-4b"}, "a cliff road"), "a cliff road" + pictures.NO_TEXT)

    def test_higher_quality_reaches_each_service_its_own_way(self):
        local = pictures.validate_pictures({"enabled": True, "service": "local", "url": self.url, "api_key": KEY,
                                            "model": "flux2-klein-4b", "quality": "higher"})
        picture_services.make(local, "a cat", (1024, 1024), [])
        sent = [c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["prompt"]
        self.assertTrue(sent.endswith('<sd_cpp_extra_args>{"sample_params": {"sample_steps": 8}}</sd_cpp_extra_args>'))
        tiny = {**local, "model": "sdxs-512"}
        picture_services.make(tiny, "a cat", (1024, 1024), [])
        self.assertNotIn("sd_cpp_extra_args", [c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["prompt"])
        google = pictures.validate_pictures({"enabled": True, "service": "google", "url": self.url, "api_key": KEY,
                                             "own_server": False, "quality": "higher"})
        picture_services.make(google, "a cat", (1024, 1024), [])
        call = [c for c in self.fake.calls if ":generateContent" in c[1]][-1][2]
        self.assertEqual(call["generationConfig"]["imageConfig"]["imageSize"], "2K")
        with mock.patch.object(picture_services, "is_openai", return_value=True):
            picture_services.make({**self.settings(own_server=False)["pictures"], "quality": "higher"}, "a cat", (1024, 1024), [])
        self.assertEqual([c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["quality"], "high")

    def test_the_chat_is_told_how_to_write_the_description(self):
        settings = self.settings()
        self.assertIn("detailed prompt", picture_tools.picture_tools(lambda: settings)[0].description)
        settings["pictures"]["detailed_prompts"] = False
        self.assertIn("user's own description", picture_tools.picture_tools(lambda: settings)[0].description)


class ToolTest(FakeCase):
    def test_the_chat_tool_makes_a_picture_and_the_card_shows_it(self):
        settings = self.settings()
        tool = picture_tools.picture_tools(lambda: settings)[0]
        self.assertIn("Family-safe", tool.description)
        text = tool.handler({"prompt": "a robot", "size": "tall"})
        listed = json.loads(text)["pictures"]
        self.assertNotIn(B64, text)  # the AI never gets the picture
        card = picture_tools.picture_card(text)
        self.assertEqual((card["kind"], card["pictures"][0]["id"]), ("pictures", listed[0]["id"]))
        self.assertTrue(Path(card["pictures"][0]["file"]).is_file())
        # The chat AI says when the user asked for words; only then is the "no text" sentence left off.
        sent = lambda: [c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["prompt"]  # noqa: E731
        self.assertEqual(sent(), "a robot" + pictures.NO_TEXT)
        tool.handler({"prompt": 'a mug with "Good morning" on it', "lettering": True})
        self.assertEqual(sent(), 'a mug with "Good morning" on it')
        tool.handler({"prompt": 'a mug with "Good morning" on it', "lettering": "yes"})  # only a real true counts
        self.assertEqual(sent(), 'a mug with "Good morning" on it' + pictures.NO_TEXT)
        self.assertEqual(tool.parameters["properties"]["lettering"]["type"], "boolean")
        off = settings_store.default_settings()
        self.assertEqual(picture_tools.picture_tools(lambda: off), [])
        online = self.settings(own_server=False)
        online["agent"]["local_only"] = True
        self.assertEqual(picture_tools.picture_tools(lambda: online), [])


class FakeJob:
    def status(self):
        return {"state": "idle", "message": ""}


class RoutesTest(FakeCase):
    def setUp(self):
        super().setUp()
        self.server = SimpleNamespace(settings=settings_store.default_settings(), unit_dir=self.folder / "units",
                                      picture_setup=FakeJob(), picture_make=picture_routes.MakeJob())

        def mutate(change):
            changed = copy.deepcopy(self.server.settings)
            change(changed)
            self.server.settings = settings_store.validate_settings(changed)

        self.server.mutate_settings = mutate
        for patcher in (mock.patch.object(picture_setup, "readiness", return_value={"ok": True, "models": []}),
                        mock.patch.object(picture_catalog, "_fetch", side_effect=OSError("tests stay offline"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_turning_on_adds_the_start_screen_button_and_off_removes_it(self):
        code, reply = picture_routes.save(self.server, {}, {"service": "openai", "url": self.url, "api_key": "wrong",
                                                            "own_server": True})
        self.assertEqual(code, 400)  # checked before saving
        code, reply = picture_routes.save(self.server, {}, {"service": "openai", "url": self.url, "api_key": KEY,
                                                            "own_server": True})
        self.assertEqual((code, reply["enabled"], reply["has_key"]), (200, True, True))
        self.assertNotIn("api_key", reply)
        self.assertIn("pictures", self.server.settings["ui"]["start_screen"])
        code, reply = picture_routes.save(self.server, {}, {"family_safe": False})
        self.assertEqual((reply["family_safe"], reply["enabled"]), (False, True))
        code, reply = picture_routes.save(self.server, {}, {"quality": "higher", "avoid_text": False, "monthly_cap": 3})
        self.assertEqual((reply["quality"], reply["avoid_text"], reply["monthly_cap"]), ("higher", False, 3.0))
        code, reply = picture_routes.save(self.server, {}, reply["recommended"])
        self.assertEqual((reply["quality"], reply["avoid_text"], reply["detailed_prompts"]), ("standard", True, True))
        self.assertEqual(picture_routes.save(self.server, {}, {"quality": "ultra"})[0], 400)
        picture_routes.save(self.server, {}, {"enabled": False})
        self.assertNotIn("pictures", self.server.settings["ui"]["start_screen"])

    def test_the_start_screen_makes_a_picture_in_the_background_and_it_can_be_saved(self):
        picture_routes.save(self.server, {}, {"service": "openai", "url": self.url, "api_key": KEY, "own_server": True})
        code, reply = picture_routes.make(self.server, {}, {"prompt": "a kite", "size": "wide"})
        self.assertEqual((code, reply["state"]), (200, "working"))
        for _ in range(100):
            done = picture_routes.make_status(self.server, {}, {})[1]
            if done["state"] != "working":
                break
            time.sleep(0.05)
        self.assertEqual(done["state"], "done")
        code, saved = picture_routes.save_picture(self.server, {}, {"id": done["pictures"][0]["id"]})
        self.assertTrue(Path(saved["path"]).is_file())
        code, reply = picture_routes.save_picture(self.server, {}, {"id": "nope"})
        self.assertEqual(code, 400)


SHA = "a" * 64


def sample_model(model_id, sizes, recommended, free=True, edits=True, memory=10, offload=False):
    return {"id": model_id, "title": model_id.title(), "maker": "Maker", "about": "Makes pictures.", "edits": edits,
            "offload": offload, "vae_tiling": offload, "steps": 4, "cfg": 1.0, "picture": 1024, "memory_gib": memory,
            "licence": {"name": "Apache 2.0" if free else "Research only", "free": free,
                        "terms": "Any use." if free else "Personal and research use only.", "url": "https://example.org/licence"},
            "sizes": sizes, "recommended": recommended,
            "files": [{"role": "diffusion-model", "repo": f"maker/{model_id}", "path": f"{model_id}.gguf", "bytes": 1000, "sha256": SHA},
                      {"role": "vae", "repo": "maker/vae", "path": "split_files/vae/ae.safetensors", "bytes": 10, "sha256": SHA}]}


SAMPLE_LIST = {"schema": 1, "revision": 3, "reviewed_on": "2026-11-29",
               "server": {"release": "master-2000-abc", "builds": {
                   "vulkan": {"file": "sd-master-abc-bin-Linux-Ubuntu-26.04-x86_64-vulkan.zip", "bytes": 100, "sha256": SHA},
                   "cpu": {"file": "sd-master-abc-bin-Linux-Ubuntu-26.04-x86_64.zip", "bytes": 90, "sha256": SHA}}},
               "models": [sample_model("tiny", ["cpu", "small"], ["cpu", "small"], memory=4, offload=True),
                          sample_model("middle", ["middle", "large"], ["middle"], memory=10),
                          sample_model("big", ["large"], ["large"], memory=24, edits=False),
                          sample_model("research", ["large"], [], free=False, memory=30)]}


class CatalogTest(unittest.TestCase):
    def test_the_list_is_checked_strictly(self):
        document = picture_catalog.checked(SAMPLE_LIST)
        self.assertEqual(document["server"]["release"], "master-2000-abc")
        for broken in ({**SAMPLE_LIST, "schema": 2},
                       {**SAMPLE_LIST, "models": SAMPLE_LIST["models"][:1]},  # no suggestion for middle or large
                       {**SAMPLE_LIST, "models": [*SAMPLE_LIST["models"][:3],
                                                  sample_model("research", ["large"], ["large"], free=False)]},
                       {**SAMPLE_LIST, "models": [{**SAMPLE_LIST["models"][0], "files": [{**SAMPLE_LIST["models"][0]["files"][0],
                                                                                         "path": "../../etc/passwd"}]},
                                                  *SAMPLE_LIST["models"][1:]]}):
            with self.assertRaises(ValueError):
                picture_catalog.checked(broken)

    def test_sizes_and_what_each_computer_is_offered(self):
        self.assertEqual([picture_catalog.size_of(gib * 1024**3, True) for gib in (2, 4, 8, 20)],
                         ["cpu", "small", "middle", "large"])
        self.assertEqual(picture_catalog.size_of(64 * 1024**3, False), "cpu")  # no Vulkan: the processor draws
        document = picture_catalog.checked(SAMPLE_LIST)
        self.assertEqual([m["id"] for m in picture_catalog.offered(document, "large")], ["big", "middle", "tiny", "research"])
        self.assertEqual([m["id"] for m in picture_catalog.offered(document, "middle")], ["middle", "tiny"])
        self.assertEqual([m["id"] for m in picture_catalog.offered(document, "cpu")], ["tiny"])

    def test_the_bundled_list_is_valid(self):
        document = picture_catalog.checked(json.loads(picture_catalog.BUNDLED.read_bytes()))
        self.assertTrue(all(m["licence"]["free"] for m in document["models"] if m["recommended"]))

    def test_a_published_list_is_used_only_when_not_older(self):
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(picture_catalog, "_fetch", return_value={**SAMPLE_LIST, "revision": 999}):
            fresh = picture_catalog.catalog(Path(root), refresh=True)
            self.assertEqual((fresh["revision"], fresh["source"]), (999, "project"))
            self.assertEqual(picture_catalog.catalog(Path(root))["revision"], 999)  # kept for the day
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(picture_catalog, "_fetch", side_effect=OSError("offline")):
            self.assertEqual(picture_catalog.catalog(Path(root), refresh=True)["source"], "bundled")
            # A failed refresh keeps only its time: an updated bundled list of the same revision is used.
            stale = (Path(root) / "picture-catalog.json")
            self.assertNotIn("models", json.loads(stale.read_text()))
            stale.write_text(json.dumps({**SAMPLE_LIST, "revision": picture_catalog.checked(
                json.loads(picture_catalog.BUNDLED.read_bytes()))["revision"], "source": "bundled", "checked_at": 1}))
            self.assertNotEqual(picture_catalog.catalog(Path(root))["models"], picture_catalog.checked(SAMPLE_LIST)["models"])


class LocalSetupTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.location = Path(folder.name) / "pictures"
        self.units = Path(folder.name) / "units"
        self.document = picture_catalog.checked(SAMPLE_LIST)
        self.middle = picture_catalog.model(self.document, "middle")

    def test_the_unit_runs_the_model_on_loopback_with_its_key_file(self):
        unit = picture_setup._unit_text(4321, self.location / "sd" / "sd-server", self.location, self.middle, True)
        for part in ('"--listen-ip" "127.0.0.1"', '"--listen-port" "4321"', '"--api-key-file"', '"--steps" "4"',
                     '"--cfg-scale" "1.0"', '"--offload-to-cpu"', '"--weight-residency-ttl" "300"',
                     f'"--diffusion-model" "{self.location}/models/maker__middle/middle.gguf"',
                     "X-HappyBot-Model=middle", "PartOf=app-io.github.dragonswithin.happybot.service"):
            self.assertIn(part, unit)
        self.units.mkdir()
        (self.units / picture_setup.UNIT).write_text(unit)
        self.assertEqual(picture_setup._port(self.units), 4321)  # the saved port is kept
        self.assertIn(f"WorkingDirectory={self.location}/sd\n", unit)  # systemd takes this one unquoted
        if shutil.which("systemd-analyze"):  # systemd's own check of the unit (the server need not exist)
            checked = subprocess.run(["systemd-analyze", "--user", "verify", str(self.units / picture_setup.UNIT)],
                                     capture_output=True, text=True, timeout=30)
            self.assertNotIn("bad unit file", checked.stderr + checked.stdout)
            self.assertNotIn("not absolute", checked.stderr + checked.stdout)
        key = picture_setup.api_key(self.location)
        self.assertEqual(oct((self.location / "api-key").stat().st_mode & 0o777), "0o600")
        self.assertEqual(picture_setup.api_key(self.location), key)  # made once

    def test_files_kept_by_name_alone_are_moved_not_downloaded_again(self):
        (self.location / "models").mkdir(parents=True)
        (self.location / "models" / "middle.gguf").write_bytes(b"x" * 1000)
        self.assertEqual(picture_setup.model_bytes(self.middle, self.location), 10)  # only the VAE is missing
        self.assertTrue((self.location / "models/maker__middle/middle.gguf").is_file())

    def test_readiness_offers_what_fits_and_suggests_a_better_model(self):
        self.units.mkdir()
        (self.units / picture_setup.UNIT).write_text("X-HappyBot=yes\nX-HappyBot-Model=middle\n")
        with mock.patch.object(picture_setup, "folder", return_value=self.location), \
                mock.patch.object(picture_setup, "_vulkan", return_value=True), \
                mock.patch.object(picture_setup, "_gpu_memory", return_value=26 * picture_setup.GIB), \
                mock.patch.object(picture_setup, "_ram", return_value=64 * picture_setup.GIB), \
                mock.patch.object(picture_setup.platform, "machine", return_value="x86_64"):
            ready = picture_setup.readiness({}, self.units, self.document)
            self.assertEqual((ready["ok"], ready["size"], ready["model"], ready["suggestion"]), (True, "large", "middle", "big"))
            research = next(m for m in ready["models"] if m["id"] == "research")
            self.assertEqual((research["recommended"], research["licence"]["free"], research["fits"]), (False, False, False))
            with mock.patch.object(picture_setup, "_vulkan", return_value=False), \
                    mock.patch.object(picture_setup, "_ram", return_value=8 * picture_setup.GIB):
                self.assertIn("online service", picture_setup.readiness({}, self.units, self.document)["problem"])
            with mock.patch.object(picture_setup, "_vulkan", return_value=False):
                cpu = picture_setup.readiness({}, self.units, self.document)
                self.assertEqual(([m["id"] for m in cpu["models"]], "several minutes" in cpu["warning"]), (["tiny"], True))

    def test_an_unsafe_download_is_refused(self):
        archive = self.location / "bad.zip"
        self.location.mkdir(parents=True)
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("../escape", "x")
        with self.assertRaisesRegex(SetupError, "unsafe"):
            picture_setup._unzip(archive, self.location / "stage")

    def test_setup_downloads_starts_tests_records_and_saves_the_settings(self):
        server = SimpleNamespace(settings=settings_store.default_settings(), unit_dir=self.units, manage_units=True)

        def mutate(change):
            changed = copy.deepcopy(server.settings)
            change(changed)
            server.settings = settings_store.validate_settings(changed)

        server.mutate_settings = mutate
        ready = {"ok": True, "models": [{"id": "middle"}]}
        with mock.patch.object(picture_catalog, "catalog", return_value=self.document), \
                mock.patch.object(picture_setup, "readiness", return_value=ready), \
                mock.patch.object(picture_setup, "folder", return_value=self.location), \
                mock.patch.object(picture_setup, "build_kind", return_value="vulkan"), \
                mock.patch.object(picture_setup, "prepare_server"), \
                mock.patch.object(picture_setup, "download_model"), \
                mock.patch.object(picture_setup, "start", return_value="http://127.0.0.1:4321"), \
                mock.patch.object(picture_setup, "test_picture", return_value=PNG), \
                mock.patch.object(picture_setup, "_systemctl"), \
                mock.patch.object(picture_setup.user_timers, "systemctl", return_value=(False, "")), \
                mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.location.parent / "data")}):
            job = picture_setup.SetupJob()
            job.start(server, "middle")
            job.worker.join(10)
            with self.assertRaisesRegex(SetupError, "Choose one"):
                job.start(server, "big")  # not offered for this computer
        self.assertEqual(job.status()["state"], "done", job.status())
        saved = server.settings["pictures"]
        self.assertEqual((saved["enabled"], saved["service"], saved["url"], saved["model"]),
                         (True, "local", "http://127.0.0.1:4321", "middle"))
        self.assertEqual(saved["api_key"], picture_setup.api_key(self.location))
        self.assertIn("pictures", server.settings["ui"]["start_screen"])
        record = picture_setup.installed(self.location)
        self.assertEqual((record["release"], record["build"], record["model"]["id"]), ("master-2000-abc", "vulkan", "middle"))

        # Switching models from Make a picture: no test picture, the same settings.
        drawn = mock.Mock(return_value=PNG)
        with mock.patch.object(picture_catalog, "catalog", return_value=self.document), \
                mock.patch.object(picture_setup, "readiness", return_value=ready), \
                mock.patch.object(picture_setup, "folder", return_value=self.location), \
                mock.patch.object(picture_setup, "build_kind", return_value="vulkan"), \
                mock.patch.object(picture_setup, "prepare_server"), \
                mock.patch.object(picture_setup, "download_model"), \
                mock.patch.object(picture_setup, "start", return_value="http://127.0.0.1:4321"), \
                mock.patch.object(picture_setup, "test_picture", drawn), \
                mock.patch.object(picture_setup, "_systemctl"), \
                mock.patch.object(picture_setup.user_timers, "systemctl", return_value=(True, "")), \
                mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.location.parent / "data")}):
            job.start(server, "middle", test=False)
            job.worker.join(10)
        drawn.assert_not_called()
        self.assertEqual((job.status()["state"], job.status()["picture"]), ("done", None))
        self.assertEqual(server.settings["pictures"]["model"], "middle")


class UpdateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.location = Path(folder.name) / "pictures"
        self.units = Path(folder.name) / "units"
        self.units.mkdir()
        self.document = picture_catalog.checked(SAMPLE_LIST)
        self.middle = picture_catalog.model(self.document, "middle")
        self.server = SimpleNamespace(settings=settings_store.default_settings(), unit_dir=self.units, manage_units=True,
                                      picture_setup=SimpleNamespace(status=lambda: {"state": "idle"}),
                                      picture_make=SimpleNamespace(status=lambda: {"state": "idle"}))
        old = picture_setup.server_binary(self.location, "master-1000-old", "vulkan")
        old.parent.mkdir(parents=True)
        old.write_text("old")
        picture_setup._record(self.location, "master-1000-old", "vulkan", self.middle)
        (self.units / picture_setup.UNIT).write_text("X-HappyBot=yes\nX-HappyBot-Model=middle\n")
        self.calls = []
        for patcher in (mock.patch.object(picture_setup, "folder", return_value=self.location),
                        mock.patch.object(picture_catalog, "catalog", return_value=self.document),
                        mock.patch.object(picture_setup, "write_unit",
                                          side_effect=lambda unit_dir, location, release, kind, entry: self.calls.append(release)),
                        mock.patch.object(picture_setup, "_systemctl"),
                        mock.patch.object(picture_setup, "wait_ready", return_value="http://127.0.0.1:1")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def new_build(self, *args):
        binary = picture_setup.server_binary(self.location, "master-2000-abc", "vulkan")
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text("new")
        return binary

    def test_a_newer_pinned_build_is_tested_then_kept_and_the_old_one_deleted(self):
        with mock.patch.object(picture_setup, "prepare_server", side_effect=self.new_build), \
                mock.patch.object(picture_setup, "test_picture", return_value=PNG):
            outcome = picture_updates.update_once(self.server)
        self.assertIn("updated from master-1000-old to master-2000-abc", outcome)
        self.assertEqual(picture_setup.installed(self.location)["release"], "master-2000-abc")
        self.assertFalse(picture_setup.server_binary(self.location, "master-1000-old", "vulkan").exists())
        self.assertEqual(picture_updates.update_once(self.server), "")  # once a week

    def test_a_failing_build_puts_the_old_one_back(self):
        with mock.patch.object(picture_setup, "prepare_server", side_effect=self.new_build), \
                mock.patch.object(picture_setup, "test_picture", side_effect=SetupError("no picture")):
            outcome = picture_updates.update_once(self.server)
        self.assertIn("stays on master-1000-old", outcome)
        self.assertEqual(self.calls, ["master-2000-abc", "master-1000-old"])
        self.assertEqual(picture_setup.installed(self.location)["release"], "master-1000-old")
        self.assertTrue(picture_setup.server_binary(self.location, "master-1000-old", "vulkan").exists())

    def test_nothing_happens_under_local_only_or_while_busy(self):
        self.server.settings["agent"]["local_only"] = True
        self.assertEqual(picture_updates.update_once(self.server, force=True), "")
        self.server.settings["agent"]["local_only"] = False
        self.server.picture_make = SimpleNamespace(status=lambda: {"state": "working"})
        self.assertEqual(picture_updates.update_once(self.server, force=True), "")

    def test_an_install_from_before_the_record_is_brought_up_to_date(self):
        (self.location / "installed.json").unlink()
        picture_setup.server_binary(self.location, "master-1000-old", "vulkan").parent.rename(self.location / "sd-master-1000-old")
        self.assertTrue(picture_updates.migrate(self.units, self.location, self.document))
        record = picture_setup.installed(self.location)
        self.assertEqual((record["release"], record["model"]["id"]), ("master-1000-old", "middle"))
        self.assertTrue(picture_setup.server_binary(self.location, "master-1000-old", "vulkan").is_file())


class DescriptionTest(FakeCase):
    def test_a_private_ai_writes_the_description_and_without_one_the_original_request_is_preserved(self):
        settings = self.settings()
        settings["models"] = {"local": {"provider": "openai_compatible", "base_url": "http://127.0.0.1:11434/v1",
                                        "model": "q", "context_window": 32768}}
        asked = []

        class Writer:
            def __init__(self, model, no_thinking=False):
                asked.append((model["max_reply_tokens"], no_thinking))

            def stream(self, messages, tools, cancel):
                from happy_bot.conversation import TextDelta
                asked.append(messages[-1].text)
                yield TextDelta("<think>hm</think> The rugged Big Sur coastline in California: steep cliffs over the Pacific.")

        with mock.patch("happy_bot.providers.create_provider", Writer):
            described = pictures.describe(settings, "make me a picture of Big Sur")
        self.assertEqual(described, "The rugged Big Sur coastline in California: steep cliffs over the Pacific.")
        self.assertEqual(asked[:2], [(300, True), "make me a picture of Big Sur"])
        settings["pictures"]["detailed_prompts"] = False
        self.assertEqual(pictures.describe(settings, "make me a picture of Big Sur"), "make me a picture of Big Sur")
        settings["pictures"]["detailed_prompts"] = True
        settings["models"]["local"]["base_url"] = "https://api.example.com/v1"  # online: never asked
        self.assertEqual(pictures.describe(settings, "make me a picture of Big Sur"), "make me a picture of Big Sur")

    def test_a_private_ai_says_whether_words_were_asked_for(self):
        settings = self.settings()
        settings["models"] = {"local": {"provider": "openai_compatible", "base_url": "http://127.0.0.1:11434/v1",
                                        "model": "q", "context_window": 32768}}
        replies, asked = [], []

        class Reader:
            def __init__(self, model, no_thinking=False):
                asked.append(model["max_reply_tokens"])

            def stream(self, messages, tools, cancel):
                from happy_bot.conversation import TextDelta
                self.instructions = messages[0].text
                yield TextDelta(replies.pop(0))

        with mock.patch("happy_bot.providers.create_provider", Reader):
            for reply, expected in (("YES", True), ("yes.", True), ("**Yes**", True), ("<think>hm</think>NO", False),
                                    ("No", False), ("", False), ("Maybe", False)):
                with self.subTest(reply=reply):
                    replies.append(reply)
                    self.assertEqual(pictures.wants_lettering(settings, 'a shop sign that says "Open"'), expected)
            self.assertEqual(set(asked), {8})  # one word is all that is wanted
            settings["pictures"]["avoid_text"] = False  # nothing depends on the answer, so nobody is asked
            self.assertFalse(pictures.wants_lettering(settings, 'a shop sign that says "Open"'))
            self.assertEqual(replies, [])
        settings["pictures"]["avoid_text"] = True
        settings["models"]["local"]["base_url"] = "https://api.example.com/v1"  # online: never asked
        self.assertFalse(pictures.wants_lettering(settings, 'a shop sign that says "Open"'))


class SessionTest(FakeCase):
    def test_sessions_are_listed_pinned_expired_and_deleted_with_their_pictures(self):
        first = pictures.generate(self.settings(), "a fox")[0]
        session = picture_sessions.add("", "make me a picture of a fox", [first])
        second = pictures.generate(self.settings(), "a fox at night")[0]
        same = picture_sessions.add(session["id"], "make it night", [second])
        self.assertEqual(same["id"], session["id"])
        listed = picture_sessions.summaries()
        self.assertEqual([(s["kind"], s["title"], s["requests"]) for s in listed], [("pictures", "make me a picture of a fox", 2)])
        self.assertEqual({p["id"] for p in picture_sessions.shown(session["id"])["pictures"]}, {first["id"], second["id"]})
        self.assertEqual(picture_sessions.kept_pictures(), {first["id"], second["id"]})
        self.assertEqual(pictures.prune(1, now=time.time() + 5 * 86400), 0)  # a session still shows them
        picture_sessions.remove_picture(session["id"], second["id"])
        with self.assertRaises(pictures.PictureError):
            pictures.picture(second["id"])
        self.assertTrue(picture_sessions.set_pinned(session["id"], True))
        self.assertEqual(picture_sessions.prune(1, now=time.time() + 5 * 86400), 0)  # pinned: kept
        picture_sessions.set_pinned(session["id"], False)
        self.assertEqual(picture_sessions.prune(1, now=time.time() + 5 * 86400), 1)
        with self.assertRaises(pictures.PictureError):
            pictures.picture(first["id"])
        self.assertFalse(picture_sessions.delete("nope"))
        self.assertIsNone(picture_sessions.load("../../x"))

    def test_sessions_show_under_conversations_and_go_from_there(self):
        from happy_bot import conversation_routes
        made = pictures.generate(self.settings(), "a kite")[0]
        session = picture_sessions.add("", "a kite", [made])
        chats = SimpleNamespace(list=lambda: [{"id": "chat1", "title": "hi", "updated": 1.0}],
                                delete=lambda chosen: False, set_pinned=lambda chosen, pinned: False)
        server = SimpleNamespace(conversations=chats)
        listed = conversation_routes.list_conversations(server, {}, {})[1]["conversations"]
        self.assertEqual([item["id"] for item in listed], [session["id"], "chat1"])  # newest first
        self.assertEqual(conversation_routes.pin_conversation(server, {}, {"id": session["id"], "pinned": True})[0], 200)
        self.assertEqual(conversation_routes.delete_conversations(server, {}, {"id": session["id"]})[0], 200)
        self.assertEqual(picture_sessions.summaries(), [])

    def test_the_job_writes_the_description_then_draws_and_keeps_the_session(self):
        server = SimpleNamespace(settings=self.settings())
        job = picture_routes.MakeJob()
        with mock.patch.object(pictures, "describe", return_value="A fox in deep snow, soft winter light") as describe:
            job.start(server, "draw a fox in snow", "square", [])
            for _ in range(100):
                if job.status()["state"] != "working":
                    break
                time.sleep(0.05)
        done = job.status()
        self.assertEqual((done["state"], done["description"]), ("done", "A fox in deep snow, soft winter light"))
        describe.assert_called_once()
        self.assertEqual(picture_sessions.load(done["session"])["pictures"][0]["asked"], "draw a fox in snow")
        sent = [c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["prompt"]
        self.assertEqual(sent, "A fox in deep snow, soft winter light" + pictures.NO_TEXT)
        with (mock.patch.object(pictures, "describe", return_value='A sign reading "Fox"'),
              mock.patch.object(pictures, "wants_lettering", return_value=True) as lettering):
            job.start(server, "a sign that says Fox", "square", [], done["session"])
            for _ in range(100):
                if job.status()["state"] != "working":
                    break
                time.sleep(0.05)
        sent = [c for c in self.fake.calls if c[1] == "/v1/images/generations"][-1][2]["prompt"]
        self.assertEqual(sent, 'A sign reading "Fox"')  # the private AI said words were asked for
        self.assertEqual(lettering.call_args.args[1], "a sign that says Fox")  # asked about the person's own words
        with mock.patch.object(pictures, "describe") as describe:  # drawn as written: no rewriting
            job.start(server, "A fox, exactly so", "square", [], done["session"], as_written=True)
            for _ in range(100):
                if job.status()["state"] != "working":
                    break
                time.sleep(0.05)
        describe.assert_not_called()
        self.assertEqual(len(picture_sessions.load(done["session"])["pictures"]), 3)


if __name__ == "__main__":
    unittest.main()
