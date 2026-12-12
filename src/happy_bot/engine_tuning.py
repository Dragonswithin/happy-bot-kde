"""Tuning Happy Bot's local chat engine to this computer: its GPU backend, how many CPU threads it uses and,
for a model that drafts its replies, how far ahead it drafts (draft_tuning.py).

Measured on the maintainer's computer on 2026-11-30 (a 32-thread Ryzen AI Max+ 395, its Radeon 8060S
running all of a 27B model): llama.cpp's default of half the processor's threads (16) kept about seven
cores busy polling for work the GPU was doing; 4 threads answered as fast with 57% less CPU. The ROCm
backend also spins a core while it waits for each GPU step, where Ollama's Vulkan backend sleeps: on
Vulkan the same model answered as fast with 1 thread and under a third of one core. Which is best depends
on the computer, the GPU and how much of the model runs on the CPU, so it is measured rather than guessed.

``TuneJob`` runs the measurement in the background. For each backend in local_chat.py ``backends`` (the
engine build's own, and Vulkan with integrated GPUs allowed when the build is the AMD one) it starts the
engine on that backend (``write_engine``) and, for each count in ``candidates`` (half the processor's
threads, halving down to 1), loads the model with that many threads (Ollama's ``num_thread`` option, which
restarts its llama-server), then times ``RUNS`` requests that read ``REFERENCE_PROMPT`` and write
``OUTPUT_TOKENS`` tokens (``/api/generate``, which reports both speeds) and reads how much CPU the
llama-server used meanwhile (``/proc``). Each prompt starts differently, so nothing is reused from the
engine's cache. A backend other than the build's own counts only when the whole model loads onto the GPU
there (``/api/ps``); otherwise it is skipped. ``choose`` keeps, of the combinations whose time for a
typical request (``REFERENCE_READ`` tokens read, ``REFERENCE_WRITE`` written) is within ``TOLERANCE`` of the
fastest (runs differ by a few percent on their own), the one using the least CPU. It is written into the
engine's unit (``LLAMA_ARG_THREADS`` and the backend's settings), the engine restarts with it and is warmed
again (engine_warmup.py). Then, on the engine as tuned, draft_tuning.py ``tune`` measures each drafting
length of a model that drafts and saves the fastest on the model. The measurements and the engine's version
(``/api/version``) are kept in ``tuning.json`` beside the engine (``record``) for the settings page to show,
also when the drafting part was stopped. A computer with too few threads and one backend keeps its engine
settings; only the drafting is measured there.

``retune_after_update`` (called hourly from local_chat.py ``update_loop``) starts a drafting-only run
(``TuneJob.start(server, draft_only=True)``) when the engine answering is a different version from the one
last tuned, because a new llama.cpp can change the best length. It does not touch the backend or the
threads: those need the engine restarted, which Happy Bot never does on its own (the maintainer's choice,
2026-12-06, local_chat.py); "Tune for this computer" measures everything again. It waits until Happy Bot
is idle, and a chat stops it like any other run.

It runs as the last step of setting up a downloaded model (local_chat.py ``StarterJob``) and when the user
asks ("Tune for this computer" in the engine's settings, ``POST /models/local-engine/tune``). The model
measured is the first in the user's order that the engine serves. Each load takes a while (about 30 s for
18 GB), so a run takes several minutes. A chat started meanwhile stops it (``Stopped``), since the two
would make each other's model reload; on any stop or failure the engine's previous settings are written
back. Only one runs at a time.

``GET /models/local-engine/tune`` reports its progress and the last tuning (``summary``), ``POST`` starts it
(refused while Happy Bot answers); both are merged into the daemon's ``ROUTES``. The job is the daemon's
``engine_tuning``.
"""

from __future__ import annotations

import json
import os
import threading
import time
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.request import Request

from . import draft_tuning, local_chat
from .network import urlopen
from .runtime_paths import write_private_file

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

RUNS = 2
OUTPUT_TOKENS = 64
FULLY_ON_GPU = 0.98  # share of the loaded model in GPU memory (/api/ps size_vram of size) that counts as all of it
REFERENCE_READ = 2000  # tokens read and written in "a typical request", for weighing the two speeds
REFERENCE_WRITE = 200
TOLERANCE = 0.05  # runs of the same setting differ by up to about 5% (measured 2026-11-30)
REQUEST_SECONDS = 600
REFERENCE_PROMPT = ("Here is a list of items: " + ", ".join(
    f"item number {number} is a {('red', 'blue', 'green')[number % 3]} box" for number in range(130))
    + ". Now write a short story about a robot who sorts them.")
RECORD_FILE = "tuning.json"


class Stopped(RuntimeError):
    """The measurement was stopped; the message says why, for the user."""


