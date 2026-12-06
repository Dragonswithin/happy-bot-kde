"""Happy Bot's own Immich: set it up for a user who has none, keep it running and current, and remove it.

The setup wizard's Photo search step offers "Set up Immich for me" (``set_up``) beside connecting an
Immich the user already runs (photo_library.py). Nothing here runs until the user chooses it. Immich is
four containers (the server, its machine-learning service, Valkey and its PostgreSQL), run with Podman
or Docker Compose (``compose_command``) from Immich's official compose file for a tested release
(``COMPOSE_TEMPLATE``, from the ``RELEASE`` assets, read 2026-11-29), changed only where Happy Bot needs:

- its own project and container names (``PROJECT``), so it never touches an Immich the user runs already;
- published on 127.0.0.1 only, on 2283 or another free port kept in ``state.json``;
- the user's picture folders mounted read-only at their own paths and added to Immich as an external
  library, so Immich reads the photos in place: nothing is copied or changed;
- restarts left to its user service ``UNIT`` (``restart: "no"`` in the file).

Its files live in ``<large downloads>/immich`` (download_storage.py; kept in the state, so a later change
of that folder does not move a running database): ``compose.yaml``, ``.env`` (0600: the database password,
random), ``library`` (Immich's ``/data``), ``postgres`` and ``backups``. The machine-learning model goes to
the project's ``model-cache`` volume.

``set_up`` checks memory and space, writes the files, pulls the images, starts the unit and waits for
Immich, then signs up the user's admin account (the email, name and password they chose in the wizard),
signs in, creates Happy Bot's API key with only photo_library.py's ``REQUIRED_PERMISSIONS``, creates the
external library and starts its scan. It returns the ``photos`` settings to save.

Updates (``update``, from ``update_loop`` once a day, acting weekly, as the user chose): the newest Immich
release (GitHub's public release list) replaces the running one after a database backup
(``pg_dumpall``, the last ``BACKUPS_KEPT`` kept); if the new version does not answer within
``START_SECONDS`` the previous one is put back and the backup named, since a database already moved on
may need it. ``remove`` stops and deletes the containers, keeping the photos' folders untouched and,
unless asked, Immich's own data.

Threading: ``set_up``, ``update`` and ``remove`` are serialised by ``LOCK`` and block (image downloads, a
first start of several minutes); callers run them off the request thread (``SetupJob``).
"""

from __future__ import annotations

import gzip
import json
import secrets
import shutil
import socket
import string
import subprocess
import threading
import time
from contextvars import copy_context
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request

from . import download_storage, feature_runtime, photo_library, system_monitor, user_timers
from .feature_runtime import SetupError
from .network import urlopen
from .runtime_paths import write_private_file

RELEASE = "v3.4.2"
PROJECT = "happy-bot-immich"
UNIT = "happy-bot-immich.service"
START_SECONDS = 600  # the first start migrates a new database and loads the model
PULL_SECONDS = 3600
MIN_MEMORY = 4 * 1024**3  # Immich's stated minimum
MIN_FREE = 10 * 1024**3  # images, the model and room for thumbnails
BACKUPS_KEPT = 3
UPDATE_DAYS = 7
RELEASES = "https://api.github.com/repos/immich-app/immich/releases/latest"
LOCK = threading.Lock()

