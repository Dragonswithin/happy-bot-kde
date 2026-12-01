"""The daemon's voice typing and Read aloud endpoints, kept apart from ``daemon_routes`` and merged into its
``ROUTES`` by ``daemon_http``.

Voice typing (the microphone button; ``voice``):

- ``POST /voice/listen``: records the microphone until the user pauses and returns ``{"text"}`` as the
  speech service heard it; it blocks for as long as the user talks (``server.voice``, a ``voice.Listener``).
  An error other than ``busy`` also plays the error sound.
- ``POST /voice/stop`` ``{"discard": bool}``: ends a recording early: the microphone clicked again sends what
  was said, Escape discards it.
- ``POST /voice/prepare`` ``{"size"}``: downloads the local Whisper model of that size (``dictation_setup``).
- ``POST /voice/check``: sends half a second of silence to the configured service (or to ``body["voice"]``,
  the settings page's unsaved fields), for the Test button.
- ``POST /voice/find``: tries the user's local AIs' addresses, then the model services found on this
  computer, and returns the first speech service that answers.

Voice errors carry ``voice.VoiceError``'s code, mapped to a status by ``_voice_error`` (409 busy, 400 not
set up, 403 local only, 422 no speech, 503 no microphone, 502 when the speech service fails).

Read aloud (``read_aloud``; jobs run in ``server.reader``):

- ``POST /speech/read`` ``{"text"}`` starts reading a reply and returns its ``job``; ``GET /speech/status?job=``
  and ``POST /speech/stop`` ``{"job"}`` follow and stop it.
- ``GET /speech/voices[?engine=piper]``: installed Piper voices, or the system voice's state.
- ``GET /speech/catalog?locale=``, ``POST /speech/sample`` ``{"voice"}``, ``POST /speech/piper-voices``: the
  Piper voice catalog, a voice's official sample, and the choices for (or download of) one voice.
- ``POST /speech/setup`` ``{"locale"}``: installs Piper and a voice for the user's language, tests it and
  switches Read aloud to it; can take minutes the first time.

Everything that downloads (the catalog, samples, voices) is refused with 403 ``local_only`` while the user's
Local only setting is on. Errors are ``{"ok": false, "error", "code"}``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from . import dictation_setup, model_discovery, read_aloud, settings as settings_store, sounds, voice

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
Route = Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]


def _error(status: int, message: str, code: str) -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def _first(query: dict[str, list[str]], name: str, default: str = "") -> str:
    return (query.get(name) or [default])[0]


def _voice_error(error: "voice.VoiceError") -> Reply:
    # 503: no microphone or no sound from it (a headset switched off); 502 only when the speech service fails.
    status = {"busy": 409, "not_set_up": 400, "local_only": 403, "no_speech": 422,
              "no_microphone": 503}.get(error.code, 502)
    return status, {"ok": False, "error": str(error), "code": error.code}


def voice_listen(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    agent = server.settings.get("agent") or {}
    try:
        heard = server.voice.listen(server.settings.get("voice") or voice.VOICE_DEFAULTS, bool(agent.get("local_only")),
                                    server.settings.get("ui", {}))
    except voice.VoiceError as error:
        # A second request should not feed an error tone into an ongoing recording.
        if error.code != "busy":
            sounds.play(server.settings.get("ui", {}), "error")
        return _voice_error(error)
    return 200, {"ok": True, **heard}


def voice_stop(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, "was_listening": server.voice.stop(discard=body.get("discard") is True)}


def prepare_dictation(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        model = dictation_setup.prepare(str(body.get("size") or ""), server.settings["agent"]["local_only"])
        return 200, {"path": str(model)}
    except (OSError, ValueError) as error:
        return _error(400, str(error), "speech_setup")


def voice_check(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """Checks ``body["voice"]`` (the settings page's unsaved fields) or else the saved voice settings."""
    agent = server.settings.get("agent") or {}
    try:
        wanted = voice.validate_voice(settings_store.merge_redacted(body, server.settings)["voice"]) if isinstance(body.get("voice"), dict) \
            else server.settings.get("voice") or voice.VOICE_DEFAULTS
        return 200, voice.check_service(wanted, bool(agent.get("local_only")))
    except voice.VoiceSettingsError as error:
        return 400, {"ok": False, "error": str(error), "code": "invalid"}
    except voice.VoiceError as error:
        return _voice_error(error)


def voice_find(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """A speech-to-text service on this computer: the user's local AIs' addresses first, then any found."""
    known = [model["base_url"] for model in server.settings.get("models", {}).values()]
    found = voice.find_service(known) or voice.find_service([item["base_url"] for item in model_discovery.discover_local()])
    if not found:
        return 404, {"ok": False, "code": "not_found",
                     "error": "No running speech service was found. In the setup wizard's Voice typing step, choose a local Whisper model or connect a transcription service."}
    return 200, {"ok": True, "base_url": found}


def piper_voices(server, query, body) -> Reply:
    if server.settings["agent"].get("local_only"):
        return _error(403, "Local only is on. Choose a voice file already on this computer.", "local_only")
    try:
        if "voice" in body:
            return 200, {"path": read_aloud.download_voice(body["voice"])}
        return 200, read_aloud.voice_choices(body.get("locale"))
    except (ValueError, OSError, KeyError) as error:
        return _error(400, str(error), "speech")


def read_reply(server, query, body) -> Reply:
    try:
        job = server.reader.start(body.get("text"), server.settings["voice"])
    except ValueError as error:
        return _error(400, str(error), "speech")
    return 200, {"ok": True, "job": job}


def speech_catalog(server, query, body) -> Reply:
    """``GET /speech/catalog?locale=``: the Piper voices by language, for choosing another voice."""
    if server.settings["agent"].get("local_only"):
        return _error(403, "Local only is on, so the voice list cannot be downloaded. Use a voice file instead.", "local_only")
    try:
        return 200, {"ok": True, **read_aloud.voice_catalog(_first(query, "locale"))}
    except (ValueError, OSError, KeyError) as error:
        return _error(502, f"The voice list could not be loaded: {error}", "speech")


def play_voice_sample(server, query, body) -> Reply:
    """``POST /speech/sample`` ``{"voice"}``: play a catalog voice's official sample; a job like ``/speech/read``."""
    if server.settings["agent"].get("local_only"):
        return _error(403, "Local only is on, so voice samples cannot be played.", "local_only")
    try:
        return 200, {"ok": True, "job": server.reader.start_sample(body.get("voice"), body.get("speaker", 0))}
    except (ValueError, OSError, KeyError) as error:
        return _error(400, str(error), "speech")


def read_status(server, query, body) -> Reply:
    return 200, server.reader.status(query.get("job", [""])[0])


def read_stop(server, query, body) -> Reply:
    server.reader.stop(str(body.get("job", "")))
    return 200, {"ok": True}


def read_voices(server, query, body) -> Reply:
    """Installed Piper voices, or the system voice's state (``ready``, ``voices``, ``problem``)."""
    if _first(query, "engine") == "piper":
        return 200, {"voices": read_aloud.installed_voices()}
    return 200, read_aloud.dispatcher_status()


def set_up_speech(server, query, body) -> Reply:
    """``POST /speech/setup`` ``{"locale"}``: install Piper and a voice for the user's language, test it,
    and switch Read aloud to it (``read_aloud.set_up_voice``); can take minutes the first time."""
    if server.settings["agent"].get("local_only"):
        return _error(403, "Local only is on, so no voice can be downloaded. Choose a voice file already on "
                           "this computer.", "local_only")
    try:
        done = read_aloud.set_up_voice(str(body.get("locale") or ""), server.runtime_dir)
    except (RuntimeError, ValueError, OSError, KeyError) as error:
        return _error(400, str(error), "speech")

    def use(settings):
        settings["voice"]["speech_engine"] = "piper"
        settings["voice"]["piper_model"] = done["path"]
        settings["voice"]["piper_speaker"] = 0
    stored = server.mutate_settings(use)
    return 200, {"ok": True, **done, "settings": settings_store.redacted(stored)}


ROUTES: dict[tuple[str, str], Route] = {
    ("POST", "/voice/listen"): voice_listen,
    ("POST", "/voice/stop"): voice_stop,
    ("POST", "/voice/prepare"): prepare_dictation,
    ("POST", "/voice/check"): voice_check,
    ("POST", "/voice/find"): voice_find,
    ("POST", "/speech/piper-voices"): piper_voices,
    ("POST", "/speech/read"): read_reply,
    ("GET", "/speech/catalog"): speech_catalog,
    ("POST", "/speech/sample"): play_voice_sample,
    ("GET", "/speech/status"): read_status,
    ("POST", "/speech/stop"): read_stop,
    ("GET", "/speech/voices"): read_voices,
    ("POST", "/speech/setup"): set_up_speech,
}
