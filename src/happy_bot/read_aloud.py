"""Reading replies aloud on this computer: setting up a voice, and speaking with cancellation.

Two engines (``voice.speech_engine`` in the settings):

- ``piper``: the Piper speech engine (``piper-tts``, installed into Happy Bot's own environment by
  ``feature_runtime``) with a voice model from the Piper catalog on Hugging Face (``voice_folder``).
  ``set_up_voice`` is the one-step setup the Read aloud page and the setup wizard recommend: it
  installs the engine, picks the catalog's best voice for the user's language (``voice_choices``;
  English when none matches), downloads it (checked against the catalog's MD5), and proves it works
  by speaking a sentence into a file before the daemon switches Read aloud to it.
- ``dispatcher``: the desktop's Speech Dispatcher. It can only speak when a synthesizer (an output
  module such as espeak-ng) is installed, which needs the system's software manager;
  ``dispatcher_status`` says whether one is, so the page can explain instead of failing.

Choosing another voice (``voice_catalog``): the catalog as the Read aloud page lists it, by language,
with each voice's region, quality, size, speakers and whether it is already downloaded. A voice pack
holds several speakers (2 to 904, named in the catalog's ``speaker_id_map``); the user picks one, kept
as ``voice.piper_speaker`` and given to Piper as ``--speaker`` (``_piper``). Each voice, and each
speaker of a pack, can be heard first: ``Reader.start_sample`` plays the official sample from the
Piper samples site (``SAMPLES``, at most ``MAX_SAMPLE_BYTES``) without downloading the voice.

``Reader`` speaks one reply or sample at a time on a worker thread and stops it on request. A reply is
spoken as ``spoken_text.speakable`` rewrites it, so Markdown marks and web addresses are not read out.
Audio is played with PipeWire's ``pw-play``, PulseAudio's ``paplay`` or ALSA's ``aplay`` (libsndfile,
which also reads the samples' MP3).
"""

import hashlib
import json
import os
import re
from . import feature_runtime, spoken_text
from .network import urlopen
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import uuid


PIPER_REPOSITORY = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
# The Piper project's own samples, one short recording per voice: .../<family>/<code>/<name>/<quality>/speaker_0.mp3
SAMPLES = "https://rhasspy.github.io/piper-samples/samples"
MAX_SAMPLE_BYTES = 4 * 1024 * 1024


def voice_folder():
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "happy-bot/voices"


def installed_voices():
    return sorted(str(path) for path in voice_folder().glob("*/*.onnx")
                  if path.is_file() and Path(str(path) + ".json").is_file())


def piper_catalog():
    with urlopen(f"{PIPER_REPOSITORY}/voices.json", timeout=15, public=True) as response:
        return json.load(response)


def voice_choices(locale, catalog=None):
    catalog = catalog if catalog is not None else piper_catalog()
    language = str(locale or "").split(".")[0].replace("-", "_").lower()
    family = language.split("_")[0]
    matches = []
    sizes = {}
    for name, spec in catalog.items():
        code = str(spec.get("language", {}).get("code", "")).lower()
        sizes[name] = sum(info.get("size_bytes", 0) for path, info in spec["files"].items()
                          if path.endswith((".onnx", ".onnx.json")))
        if code and code.split("_")[0] == family:
            matches.append((code != language, spec.get("quality") != "medium", sizes[name], name))
    return {"voices": sorted(catalog), "recommended": min(matches)[-1] if matches else "", "bytes": sizes}


def voice_catalog(locale):
    """The Piper voices as the Read aloud page lists them, with the user's language first chosen."""
    catalog = piper_catalog()
    choices = voice_choices(locale, catalog)
    downloaded = {Path(path).stem for path in installed_voices()}
    voices, languages = [], {}
    for key, spec in sorted(catalog.items()):
        language = spec.get("language", {})
        family = str(language.get("family") or key.split("_")[0])
        languages.setdefault(family, str(language.get("name_english") or family))
        voices.append({"key": key, "name": str(spec.get("name") or key), "family": family,
                       "language": languages[family], "country": str(language.get("country_english") or ""),
                       "quality": str(spec.get("quality") or ""), "speakers": int(spec.get("num_speakers") or 1),
                       # A pack's speakers by number, with the catalog's name for each (a name, "M"/"F", a code).
                       "speaker_names": [name for name, _ in sorted((spec.get("speaker_id_map") or {}).items(),
                                                                    key=lambda item: item[1])],
                       "bytes": choices["bytes"].get(key, 0), "downloaded": key in downloaded})
    wanted = str(locale or "").split(".")[0].replace("-", "_").lower().split("_")[0]
    return {"voices": voices, "recommended": choices["recommended"],
            "languages": [{"family": family, "name": name} for family, name in sorted(languages.items(), key=lambda item: item[1])],
            "language": wanted if wanted in languages else "en"}


