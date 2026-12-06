"""Happy Bot's own picture generator: stable-diffusion.cpp's server and one open image model, sized to the computer.

"Set it up for me" in the setup wizard's Image generation step (PictureSetup.qml, picture_routes.py)
installs, in one background job (``SetupJob``), what the reviewed list offers (picture_catalog.py):

1. stable-diffusion.cpp's ``sd-server`` (MIT) at the list's pinned release: the Vulkan build, so AMD,
   Intel and NVIDIA graphics work with the system's Vulkan driver, or the CPU build on a computer
   without Vulkan; size and SHA-256 from the list; unpacked into ``<folder>/sd-<release>-<build>``;
2. the model the user picked from those offered for this computer's size (``readiness``: every file's
   size and SHA-256 from the list), into ``<folder>/models/<repository>/``. Several can be downloaded;
   the server runs one at a time;
3. the user unit ``UNIT``: the server on ``127.0.0.1`` at a free port, with a random key in
   ``<folder>/api-key`` (0600; ``--api-key-file``, so it is not on the command line) that requests must
   send, the model's sampling settings, its weights unloaded after ``IDLE_SECONDS`` without a picture,
   parts kept in main memory (``--offload-to-cpu``) when the model asks for it or the graphics card has
   less than the model needs, and tiled decoding when the model asks for it. Like the local chat
   engine it starts and stops with the daemon (``PartOf``/``WantedBy``);
4. a test picture, which the wizard shows, and the ``pictures`` settings pointing at it
   (``service`` "local", ``own_server``). Switching models from Make a picture (MakePicture.qml) runs the
   same job with ``test=False``: the server answering is the check, so a downloaded model is ready in
   seconds rather than after a picture.

What is installed is recorded in ``<folder>/installed.json`` (the release, the build and the model's
whole list entry), so restarting, moving and updating never depend on the list still offering it.
picture_updates.py keeps the server at the list's pinned release. ``<folder>`` is the large-downloads
folder's ``pictures`` (download_storage.py ``picture_folder``); moving the large downloads stops the
server (``pause``) and points the unit at the new place (``relocate``). Downloads are refused under
Local only. A failed setup leaves finished downloads in place (a retry skips them) and disables a unit
it started. ``remove`` stops and deletes the unit and, when asked, the downloads. Files from before
models were kept per repository (``models/<file>``) are moved into place rather than downloaded again.
"""

from __future__ import annotations

import ctypes.util
import json
import platform
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time
import zipfile
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.request import Request

from . import feature_runtime, picture_catalog, user_timers
from .feature_runtime import SetupError
from .network import urlopen
from .runtime_paths import DAEMON_UNIT, write_private_file

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

UNIT = "happy-bot-pictures.service"
IDLE_SECONDS = 300
GIB = 1024**3
DOWNLOADS = "https://github.com/leejet/stable-diffusion.cpp/releases/download"
TEST_PROMPT = "A friendly little robot waving hello in a sunny meadow, bright colours, simple cartoon style"


def folder(settings: dict[str, Any] | None = None) -> Path:
    from . import download_storage
    return download_storage.picture_folder(settings)


def _model_path(location: Path, item: dict[str, Any]) -> Path:
    return location / "models" / item["repo"].replace("/", "__") / Path(item["path"]).name


def _present(location: Path, item: dict[str, Any]) -> bool:
    """Whether a model file is in place; one kept by its name alone (before repositories) is moved there."""
    target = _model_path(location, item)
    if target.is_file() and target.stat().st_size == item["bytes"]:
        return True
    legacy = location / "models" / Path(item["path"]).name
    if legacy.is_file() and legacy.stat().st_size == item["bytes"]:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        legacy.rename(target)
        return True
    return False


def model_bytes(entry: dict[str, Any], location: Path) -> int:
    """What is still to download for a model (files already there count as done)."""
    return sum(item["bytes"] for item in entry["files"] if not _present(location, item))


