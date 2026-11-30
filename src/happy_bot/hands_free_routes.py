"""The daemon's hands-free routes, for the voice typing step's "Hands-free" switch (SetupVoice.qml).

- ``GET /voice/hands-free``: ``{"on", "installed", "listening", "talking", "job", "problem"}``: whether
  the setting is on, the wake word listener installed and running, a conversation going on, the
  install's progress (``HandsFreeJob``) and the last problem.
- ``POST /voice/hands-free`` ``{"on": true}``: install the wake word listener (wake_word.py ``install``,
  a 48 MB download, in the background), then switch the setting on, which starts listening
  (hands_free.py ``HandsFree.apply``). Voice typing must be set up first: it hears the request.
  ``{"on": false}`` switches it off, which closes the microphone; the model stays for next time.
- ``POST /voice/hands-free/stop``: end the conversation going on now.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Callable

from . import wake_word
from .settings import SettingsError

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]


class HandsFreeJob:
    """One wake word install at a time, in the background; ``status`` is what the page shows."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"state": "idle", "step": "", "error": ""}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _set(self, **changes: Any) -> None:
        with self._lock:
            self._state = {**self._state, **changes}

    def start(self, server: "AssistantServer", install: Callable[..., None] = wake_word.install) -> None:
        with self._lock:
            if self._state["state"] == "working":
                raise ValueError("Hands-free is already being set up.")
            self._state = {"state": "working", "step": "", "error": ""}
        threading.Thread(target=self._work, args=(server, install), daemon=True).start()

    def _work(self, server: "AssistantServer", install: Callable[..., None]) -> None:
        try:
            install(lambda step: self._set(step=step))
            _switch(server, True)
            self._set(state="done", step="")
        except Exception as error:  # noqa: BLE001 - the page shows any failure
            self._set(state="failed", step="", error=str(error))


def _switch(server: "AssistantServer", on: bool) -> None:
    def apply(settings: dict[str, Any]) -> None:
        settings["voice"] = {**settings["voice"], "hands_free": on}
    server.mutate_settings(apply)
    server.hands_free.apply()


def _view(server: "AssistantServer") -> dict[str, Any]:
    hands_free = server.hands_free
    return {"ok": True, "on": bool(server.settings["voice"].get("hands_free")), "installed": wake_word.ready(),
            "listening": hands_free.listening, "talking": hands_free.talking, "job": server.hands_free_job.status(),
            "problem": hands_free.problem}


def status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, _view(server)


def switch(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        if body.get("on") is True:
            voice = server.settings["voice"]
            if not voice.get("enabled"):
                return 400, {"ok": False, "error": "Set up voice typing first: it hears what you ask."}
            server.hands_free_job.start(server)
        else:
            _switch(server, False)
    except (ValueError, SettingsError) as error:
        return 400, {"ok": False, "error": str(error)}
    return 200, _view(server)


def stop(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    server.hands_free.stop()
    return 200, _view(server)


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/voice/hands-free"): status,
    ("POST", "/voice/hands-free"): switch,
    ("POST", "/voice/hands-free/stop"): stop,
}
