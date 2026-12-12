"""Install a chosen starter and test it through the same provider used for chats.

The engine (a pinned Ollama release), its models and its home folder live in one folder, ``root``:
the large-downloads folder the user chose (download_storage.py ``local_chat_folder``). The engine runs
as the user unit ``UNIT``, written by ``engine_service`` with that folder's paths. When the user moves
the large downloads, download_storage.py stops the engine (``pause``), moves the folder and points the
unit at the new place (``relocate``).

The engine's own settings apply to every model it runs and live in its unit (``engine_settings``):
the context size (``OLLAMA_CONTEXT_LENGTH``; ``CONTEXT_WINDOW`` until another is chosen), how long a
model stays loaded after a reply (``OLLAMA_KEEP_ALIVE``, one of ``KEEP_ALIVE``), the memory saver
(``OLLAMA_FLASH_ATTENTION`` with an 8-bit cache, ``OLLAMA_KV_CACHE_TYPE=q8_0``) and the CPU threads of the
llama-server Ollama starts (``LLAMA_ARG_THREADS``, which llama-server reads from its environment; unset,
llama.cpp uses half the processor's threads, which spin needlessly when the model runs on the GPU) and
its GPU backend (``backend``: the build's own, or Ollama's Vulkan backend with integrated GPUs allowed,
``OLLAMA_VULKAN``, ``OLLAMA_LLM_LIBRARY=vulkan``, ``OLLAMA_IGPU_ENABLE``; ``backends`` lists those worth
comparing). engine_tuning.py measures both. Setup sets the context
size suggested for the model it just downloaded (local_engine.py ``plan``); the user changes them in a
model's settings in the setup wizard (local_engine.py ``apply``, which calls ``write_engine``).

When the engine gets stuck, ``stuck`` recognises its error and the chat explains it with a button that
calls ``restart`` (ask_stream.py, model_routes.py ``POST /models/local-engine/restart``). Happy Bot never
restarts it on its own (the maintainer's choice, 2026-12-06): a restart ends any other reply the engine is
giving, so the user decides when. ``serves`` tells whether a configured model runs on this engine, the only
one Happy Bot may restart.

``update_loop`` (a daemon thread) keeps Happy Bot's own engine on the reviewed release once a day
(``UPDATE_SECONDS``), and every ``RETUNE_CHECK_SECONDS`` asks engine_tuning.py ``retune_after_update`` to
measure the drafting again once the engine runs a new version:
``stage_engine_update`` downloads and verifies ``VERSION`` when the unit still starts an older engine
Happy Bot installed, then points the unit at it for the engine's next start, so a chat in progress is not
interrupted. It does nothing under Local only, for a unit Happy Bot did not write, or while setup runs.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
from contextvars import copy_context
from pathlib import Path
from urllib.request import Request

from . import feature_runtime, model_setup, setup_options, user_timers
from .feature_runtime import SetupError
from .network import urlopen
from .runtime_paths import DAEMON_UNIT, write_private_file

VERSION = "0.40.21"
UPDATE_SECONDS = 24 * 3600
RETUNE_CHECK_SECONDS = 3600  # a staged engine runs from its next start, whenever that is
# Sizes and SHA-256 digests published on the pinned Ollama GitHub release.
PACKAGES = {
    "amd64": (1678084821, "cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b"),
    "arm64": (1736527046, "3c1ea88ea926ff2996ded5d2062a4fca3cccde198b2b3997603b10d121a8be67"),
    "amd64-rocm": (1065522926, "84e990b5d562ae4dee488353e5fa3de92e8a4e7ab9da92380b3211598e83c304"),
}
UNIT = "happy-bot-local-chat.service"
# The default desktop tool schemas alone can exceed 15,000 tokens. The engine's context size until the
# user picks another (local_engine.py suggests one from the model and this computer's memory); it is
# kept in the unit, OLLAMA_CONTEXT_LENGTH, so it survives restarts and moves.
CONTEXT_WINDOW = 24576
# How long a model stays loaded after a reply: Ollama's default, an hour, always, or not at all.
KEEP_ALIVE = ("5m", "1h", "-1", "0")
_ENGINE_KEYS = ("OLLAMA_CONTEXT_LENGTH", "OLLAMA_KEEP_ALIVE", "OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE",
                "LLAMA_ARG_THREADS", "OLLAMA_VULKAN", "OLLAMA_LLM_LIBRARY", "OLLAMA_IGPU_ENABLE")
# Ollama ends a reply with "prediction aborted, token repeat limit reached" when the model keeps repeating
# itself. On 2026-12-06 Happy Bot's own engine began ending every request that reused its cached prompt this
# way, while a short new prompt still worked, until the model was loaded afresh. Once can be the model looping
# by itself; either way a restart is the cure the user is offered.
STUCK_SIGNS = ("token repeat limit",)
# How long ``restart`` waits for the engine to answer again, in seconds.
RESTART_SECONDS = 30
# The GPU backends the engine can run on: "" is the build's own (ROCm in the AMD build, CUDA for NVIDIA),
# "vulkan" Ollama's Vulkan backend, with integrated GPUs allowed (Ollama leaves them out under Vulkan).
BACKENDS = ("", "vulkan")


def root(settings=None) -> Path:
    """The local chat folder for ``settings`` (the default folder when there are none)."""
    from . import download_storage
    return download_storage.local_chat_folder(settings)


def packages(amd):
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
    if arch not in ("amd64", "arm64"):
        raise SetupError("Choose an existing local service or an online model on this CPU architecture.")
    return [arch, "amd64-rocm"] if arch == "amd64" and amd else [arch]


def runtime_path(amd, location):
    suffix = "-rocm" if amd and platform.machine() in ("x86_64", "amd64") else ""
    return location / ("ollama-" + VERSION + suffix)


def existing_binary(amd, location):
    private = runtime_path(amd, location) / "bin/ollama"
    return str(private) if private.is_file() else shutil.which("ollama")


def runtime_bytes(amd, location):
    if existing_binary(amd, location):
        return 0
    return sum(PACKAGES[name][0] for name in packages(amd))


def _unpack(archive, stage):
    # Python before 3.14 lacks built-in zstd. Stream the verified tar through
    # the distro decompressor and confine all members and links to staging.
    if hasattr(tarfile, "ZstdError") or "zst" in tarfile.TarFile.OPEN_METH:
        with tarfile.open(archive, "r:zst") as bundle:
            bundle.extractall(stage, filter="data")
    elif shutil.which("zstd"):
        with subprocess.Popen(["zstd", "-dc", str(archive)], stdout=subprocess.PIPE) as decoder:
            with tarfile.open(fileobj=decoder.stdout, mode="r|") as bundle:
                bundle.extractall(stage, filter="data")
            decoder.stdout.close()
            if decoder.wait():
                raise SetupError("Could not unpack the model engine. Retry the download.")
    else:
        raise SetupError("Install zstd in your software manager to unpack the local chat engine.")


def prepare_engine(amd, progress, location, *, managed_only=False):
    private = runtime_path(amd, location) / "bin/ollama"
    if private.is_file():
        return str(private)
    if not managed_only and (binary := shutil.which("ollama")):
        return binary
    location.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = runtime_path(amd, location)
    with tempfile.TemporaryDirectory(dir=location) as tmp:
        stage = Path(tmp) / "runtime"
        stage.mkdir()
        for name in packages(amd):
            size, digest = PACKAGES[name]
            filename = f"ollama-linux-{name}.tar.zst"
            archive = Path(tmp) / filename
            url = f"https://github.com/ollama/ollama/releases/download/v{VERSION}/{filename}"
            feature_runtime.download(
                url,
                archive,
                size,
                digest,
                progress=lambda done: progress("Downloading the chat engine", done, size),
            )
            progress("Unpacking the verified engine", 0, 0)
            _unpack(archive, stage)
            archive.unlink()
        if not os.access(stage / "bin/ollama", os.X_OK):
            raise SetupError("The downloaded engine is missing its executable. Retry setup.")
        try:
            stage.rename(target)
        except OSError:
            # A concurrent setup can finish installing the same verified release first.
            if not os.access(private, os.X_OK):
                raise
    return str(target / "bin/ollama")


def stage_engine_update(server, closing):
    """Point our unit at the reviewed runtime for its next start. Keep active chats running."""
    if not server.manage_units or server.settings["agent"]["local_only"]:
        return ""
    unit = _own_unit(server.unit_dir)
    if not unit or server.local_chat_setup.status()["state"] == "working":
        return ""
    location = root(server.settings)
    original = unit.read_text()
    for previous in location.glob("ollama-*/bin/ollama"):
        match = re.fullmatch(r"ollama-(\d+\.\d+\.\d+)(-rocm)?", previous.parents[1].name)
        command = f"ExecStart={user_timers.quote_exec(str(previous))} serve"
        if not match or command not in original.splitlines():
            continue
        if tuple(map(int, match[1].split("."))) >= tuple(map(int, VERSION.split("."))):
            return ""

        def progress(*_):
            if closing.is_set() or server.settings["agent"]["local_only"]:
                raise SetupError("Engine update paused.")

        binary = prepare_engine(bool(match[2]), progress, location, managed_only=True)
        with server.local_chat_setup.lock:
            progress()
            if unit.read_text() != original or server.local_chat_setup.status()["state"] == "working":
                return ""
            replacement = f"ExecStart={user_timers.quote_exec(binary)} serve"
            write_private_file(unit, original.replace(command + "\n", replacement + "\n"))
            _systemctl("daemon-reload")
        return f"Verified Ollama {VERSION} for the next local chat engine start."
    return ""


def update_loop(server, closing):
    staged = float("-inf")
    while not closing.is_set():
        if time.monotonic() - staged >= UPDATE_SECONDS:
            staged = time.monotonic()
            try:
                message = stage_engine_update(server, closing)
                if message:
                    print(message, flush=True)
            except (OSError, SetupError) as error:
                print(f"Local chat engine update: {error}", flush=True)
        from .engine_tuning import retune_after_update  # it imports this module

        try:
            if retune_after_update(server):
                print("The local chat engine changed version; measuring its drafting again.", flush=True)
        except (OSError, ValueError, KeyError) as error:
            print(f"Local chat engine tuning: {error}", flush=True)
        if closing.wait(RETUNE_CHECK_SECONDS):
            return


def _systemctl(*args):
    ok, message = user_timers.systemctl(*args)
    if not ok:
        raise SetupError(f"Could not configure the local chat service. {message or args[0]}")


def stop_if_unused(unit_dir, previous, current):
    path = unit_dir / UNIT
    if not path.exists() or user_timers.read_setting(path, "X-HappyBot") != "yes":
        return
    host = user_timers.read_setting(path, "Environment").removeprefix("OLLAMA_HOST=")

    def uses_engine(models):
        return any(
            entry["base_url"].rstrip("/").removesuffix("/v1") == "http://" + host for entry in models.values()
        )

    if uses_engine(previous) and not uses_engine(current):
        _systemctl("disable", "--now", UNIT)


def model_loaded(endpoint, model):
    """None means the engine could not report its state."""
    try:
        with urlopen(endpoint + "/api/ps", timeout=2) as response:
            entries = json.load(response)["models"]
        return any(model in (entry.get("model"), entry.get("name")) for entry in entries)
    except (ValueError, KeyError, OSError):
        return None


def acceleration(endpoint, model):
    try:
        with urlopen(endpoint + "/api/ps", timeout=2) as response:
            loaded = json.load(response).get("models", [])
        for entry in loaded:
            if model in (entry.get("model"), entry.get("name")) and isinstance(entry.get("size_vram"), int):
                if entry["size_vram"] > 0:
                    return f"The engine reports {entry['size_vram'] / 1024**3:.1f} GiB loaded on the GPU."
                return "The engine reports that this model ran on the CPU."
    except (ValueError, OSError):
        pass
    return "The engine did not report whether it used the GPU."


def _engine_lines(context=CONTEXT_WINDOW, keep_alive="5m", memory_saver=False, threads=0, backend=""):
    lines = [f"Environment=OLLAMA_CONTEXT_LENGTH={int(context)}\n", f"Environment=OLLAMA_KEEP_ALIVE={keep_alive}\n"]
    if memory_saver:
        lines += ["Environment=OLLAMA_FLASH_ATTENTION=1\n", "Environment=OLLAMA_KV_CACHE_TYPE=q8_0\n"]
    if threads:
        # Read by the llama-server Ollama starts (its --threads); engine_tuning.py measures the value.
        lines.append(f"Environment=LLAMA_ARG_THREADS={int(threads)}\n")
    if backend == "vulkan":
        lines += ["Environment=OLLAMA_VULKAN=1\n", "Environment=OLLAMA_LLM_LIBRARY=vulkan\n",
                  "Environment=OLLAMA_IGPU_ENABLE=1\n"]
    return "".join(lines)


def _unit_text(port, binary, location, engine=None):
    def env(name, value):
        return user_timers.quote_exec(f"{name}={value}").replace("$$", "$")

    return (
        f"[Unit]\nDescription=Happy Bot local chat\nX-HappyBot=yes\nPartOf={DAEMON_UNIT}\n"
        f"[Service]\nEnvironment=OLLAMA_HOST=127.0.0.1:{port}\nEnvironment=OLLAMA_NO_CLOUD=1\n"
        + _engine_lines(**(engine or {})) +
        "Environment=OLLAMA_NUM_PARALLEL=1\nEnvironment=OLLAMA_MAX_LOADED_MODELS=1\n"
        f"Environment={env('HOME', location / 'home')}\nEnvironment={env('OLLAMA_MODELS', location / 'models')}\n"
        f"ExecStart={user_timers.quote_exec(binary)} serve\nRestart=on-failure\nRestartSec=3\nUMask=0077\n"
        f"[Install]\nWantedBy={DAEMON_UNIT}\n"
    )


def _own_unit(unit_dir):
    path = unit_dir / UNIT
    return path if path.exists() and user_timers.read_setting(path, "X-HappyBot") == "yes" else None


def engine_settings(unit_dir):
    """``{"context", "keep_alive", "memory_saver", "threads", "backend"}`` from the engine's unit, defaults where
    unset (``threads`` 0: llama.cpp's own choice, half the processor's threads; ``backend`` one of
    ``BACKENDS``)."""
    found = {}
    path = _own_unit(unit_dir)
    for line in (path.read_text().splitlines() if path else []):
        key, _, value = line.removeprefix("Environment=").partition("=")
        if line.startswith("Environment=") and key in _ENGINE_KEYS:
            found[key] = value
    context = found.get("OLLAMA_CONTEXT_LENGTH", "")
    keep = found.get("OLLAMA_KEEP_ALIVE", "5m")
    threads = found.get("LLAMA_ARG_THREADS", "")
    return {"context": int(context) if context.isdigit() else CONTEXT_WINDOW,
            "keep_alive": keep if keep in KEEP_ALIVE else "5m",
            "memory_saver": found.get("OLLAMA_KV_CACHE_TYPE") == "q8_0",
            "threads": int(threads) if threads.isdigit() else 0,
            "backend": "vulkan" if found.get("OLLAMA_LLM_LIBRARY") == "vulkan" else ""}


def backends(unit_dir):
    """The ``BACKENDS`` worth comparing for the engine in its unit: Vulkan too when its build is the AMD one
    (a ``rocm`` library folder) and ships Ollama's Vulkan backend; otherwise only the build's own."""
    path = _own_unit(unit_dir)
    binary = user_timers.read_setting(path, "ExecStart").split(" ")[0].strip("'\"") if path else ""
    library = Path(binary).parent.parent / "lib" / "ollama" if binary else None
    if library and (library / "vulkan").is_dir() and any(library.glob("rocm*")):
        return list(BACKENDS)
    return [""]


def unit_context(unit_dir):
    """The engine's context size in tokens, from its unit; ``CONTEXT_WINDOW`` when there is none."""
    return engine_settings(unit_dir)["context"]