def build_kind() -> str:
    return "vulkan" if _vulkan() else "cpu"


def server_binary(location: Path, release: str, kind: str) -> Path:
    return location / f"sd-{release}-{kind}" / "sd-server"


def _gpu_memory() -> int:
    from . import setup_options, system_monitor
    available = system_monitor.memory_info().get("MemAvailable", 0)
    try:
        return int(setup_options.gpu_plan(system_monitor.gpu_info(for_setup=True), available)[1])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _ram() -> int:
    from . import system_monitor
    return int(system_monitor.memory_info().get("MemTotal", 0))


def _vulkan() -> bool:
    drivers = [Path(base) / "vulkan/icd.d" for base in ("/usr/share", "/etc", "/usr/local/share")]
    return bool(ctypes.util.find_library("vulkan")) and any(d.is_dir() and any(d.glob("*.json")) for d in drivers)


def installed(location: Path) -> dict[str, Any]:
    """``{"release", "build", "model": <list entry>}`` of what is installed, or {}."""
    try:
        record = json.loads((location / "installed.json").read_text())
        picture_catalog._model(record["model"])
        return record if isinstance(record.get("release"), str) and record.get("build") in ("vulkan", "cpu") else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _record(location: Path, release: str, kind: str, entry: dict[str, Any]) -> None:
    location.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_file(location / "installed.json", json.dumps({"release": release, "build": kind, "model": entry}))


def readiness(settings: dict[str, Any] | None, unit_dir: Path, document: dict[str, Any] | None = None) -> dict[str, Any]:
    """What this computer can run: ``{"ok", "problem", "warning", "size", "gpu_gib", "free_gib", "installed",
    "model", "suggestion", "models": [...]}``; each model with its licence, abilities, download size,
    whether it is downloaded and whether it fits (``fits``); ``suggestion``: the list's model for this
    size when the one running is another and it is not downloaded yet."""
    document = document or picture_catalog.catalog()
    location = folder(settings)
    existing = next((p for p in (location, *location.parents) if p.is_dir()), Path.home())
    free = shutil.disk_usage(existing).free
    vulkan, gpu, ram = _vulkan(), _gpu_memory(), _ram()
    size = picture_catalog.size_of(gpu, vulkan)
    memory = (gpu if size != "cpu" else ram) / GIB
    models = []
    for entry in picture_catalog.offered(document, size):
        missing = model_bytes(entry, location)
        models.append({key: entry[key] for key in ("id", "title", "maker", "about", "edits", "licence", "picture")}
                      | {"recommended": size in entry["recommended"], "download_gb": round(missing / 1e9, 1),
                         "downloaded": missing == 0, "fits": entry["memory_gib"] <= memory or entry["offload"]})
    running = running_model(unit_dir)
    best = next((item for item in models if item["recommended"]), None)
    problem = warning = ""
    if platform.machine() not in ("x86_64", "amd64"):
        problem = "Happy Bot's picture generator needs a 64-bit PC (x86_64). Choose an online service instead."
    elif size == "cpu" and ram < 16 * GIB:
        problem = ("This computer has no graphics card Happy Bot can draw with and less than 16 GB of memory. "
                   "Choose an online service instead.")
    elif free < 8 * GIB:
        problem = "There is not enough free space for the picture generator (5 to 30 GB, depending on the model)."
    elif size == "cpu":
        warning = ("No graphics card Happy Bot can draw with was found" + ("" if vulkan else " (no Vulkan driver)")
                   + ", so pictures are drawn by the processor: each one takes several minutes. "
                   "An online service is much faster.")
    return {"ok": not problem, "problem": problem, "warning": warning, "size": size, "gpu_gib": round(gpu / GIB, 1),
            "free_gib": round(free / GIB, 1), "models": models, "installed": _own_unit(unit_dir) is not None,
            "model": running,
            "suggestion": best["id"] if best and running and best["id"] != running and not best["downloaded"] else ""}