# Immich's official docker-compose.yml for RELEASE, with Happy Bot's changes (see the module docstring).
COMPOSE_TEMPLATE = """\
# Written by Happy Bot from Immich's official compose file ({release}); Happy Bot rewrites it.
name: {project}

services:
  immich-server:
    container_name: {project}-server
    image: ghcr.io/immich-app/immich-server:${{IMMICH_VERSION:-release}}
    volumes:
      - ${{UPLOAD_LOCATION}}:/data
      - /etc/localtime:/etc/localtime:ro
{pictures}    env_file:
      - .env
    ports:
      - '127.0.0.1:{port}:2283'
    depends_on:
      - redis
      - database
    restart: "no"
    healthcheck:
      disable: false

  immich-machine-learning:
    container_name: {project}-machine-learning
    image: ghcr.io/immich-app/immich-machine-learning:${{IMMICH_VERSION:-release}}
    volumes:
      - model-cache:/cache
    env_file:
      - .env
    environment:
      MACHINE_LEARNING_MODEL_REVISION: v2
    restart: "no"
    healthcheck:
      disable: false

  redis:
    container_name: {project}-redis
    image: docker.io/valkey/valkey:9@sha256:418652cfb58ef879d4978c33553735d7147016032d5aefaa14c828e611eb9dfd
    healthcheck:
      test: redis-cli ping | grep -q PONG || exit 1
    restart: "no"

  database:
    container_name: {project}-postgres
    image: ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0@sha256:bcf63357191b76a916ae5eb93464d65c07511da41e3bf7a8416db519b40b1c23
    environment:
      POSTGRES_PASSWORD: ${{DB_PASSWORD}}
      POSTGRES_USER: ${{DB_USERNAME}}
      POSTGRES_DB: ${{DB_DATABASE_NAME}}
      POSTGRES_INITDB_ARGS: '--data-checksums'
    volumes:
      - ${{DB_DATA_LOCATION}}:/var/lib/postgresql/data
    shm_size: 128mb
    restart: "no"
    healthcheck:
      disable: false

volumes:
  model-cache:
"""


def state_path() -> Path:
    from .feature_locations import file_path
    return file_path("photo_service", feature_runtime.folder().parent / "immich-state.json")


def state() -> dict[str, Any]:
    try:
        return json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}


def _save_state(value: dict[str, Any]) -> None:
    state_path().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_private_file(state_path(), json.dumps(value, indent=2))


def compose_command() -> list[str]:
    """How to run Compose here (Podman's or Docker's), or [] when neither is available to this user."""
    candidates = [["podman", "compose"], ["podman-compose"], ["docker", "compose"], ["docker-compose"]]
    for command in candidates:
        if not shutil.which(command[0]):
            continue
        try:
            probe = command + ["version"]
            if subprocess.run(probe, capture_output=True, timeout=20).returncode != 0:
                continue
            if command[0].startswith("docker") and subprocess.run(["docker", "info"], capture_output=True,
                                                                     timeout=20).returncode != 0:
                continue  # installed, but this user may not use it
            return command
        except (OSError, subprocess.TimeoutExpired):
            continue
    return []


def readiness(base: Path | None = None) -> dict[str, Any]:
    """Whether this computer can run Immich: ``{"ok", "problem", "compose"}``."""
    if not compose_command():
        return {"ok": False, "compose": False, "problem": "Immich runs in containers: install Podman with podman-compose "
                "(or Docker with Compose) in your software manager, then try again."}
    if system_monitor.memory_info().get("MemTotal", 0) < MIN_MEMORY:
        return {"ok": False, "compose": True, "problem": "Immich needs at least 4 GB of memory."}
    folder = base or download_storage.data_home()
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    if shutil.disk_usage(folder).free < MIN_FREE:
        return {"ok": False, "compose": True, "problem": "Free at least 10 GB of space for Immich, then try again."}
    return {"ok": True, "compose": True, "problem": ""}


def _port() -> int:
    for port in (2283, 0):
        with socket.socket() as listener:
            try:
                listener.bind(("127.0.0.1", port))
                return listener.getsockname()[1]
            except OSError:
                continue
    raise SetupError("No free port for Immich.")


def compose_text(port: int, pictures: list[str]) -> str:
    mounts = "".join(f"      - {json.dumps(path + ':' + path + ':ro')}\n" for path in pictures)
    return COMPOSE_TEMPLATE.format(release=RELEASE, project=PROJECT, port=port, pictures=mounts)


def env_text(folder: Path, password: str, version: str) -> str:
    return (f"UPLOAD_LOCATION={folder / 'library'}\nDB_DATA_LOCATION={folder / 'postgres'}\n"
            f"IMMICH_VERSION={version}\nDB_PASSWORD={password}\nDB_USERNAME=postgres\nDB_DATABASE_NAME=immich\n")