def endpoint(unit_dir):
    """``http://127.0.0.1:<port>`` of Happy Bot's engine, or ``None`` when it was never set up."""
    path = _own_unit(unit_dir)
    port = user_timers.read_setting(path, "Environment").removeprefix("OLLAMA_HOST=127.0.0.1:") if path else ""
    return f"http://127.0.0.1:{port}" if port.isdigit() else None


def serves(unit_dir, base_url):
    """Whether a model at ``base_url`` (an API root, with or without ``/v1``) runs on Happy Bot's own engine."""
    own = endpoint(unit_dir)
    return bool(own) and base_url.rstrip("/").removesuffix("/v1") == own


def stuck(message):
    """Whether an error the engine reported says it got stuck (``STUCK_SIGNS``)."""
    return any(sign in message.casefold() for sign in STUCK_SIGNS)


def restart(unit_dir):
    """Restart Happy Bot's own engine, which loads the model afresh, and wait until it answers again.

    Raises ``SetupError`` when the engine was never set up, systemd refuses, or it does not answer within
    ``RESTART_SECONDS``. A reply the engine is giving to another chat ends with the restart."""
    if not _own_unit(unit_dir):
        raise SetupError("Happy Bot's local chat engine is not set up.")
    ok, message = user_timers.systemctl("restart", UNIT)
    if not ok:
        raise SetupError(f"Could not restart the local chat engine. {message}".strip())
    if not answering(endpoint(unit_dir), RESTART_SECONDS):
        raise SetupError("The local chat engine did not answer after the restart. Try again in a minute.")


