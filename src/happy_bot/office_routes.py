"""The daemon's office routes, for the setup wizard's Office apps step (OfficeSetup.qml).

- ``GET /office``: the chosen suite (``settings["office"]["suite"]``), every suite Happy Bot knows with which
  of its apps are installed (office_apps.py ``installed``), the recommended one, whether Happy Bot can work
  inside the Craft suite (office_craft.py ``available``) and the install job's state.
- ``POST /office`` ``{"suite"}``: choose an installed suite ("" chooses none); saved with the other settings.
  Choosing the Craft suite also adds its apps' own MCP servers as on-demand tool servers (office_craft.py
  ``tool_servers``), so Happy Bot can do everything the apps can; choosing another suite or none takes
  them away again (only the ones Happy Bot added, ``is_craft_server``).
- ``POST /office/install`` ``{"suite"}``: install a suite for this user (office_apps.py ``install_command``:
  Flathub, or the Craft apps' own Flatpak bundles) in a terminal window the user watches
  (tools/shell.py ``run_in_terminal``, outside the command sandbox: it is Happy Bot's own fixed command,
  started by the user's press, and a per-user install writes to the home folder). It runs in the
  background (``InstallJob``); ``GET /office/install`` reports it. Nextcloud Office Desktop has no per-user
  package, so the page links to its download page instead. Under "local only" the install still runs: it
  is software the user asked for, not a question sent to an online service.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Callable

from . import office_apps, office_craft
from .settings import SettingsError

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]


class InstallJob:
    """One office install at a time, in the background; ``status`` is what the page shows."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"state": "idle", "suite": "", "error": ""}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def start(self, server: "AssistantServer", suite_id: str,
              run: Callable[[dict[str, Any], str, bool], str] | None = None) -> dict[str, Any]:
        command = office_apps.install_command(suite_id)
        if not command:
            raise ValueError("Happy Bot cannot install that suite; use its download page")
        with self._lock:
            if self._state["state"] == "working":
                raise ValueError("an install is already running")
            self._state = {"state": "working", "suite": suite_id, "error": ""}
        if run is None:
            from .tools.shell import run_in_terminal
            run = run_in_terminal
        terminal = str((server.settings.get("agent") or {}).get("terminal", ""))
        threading.Thread(target=self._work, args=(run, command, terminal, suite_id), daemon=True).start()
        return self.status()

    def _work(self, run, command: str, terminal: str, suite_id: str) -> None:
        from .tools.registry import ToolFailure
        try:
            run({"command": command}, terminal, False)
            outcome = {"state": "done", "suite": suite_id, "error": ""}
        except ToolFailure as error:
            outcome = {"state": "failed", "suite": suite_id, "error": str(error)[-600:]}
        except Exception as error:  # noqa: BLE001 - the page shows any failure
            outcome = {"state": "failed", "suite": suite_id, "error": str(error)}
        office_craft.cli.cache_clear()
        with self._lock:
            self._state = outcome


def _view(server: "AssistantServer") -> dict[str, Any]:
    suites = office_apps.installed()
    craft = next(item for item in suites if item["id"] == "craft")
    return {"ok": True, "suite": (server.settings.get("office") or {}).get("suite", ""), "suites": suites,
            "recommended": office_apps.RECOMMENDED, "craft_control": craft["complete"] and office_craft.available(),
            "install": server.office_install.status()}


def status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, _view(server)


def save(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    chosen = str(body.get("suite") or "")
    try:
        office = office_apps.validate_office({"suite": chosen})
    except office_apps.OfficeError as error:
        return 400, {"ok": False, "error": str(error)}
    if chosen and not any(item["id"] == chosen and item["installed"] for item in office_apps.installed()):
        return 400, {"ok": False, "error": "That office suite is not installed yet."}
    servers = office_craft.tool_servers() if chosen == "craft" else {}

    def apply(settings: dict[str, Any]) -> None:
        settings["office"] = office
        kept = {name: entry for name, entry in settings.get("tool_servers", {}).items()
                if not office_craft.is_craft_server(name, entry)}
        # A server of the user's own under one of these names stays, and that app is not added.
        settings["tool_servers"] = {**kept, **{name: entry for name, entry in servers.items() if name not in kept}}

    try:
        server.mutate_settings(apply)
    except SettingsError as error:
        return 400, {"ok": False, "error": str(error)}
    return 200, _view(server)


def install(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, **server.office_install.start(server, str(body.get("suite") or ""))}
    except ValueError as error:
        return 400, {"ok": False, "error": str(error)}


def install_status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, **server.office_install.status()}


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/office"): status,
    ("POST", "/office"): save,
    ("POST", "/office/install"): install,
    ("GET", "/office/install"): install_status,
}