def _compose(current: dict[str, Any], *args: str, seconds: int = 300, problem: str = "") -> str:
    folder = Path(current["folder"])
    command = current["compose"] + ["-f", str(folder / "compose.yaml"), "--env-file", str(folder / ".env"), *args]
    try:
        done = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SetupError(problem or f"Immich's containers did not respond ({args[0]}).") from error
    if done.returncode:
        last = (done.stderr or done.stdout).strip().splitlines()[-1:] or [""]
        raise SetupError((problem or f"Immich's containers failed ({args[0]}).") + f" {last[0]}".rstrip())
    return done.stdout


def _unit_text(current: dict[str, Any]) -> str:
    q = user_timers.quote_exec
    folder = Path(current["folder"])
    compose = " ".join(q(part) for part in current["compose"])
    files = f"-f {q(str(folder / 'compose.yaml'))} --env-file {q(str(folder / '.env'))}"
    return ("[Unit]\nDescription=Happy Bot photo search (Immich)\nX-HappyBot=yes\n"
            f"[Service]\nWorkingDirectory={q(str(folder))}\n"
            f"ExecStart={compose} {files} up --remove-orphans\nExecStop={compose} {files} down\n"
            "Restart=on-failure\nRestartSec=15\nTimeoutStopSec=120\n[Install]\nWantedBy=default.target\n")


def _start(current: dict[str, Any], unit_dir: Path) -> None:
    unit_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = unit_dir / UNIT
    if path.exists() and user_timers.read_setting(path, "X-HappyBot") != "yes":
        raise SetupError("A different service already uses Happy Bot's Immich unit name.")
    write_private_file(path, _unit_text(current))
    user_timers.systemctl("daemon-reload")
    ok, message = user_timers.systemctl("enable", "--now", UNIT)
    if not ok:
        raise SetupError(f"Immich could not be started: {message}")


def url(current: dict[str, Any] | None = None) -> str:
    return f"http://127.0.0.1:{(current or state())['port']}"


def _wait(address: str, seconds: int = START_SECONDS) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urlopen(address + "/api/server/ping", timeout=5) as response:
                if json.load(response).get("res") == "pong":
                    return
        except (URLError, OSError, ValueError):
            pass
        time.sleep(3)
    raise SetupError("Immich did not start in time. Try again; its first start can take several minutes.")


def _api(address: str, method: str, path: str, body: Any = None, token: str = "") -> Any:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(address + "/api" + path, data=None if body is None else json.dumps(body).encode(),
                      headers=headers, method=method)
    try:
        with urlopen(request, timeout=60) as response:
            content = response.read()
            return json.loads(content) if content else None
    except HTTPError as error:
        with error:
            detail = ""
            try:
                detail = str(json.loads(error.read() or b"{}").get("message") or "")
            except ValueError:
                pass
            raise SetupError(f"Immich refused a setup step ({path}): {detail or error.code}") from error
    except (URLError, OSError, ValueError) as error:
        raise SetupError(f"Immich did not answer during setup: {error}") from error


def _account(address: str, email: str, name: str, password: str, pictures: list[str]) -> str:
    """Create the admin account, Happy Bot's API key and the external library; the key's secret."""
    user = _api(address, "POST", "/auth/admin-sign-up", {"email": email, "name": name, "password": password})
    token = _api(address, "POST", "/auth/login", {"email": email, "password": password})["accessToken"]
    key = _api(address, "POST", "/api-keys", {"name": "Happy Bot photo search",
                                             "permissions": list(photo_library.REQUIRED_PERMISSIONS)}, token)
    if pictures:
        library = _api(address, "POST", "/libraries", {"ownerId": user["id"], "importPaths": pictures,
                                                      "name": "Your pictures (read in place)"}, token)
        _api(address, "POST", f"/libraries/{library['id']}/scan", None, token)
    return key["secret"]


def _password() -> str:
    alphabet = string.ascii_letters + string.digits  # Immich asks for A-Za-z0-9 only
    return "".join(secrets.choice(alphabet) for _ in range(32))