def write_engine(unit_dir, restart, **changes):
    """Change the engine's settings in its unit (``context``, ``keep_alive``, ``memory_saver``, ``threads``,
    ``backend``; the rest stay); start it again when asked (local_engine.py ``apply``, engine_tuning.py)."""
    path = _own_unit(unit_dir)
    if not path:
        raise SetupError("Happy Bot's local chat engine is not set up.")
    engine = {**engine_settings(unit_dir), **{key: value for key, value in changes.items() if value is not None}}
    if engine["keep_alive"] not in KEEP_ALIVE:
        raise SetupError("Choose how long the model stays loaded from the list.")
    lines = [line for line in path.read_text().splitlines(keepends=True)
             if line.removeprefix("Environment=").partition("=")[0] not in _ENGINE_KEYS or not line.startswith("Environment=")]
    at = next(index for index, line in enumerate(lines) if line.startswith("Environment=OLLAMA_NO_CLOUD"))
    lines.insert(at + 1, _engine_lines(**engine))
    write_private_file(path, "".join(lines))
    _systemctl("daemon-reload")
    if restart:
        _systemctl("start", UNIT)


def pause(unit_dir):
    """Stop Happy Bot's engine for a move; whether it was running (so ``relocate`` can start it again)."""
    if not _own_unit(unit_dir) or not user_timers.systemctl("is-active", "--quiet", UNIT)[0]:
        return False
    _systemctl("stop", UNIT)
    return True


