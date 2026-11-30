"""The daemon's Home Assistant routes, for the setup wizard's Home Assistant step (HomeSetup.qml).

The access token never travels back to the page: the view says only whether one is saved
(``has_token``), and a request that leaves ``token`` out (or ``null``) keeps the saved one for the same
address.

- ``GET /home``: the address, whether it is connected (``ready``) and whether Home Assistant's own tools
  are added (``mcp``).
- ``POST /home`` ``{"url", "token", "mcp"}``: check the address and token (home_assistant.py ``check``:
  its name and version come back), then save them (``settings["home"]``). With ``mcp`` true, Home
  Assistant's own MCP server (its "Model Context Protocol Server" integration, at ``/api/mcp``) is also
  added as the tool server ``MCP_SERVER``: on demand, and every call asks the user first, since Happy
  Bot cannot tell which of its tools are risky. ``mcp`` false removes that server again.
- ``POST /home/remove``: forget the address and token, and remove that tool server.
- ``POST /home/setup`` ``{"password"}``: set up Home Assistant on this computer for a user who has none
  (homeassistant_setup.py, in the background: ``HomeAssistantJob``, reported as ``own.job``), then
  connect to it. Refused while another Home Assistant is connected. The password is the user's, for
  signing in to Home Assistant to add devices; Happy Bot does not keep it.
- ``POST /home/own/remove`` ``{"delete_data"}``: stop and remove that Home Assistant, and forget it when
  it was the one connected; its home (devices, history) is kept unless ``delete_data``.

A Home Assistant reached over plain ``http`` across the internet is refused (network.py
``plain_internet_address``): the token would travel unencrypted.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Callable

from . import home_assistant, homeassistant_setup
from .feature_runtime import SetupError
from .network import plain_internet_address
from .settings import SettingsError

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
MCP_SERVER = "home-assistant"
MCP_DESCRIPTION = "Home Assistant's own tools (each use asks first)"


def _mcp_entry(url: str, token: str) -> dict[str, Any]:
    return {"command": "", "args": [], "env": {}, "enabled": True, "read_only": False, "tools": None,
            "url": f"{url}/api/mcp", "headers": {"Authorization": f"Bearer {token}"}, "on_demand": True,
            "approve_each_call": True, "description": MCP_DESCRIPTION}


def _is_ours(entry: dict[str, Any] | None) -> bool:
    return bool(entry) and entry.get("description") == MCP_DESCRIPTION and str(entry.get("url", "")).endswith("/api/mcp")


class HomeAssistantJob:
    """One Home Assistant setup at a time, in the background; ``status`` is what the page shows."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"state": "idle", "step": "", "error": ""}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _set(self, **changes: Any) -> None:
        with self._lock:
            self._state = {**self._state, **changes}

    def start(self, server: "AssistantServer", password: str,
              set_up: Callable[..., dict[str, str]] = homeassistant_setup.set_up) -> None:
        with self._lock:
            if self._state["state"] == "working":
                raise ValueError("Home Assistant is already being set up.")
            self._state = {"state": "working", "step": "", "error": ""}
        threading.Thread(target=self._work, args=(server, password, set_up), daemon=True).start()

    def _work(self, server: "AssistantServer", password: str, set_up: Callable[..., dict[str, str]]) -> None:
        try:
            home = set_up(server.unit_dir, password, lambda step: self._set(step=step))

            def apply(settings: dict[str, Any]) -> None:
                settings["home"] = home
            server.mutate_settings(apply)
            self._set(state="done", step="")
        except Exception as error:  # noqa: BLE001 - the page shows any failure
            self._set(state="failed", step="", error=str(error))


def _own(server: "AssistantServer") -> dict[str, Any]:
    current = homeassistant_setup.state()
    set_up = bool(current.get("port"))
    in_use = set_up and (server.settings.get("home") or {}).get("url") == homeassistant_setup.url(current)
    return {"set_up": set_up, "in_use": in_use, "user": current.get("user", ""),
            "url": homeassistant_setup.url(current) if set_up else "", "job": server.home_job.status()}


def _view(server: "AssistantServer", name: str = "") -> dict[str, Any]:
    home = server.settings.get("home") or dict(home_assistant.DEFAULTS)
    return {"ok": True, "url": home.get("url", ""), "has_token": bool(home.get("token")),
            "ready": home_assistant.ready(server.settings), "name": name,
            "mcp": _is_ours((server.settings.get("tool_servers") or {}).get(MCP_SERVER)), "own": _own(server)}


def status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, _view(server)


def _bad(message: str) -> Reply:
    return 400, {"ok": False, "error": message}


def connect(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    saved = server.settings.get("home") or {}
    try:
        url = home_assistant.validate_home({"url": str(body.get("url") or ""), "token": ""})["url"]
    except home_assistant.HomeError as error:
        return _bad(str(error))
    given = body.get("token")
    token = given.strip() if isinstance(given, str) and given.strip() else (
        saved.get("token", "") if url == saved.get("url") else "")
    if not url or not token:
        return _bad("Give Home Assistant's address and a long-lived access token.")
    if plain_internet_address(url):
        return _bad("That address is plain http over the internet; use https so the token stays private.")
    try:
        found = home_assistant.HomeAssistant(url, token).check()
    except home_assistant.HomeError as error:
        return _bad(str(error))
    wants_mcp = body.get("mcp") is True

    def apply(settings: dict[str, Any]) -> None:
        settings["home"] = {"url": url, "token": token}
        servers = dict(settings.get("tool_servers") or {})
        if wants_mcp and (MCP_SERVER not in servers or _is_ours(servers[MCP_SERVER])):
            servers[MCP_SERVER] = _mcp_entry(url, token)
        elif not wants_mcp and _is_ours(servers.get(MCP_SERVER)):
            servers.pop(MCP_SERVER)
        settings["tool_servers"] = servers

    try:
        server.mutate_settings(apply)
    except SettingsError as error:
        return _bad(str(error))
    return 200, _view(server, found["name"])


def remove(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    def apply(settings: dict[str, Any]) -> None:
        settings["home"] = dict(home_assistant.DEFAULTS)
        servers = dict(settings.get("tool_servers") or {})
        if _is_ours(servers.get(MCP_SERVER)):
            servers.pop(MCP_SERVER)
        settings["tool_servers"] = servers

    try:
        server.mutate_settings(apply)
    except SettingsError as error:
        return _bad(str(error))
    return 200, _view(server)


def set_up_own(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    home = server.settings.get("home") or {}
    if home.get("url") and not (homeassistant_setup.is_set_up() and home["url"] == homeassistant_setup.url()):
        return _bad("Disconnect your current Home Assistant first.")
    password = str(body.get("password") or "")
    if len(password) < homeassistant_setup.MIN_PASSWORD:
        return _bad(f"Choose a password of at least {homeassistant_setup.MIN_PASSWORD} characters for Home Assistant.")
    try:
        server.home_job.start(server, password)
    except ValueError as error:
        return _bad(str(error))
    return 200, _view(server)


def remove_own(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    in_use = _own(server)["in_use"]
    try:
        homeassistant_setup.remove(server.unit_dir, body.get("delete_data") is True)
    except (SetupError, OSError) as error:
        return _bad(str(error))
    if in_use:
        return remove(server, query, body)
    return 200, _view(server)


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/home"): status,
    ("POST", "/home"): connect,
    ("POST", "/home/remove"): remove,
    ("POST", "/home/setup"): set_up_own,
    ("POST", "/home/own/remove"): remove_own,
}