def set_up(unit_dir: Path, settings: dict[str, Any], email: str, name: str, password: str, pictures: list[str],
           progress: Callable[[str], None] = lambda message: None) -> dict[str, Any]:
    """Install and start Immich, create the user's account, and return the ``photos`` settings to save."""
    if "@" not in email or len(password) < 8 or not name.strip():
        raise SetupError("Give an email address, your name and a password of at least 8 characters for your Immich.")
    pictures = [str(Path(p)) for p in pictures if Path(p).is_absolute() and Path(p).is_dir()]
    with LOCK:
        if state().get("folder"):
            raise SetupError("Happy Bot has already set up Immich. Remove it first to set it up again.")
        base = download_storage.data_home() / "happy-bot"
        ready = readiness(base)
        if not ready["ok"]:
            raise SetupError(ready["problem"])
        folder = base / "immich"
        for part in ("library", "postgres", "backups"):
            (folder / part).mkdir(parents=True, exist_ok=True, mode=0o700)
        current = {"folder": str(folder), "port": _port(), "compose": compose_command(), "version": RELEASE,
                   "pictures": pictures, "updated": time.time()}
        (folder / "compose.yaml").write_text(compose_text(current["port"], pictures))
        write_private_file(folder / ".env", env_text(folder, _password(), RELEASE))
        _save_state(current)
        try:
            progress("Downloading Immich (several GB the first time)…")
            _compose(current, "pull", seconds=PULL_SECONDS,
                     problem="Immich could not be downloaded. Check the internet connection and try again.")
            progress("Starting Immich…")
            _start(current, unit_dir)
            _wait(url(current))
            progress("Creating your Immich account…")
            key = _account(url(current), email.strip(), name.strip(), password, pictures)
        except SetupError:
            _stop(unit_dir, current, delete_data=True)
            raise
    progress("Immich is ready. It is now looking at your pictures; that takes a while the first time.")
    return {"enabled": True, "source": "immich", "url": url(current), "api_key": key,
            "library_folder": str(folder / "library")}


def _stop(unit_dir: Path, current: dict[str, Any], delete_data: bool) -> None:
    path = unit_dir / UNIT
    if path.exists() and user_timers.read_setting(path, "X-HappyBot") == "yes":
        user_timers.systemctl("disable", "--now", UNIT)
        path.unlink()
        user_timers.systemctl("daemon-reload")
    if current.get("compose") and current.get("folder") and Path(current["folder"], "compose.yaml").exists():
        try:
            _compose(current, "down", *(["--volumes", "--rmi", "all"] if delete_data else []), seconds=300)
        except SetupError:
            pass
    if delete_data and current.get("folder"):
        from .feature_locations import remove_service_data
        remove_service_data("photo_service", current["folder"])
    state_path().unlink(missing_ok=True)


def remove(unit_dir: Path, delete_data: bool = False) -> None:
    """Stop and remove Happy Bot's Immich. The user's picture folders are never touched; Immich's own data
    (its database, thumbnails and anything uploaded to it) is deleted only with ``delete_data``."""
    with LOCK:
        _stop(unit_dir, state(), delete_data)


def _backup(current: dict[str, Any]) -> Path:
    folder = Path(current["folder"]) / "backups"
    dump = _compose(current, "exec", "-T", "database", "pg_dumpall", "--clean", "--if-exists", "-U", "postgres",
                    seconds=1800, problem="The Immich database could not be backed up, so it was not updated.")
    target = folder / f"immich-{current['version']}-{time.strftime('%Y%m%d-%H%M%S')}.sql.gz"
    with gzip.open(target, "wt") as out:
        out.write(dump)
    for old in sorted(folder.glob("immich-*.sql.gz"))[:-BACKUPS_KEPT]:
        old.unlink()
    return target


def _latest() -> str:
    with urlopen(Request(RELEASES, headers={"Accept": "application/vnd.github+json"}), timeout=30, public=True) as response:
        tag = json.load(response).get("tag_name", "")
    if not tag.startswith("v") or not all(part.isdigit() for part in tag[1:].split(".")):
        raise SetupError("Immich's newest release could not be read.")
    return tag