def relocate(unit_dir, location, restart):
    """Point Happy Bot's engine unit at ``location`` (its engine, models and home), keeping its port."""
    path = _own_unit(unit_dir)
    if not path:
        return
    port = user_timers.read_setting(path, "Environment").removeprefix("OLLAMA_HOST=127.0.0.1:")
    if not (port.isdigit() and 1024 <= int(port) <= 65535):
        raise SetupError("The saved local chat service has an invalid address.")
    rocm = "-rocm/bin/ollama" in user_timers.read_setting(path, "ExecStart")
    binary = existing_binary(rocm, location)
    if not binary:
        raise SetupError("The local chat engine is not in the new folder. Run local chat setup again.")
    unit = _unit_text(int(port), binary, location, engine_settings(unit_dir))
    if path.read_text() != unit:
        write_private_file(path, unit)
        _systemctl("daemon-reload")
    if restart:
        _systemctl("start", UNIT)


def engine_service(unit_dir, binary, location, context=None, keep_alive=None):
    """Write and (re)start the engine's unit; ``context`` in tokens and ``keep_alive`` (one of ``KEEP_ALIVE``)
    when given, else what it already has. Its other settings (local_engine.py) stay as they are."""
    engine = {**engine_settings(unit_dir), **({"context": context} if context else {}),
              **({"keep_alive": keep_alive} if keep_alive in KEEP_ALIVE else {})}
    location.mkdir(parents=True, exist_ok=True, mode=0o700)
    # The generated unit records the port so existing saved models keep working.
    path = unit_dir / UNIT
    port = 0
    if path.exists():
        if user_timers.read_setting(path, "X-HappyBot") != "yes":
            raise SetupError("A different service already uses Happy Bot’s local chat unit name.")
        host = user_timers.read_setting(path, "Environment").removeprefix("OLLAMA_HOST=127.0.0.1:")
        if host.isdigit() and 1024 <= int(host) <= 65535:
            port = int(host)
        else:
            raise SetupError("The saved local chat service has an invalid address.")
    if not port:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
    for name in ("home", "models"):
        (location / name).mkdir(mode=0o700, exist_ok=True)

    unit = _unit_text(port, binary, location, engine)
    unit_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    changed = not path.exists() or path.read_text() != unit
    if changed:
        write_private_file(path, unit)
        _systemctl("daemon-reload")
    _systemctl("restart" if changed else "start", UNIT)
    endpoint = f"http://127.0.0.1:{port}"
    if answering(endpoint, 15):
        return endpoint
    raise SetupError("The local engine did not start. Retry setup or choose an online service.")


