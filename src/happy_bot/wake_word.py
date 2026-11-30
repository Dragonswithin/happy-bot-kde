"""Hands-free's wake word: the local model that hears "Hey Happy Bot", and the listener that runs it.

Allowed by the maintainer for Phase 25 only (2026-11-30): a small wake-word model on the CPU, downloaded
when the user switches hands-free on and running only while it is on, with nothing sent anywhere.

- **Install** (``install``): Vosk (``PACKAGE``, a speech recogniser's C library with a Python binding) in
  Happy Bot's private feature environment (feature_runtime.py ``install_python_package``), and its small
  English model (``MODEL_URL``, 41 MB, checked against ``MODEL_SHA256``) unpacked into ``model_folder()``.
  ``remove`` deletes the model again.
- **Listening** (``WakeListener``): ``pw-record`` (else ``parecord``) records the default microphone as
  16 kHz mono 16-bit sound into wake_worker.py, which runs in Vosk's environment and prints ``wake`` each
  time it hears the phrase. Vosk is given only the phrase and "anything else", so nothing else said is
  turned into text and no audio is kept. While the microphone is in use the desktop shows its
  microphone indicator. ``on_wake`` is called on the listener's thread; wakes are ignored while
  ``paused()`` says so (a conversation is going on, or Happy Bot is speaking) and for ``REARM_SECONDS``
  after one. If the recorder or worker stops, the listener starts them again after ``RESTART_SECONDS``.

Threading: one reader thread per listener; ``stop`` ends the processes and the thread.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable

from . import feature_runtime
from .feature_runtime import SetupError

PACKAGE = "vosk==0.3.45"
MODEL_NAME = "vosk-model-small-en-us-0.15"
MODEL_URL = f"https://alphacephei.com/vosk/models/{MODEL_NAME}.zip"
MODEL_SIZE = 41205931
MODEL_SHA256 = "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498"
PHRASE = "hey happy bot"
REARM_SECONDS = 3.0
RESTART_SECONDS = 5.0
_log = logging.getLogger(__name__)


def model_folder() -> Path:
    return feature_runtime.folder() / "wake" / MODEL_NAME


def ready() -> bool:
    python = feature_runtime.managed_python(PACKAGE)
    return (model_folder() / "am" / "final.mdl").is_file() and python.is_file() and (python.parent.parent / ".ready").is_file()


def install(progress: Callable[[str], None] = lambda step: None) -> None:
    """Install Vosk and its small English model (a 48 MB download in all); nothing when already there."""
    progress("Installing the wake word listener")
    feature_runtime.install_python_package(PACKAGE)
    if (model_folder() / "am" / "final.mdl").is_file():
        return
    progress("Downloading the wake word model (41 MB)")
    archive = model_folder().parent / f"{MODEL_NAME}.zip"
    feature_runtime.download(MODEL_URL, archive, MODEL_SIZE, MODEL_SHA256)
    try:
        with zipfile.ZipFile(archive) as bundle:
            for name in bundle.namelist():
                if name.startswith("/") or ".." in Path(name).parts or not name.startswith(MODEL_NAME + "/"):
                    raise SetupError("The wake word model was not what was expected.")
            bundle.extractall(model_folder().parent)
    finally:
        archive.unlink(missing_ok=True)


def remove() -> None:
    shutil.rmtree(model_folder(), ignore_errors=True)


def _recorder() -> list[str]:
    if shutil.which("pw-record"):
        return ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", "-"]
    if shutil.which("parecord"):
        return ["parecord", "--rate=16000", "--channels=1", "--format=s16le", "--raw"]
    raise SetupError("Hands-free needs PipeWire's pw-record (or parecord) to hear the microphone.")


class WakeListener:
    """Listens for the wake phrase until ``stop``; see the module docstring."""

    def __init__(self, on_wake: Callable[[], None], paused: Callable[[], bool] = lambda: False,
                 phrase: str = PHRASE, clock: Callable[[], float] = time.monotonic) -> None:
        self._on_wake = on_wake
        self._paused = paused
        self._phrase = phrase
        self._clock = clock
        self._stopping = threading.Event()
        self._processes: list[subprocess.Popen] = []
        self._thread: threading.Thread | None = None
        self._last_wake = float("-inf")

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def heard(self, line: str) -> bool:
        """One line from the worker; True when it starts a conversation."""
        if line.strip() != "wake" or self._paused() or self._clock() - self._last_wake < REARM_SECONDS:
            return False
        self._last_wake = self._clock()
        try:
            self._on_wake()
        except Exception:  # noqa: BLE001 - a failing conversation must not stop the listening
            _log.exception("hands-free conversation failed")
        return True

    def _run_once(self) -> None:
        python = feature_runtime.managed_python(PACKAGE)
        recorder = subprocess.Popen(_recorder(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        worker = subprocess.Popen([str(python), "-I", str(Path(__file__).with_name("wake_worker.py")),
                                   str(model_folder()), self._phrase], stdin=recorder.stdout,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        recorder.stdout.close()  # the worker owns the pipe now
        self._processes = [recorder, worker]
        try:
            for line in worker.stdout:  # type: ignore[union-attr]
                if self._stopping.is_set():
                    break
                self.heard(line)
        finally:
            self._end_processes()

    def _end_processes(self) -> None:
        for process in self._processes:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
        self._processes = []

    def _loop(self) -> None:
        while not self._stopping.is_set():
            try:
                self._run_once()
            except (OSError, SetupError):
                _log.exception("the wake word listener could not run")
            self._stopping.wait(RESTART_SECONDS)

    def start(self) -> None:
        if not ready():
            raise SetupError("The wake word listener is not installed yet.")
        if self.running:
            return
        self._stopping.clear()
        self._thread = threading.Thread(target=self._loop, name="wake-word", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._end_processes()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None
