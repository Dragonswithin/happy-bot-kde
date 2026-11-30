"""Warming Happy Bot's local chat engine, so the first chat after it starts does not wait to read the tools.

Every request to a model starts with the same long beginning: Happy Bot's instructions and its tool
descriptions, about 18,000 tokens. The local engine (Ollama, local_chat.py) keeps what it last read and
reuses it for a request that starts the same way, so later chats begin in seconds; but after the engine
starts, and after a setting that changes that beginning (the instructions, the tools, the model's
thinking), the next chat had to read all of it first: about 55 seconds on the maintainer's computer
(measured 2026-11-29: 18,239 tokens at 333 a second).

``Warmup`` sends that beginning once in the background (``warm_once``): the opening request a new
conversation would send to the first model in the user's order that runs on the engine
(ask_stream.py ``opening_request``, built exactly as a real turn builds it), with a one-token reply, so the
engine has read it before the user asks. It runs when asked (``request``): at daemon start, after an
engine setting change (local_engine.py ``apply``) and after any settings save (daemon_http.py), each time
after ``DELAY_SECONDS`` so a burst of changes warms once. It does nothing when the engine is not set up or
not running, when that beginning is the same as the one last warmed (``fingerprint``, which leaves out
the minute-by-minute time line), and while a chat is running (it tries again later), so it never delays
the user. Only one warm-up runs at a time, on its own thread; failures are logged and ignored.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

DELAY_SECONDS = 5.0
BUSY_RETRY_SECONDS = 30.0
_NOW_LINE = re.compile(r"Now: [^.]*\.")


def fingerprint(name: str, model: dict[str, Any], messages: list, specs: list) -> str:
    """What decides whether the engine can reuse a warmed beginning; the current time is left out."""
    texts = [_NOW_LINE.sub("", getattr(message, "text", "") or "") for message in messages[:-1]]
    tools = [getattr(spec, "__dict__", spec) for spec in specs]
    body = json.dumps([name, model.get("model"), model.get("thinking"), texts, tools], default=str, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


class Warmup:
    """The daemon's one engine warm-up; ``request`` schedules it, ``warm_once`` does it."""

    def __init__(self, server: "AssistantServer", report: Callable[[str], None] = lambda message: None) -> None:
        self.server = server
        self.report = report
        self.last = ""
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()
        self._running = threading.Lock()

    def request(self, delay: float = DELAY_SECONDS) -> None:
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(delay, self._run)
            self._timer.daemon = True
            self._timer.start()

    def _run(self) -> None:
        if not self._running.acquire(blocking=False):
            return
        try:
            outcome = self.warm_once()
        except Exception as error:  # noqa: BLE001  a warm-up is only ever a help
            outcome = f"warming the local engine failed: {error}"
        finally:
            self._running.release()
        if outcome == "busy":
            self.request(BUSY_RETRY_SECONDS)
        elif outcome:
            self.report(outcome)

    def _busy(self) -> bool:
        return self.server.conversations.busy()

    def target(self) -> tuple[str, dict[str, Any], str] | None:
        """The first model in the user's order that runs on Happy Bot's engine: ``(name, model, endpoint)``."""
        from . import local_chat, local_engine
        from .model_routing import ranked_names
        settings = self.server.settings
        endpoint = local_chat.endpoint(self.server.unit_dir) if getattr(self.server, "manage_units", False) else ""
        if not endpoint:
            return None
        served = set(local_engine.served_models(settings, endpoint))
        name = next((name for name in ranked_names(settings) if name in served), None)
        return (name, settings["models"][name], endpoint) if name else None

    def warm_once(self) -> str:
        """Warm the engine now; returns what happened ("" when there was nothing to do, "busy" to try later)."""
        from . import ask_stream, local_chat
        from .providers import ProviderError, create_provider
        found = self.target()
        if found is None:
            return ""
        name, model, endpoint = found
        if self._busy():
            return "busy"
        if not local_chat.answering(endpoint, 30):
            return ""
        messages, specs = ask_stream.opening_request(self.server, name)
        mark = fingerprint(name, model, messages, specs)
        if mark == self.last:
            return ""
        provider = create_provider({**model, "max_reply_tokens": 1})
        started = time.monotonic()
        try:
            for _event in provider.stream(messages, specs, threading.Event()):
                pass
        except ProviderError as error:
            return f"warming the local engine failed: {error}"
        self.last = mark
        return f"The local engine read Happy Bot's instructions and tools for {name} in {time.monotonic() - started:.0f}s."