def _unzip(archive: Path, stage: Path) -> None:
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            name = member.filename
            if name.startswith("/") or ".." in Path(name).parts:
                raise SetupError("The picture generator's download holds an unsafe file name. Retry setup.")
        bundle.extractall(stage)
    for path in stage.rglob("*"):
        if path.is_file():
            path.chmod(0o755 if path.name.startswith("sd-") or ".so" in path.name else 0o644)


def prepare_server(location: Path, server: dict[str, Any], kind: str, progress: Callable[..., None]) -> Path:
    """The list's ``sd-server`` build, downloaded, checked and unpacked once."""
    binary = server_binary(location, server["release"], kind)
    if binary.is_file():
        return binary
    location.mkdir(mode=0o700, parents=True, exist_ok=True)
    build = server["builds"][kind]
    with tempfile.TemporaryDirectory(dir=location) as tmp:
        archive = Path(tmp) / build["file"]
        feature_runtime.download(f"{DOWNLOADS}/{server['release']}/{build['file']}", archive, build["bytes"], build["sha256"],
                                 progress=lambda done: progress("Downloading the picture generator", done, build["bytes"]))
        stage = Path(tmp) / "server"
        stage.mkdir()
        progress("Unpacking the picture generator", 0, 0)
        _unzip(archive, stage)
        found = next((path for path in stage.rglob("sd-server") if path.is_file()), None)
        if found is None:
            raise SetupError("The picture generator's download has no sd-server program. Retry setup.")
        found.parent.rename(binary.parent)
    return binary


def download_model(location: Path, entry: dict[str, Any], progress: Callable[..., None]) -> None:
    """Each file of a model, downloaded and checked once."""
    for item in entry["files"]:
        if _present(location, item):
            continue
        target = _model_path(location, item)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        feature_runtime.download(f"https://huggingface.co/{item['repo']}/resolve/main/{item['path']}", target,
                                 item["bytes"], item["sha256"],
                                 progress=lambda done, size=item["bytes"], role=item["role"]: progress(
                                     f"Downloading {entry['title']} ({role.replace('-', ' ')})", done, size))


def _unit_path(path: Path) -> str:
    """A path for a unit setting that takes it unquoted (``WorkingDirectory=``): ``%`` doubled, no new lines."""
    text = str(path)
    if "\n" in text or not path.is_absolute():
        raise SetupError("The picture generator's folder has an unusable name. Choose another large-downloads folder.")
    return text.replace("%", "%%")


def _unit_text(port: int, binary: Path, location: Path, entry: dict[str, Any], offload: bool) -> str:
    arguments = [str(binary), "--listen-ip", "127.0.0.1", "--listen-port", str(port),
                 "--api-key-file", str(location / "api-key"), "--model-dir", str(location / "models"),
                 *[part for item in entry["files"] for part in (f"--{item['role']}", str(_model_path(location, item)))],
                 "--steps", str(entry["steps"]), "--cfg-scale", str(entry["cfg"]), "--sampling-method", "euler",
                 "--weight-residency-ttl", str(IDLE_SECONDS), *(["--offload-to-cpu"] if offload else []),
                 *(["--vae-tiling"] if entry["vae_tiling"] else [])]
    command = " ".join(user_timers.quote_exec(part) for part in arguments)
    return (f"[Unit]\nDescription=Happy Bot pictures ({entry['title']})\nX-HappyBot=yes\nX-HappyBot-Model={entry['id']}\n"
            f"PartOf={DAEMON_UNIT}\n"
            f"[Service]\nWorkingDirectory={_unit_path(binary.parent)}\nExecStart={command}\n"
            f"Restart=on-failure\nRestartSec=3\nUMask=0077\n[Install]\nWantedBy={DAEMON_UNIT}\n")


def _systemctl(*args: str) -> None:
    ok, message = user_timers.systemctl(*args)
    if not ok:
        raise SetupError(f"Could not configure the picture generator's service. {message or args[0]}")


