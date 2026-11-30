"""Hands-free: "Hey Happy Bot", then a spoken back-and-forth, with no key pressed (Phase 25).

``HandsFree`` belongs to the daemon (``AssistantServer.hands_free``). While the user's ``voice.hands_free``
setting is on and the wake word listener is installed (wake_word.py), ``apply`` keeps a
``wake_word.WakeListener`` running; otherwise it stops it, which closes the microphone.

When the phrase is heard, ``converse`` runs one conversation on its own thread:

1. listen for the request with the user's voice typing (voice.py ``Listener.listen``: its "listening"
   sound, then until the user pauses);
2. send it to the assistant like a request typed in the bar (``POST /ask`` on the daemon itself, kept as
   a conversation in the history); an action that needs approval is declined (nobody is at the keyboard
   to see it), and the reply says so;
3. read the answer aloud (read_aloud.py ``Reader``) and wait for it to finish;
4. listen again for a follow-up, without the wake word, up to ``MAX_TURNS``.

It ends when the user says nothing, says a ``STOP_WORDS`` phrase ("stop", "never mind", "that's all"),
presses the microphone (voice.py ``Listener.stop``), or switches hands-free off (``stop``). Wakes are
ignored while a conversation runs or Happy Bot is speaking. Nothing is recorded or sent before the wake
word; after it, the request goes where voice typing and the chosen AI already send things.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import TYPE_CHECKING, Any, Callable
from urllib.request import Request, urlopen

from . import wake_word
from .feature_runtime import SetupError
from .voice import VoiceError

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

MAX_TURNS = 10
SPEAK_LIMIT_SECONDS = 300
STOP_WORDS = re.compile(r"^(stop|cancel|never ?mind|that'?s all|that is all|goodbye|bye|thanks?,? that'?s all|"
                        r"no thanks?|nothing)\W*$", re.IGNORECASE)
ASK_TIMEOUT = 900.0
_log = logging.getLogger(__name__)


class HandsFree:
    """The wake word listener and the conversations it starts; see the module docstring."""

    def __init__(self, server: "AssistantServer",
                 listener_factory: Callable[..., wake_word.WakeListener] = wake_word.WakeListener) -> None:
        self.server = server
        self._factory = listener_factory
        self._listener: wake_word.WakeListener | None = None
        self._lock = threading.Lock()
        self._ending = threading.Event()
        self.talking = False
        self.problem = ""

    # --- the listener --------------------------------------------------------------------------
    def apply(self) -> None:
        """Listen for the wake word exactly while the setting is on and the listener is installed."""
        wanted = bool(self.server.settings.get("voice", {}).get("hands_free")) and wake_word.ready()
        with self._lock:
            if wanted and self._listener is None:
                listener = self._factory(self.on_wake, self.busy)
                try:
                    listener.start()
                except SetupError as error:
                    self.problem = str(error)
                    return
                self._listener, self.problem = listener, ""
            elif not wanted and self._listener is not None:
                self._listener.stop()
                self._listener = None

    @property
    def listening(self) -> bool:
        return self._listener is not None

    def busy(self) -> bool:
        return self.talking or bool(self.server.reader.result.get("playing"))

    def on_wake(self) -> None:
        if self.busy():
            return
        self.talking = True
        threading.Thread(target=self.converse, name="hands-free", daemon=True).start()

    def stop(self) -> None:
        """End a conversation now: the listening and the reading stop."""
        self._ending.set()
        self.server.voice.stop(discard=True)
        self.server.reader.stop()

    def close(self) -> None:
        self.stop()
        with self._lock:
            if self._listener is not None:
                self._listener.stop()
                self._listener = None

    # --- one conversation ----------------------------------------------------------------------
    def converse(self) -> list[str]:
        """Listen, ask, speak, and again for a follow-up; returns what the user said, in order."""
        self._ending.clear()
        self.talking = True
        said: list[str] = []
        conversation = ""
        try:
            for _turn in range(MAX_TURNS):
                if self._ending.is_set():
                    break
                text = self._listen()
                if not text or STOP_WORDS.match(text.strip()):
                    break
                said.append(text)
                answer, conversation = self.ask(text, conversation)
                if self._ending.is_set():
                    break
                self._speak(answer)
        except Exception:  # noqa: BLE001 - a broken turn ends the conversation, never the daemon
            _log.exception("hands-free conversation failed")
        finally:
            self.talking = False
        return said

    def _listen(self) -> str:
        settings = self.server.settings
        try:
            heard = self.server.voice.listen(settings["voice"], bool(settings["agent"].get("local_only")), settings["ui"])
        except VoiceError as error:
            if error.code not in ("no_speech",):
                self.problem = str(error)
            return ""
        return "" if heard.get("discarded") else str(heard.get("text") or "").strip()

    def ask(self, message: str, conversation: str) -> tuple[str, str]:
        """Send one request to the daemon's own ``/ask``; ``(answer, conversation id)``."""
        state = self.server.state
        request = Request(f"http://{state.host}:{state.port}/ask", method="POST",
                          data=json.dumps({"message": message, "conversation_id": conversation}).encode("utf-8"),
                          headers={"Authorization": f"Bearer {self.server.auth_token}", "Content-Type": "application/json"})
        answer: list[str] = []
        declined = False
        with urlopen(request, timeout=ASK_TIMEOUT) as response:
            for raw in response:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                kind = event.get("type")
                if kind == "start":
                    conversation = str(event.get("conversation_id") or conversation)
                elif kind == "text_delta":
                    answer.append(str(event.get("text") or ""))
                elif kind == "approval_required":
                    declined = True
                    self.server.approvals.resolve(str(event.get("id") or ""), "deny")
                elif kind == "error":
                    answer.append(" " + str(event.get("message") or ""))
        text = "".join(answer).strip() or "Done."
        if declined:
            text += " One step needed your approval, so I did not do it; do it at the computer."
        return text, conversation

    def _speak(self, text: str) -> None:
        reader = self.server.reader
        try:
            job = reader.start(text, self.server.settings["voice"])
        except ValueError:
            return
        deadline = time.monotonic() + SPEAK_LIMIT_SECONDS
        while reader.status(job).get("playing") and not self._ending.is_set() and time.monotonic() < deadline:
            time.sleep(0.2)
