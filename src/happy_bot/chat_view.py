"""Which conversation is on screen in Happy Bot, so a finished request does not notify about a chat being read.

Asked for by the maintainer on 2026-11-30: the "The assistant finished" notification
(``ask_stream.notify_finished``) popped up over the open app, covering the answer, and clicking it away closed
the app. The app and the panel widget's popup (ChatViewReporter.qml) report what they show through
``POST /chat/viewing`` (``{"client": "app"|"panel", "conversation": id or ""}``): the conversation while
their window is open on it, "" when it closes or shows something else. They repeat it every minute while
it holds, and a report older than ``FRESH_SECONDS`` no longer counts, so a window that went away without
saying so (a crash) stops suppressing notifications soon. ``ChatView.watching(id)`` is what ``ask_stream``
asks before notifying; the completion sound is played either way.

State lives in the daemon's memory only (``AssistantServer.chat_view``) and is guarded by a lock: requests
are served on several threads.
"""

from __future__ import annotations

import re
import threading
import time
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

FRESH_SECONDS = 150.0  # the clients repeat their report every 60 s
CLIENTS = ("app", "panel")
_ID = re.compile(r"[A-Za-z0-9_-]{0,64}")
Reply = tuple[int, dict[str, Any]]


class ChatView:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._shown: dict[str, tuple[str, float]] = {}

    def report(self, client: str, conversation: str) -> None:
        with self._lock:
            self._shown[client] = (conversation, self._clock())

    def watching(self, conversation: str) -> bool:
        """Whether a Happy Bot window has ``conversation`` on screen now."""
        now = self._clock()
        with self._lock:
            return bool(conversation) and any(shown == conversation and now - at <= FRESH_SECONDS
                                              for shown, at in self._shown.values())


def viewing(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    client = str(body.get("client") or "")
    conversation = str(body.get("conversation") or "")
    if client not in CLIENTS or not _ID.fullmatch(conversation):
        return 400, {"ok": False, "error": "give client (app or panel) and a conversation id or \"\"",
                     "code": "invalid"}
    server.chat_view.report(client, conversation)
    return 200, {"ok": True}


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("POST", "/chat/viewing"): viewing,
}