def _own_unit(unit_dir: Path) -> Path | None:
    path = unit_dir / UNIT
    return path if path.exists() and user_timers.read_setting(path, "X-HappyBot") == "yes" else None


def _port(unit_dir: Path) -> int:
    path = _own_unit(unit_dir)
    if path:
        found = re.search(r'"?--listen-port"?\s+"?(\d{4,5})', path.read_text())
        if found and 1024 <= int(found.group(1)) <= 65535:
            return int(found.group(1))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def api_key(location: Path) -> str:
    """The server's key (made once, 0600)."""
    path = location / "api-key"
    if not path.is_file():
        location.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private_file(path, secrets.token_urlsafe(32) + "\n")
    return path.read_text().strip()


def write_unit(unit_dir: Path, location: Path, release: str, kind: str, entry: dict[str, Any]) -> bool:
    """Write the unit for this server build and model; True when it changed."""
    if unit_dir.joinpath(UNIT).exists() and not _own_unit(unit_dir):
        raise SetupError("A different service already uses Happy Bot's picture generator unit name.")
    memory = _gpu_memory() if kind == "vulkan" else _ram()
    unit = _unit_text(_port(unit_dir), server_binary(location, release, kind), location, entry,
                      entry["offload"] or memory < entry["memory_gib"] * GIB)
    unit_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = unit_dir / UNIT
    if path.exists() and path.read_text() == unit:
        return False
    write_private_file(path, unit)
    _systemctl("daemon-reload")
    return True


def wait_ready(unit_dir: Path, location: Path, seconds: float = 60) -> str:
    """The running server's address once it answers with its key; raises ``SetupError``."""
    endpoint = f"http://127.0.0.1:{_port(unit_dir)}"
    key = api_key(location)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urlopen(Request(endpoint + "/v1/models", headers={"Authorization": f"Bearer {key}"}), timeout=2) as reply:
                if json.load(reply).get("data"):
                    return endpoint
        except (ValueError, OSError):
            pass
        time.sleep(0.25)
    raise SetupError("The picture generator did not start. Check that your graphics driver supports Vulkan, "
                     "then retry setup.")


def start(unit_dir: Path, location: Path, release: str, kind: str, entry: dict[str, Any]) -> str:
    """Write the unit for ``entry`` and (re)start it; returns the server's address once it answers."""
    changed = write_unit(unit_dir, location, release, kind, entry)
    _systemctl("restart" if changed else "start", UNIT)
    return wait_ready(unit_dir, location)


def pause(unit_dir: Path) -> bool:
    """Stop the server before its folder moves; True when it was running."""
    if not _own_unit(unit_dir):
        return False
    running = user_timers.systemctl("is-active", UNIT)[0]
    if running:
        user_timers.systemctl("stop", UNIT)
    return running


def relocate(unit_dir: Path, location: Path, restart: bool) -> None:
    """Point the unit at the moved folder (download_storage.py), restarting it when asked."""
    record = installed(location)
    if not _own_unit(unit_dir) or not record:
        return
    write_unit(unit_dir, location, record["release"], record["build"], record["model"])
    if restart:
        _systemctl("restart", UNIT)


def running_model(unit_dir: Path) -> str:
    path = _own_unit(unit_dir)
    return user_timers.read_setting(path, "X-HappyBot-Model") if path else ""


def remove(unit_dir: Path, location: Path, delete_downloads: bool) -> None:
    """Stop and delete the unit; with ``delete_downloads`` also the server and models."""
    if _own_unit(unit_dir):
        user_timers.systemctl("disable", "--now", UNIT)
        (unit_dir / UNIT).unlink(missing_ok=True)
        user_timers.systemctl("daemon-reload")
    if delete_downloads and location.is_dir():
        shutil.rmtree(location)