def answering(endpoint, seconds):
    """Whether the engine at ``endpoint`` answers (its version) within ``seconds``."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            with urlopen(endpoint + "/api/version", timeout=1) as reply:
                if json.load(reply).get("version"):
                    return True
        except (ValueError, OSError):
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def pull(endpoint, model, progress, cancelled):
    req = Request(
        endpoint + "/api/pull",
        data=json.dumps({"model": model, "stream": True}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(req, timeout=120) as response:
        while line := response.readline(65537):
            if cancelled():
                raise SetupError("Setup stopped. Retry to continue the model download.")
            if len(line) > 65536:
                raise SetupError("The model registry returned an unreadable progress message. Retry setup.")
            item = json.loads(line)
            if error := item.get("error"):
                raise SetupError(f"Could not download this model. {str(error)[:250]}")
            if item.get("status") == "success":
                return
            progress("Downloading and verifying the model", item.get("completed", 0), item.get("total", 0))
    raise SetupError("The model download ended early. Retry setup to resume it.")


class StarterJob:
    def __init__(self):
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.state = {"state": "idle"}
        self.worker = None

    def status(self):
        with self.lock:
            return dict(self.state)

    def start(self, server, model, *, router=False, specialist=False):
        if router and specialist:
            raise SetupError("Choose one role for this model.")
        options = setup_options.options(server.runtime_dir, chat_folder=root(server.settings))
        choice = next((item for item in options["fitting_models"] if item["model"] == model), None)
        if not choice:
            raise SetupError(
                "This model is no longer suggested for the available memory and disk space. Refresh suggestions."
            )
        if server.settings["agent"]["local_only"] and not (choice.get("downloaded") and
                existing_binary(options["amd_engine"], root(server.settings))):
            raise SetupError("Allow downloads in Privacy first, or choose an existing local model.")
        from .download_storage import starting_download
        with starting_download(server, "models", SetupError), self.lock:
            if self.worker and self.worker.is_alive():
                raise SetupError("Local chat setup is already running.")
            if not server.manage_units:
                raise SetupError("Local chat setup needs the desktop session’s user service manager.")
            self.stop.clear()
            self.state = {
                "state": "working",
                "model": model,
                "message": "Preparing local chat",
                "completed": 0,
                "total": 0,
            }
            self.worker = threading.Thread(
                target=copy_context().run,
                args=(self._run, server, choice, options, router, specialist),
                daemon=True,
                name="local-chat-setup",
            )
            self.worker.start()
            return self.status()

    def _run(self, server, choice, options, router=False, specialist=False):
        offline = server.settings["agent"]["local_only"]

        def cancelled():
            return self.stop.is_set() or (server.settings["agent"]["local_only"] and not offline)

        def progress(message, done=0, total=0):
            if cancelled():
                raise SetupError("Setup stopped. Retry when downloads are allowed.")
            with self.lock:
                self.state.update(message=message, completed=done, total=total)

        model = choice["model"]
        already_enabled = user_timers.systemctl("is-enabled", UNIT)[0]
        started = False
        try:
            progress("Preparing the local chat engine")
            location = root(server.settings)
            fresh = _own_unit(server.unit_dir) is None  # a new engine gets suggested settings; a kept one keeps the user's
            if offline:
                binary = existing_binary(options["amd_engine"], location)
                if not binary or not choice.get("downloaded"):
                    raise SetupError("The local engine and model must be downloaded before offline setup.")
            else:
                binary = prepare_engine(options["amd_engine"], progress, location)
            progress("Starting the local chat engine")
            started = True
            endpoint = engine_service(server.unit_dir, binary, location)
            if not choice.get("downloaded"):
                pull(endpoint, model, progress, cancelled)
            # The context size suggested for this model and this computer's memory (local_engine.py);
            # it is the engine's size for every model it runs, and can be changed in the model's settings.
            from . import local_engine
            context, keep_alive = CONTEXT_WINDOW, None
            try:
                planned = local_engine.plan(endpoint, model, engine_settings(server.unit_dir))
                context = planned["recommended"]
                keep_alive = planned["suggested_keep_alive"] if fresh else None
            except local_engine.EngineError:
                pass
            if specialist and not fresh:
                context = unit_context(server.unit_dir)
            if context != unit_context(server.unit_dir) or (
                    keep_alive and keep_alive != engine_settings(server.unit_dir)["keep_alive"]):
                progress("Setting the context size")
                endpoint = engine_service(server.unit_dir, binary, location, context, keep_alive)
            progress("Testing answers and desktop tools")

            def finish():
                progress("Saving the tested model")
                _systemctl("enable", UNIT)

            job = "none" if specialist else "router" if router else "main"
            result = model_setup.use(
                server, {"model": model, "base_url": endpoint + "/v1", "job": job},
                before_save=finish, runtime_context=context
            )
            if not result["ok"]:
                raise SetupError(result["error"])
            message = (result["message"] + " " + acceleration(endpoint, model)
                       + f" Its context size is {context:,} tokens, suggested for this computer's memory;"
                       " change it in the model's Settings.")
            # Which GPU backend and how many CPU threads the engine needs here (engine_tuning.py), measured once.
            if not specialist:
                progress("Tuning the engine to this computer (several minutes)")
            tuning = getattr(server, "engine_tuning", None)
            found = tuning.run(server) if tuning is not None and not specialist else None
            if found:
                from .engine_tuning import summary
                message += " " + summary(found)
            with self.lock:
                self.state.update(state="done", message=message, completed=0, total=0)
        except Exception as error:
            if (
                started
                and not already_enabled
                and user_timers.read_setting(server.unit_dir / UNIT, "X-HappyBot") == "yes"
            ):
                user_timers.systemctl("disable", "--now", UNIT)
            with self.lock:
                self.state.update(
                    state="failed",
                    message=str(error) or "Setup failed. Try a smaller model.",
                    completed=0,
                    total=0,
                )
