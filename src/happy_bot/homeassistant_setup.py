"""Happy Bot's own Home Assistant: set it up for a user who has none, and remove it (Phase 23).

The Home Assistant step's "Set up Home Assistant on this computer" (home_routes.py ``HomeAssistantJob``)
calls ``set_up``; the address and access token it returns become the user's ``home`` settings, so the
home tools reach it like any Home Assistant (home_assistant.py). Nothing here runs until the user
chooses it (the maintainer's choice, 2026-11-30).

- **Program:** Home Assistant's official container image (``IMAGE``, the ``stable`` tag, its digest
  recorded in ``state.json``), run by Podman or Docker (searxng_setup.py ``container_engine``) as the
  user service ``UNIT`` (marked ``X-HappyBot=yes``; ``PartOf`` and wanted by the daemon, like Happy Bot's
  other services). It uses the computer's own network (``--network=host``) so it can find the devices
  on the home network, as Home Assistant's own instructions say.
- **This computer only:** ``configuration.yaml`` (``configuration_text``) makes its web page and API
  listen on 127.0.0.1, on a free port chosen once, from its very first start. Home Assistant 2026.11
  and later take that only as a trial that reverts to every network address after five minutes, so
  ``keep_local`` confirms it over the websocket API, and ``set_up`` refuses to finish otherwise. A
  phone's Home Assistant app cannot reach it unless the user changes that in Home Assistant.
- **Account:** at first start Home Assistant asks for an owner. ``set_up`` answers its onboarding API
  with the user's login name and the password the user typed (they sign in with it to add devices),
  finishes onboarding, and asks for a long-lived access token for Happy Bot
  (home_assistant.py ``long_lived_token``). For a home kept from an earlier setup it signs in to that
  owner with the password instead (Home Assistant's login flow). The password is not stored by Happy Bot.
- **Files:** Home Assistant's configuration and history live in ``folder()``; the container writes them
  as its own user, which under Docker is root, so ``remove(delete_data=True)`` deletes them through the
  container, then the image. ``remove`` alone keeps both, so setting up again brings the home back.
- **Updates:** none automatic: a Home Assistant update can change how a home behaves, and Home
  Assistant tells its user about new versions; ``update`` pulls the newest ``stable`` and restarts it.

Threading: ``set_up``, ``update`` and ``remove`` are serialised by ``LOCK`` and block (a 2 GB download, a
first start of a minute or more); callers run them off request threads.
"""

from __future__ import annotations

import getpass
import json
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import feature_runtime, home_assistant, user_timers
from .feature_runtime import SetupError
from .runtime_paths import DAEMON_UNIT, write_private_file
from .searxng_setup import container_engine

UNIT = "happy-bot-homeassistant.service"
CONTAINER = "happy-bot-homeassistant"
IMAGE = "ghcr.io/home-assistant/home-assistant"
START_SECONDS = 600
MIN_PASSWORD = 8
LOCK = threading.Lock()


def folder() -> Path:
    return feature_runtime.folder().parent / "homeassistant"


def _state_file():
    from .feature_locations import file_path
    return file_path("home", folder().parent / "homeassistant-state.json")