def test_picture(endpoint: str, key: str, side: int = 512) -> bytes:
    """One small picture from the running server (the wizard shows it; updates check with it)."""
    import base64
    body = json.dumps({"prompt": TEST_PROMPT, "size": f"{side}x{side}", "n": 1}).encode()
    request = Request(endpoint + "/v1/images/generations", data=body, method="POST",
                      headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urlopen(request, timeout=1800) as reply:
            data = json.load(reply)
        return base64.b64decode(data["data"][0]["b64_json"])
    except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
        raise SetupError(f"The picture generator started but could not make a test picture: {error}") from error


class SetupJob:
    """Setting up the local generator in the background; ``status`` is
    ``{"state": "idle"|"working"|"done"|"failed", "message", "completed", "total", "picture"}``."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.state: dict[str, Any] = {"state": "idle", "message": ""}
        self.worker: threading.Thread | None = None

    def status(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.state)

    def start(self, server: "AssistantServer", model: str, test: bool = True) -> dict[str, Any]:
        document = picture_catalog.catalog()
        ready = readiness(server.settings, server.unit_dir, document)
        entry = picture_catalog.model(document, model)
        if entry is None or model not in [item["id"] for item in ready["models"]]:
            raise SetupError("Choose one of the picture models offered for this computer.")
        if server.settings["agent"]["local_only"]:
            raise SetupError("Local only is on, so nothing can be downloaded. Turn it off first.")
        if not ready["ok"]:
            raise SetupError(ready["problem"])
        from .download_storage import starting_download
        with starting_download(server, "pictures", SetupError), self.lock:
            if self.worker and self.worker.is_alive():
                raise SetupError("The picture generator is already being set up.")
            if not server.manage_units:
                raise SetupError("Setting up the picture generator needs the desktop session's user service manager.")
            self.stop.clear()
            self.state = {"state": "working", "model": model, "message": "Preparing", "completed": 0, "total": 0}
            self.worker = threading.Thread(target=copy_context().run, args=(self._run, server, document, entry, test),
                                           daemon=True, name="picture-setup")
            self.worker.start()
            return self.status()

    def _run(self, server: "AssistantServer", document: dict[str, Any], entry: dict[str, Any], test: bool = True) -> None:
        def progress(message: str, done: int = 0, total: int = 0) -> None:
            if self.stop.is_set() or server.settings["agent"]["local_only"]:
                raise SetupError("Setup stopped. Retry to continue the downloads.")
            with self.lock:
                self.state.update(message=message, completed=done, total=total)

        already = user_timers.systemctl("is-enabled", UNIT)[0]
        started = False
        try:
            location = folder(server.settings)
            kind = build_kind()
            release = document["server"]["release"]
            prepare_server(location, document["server"], kind, progress)
            download_model(location, entry, progress)
            progress("Starting the picture generator")
            started = True
            endpoint = start(server.unit_dir, location, release, kind, entry)
            _record(location, release, kind, entry)
            sample = None
            if test:
                progress("Making a test picture (the first one takes longest)")
                from . import pictures
                sample = pictures.keep(test_picture(endpoint, api_key(location)),
                                       {"prompt": TEST_PROMPT, "service": "local", "model": entry["id"], "cost": 0})
            _systemctl("enable", UNIT)
            previous = server.settings.get("pictures") or {}

            def change(settings: dict[str, Any]) -> None:
                settings["pictures"] = {**previous, "enabled": True, "service": "local", "url": endpoint,
                                        "api_key": api_key(location), "model": entry["id"], "own_server": True,
                                        "price": 0.0}

            server.mutate_settings(change)
            from .picture_routes import show_start_button
            show_start_button(server)
            with self.lock:
                self.state.update(state="done", completed=0, total=0, picture=sample,
                                  message=f"{entry['title']} is ready. Here is its first picture." if test
                                  else f"{entry['title']} is ready.")
        except Exception as error:  # noqa: BLE001  any failure is reported and the unit left off
            if started and not already and _own_unit(server.unit_dir):
                user_timers.systemctl("disable", "--now", UNIT)
            with self.lock:
                self.state.update(state="failed", completed=0, total=0,
                                  message=str(error) or "Setup failed. Retry, or choose an online service.")