def _newer(tag: str, than: str) -> bool:
    return tuple(int(x) for x in tag[1:].split(".")) > tuple(int(x) for x in than[1:].split("."))


def _set_version(current: dict[str, Any], version: str) -> None:
    env = Path(current["folder"]) / ".env"
    lines = [f"IMMICH_VERSION={version}" if line.startswith("IMMICH_VERSION=") else line
             for line in env.read_text().splitlines()]
    write_private_file(env, "\n".join(lines) + "\n")


def update(unit_dir: Path, *, force: bool = False) -> str:
    """Move Happy Bot's Immich to the newest release when a week has passed (or ``force``); a sentence."""
    with LOCK:
        current = state()
        if not current.get("folder"):
            return "Happy Bot has not set up Immich."
        if not force and time.time() - current.get("updated", 0) < UPDATE_DAYS * 86400:
            return "Immich was checked this week."
        newest = _latest()
        current["updated"] = time.time()
        if not _newer(newest, current["version"]):
            _save_state(current)
            return f"Immich {current['version']} is the newest release."
        backup = _backup(current)
        previous = current["version"]
        _set_version(current, newest)
        try:
            _compose(current, "pull", seconds=PULL_SECONDS, problem=f"Immich {newest} could not be downloaded.")
            user_timers.systemctl("restart", UNIT)
            _wait(url(current))
        except SetupError as error:
            _set_version(current, previous)
            user_timers.systemctl("restart", UNIT)
            _save_state(current)
            return (f"Immich {newest} did not start, so {previous} was put back. If Immich does not work now, "
                    f"its database from before the update is saved in {backup}. ({error})")
        current["version"] = newest
        _save_state(current)
        return f"Immich was updated to {newest}. Its database from before is saved in {backup}."


def update_loop(unit_dir: Path, closing: threading.Event, report: Callable[[str], None] = print) -> None:
    """Check once a day whether the weekly update is due, until ``closing`` is set."""
    while not closing.wait(86400):
        if state().get("folder"):
            try:
                report(update(unit_dir))
            except (SetupError, OSError, URLError, ValueError) as error:
                report(f"Immich update check failed: {error}")


def status() -> dict[str, Any]:
    """``{"installed", "version", "url", "running", "pictures"}`` for the wizard and ``happy-bot immich status``."""
    current = state()
    if not current.get("folder"):
        return {"installed": False}
    running = user_timers.systemctl("is-active", "--quiet", UNIT)[0]
    return {"installed": True, "version": current.get("version", ""), "url": url(current), "running": running,
            "pictures": current.get("pictures", []), "folder": current["folder"]}


class SetupJob:
    """``set_up`` in the background for the wizard, with its progress (``status``)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {"state": "idle", "message": ""}
        self.worker: threading.Thread | None = None

    def status(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.state)

    def start(self, server: Any, email: str, name: str, password: str, pictures: list[str]) -> dict[str, Any]:
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise SetupError("Immich is already being set up.")
            self.state = {"state": "working", "message": "Checking this computer…"}
            self.worker = threading.Thread(target=copy_context().run,
                                           args=(self._run, server, email, name, password, pictures),
                                           daemon=True, name="immich-setup")
            self.worker.start()
        return self.status()

    def _run(self, server: Any, email: str, name: str, password: str, pictures: list[str]) -> None:
        def progress(message: str) -> None:
            with self.lock:
                self.state["message"] = message

        try:
            photos = set_up(server.unit_dir, server.settings, email, name, password, pictures, progress)
            server.mutate_settings(lambda settings: settings["photos"].update(photos))  # keeps ``folders``
            with self.lock:
                self.state = {"state": "done", "message": "Immich is set up and photo search is on. It is looking at "
                              "your pictures now; photos show up in searches as it finds them."}
        except (SetupError, OSError, ValueError) as error:
            with self.lock:
                self.state = {"state": "failed", "message": str(error)}