def candidates(cpu_threads: int) -> list[int]:
    """Thread counts to compare: llama.cpp's default (half the processor's threads), halving down to 1."""
    found, count = [], max(1, cpu_threads // 2)
    while count >= 1:
        found.append(count)
        count //= 2
    return found


def _seconds(result: dict[str, Any]) -> float:
    return REFERENCE_READ / result["read_per_second"] + REFERENCE_WRITE / result["write_per_second"]


def choose(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Of the results whose typical request takes at most ``TOLERANCE`` longer than the fastest, the one using
    the least CPU (fewer threads when that was not measured or ties)."""
    fastest = min(_seconds(result) for result in results)
    near = [result for result in results if _seconds(result) <= fastest * (1 + TOLERANCE)]
    return min(near, key=lambda result: (result.get("cpu_percent") if result.get("cpu_percent") is not None
                                         else float("inf"), result["threads"]))


def _server_pid(location: Path) -> int:
    """The llama-server Happy Bot's engine started last (its command names a file in the engine's folder), or 0.

    The newest by start time: the one replaced when the model was loaded again may still be exiting."""
    newest = (-1, 0)
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            command = (entry / "cmdline").read_bytes().split(b"\0")
            started = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[19])
        except (OSError, IndexError, ValueError):
            continue
        if command and command[0].endswith(b"llama-server") and any(str(location).encode() in part for part in command):
            newest = max(newest, (started, int(entry.name)))
    return newest[1]


def _cpu_seconds(pid: int) -> float:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return 0.0
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def _generate(endpoint: str, model: str, threads: int, prompt: str, tokens: int) -> dict[str, Any]:
    body = {"model": model, "prompt": prompt, "stream": False, "think": False,
            "options": {"num_thread": threads, "num_predict": tokens, "temperature": 0, "seed": 1}}
    request = Request(endpoint + "/api/generate", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=REQUEST_SECONDS) as response:
        return json.load(response)


def fully_on_gpu(endpoint: str) -> bool:
    """Whether the model the engine has loaded is (nearly) all in GPU memory (``/api/ps``)."""
    with urlopen(endpoint + "/api/ps", timeout=10) as response:
        loaded = json.load(response).get("models") or []
    return bool(loaded) and all(item.get("size_vram", 0) >= FULLY_ON_GPU * item.get("size", 1) for item in loaded)


def measure(endpoint: str, model: str, threads: int, location: Path, check: Callable[[], None],
            backend: str = "") -> dict[str, Any] | None:
    """Speeds and CPU use with ``threads``: the best of ``RUNS`` timed requests after loading the model. None
    when ``backend`` is not the build's own and the model did not load wholly onto the GPU there."""
    _generate(endpoint, model, threads, "hi", 1)  # loads the model with this many threads
    if backend and not fully_on_gpu(endpoint):
        return None
    best: dict[str, Any] | None = None
    for _ in range(RUNS):
        check()
        pid = _server_pid(location)
        before, started = _cpu_seconds(pid), time.monotonic()
        reply = _generate(endpoint, model, threads, f"Run {time.time_ns()}. " + REFERENCE_PROMPT, OUTPUT_TOKENS)
        cpu = (_cpu_seconds(pid) - before) / max(time.monotonic() - started, 0.001)
        result = {"backend": backend, "threads": threads,
                  "read_per_second": round(reply["prompt_eval_count"] / (reply["prompt_eval_duration"] / 1e9), 1),
                  "write_per_second": round(reply["eval_count"] / (reply["eval_duration"] / 1e9), 2),
                  "cpu_percent": round(cpu * 100) if pid else None}
        if best is None or result["write_per_second"] > best["write_per_second"]:
            best = result
    assert best is not None
    return best


def record(settings: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The last tuning (``{"model", "backend", "threads", "cpu_threads", "results", "skipped", "at",
    "engine_version"}``, and ``"draft"``, draft_tuning.py ``tune``'s result, for a model that drafts), or None."""
    try:
        return json.loads((local_chat.root(settings) / RECORD_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def engine_version(endpoint: str) -> str:
    """The version of the engine answering at ``endpoint`` (``/api/version``), or "" when it does not say."""
    with urlopen(endpoint + "/api/version", timeout=10) as response:
        return str(json.load(response).get("version") or "")


def summary(found: dict[str, Any]) -> str:
    """What a tuning chose, for the user: the engine's settings (when they were measured) and the drafting."""
    parts = [_engine_summary(found)] if found.get("results") else []
    if found.get("draft"):
        parts.append(draft_tuning.summary(found["draft"]))
    return " ".join(parts) or "This computer has too few CPU threads to tune."


def _engine_summary(found: dict[str, Any]) -> str:
    """One sentence on the engine's settings, against the untuned engine (the build's own backend with the
    most threads)."""
    backend = found.get("backend", "")
    chosen = next((item for item in found["results"]
                   if item["threads"] == found["threads"] and item.get("backend", "") == backend), None)
    own = [item for item in found["results"] if not item.get("backend")] or found["results"]
    untuned = max(own, key=lambda item: item["threads"])
    text = (f"The engine runs on {'Vulkan' if backend == 'vulkan' else 'the graphics driver it came with'} with "
            f"{found['threads']} of this computer's {found['cpu_threads']} CPU threads")
    if chosen and chosen is not untuned and chosen.get("cpu_percent") is not None and untuned.get("cpu_percent"):
        saved = round(100 * (1 - chosen["cpu_percent"] / untuned["cpu_percent"]))
        if saved > 0:
            return text + f": about as fast as before tuning, with {saved}% less CPU."
    return text + ", the best it measured."


class TuneJob:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {"state": "idle"}
        self.worker: threading.Thread | None = None
        self.active = False  # a measurement runs, from the button's worker or from setup's own thread

    def status(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.state)

    def running(self) -> bool:
        with self.lock:
            return self.active

    def start(self, server: "AssistantServer", draft_only: bool = False) -> dict[str, Any]:
        """Start measuring in the background (only the drafting with ``draft_only``); raises ``Stopped`` when
        it cannot start."""
        with self.lock:
            if self.active:
                raise Stopped("The engine is being tuned already.")
            self._begin()
            self.worker = threading.Thread(target=copy_context().run, args=(self._execute, server, draft_only),
                                           daemon=True, name="engine-tuning")
            self.worker.start()
            return dict(self.state)

    def _begin(self) -> None:
        """Mark a measurement as running (with ``lock`` held), so the start's reply already says so."""
        self.active = True
        self.state = {"state": "working", "message": "Preparing to measure", "completed": 0, "total": 0}

    def _progress(self, **changes: Any) -> None:
        with self.lock:
            self.state.update(changes)

    def run(self, server: "AssistantServer") -> dict[str, Any] | None:
        """Measure and apply on the caller's thread (setup's); returns the record, or None when it stopped."""
        with self.lock:
            if self.active:
                return None  # the button started one: that one's result stands
            self._begin()
        return self._execute(server)

    def _execute(self, server: "AssistantServer", draft_only: bool = False) -> dict[str, Any] | None:
        try:
            found = self._measure_and_apply(server, draft_only)
        except (Stopped, OSError, ValueError, KeyError, local_chat.SetupError) as error:
            message = str(error) if isinstance(error, (Stopped, local_chat.SetupError)) else (
                f"The engine could not be measured: {error}")
            self._progress(state="failed", message=message, completed=0, total=0)
            return None
        finally:
            with self.lock:
                self.active = False
        self._progress(state="done", message=summary(found) if found else "This computer has too few CPU threads to tune.",
                       completed=0, total=0)
        return found

    def _measure_and_apply(self, server: "AssistantServer", draft_only: bool = False) -> dict[str, Any] | None:
        endpoint = local_chat.endpoint(server.unit_dir)
        if not endpoint:
            raise Stopped("Happy Bot's local chat engine is not set up.")
        from .local_engine import served_models
        served = served_models(server.settings, endpoint)
        name = next((item for item in server.settings.get("model_order", []) if item in served), served[0] if served else "")
        if not name:
            raise Stopped("No model on Happy Bot's local engine to measure.")
        model = server.settings["models"][name]["model"]
        cpu_threads = os.cpu_count() or 1
        counts = candidates(cpu_threads)
        backends = local_chat.backends(server.unit_dir)

        def check() -> None:
            if server.state.status != "idle":
                raise Stopped("Tuning stopped because Happy Bot was asked something; tune again when it is free.")

        location = local_chat.root(server.settings)
        previous = local_chat.engine_settings(server.unit_dir)
        earlier = record(server.settings) or {}
        if draft_only or (len(counts) < 2 and len(backends) < 2):
            # The engine's settings stay; the last measurement of them is kept with the new drafting.
            kept = earlier if earlier.get("model") == name else {}
            found = {"model": name, "backend": previous["backend"], "threads": previous["threads"],
                     "cpu_threads": cpu_threads, "results": kept.get("results", []), "skipped": kept.get("skipped", [])}
        else:
            found = self._measure_engine(server, endpoint, model, name, location, previous, counts, backends, check)
            found["cpu_threads"] = cpu_threads
        found.update(at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), engine_version=engine_version(endpoint))
        try:
            found["draft"] = draft_tuning.tune(endpoint, model, check, lambda text: self._progress(message=text))
        finally:
            # Kept also when the drafting was stopped: the engine's own settings were already applied.
            write_private_file(location / RECORD_FILE, json.dumps(found, indent=2))
            warmup = getattr(server, "engine_warmup", None)
            if warmup is not None:
                warmup.last = ""  # loads the model as tuned and reads the instructions ahead of a chat
                warmup.request()
        if not found["results"] and not found["draft"]:
            return None
        return found

    def _measure_engine(self, server: "AssistantServer", endpoint: str, model: str, name: str, location: Path,
                        previous: dict[str, Any], counts: list[int], backends: list[str],
                        check: Callable[[], None]) -> dict[str, Any]:
        """Measure every backend and thread count, then restart the engine with the best (``choose``)."""
        results, skipped, total, step = [], [], len(backends) * len(counts), 0
        try:
            for backend in backends:
                check()
                self._switch(server, endpoint, backend)
                label = "Vulkan" if backend == "vulkan" else "the graphics driver it came with"
                for threads in counts:
                    check()
                    self._progress(message=f"Measuring {label} with {threads} CPU threads", completed=step, total=total)
                    step += 1
                    found = measure(endpoint, model, threads, location, check, backend)
                    if found is None:  # not wholly on the GPU there: not worth using
                        skipped.append(backend)
                        step += len(counts) - counts.index(threads) - 1
                        break
                    results.append(found)
            chosen = choose(results)
            self._progress(message="Restarting the engine with the best setting", completed=total, total=total)
            local_chat.pause(server.unit_dir)
            local_chat.write_engine(server.unit_dir, True, threads=chosen["threads"], backend=chosen["backend"])
            local_chat.answering(endpoint, 60)
        except BaseException:
            self._restore(server, endpoint, previous)
            raise
        return {"model": name, "backend": chosen["backend"], "threads": chosen["threads"], "results": results,
                "skipped": skipped}

    def _switch(self, server: "AssistantServer", endpoint: str, backend: str) -> None:
        """Run the engine on ``backend`` (restarting it when that changes); its other settings stay."""
        if local_chat.engine_settings(server.unit_dir)["backend"] == backend and local_chat.answering(endpoint, 1):
            return
        self._progress(message="Starting the engine on " + ("Vulkan" if backend == "vulkan" else "its own graphics driver"))
        local_chat.pause(server.unit_dir)
        local_chat.write_engine(server.unit_dir, True, backend=backend)
        if not local_chat.answering(endpoint, 60):
            raise Stopped("The engine did not start on " + ("Vulkan." if backend == "vulkan" else "its own graphics driver."))

    @staticmethod
    def _restore(server: "AssistantServer", endpoint: str, previous: dict[str, Any]) -> None:
        """Put the engine's settings from before the measurement back (after a stop or failure)."""
        try:
            if local_chat.engine_settings(server.unit_dir) != previous:
                local_chat.pause(server.unit_dir)
                local_chat.write_engine(server.unit_dir, True, **previous)
                local_chat.answering(endpoint, 60)
        except (OSError, local_chat.SetupError):
            pass


def retune_after_update(server: "AssistantServer") -> bool:
    """Start a drafting-only tuning when the engine answering is not the version last tuned; True if started.

    Only after a tuning that recorded its engine version, while Happy Bot is idle and nothing is tuning."""
    found = record(server.settings)
    endpoint = local_chat.endpoint(server.unit_dir)
    if not found or not found.get("engine_version") or not endpoint:
        return False
    tuning = getattr(server, "engine_tuning", None)
    if tuning is None or server.state.status != "idle" or tuning.running():
        return False
    try:
        version = engine_version(endpoint)
    except (OSError, ValueError):
        return False  # the engine is not running; it is checked again later
    if not version or version == found["engine_version"]:
        return False
    try:
        tuning.start(server, draft_only=True)
    except Stopped:
        return False
    return True


Reply = tuple[int, dict[str, Any]]


def tune_status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """``GET /models/local-engine/tune``: the measurement's progress and the last tuning."""
    found = record(server.settings)
    return 200, {"ok": True, **server.engine_tuning.status(), "tuning": found,
                 "summary": summary(found) if found else ""}


def tune(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """``POST /models/local-engine/tune``: start measuring in the background."""
    if server.state.status != "idle":
        return 409, {"ok": False, "error": "Happy Bot is answering; tune the engine when it is free.", "code": "busy"}
    if not local_chat.endpoint(server.unit_dir):
        return 400, {"ok": False, "error": "Happy Bot's local chat engine is not set up.", "code": "invalid"}
    try:
        return 200, {"ok": True, **server.engine_tuning.start(server)}
    except Stopped as error:
        return 409, {"ok": False, "error": str(error), "code": "busy"}


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/models/local-engine/tune"): tune_status,
    ("POST", "/models/local-engine/tune"): tune,
}
