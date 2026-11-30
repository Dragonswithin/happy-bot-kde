"""Exercise speech completion, request-scoped Stop, backend errors, the one-step voice setup and the
system voice's readiness, all without audio: Piper, Speech Dispatcher and downloads are faked."""

from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from happy_bot import read_aloud
from happy_bot.voice import VOICE_DEFAULTS


class ReadAloudTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.reader = read_aloud.Reader(directory.name)
        self.addCleanup(self.reader.stop)

    def finished(self, job):
        deadline = time.monotonic() + 2
        while self.reader.status(job)["playing"] and time.monotonic() < deadline:
            time.sleep(.01)
        result = self.reader.status(job)
        self.assertFalse(result["playing"])
        return result

    @patch.object(read_aloud, "dispatcher")
    def test_stops_only_own_request(self, dispatcher):
        spoke = threading.Event()
        client = dispatcher.return_value
        client.speak.side_effect = lambda *args, **kwargs: spoke.set()
        job = self.reader.start("A reply.", {**VOICE_DEFAULTS, "dispatcher_voice": "English"})
        self.assertTrue(spoke.wait(2))
        self.reader.stop("older-job")
        self.assertTrue(self.reader.status(job)["playing"])
        with self.assertRaises(ValueError):
            self.reader.start("Another.", VOICE_DEFAULTS)
        self.reader.stop(job)
        self.assertNotIn("error", self.finished(job))
        client.set_synthesis_voice.assert_called_once_with("English")
        client.cancel.assert_called_once_with()
        client.close.assert_called_once_with()

    @patch.object(read_aloud, "dispatcher")
    def test_completion_and_silent_output_configuration(self, dispatcher):
        client = dispatcher.return_value
        client.speak.side_effect = lambda text, callback, event_types: callback("end")
        self.assertNotIn("error", self.finished(self.reader.start("One", VOICE_DEFAULTS)))
        client.get_output_module.return_value = "dummy"
        self.assertIn("synthesizer", self.finished(self.reader.start("Two", VOICE_DEFAULTS))["error"])
        client.speak.assert_called_once()

    def test_voice_suggestions_match_region_quality_and_actual_download_size(self):
        def entry(code, quality):
            return {"language": {"code": code}, "quality": quality, "files": {
                "voice.onnx": {"size_bytes": 100}, "voice.onnx.json": {"size_bytes": 2},
                "MODEL_CARD": {"size_bytes": 3}}}

        voices = {"regional": entry("en_US", "low"), "medium": entry("en_US", "medium"),
                  "british": entry("en_GB", "medium"), "french": entry("fr_FR", "medium")}
        with patch.object(read_aloud, "piper_catalog", return_value=voices):
            result = read_aloud.voice_choices("en-US.UTF-8")
            self.assertEqual(result["recommended"], "medium")
            self.assertEqual(result["bytes"]["medium"], 102)
            self.assertEqual(read_aloud.voice_choices("fr_CA")["recommended"], "french")
            self.assertEqual(read_aloud.voice_choices("it_IT")["recommended"], "")

    def test_missing_piper_voice_can_retry(self):
        settings = {**VOICE_DEFAULTS, "speech_engine": "piper"}
        for _ in range(2):
            self.assertIn("Set up a voice for me", self.finished(self.reader.start("Hello", settings))["error"])

    def test_one_step_setup_installs_picks_downloads_and_proves_the_voice(self):
        def piper(command, stdin, **options):
            Path(command[command.index("--output_file") + 1]).write_bytes(b"RIFF" + b"\0" * 4 + b"WAVE" + b"\0" * 5000)
        runtime = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(runtime, ignore_errors=True))
        with patch.object(read_aloud, "audio_player", return_value="/usr/bin/pw-play"), \
                patch.object(read_aloud.feature_runtime, "executable", return_value="/env/bin/piper") as install, \
                patch.object(read_aloud, "voice_choices", side_effect=lambda locale: {"recommended": "it_IT-paola-medium"
                             if locale == "it_IT" else ("" if locale == "xx_XX" else "en_US-lessac-medium")}), \
                patch.object(read_aloud, "download_voice", side_effect=lambda name: f"/voices/{name}.onnx") as download, \
                patch.object(read_aloud.subprocess, "run", side_effect=piper) as run:
            self.assertEqual(read_aloud.set_up_voice("it_IT", runtime),
                             {"path": "/voices/it_IT-paola-medium.onnx", "voice": "it_IT-paola-medium"})
            install.assert_called_with("piper-tts==1.8.0", "piper", install=True)
            self.assertEqual(run.call_args.args[0][:3], ["/env/bin/piper", "--model", "/voices/it_IT-paola-medium.onnx"])
            # No voice for the language: English instead.
            self.assertEqual(read_aloud.set_up_voice("xx_XX", runtime)["voice"], "en_US-lessac-medium")
            download.assert_called_with("en_US-lessac-medium")
            # A voice that makes no sound is not used.
            run.side_effect = lambda command, stdin, **options: Path(
                command[command.index("--output_file") + 1]).write_bytes(b"nothing")
            with self.assertRaisesRegex(RuntimeError, "made no sound"):
                read_aloud.set_up_voice("en_US", runtime)
        with patch.object(read_aloud, "audio_player", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "pw-play"):
                read_aloud.set_up_voice("en_US", runtime)

    def test_the_voice_list_is_by_language_with_what_each_voice_is(self):
        def entry(code, name, quality, speakers=1):
            family, region = code.split("_")
            return {"name": name, "quality": quality, "num_speakers": speakers,
                    "speaker_id_map": {f"p{225 + i}": i for i in range(speakers)} if speakers > 1 else {},
                    "language": {"code": code, "family": family, "name_english": {"en": "English", "de": "German"}[family],
                                 "country_english": {"US": "United States", "GB": "United Kingdom", "DE": "Germany"}[region]},
                    "files": {f"{code}-{name}-{quality}.onnx": {"size_bytes": 63_000_000}, "x.onnx.json": {"size_bytes": 5}}}
        catalog = {"en_US-lessac-medium": entry("en_US", "lessac", "medium"),
                   "en_GB-vctk-medium": entry("en_GB", "vctk", "medium", 109),
                   "de_DE-thorsten-high": entry("de_DE", "thorsten", "high")}
        with patch.object(read_aloud, "piper_catalog", return_value=catalog), \
                patch.object(read_aloud, "installed_voices", return_value=["/voices/en_GB-vctk-medium/en_GB-vctk-medium.onnx"]):
            listed = read_aloud.voice_catalog("en_US.UTF-8")
            self.assertEqual((listed["language"], listed["recommended"]), ("en", "en_US-lessac-medium"))
            self.assertEqual(listed["languages"], [{"family": "en", "name": "English"}, {"family": "de", "name": "German"}])
            vctk = next(voice for voice in listed["voices"] if voice["key"] == "en_GB-vctk-medium")
            self.assertEqual((vctk["country"], vctk["speakers"], vctk["downloaded"], vctk["bytes"]),
                             ("United Kingdom", 109, True, 63_000_005))
            self.assertEqual(vctk["speaker_names"][:2], ["p225", "p226"])  # in speaker-number order
            self.assertEqual(read_aloud.sample_url("en_GB-vctk-medium", 5),
                             f"{read_aloud.SAMPLES}/en/en_GB/vctk/medium/speaker_5.mp3")
            for bad in (109, -1, "2"):
                with self.assertRaises(ValueError):
                    read_aloud.sample_url("en_GB-vctk-medium", bad)
            self.assertEqual(read_aloud.voice_catalog("xx_YY")["language"], "en")  # no voices in that language
            self.assertEqual(read_aloud.sample_url("de_DE-thorsten-high"),
                             f"{read_aloud.SAMPLES}/de/de_DE/thorsten/high/speaker_0.mp3")
            with self.assertRaises(ValueError):
                read_aloud.sample_url("../etc")
            with self.assertRaises(ValueError):
                self.reader.start_sample("en_US-missing-medium")

    def test_a_sample_is_played_from_a_small_download(self):
        played = []
        response = __import__("io").BytesIO(b"ID3" + b"\0" * 100)
        response.__enter__ = lambda: response
        with patch.object(read_aloud, "audio_player", return_value="/usr/bin/pw-play"), \
                patch.object(read_aloud, "sample_url", return_value="https://samples.example/s.mp3"), \
                patch.object(read_aloud, "urlopen", return_value=__import__("contextlib").nullcontext(response)), \
                patch.object(read_aloud, "_command", side_effect=lambda args, stop: played.append(Path(args[1]).read_bytes())):
            self.assertNotIn("error", self.finished(self.reader.start_sample("en_US-lessac-medium")))
            self.assertEqual(played, [b"ID3" + b"\0" * 100])
            with patch.object(read_aloud, "MAX_SAMPLE_BYTES", 10):
                response.seek(0)
                self.assertIn("larger than expected", self.finished(self.reader.start_sample("en_US-lessac-medium"))["error"])

    def test_a_voice_pack_speaks_with_the_chosen_speaker(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        pack, single = folder / "pack.onnx", folder / "single.onnx"
        for model, speakers in ((pack, 18), (single, 1)):
            model.write_bytes(b"x")
            Path(str(model) + ".json").write_text(__import__("json").dumps({"num_speakers": speakers}))
        option = read_aloud._speaker_option
        self.assertEqual(option(pack, {"piper_speaker": 4}), ["--speaker", "4"])
        self.assertEqual(option(pack, {"piper_speaker": 40}), [])  # not in this pack: its first speaker
        self.assertEqual(option(single, {"piper_speaker": 4}), [])
        from happy_bot import voice
        self.assertEqual(voice.validate_voice({})["piper_speaker"], 0)
        for bad in (-1, "3", True, 10_000):
            with self.assertRaises(voice.VoiceSettingsError):
                voice.validate_voice({"piper_speaker": bad})

    @patch.object(read_aloud, "dispatcher")
    def test_the_system_voice_says_when_it_has_nothing_to_speak_with(self, dispatcher):
        client = dispatcher.return_value
        client.list_output_modules.return_value = ["dummy"]
        status = read_aloud.dispatcher_status()
        self.assertEqual((status["ready"], status["voices"]), (False, []))
        self.assertIn("espeak-ng", status["problem"])
        client.list_output_modules.return_value = ["dummy", "espeak-ng"]
        client.list_synthesis_voices.return_value = [("English", "en", ""), ("dummy", "en", ""), ("German", "de", "")]
        self.assertEqual(read_aloud.dispatcher_status(), {"ready": True, "voices": ["English", "German"], "problem": ""})
        dispatcher.side_effect = RuntimeError("Could not connect to Speech Dispatcher.")
        self.assertFalse(read_aloud.dispatcher_status()["ready"])

    def test_the_setup_route_switches_read_aloud_to_the_new_voice(self):
        from types import SimpleNamespace
        from happy_bot import daemon_routes, settings as settings_store
        settings = settings_store.default_settings()

        def mutate(change):
            change(settings)
            return settings

        server = SimpleNamespace(settings=settings, mutate_settings=mutate, runtime_dir=tempfile.gettempdir())
        with patch.object(read_aloud, "set_up_voice", return_value={"path": "/voices/v.onnx", "voice": "v"}):
            code, reply = daemon_routes.set_up_speech(server, {}, {"locale": "en_US"})
        self.assertEqual((code, reply["voice"]), (200, "v"))
        self.assertEqual((settings["voice"]["speech_engine"], settings["voice"]["piper_model"]), ("piper", "/voices/v.onnx"))
        settings["agent"]["local_only"] = True
        code, reply = daemon_routes.set_up_speech(server, {}, {"locale": "en_US"})
        self.assertEqual(code, 403)