def sample_url(name, speaker=0):
    """The address of the official sample of a catalog voice (of one ``speaker`` of a pack)."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Choose a voice from the Piper catalog.")
    spec = piper_catalog().get(name)
    if not spec:
        raise ValueError("This voice is no longer listed.")
    if type(speaker) is not int or not 0 <= speaker < max(1, int(spec.get("num_speakers") or 1)):
        raise ValueError("Choose one of this voice's speakers.")
    language = spec["language"]
    return f"{SAMPLES}/{language['family']}/{language['code']}/{spec['name']}/{spec['quality']}/speaker_{speaker}.mp3"


def _play_sample(name, speaker, stop, runtime):
    player = audio_player()
    if not player:
        raise RuntimeError("Install PipeWire, PulseAudio or ALSA's audio tools to hear voices.")
    with tempfile.TemporaryDirectory(dir=runtime) as directory:
        sample = Path(directory) / "sample.mp3"
        with urlopen(sample_url(name, speaker), timeout=30, public=True) as response, sample.open("wb") as output:
            data = response.read(MAX_SAMPLE_BYTES + 1)
            if len(data) > MAX_SAMPLE_BYTES:
                raise RuntimeError("The voice sample was larger than expected.")
            output.write(data)
        if not stop.is_set():
            _command([player, str(sample)], stop)


def download_voice(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Choose a voice from the Piper catalog.")
    spec = piper_catalog().get(name)
    if not spec:
        raise ValueError("This voice is no longer listed.")
    feature_runtime.executable("piper-tts==1.8.0", "piper", install=True)
    folder = voice_folder()
    folder.mkdir(parents=True, exist_ok=True)
    model = folder / name / (name + ".onnx")
    if model.is_file() and Path(str(model) + ".json").is_file():
        return str(model)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        staged = Path(tmp) / name
        staged.mkdir()
        for suffix in (".onnx", ".onnx.json"):
            filename = name + suffix
            remote, info = next(((path, info) for path, info in spec["files"].items()
                                 if Path(path).name == filename), ("", {}))
            if not remote:
                raise ValueError("The voice catalog has an incomplete file list.")
            checksum = hashlib.md5(usedforsecurity=False)
            with urlopen(f"{PIPER_REPOSITORY}/{remote}", timeout=60, public=True) as response, (staged / filename).open("wb") as dest:
                while chunk := response.read(128 * 1024):
                    checksum.update(chunk)
                    dest.write(chunk)
            if checksum.hexdigest() != info["md5_digest"]:
                raise ValueError("The downloaded voice is incomplete. Try the download again.")
        try:
            staged.rename(model.parent)
        except OSError:
            if not (model.is_file() and Path(str(model) + ".json").is_file()):
                raise
    return str(model)


FALLBACK_LOCALE = "en_US"
SETUP_TEXT = "Hello. This is your Happy Bot reading voice."
NO_SYNTHESIZER = ("The system voice has nothing to speak with: Speech Dispatcher has no speech synthesizer "
                  "installed. Install espeak-ng from your software manager, or use Set up a voice for me.")


def audio_player():
    return shutil.which("pw-play") or shutil.which("paplay") or shutil.which("aplay")


def set_up_voice(locale, runtime):
    """Install Piper and the best voice for ``locale``, prove it speaks; ``{"path", "voice"}``."""
    if not audio_player():
        raise RuntimeError("Install PipeWire, PulseAudio or ALSA's audio tools (pw-play, paplay or aplay) "
                           "so Happy Bot can play its voice.")
    try:
        engine = feature_runtime.executable("piper-tts==1.8.0", "piper", install=True)
    except feature_runtime.SetupError as error:
        raise RuntimeError(str(error)) from error
    if not engine:
        raise RuntimeError("The Piper speech engine could not be installed. Check free space and the internet "
                           "connection, then try again.")
    voice = voice_choices(locale)["recommended"] or voice_choices(FALLBACK_LOCALE)["recommended"]
    if not voice:
        raise RuntimeError("The Piper voice catalog lists no voice to use. Try again later.")
    model = download_voice(voice)
    with tempfile.TemporaryDirectory(dir=runtime) as directory:
        sample = Path(directory) / "test.wav"
        with tempfile.TemporaryFile(dir=directory) as source:
            source.write(SETUP_TEXT.encode("utf-8"))
            source.seek(0)
            try:
                subprocess.run([engine, "--model", model, "--output_file", str(sample)], stdin=source,
                               capture_output=True, timeout=120, check=True)
            except (OSError, subprocess.SubprocessError) as error:
                raise RuntimeError("The voice was downloaded but could not speak. Try again, or choose "
                                   "another voice.") from error
        with sample.open("rb") as audio:
            header = audio.read(12)
        if header[:4] != b"RIFF" or header[8:12] != b"WAVE" or sample.stat().st_size < 4096:
            raise RuntimeError("The voice was downloaded but made no sound. Try again, or choose another voice.")
    return {"path": model, "voice": voice}


def dispatcher_status():
    """Whether the system voice can speak: ``{"ready", "voices", "problem"}``."""
    try:
        client = dispatcher()
    except RuntimeError as error:
        return {"ready": False, "voices": [], "problem": str(error)}
    try:
        modules = [module for module in client.list_output_modules() if module != "dummy"]
        voices = sorted({row[0] for row in client.list_synthesis_voices()} - {"dummy"}) if modules else []
    except Exception as error:  # noqa: BLE001 - the bindings raise their own and socket errors
        return {"ready": False, "voices": [], "problem": f"Could not ask Speech Dispatcher: {error}"}
    finally:
        client.close()
    return {"ready": bool(modules), "voices": voices, "problem": "" if modules else NO_SYNTHESIZER}


def dispatcher():
    try:
        import speechd
    except ImportError as error:
        raise RuntimeError("Install Speech Dispatcher and its Python bindings to use this voice.") from error
    try:
        return speechd.SSIPClient("happy-bot")
    except (speechd.SSIPCommunicationError, OSError) as error:
        raise RuntimeError("Could not connect to Speech Dispatcher. Check its output configuration or choose Piper.") from error


def voices():
    client = dispatcher()
    try:
        return sorted({row[0] for row in client.list_synthesis_voices()})
    finally:
        client.close()


def _dispatch(text, settings, stop):
    client = dispatcher()
    try:
        if client.get_output_module() == "dummy":
            raise RuntimeError(NO_SYNTHESIZER)
        if settings["dispatcher_voice"]:
            client.set_synthesis_voice(settings["dispatcher_voice"])
        done = threading.Event()
        if stop.is_set():
            return
        client.speak(text, callback=lambda *_, **kw: done.set(), event_types=("end", "cancel"))
        deadline = time.monotonic() + max(60, len(text) / 3)
        while not done.wait(0.1):
            if stop.is_set():
                client.cancel()
                return
            if time.monotonic() > deadline:
                client.cancel()
                raise RuntimeError("Speech Dispatcher stopped responding. Check its output module and try again.")
    finally:
        client.close()


def _command(args, stop, stdin=None):
    with subprocess.Popen(args, stdin=stdin or subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as process:
        while process.poll() is None:
            if stop.wait(0.1):
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                return
        if process.returncode:
            raise RuntimeError(f"{Path(args[0]).name} failed. Check the voice and audio settings.")


def _speaker_option(model, settings):
    """``--speaker N`` for a voice pack (its configuration lists more than one speaker), else nothing."""
    try:
        speakers = int(json.loads(Path(str(model) + ".json").read_text(encoding="utf-8")).get("num_speakers") or 1)
    except (OSError, ValueError):
        speakers = 1
    speaker = settings.get("piper_speaker", 0)
    return ["--speaker", str(speaker)] if speakers > 1 and 0 <= speaker < speakers else []


def _piper(text, settings, stop, runtime):
    model = Path(settings["piper_model"]).expanduser()
    if model.suffix != ".onnx" or not model.is_file() or not Path(str(model) + ".json").is_file():
        raise ValueError("No Piper voice is chosen yet. Choose Set up a voice for me.")
    engine = feature_runtime.executable("piper-tts==1.8.0", "piper")
    player = audio_player()
    if not engine or not player:
        raise RuntimeError("Piper is not set up. Choose Set up a voice for me.")
    with tempfile.TemporaryDirectory(dir=runtime) as directory, tempfile.TemporaryFile(dir=directory) as source:
        audio = os.path.join(directory, "reply.wav")
        source.write(text.encode("utf-8"))
        source.seek(0)
        _command([engine, "--model", str(model), *_speaker_option(model, settings), "--output_file", audio], stop, source)
        if not stop.is_set():
            _command([player, audio], stop)


class Reader:
    def __init__(self, runtime):
        self.runtime = runtime
        self.lock = threading.Lock()
        self.current = ""
        self.stop_event = threading.Event()
        self.result = {"playing": False}

    def start(self, text, settings):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Choose a reply to read.")
        text = spoken_text.speakable(text) or text.strip()
        return self._begin(lambda stop: _piper(text, settings, stop, self.runtime) if settings["speech_engine"] == "piper"
                           else _dispatch(text, settings, stop))

    def start_sample(self, name, speaker=0):
        """Play a catalog voice's official sample (a download from the Piper samples site)."""
        sample_url(name, speaker)  # refuse an unknown voice or speaker before starting
        return self._begin(lambda stop: _play_sample(name, speaker, stop, self.runtime))

    def _begin(self, work):
        with self.lock:
            if self.result["playing"]:
                raise ValueError("Stop the current reading before starting another.")
            self.current = uuid.uuid4().hex
            self.stop_event = threading.Event()
            self.result = {"playing": True}
            threading.Thread(target=self._run, args=(work, self.stop_event), daemon=True).start()
            return self.current

    def _run(self, work, stop):
        result = {"playing": False}
        try:
            work(stop)
        except Exception as error:
            result["error"] = str(error) or "Could not read aloud."
        finally:
            with self.lock:
                self.result = result

    def status(self, job):
        with self.lock:
            return self.result.copy() if job == self.current else {"playing": False}

    def stop(self, job=None):
        with self.lock:
            if job is None or job == self.current:
                self.stop_event.set()