def state() -> dict[str, Any]:
    try:
        saved = json.loads(_state_file().read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(value: dict[str, Any]) -> None:
    folder().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_file(_state_file(), json.dumps(value))


def is_set_up() -> bool:
    return bool(state().get("port"))


def url(current: dict[str, Any] | None = None) -> str:
    return f"http://127.0.0.1:{(current or state())['port']}"


def configuration_text(port: int) -> str:
    return ("# Written by Happy Bot (homeassistant_setup.py): Home Assistant's usual setup, on this computer only.\n"
            "default_config:\n\nhttp:\n  server_host: 127.0.0.1\n"
            f"  server_port: {int(port)}\n")


def unit_text(engine: str, image: str, data: Path) -> str:
    q = user_timers.quote_exec
    return ("[Unit]\nDescription=Happy Bot home automation (Home Assistant)\nX-HappyBot=yes\n"
            f"PartOf={DAEMON_UNIT}\n"
            f"[Service]\nExecStartPre=-{q(engine)} rm -f {CONTAINER}\n"
            f"ExecStart={q(engine)} run --rm --name {CONTAINER} --pull=never --network=host "
            f"-v {q(str(data) + ':/config:Z')} -v /etc/localtime:/etc/localtime:ro {q(image)}\n"
            f"ExecStop={q(engine)} stop -t 30 {CONTAINER}\nRestart=on-failure\nRestartSec=10\n"
            f"[Install]\nWantedBy={DAEMON_UNIT}\n")


def _free_port() -> int:
    for port in range(8123, 8200):  # Home Assistant's usual port first
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _run(command: list[str], seconds: int, problem: str) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SetupError(problem) from error
    if done.returncode:
        raise SetupError(problem)
    return done.stdout


def _pull(engine: str) -> str:
    """Pull the ``stable`` image; the digest it resolved to."""
    _run([engine, "pull", f"{IMAGE}:stable"], 3600, "Home Assistant could not be downloaded. Check the internet "
                                                     "connection and free space (it needs about 2 GB), then try again.")
    out = _run([engine, "image", "inspect", f"{IMAGE}:stable", "--format", "{{range .RepoDigests}}{{println .}}{{end}}"],
               60, "The Home Assistant image could not be checked.")
    for line in out.split():
        if "@sha256:" in line:
            return line.split("@", 1)[1]
    raise SetupError("The Home Assistant image could not be checked.")


def _start(unit_dir: Path, engine: str, current: dict[str, Any]) -> None:
    unit_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = unit_dir / UNIT
    if path.exists() and user_timers.read_setting(path, "X-HappyBot") != "yes":
        raise SetupError("A different service already uses Happy Bot's Home Assistant unit name.")
    write_private_file(path, unit_text(engine, f"{IMAGE}@{current['version']}", folder()))
    user_timers.systemctl("daemon-reload")
    user_timers.systemctl("enable", UNIT)
    ok, message = user_timers.systemctl("restart", UNIT)
    if not ok:
        raise SetupError(f"Home Assistant could not be started: {message}")


def _json(method: str, address: str, body: Any = None, token: str = "", form: bool = False, seconds: float = 30) -> Any:
    data = None
    headers = {"User-Agent": "Happy Bot"}
    if form:
        data = urllib.parse.urlencode(body).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(address, data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=seconds) as response:
        content = response.read()
    return json.loads(content) if content else None


def _wait_for_onboarding(base: str, wait: float) -> list[dict[str, Any]]:
    """Home Assistant's onboarding steps, once it answers (its first start installs things for a while)."""
    deadline = time.monotonic() + wait
    while True:
        try:
            steps = _json("GET", f"{base}/api/onboarding", seconds=10)
            if isinstance(steps, list):
                return steps
        except urllib.error.HTTPError as error:
            if error.code == 404:  # a Home Assistant that finished onboarding no longer offers it
                return [{"step": step, "done": True} for step in ("user", "core_config", "analytics", "integration")]
        except (urllib.error.URLError, OSError, ValueError):
            pass
        if time.monotonic() > deadline:
            raise SetupError("Home Assistant did not start. Try again in a few minutes.")
        time.sleep(3)


def _sign_in(base: str, client_id: str, user: str, password: str) -> str:
    """An authorization code for an existing owner, through Home Assistant's own login flow."""
    flow = _json("POST", f"{base}/auth/login_flow", {"client_id": client_id, "handler": ["homeassistant", None],
                                                      "redirect_uri": f"{base}/?auth_callback=1"})
    done = _json("POST", f"{base}/auth/login_flow/{flow['flow_id']}",
                 {"client_id": client_id, "username": user, "password": password})
    if done.get("type") != "create_entry":
        raise SetupError("Home Assistant did not accept that password for its owner "
                         f"({user}); use the password you chose when it was first set up.")
    return done["result"]


def onboard(base: str, user: str, password: str, wait: float = START_SECONDS) -> str:
    """Create the owner account (or sign in to it, for a home kept from before), finish onboarding, and
    return a long-lived token for Happy Bot."""
    steps = {step.get("step"): step.get("done") for step in _wait_for_onboarding(base, wait)}
    client_id = f"{base}/"
    try:
        code = (_sign_in(base, client_id, user, password) if steps.get("user") else
                _json("POST", f"{base}/api/onboarding/users", {"client_id": client_id, "name": user, "username": user,
                                                               "password": password, "language": "en"})["auth_code"])
        tokens = _json("POST", f"{base}/auth/token", {"grant_type": "authorization_code", "code": code,
                                                      "client_id": client_id}, form=True)
        access = tokens["access_token"]
        for step, body in (("core_config", {}), ("analytics", {}),
                           ("integration", {"client_id": client_id, "redirect_uri": f"{base}/?auth_callback=1"})):
            if not steps.get(step):
                _json("POST", f"{base}/api/onboarding/{step}", body, token=access)
    except SetupError:
        raise
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as error:
        raise SetupError(f"Home Assistant's first setup did not finish: {error}") from error
    try:
        keep_local(base, access, wait)
        return home_assistant.long_lived_token(base, access)
    except (home_assistant.HomeError, OSError) as error:
        raise SetupError(f"Home Assistant's first setup did not finish: {error}") from error


def _local(config: dict[str, Any] | None, port: int) -> bool:
    """Whether a stored web server setting listens on this computer only, on ``port``."""
    if not config or config.get("error"):
        return False
    hosts = config.get("server_host")
    hosts = [hosts] if isinstance(hosts, str) else list(hosts or [])
    return bool(hosts) and all(host in ("127.0.0.1", "::1") for host in hosts) and config.get("server_port") == port


def keep_local(base: str, access: str, wait: float = START_SECONDS) -> None:
    """Make "this computer only" Home Assistant's confirmed web server setting.

    Since 2026.11 Home Assistant takes ``configuration.yaml``'s ``http`` settings only once, as a trial
    it reverts to its built-in default (every network address) unless confirmed within five minutes.
    So it is confirmed here (``http/config/promote``); a home whose trial already reverted is given the
    setting again (``http/config/configure``, which restarts Home Assistant) and confirmed after the
    restart. The ``http`` lines are then taken out of ``configuration.yaml``, which Home Assistant no
    longer reads.
    """
    port = urllib.parse.urlsplit(base).port or 80
    local = {"server_host": ["127.0.0.1"], "server_port": port}
    restarted = False
    with home_assistant.WebSocketSession(base, access) as session:
        config = session.call("http/config")
        if _local(config.get("stable"), port):
            pass  # already confirmed (a home kept from before)
        elif config.get("active_config_type") == "pending" and _local(config.get("pending"), port):
            session.call("http/config/promote")
        else:
            session.call("http/config/configure", config=local)  # Home Assistant restarts to try it
            restarted = True
    if restarted:
        time.sleep(5)
        _wait_for_onboarding(base, wait)
        with home_assistant.WebSocketSession(base, access) as session:
            session.call("http/config/promote")
    with home_assistant.WebSocketSession(base, access) as session:
        if not _local(session.call("http/config").get("stable"), port):
            raise SetupError("Home Assistant would not keep to this computer only, so it was not connected.")
    configuration = folder() / "configuration.yaml"
    if configuration.exists() and "server_host" in configuration.read_text(encoding="utf-8"):
        configuration.write_text("# Written by Happy Bot (homeassistant_setup.py): Home Assistant's usual setup.\n"
                                 "# Its web page listens on this computer only (kept in Home Assistant's own "
                                 "storage).\ndefault_config:\n", encoding="utf-8")


def set_up(unit_dir: Path, password: str, progress: Callable[[str], None] = lambda step: None) -> dict[str, str]:
    """Install, start and onboard Home Assistant on this computer; the ``home`` settings for it."""
    if len(password) < MIN_PASSWORD:
        raise SetupError(f"Choose a password of at least {MIN_PASSWORD} characters for Home Assistant.")
    with LOCK:
        engine = container_engine()
        if not engine:
            raise SetupError("Setting up Home Assistant needs Podman or Docker; install one, then try again.")
        current = state()
        progress("Downloading Home Assistant (about 2 GB)")
        version = _pull(engine)
        # A home kept from before keeps its port: Home Assistant stores it and listens there again.
        port = current.get("port") or current.get("kept_port") or _free_port()
        current = {"port": port, "user": current.get("user") or getpass.getuser(),
                   "version": version, "engine": engine}
        data = folder()
        data.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not (data / "configuration.yaml").exists():
            (data / "configuration.yaml").write_text(configuration_text(current["port"]), encoding="utf-8")
        _save_state(current)
        progress("Starting Home Assistant (its first start takes a few minutes)")
        _start(unit_dir, engine, current)
        progress("Creating your Home Assistant account")
        try:
            token = onboard(url(current), current["user"], password)
        except SetupError:
            # Never leave it running unconfirmed: it would fall back to every network address.
            user_timers.systemctl("stop", UNIT)
            raise
        return {"url": url(current), "token": token}


def update(unit_dir: Path) -> str:
    """Pull the newest ``stable`` Home Assistant and restart it with that version."""
    with LOCK:
        current = state()
        if not current.get("port"):
            raise SetupError("Happy Bot has not set up Home Assistant.")
        engine = current.get("engine") or container_engine()
        current["version"] = _pull(engine)
        _save_state(current)
        _start(unit_dir, engine, current)
        return current["version"]


def running() -> bool:
    ok, _message = user_timers.systemctl("is-active", "--quiet", UNIT)
    return ok


def remove(unit_dir: Path, delete_data: bool = False) -> None:
    """Stop Home Assistant and delete its service; its home (devices, history) only with ``delete_data``."""
    with LOCK:
        current = state()
        path = unit_dir / UNIT
        if path.exists() and user_timers.read_setting(path, "X-HappyBot") == "yes":
            user_timers.systemctl("disable", "--now", UNIT)
            path.unlink()
            user_timers.systemctl("daemon-reload")
        engine = current.get("engine") or container_engine()
        if delete_data and folder().exists():
            if engine and current.get("version"):
                # The container wrote these files as its own user (root under Docker), so it deletes them.
                subprocess.run([engine, "run", "--rm", "-v", f"{folder()}:/config:Z", "--entrypoint", "sh",
                                f"{IMAGE}@{current['version']}", "-c", "rm -rf /config/* /config/.[!.]*"],
                               capture_output=True, timeout=300)
            from .feature_locations import remove_service_data
            remove_service_data("home", folder())
        if delete_data and engine and current.get("version"):
            subprocess.run([engine, "image", "rm", f"{IMAGE}@{current['version']}", f"{IMAGE}:stable"],
                           capture_output=True, timeout=120)  # 2 GB back; kept while the home is kept
        # Kept data remembers the image that wrote it, so deleting it later can still use that image.
        _save_state({} if delete_data else {"user": current.get("user", ""), "removed": True,
                                            "version": current.get("version", ""), "engine": engine,
                                            "kept_port": current.get("port") or current.get("kept_port")})
