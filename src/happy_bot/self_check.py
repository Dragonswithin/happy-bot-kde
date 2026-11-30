"""The assistant's self-check: is everything it depends on working, and what to do if not.

``run_checks(server)`` returns a list of ``{"name", "ok", "detail", "fix"}``
for ``GET /check`` (Settings → Setup's "Check everything" button and
``happy-bot doctor``). Each check is quick and read-only:

- the active model answers its model list (or is reachable at all);
- each enabled tool server starts and lists its tools;
- the file-search and web-search roles point at tools that exist;
- keyboard control has the desktop's consent saved (the portal restore
  token), so typing into other apps will not ask again;
- the installed panel applet's version matches the daemon's;
- routines' systemd units match the settings, and the daemon has no
  recorded error;
- the offline library, when it is set up, still has its archives, and its last
  background download did not fail (``_library``);
- the helper programs the most-used tools rely on are installed.

``fix`` is a plain sentence the user can act on, never a log path. A check
that cannot run reports itself as failed with the reason; nothing here
changes anything.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__, input_portal, settings as settings_store, user_timers
from .network import is_private_model
from .mcp_client import McpError
from .providers import ProviderError
from .providers.openai_compatible import list_models
from .routines import desired_units

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

APPLET_ID = "io.github.dragonswithin.happybot"
HELPERS = {"gio": "opening files and the trash", "qdbus6": "the clipboard and KDE settings",
           "wpctl": "sound", "nmcli": "networking", "kreadconfig6": "reading KDE settings",
           "notify-send": "notifications and reminders", "tesseract": "reading text in pictures",
           "spectacle": "screenshots", "pactl": "sound devices", "kdeconnect-cli": "the phone",
           "pw-record": "talking to Happy Bot (the microphone)"}


def _check(name: str, ok: bool, detail: str, fix: str = "") -> dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail, "fix": "" if ok else fix}


def _model(settings: dict[str, Any]) -> dict[str, Any]:
    model = settings_store.active_model(settings)
    if model is None:
        return _check("AI model", False, "No model is chosen.", "Add one in the setup wizard's Chat step.")
    if settings.get("agent", {}).get("local_only") and not is_private_model(model):
        return _check("AI model", False, "Local only blocks this service.", "Choose a local model.")
    try:
        offered = list_models(model["base_url"], model.get("api_key", ""), headers=model.get("headers"))
    except ProviderError as error:
        return _check("AI model", False, f"{model['model']} at {model['base_url']} did not answer: {error}",
                      "Start the model service, or check its address and key in the setup wizard's Chat step.")
    listed = any(item["id"] == model["model"] for item in offered)
    return _check("AI model", True, f"{model['model']} answers" + ("" if listed or not offered else
                  " (the service does not list it, which some services do not)"))


def _tool_servers(server: "AssistantServer") -> list[dict[str, Any]]:
    results = []
    for name, entry in sorted(server.settings["tool_servers"].items()):
        if not entry["enabled"]:
            continue
        try:
            count = len(server.mcp.list_tools(name))
            results.append(_check(f"Tool server {name}", True, f"{count} tools"))
        except McpError as error:
            results.append(_check(f"Tool server {name}", False, str(error),
                                  "Check its start command and environment under Settings → Advanced, or switch it off."))
    return results


def _roles(server: "AssistantServer") -> list[dict[str, Any]]:
    results = []
    for role, label in (("file_search", "File search"), ("web_search", "Web search")):
        config = server.settings["roles"].get(role)
        if not config:
            results.append(_check(label, False, "Not set up.",
                                  f"Set it up in the setup wizard's {label} step."))
            continue
        try:
            names = [tool["name"] for tool in server.mcp.list_tools(config["server"])]
        except McpError as error:
            results.append(_check(label, False, str(error), f"Open the setup wizard's {label} step to test or replace this search source."))
            continue
        ok = config["tool"] in names
        results.append(_check(label, ok, f"{config['tool']} from {config['server']}" if ok else
                              f"{config['server']} no longer offers {config['tool']}", f"In the setup wizard's {label} step, pick a working search source."))
    return results


def _applet_version() -> str:
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    try:
        return json.loads((data_home / "plasma/plasmoids" / APPLET_ID / "metadata.json").read_text())["KPlugin"]["Version"]
    except (OSError, ValueError, KeyError):
        return ""


def _routines(server: "AssistantServer") -> dict[str, Any]:
    wanted = set(desired_units(server.settings.get("routines", {})))
    present = set(user_timers.owned_units(server.unit_dir, "routine"))
    if wanted == present:
        return _check("Routines", True, f"{len(wanted)} scheduled or watching")
    return _check("Routines", False, f"{len(wanted - present)} missing, {len(present - wanted)} left over",
                  "Open the Routines page and save any routine again, or restart the assistant.")


def _library(server: "AssistantServer") -> list[dict[str, Any]]:
    from . import offline_library

    library = server.settings.get("library") or {}
    download = server.library_download.progress.snapshot()
    results = []
    if library.get("server"):
        found = offline_library.in_use(library)
        missing = [book for book in library.get("books") or [] if book not in {archive.book for archive in found}]
        where = ", ".join(library.get("folders") or [])
        results.append(_check("Offline library", bool(found) and not missing,
                              f"{len(found)} archive(s) in {where}" if not missing
                              else f"{', '.join(missing)} not found in {where}",
                              "Choose the archives again in the setup wizard's Offline library step."))
    if download["state"] == "failed":
        results.append(_check("Offline library download", False, download["message"],
                              "Try again in the setup wizard's Offline library step; "
                              "it carries on from where it stopped."))
    return results


def run_checks(server: "AssistantServer") -> list[dict[str, Any]]:
    """Every check, in the order a user would fix them (see module docstring)."""
    results = [_model(server.settings), *_tool_servers(server), *_roles(server)]
    allowed = input_portal.consent_saved()
    results.append(_check("Typing into other apps", allowed,
                          "Allowed." if allowed else "Not allowed yet.",
                          "On the Behaviour page, press Allow next to Typing into other apps, then choose "
                          "Allow when Plasma asks."))
    applet = _applet_version()
    results.append(_check("Panel applet", applet == __version__,
                          f"applet {applet or 'not installed'}, assistant {__version__}",
                          "Run the installer again, then restart the panel (log out and in)."))
    results.append(_routines(server))
    results.extend(_library(server))
    missing = [f"{program} ({purpose})" for program, purpose in HELPERS.items() if not shutil.which(program)]
    results.append(_check("Helper programs", not missing, "all installed" if not missing else "missing: " + ", ".join(missing),
                          "Install the missing programs with the system's package manager."))
    error = server.state.last_error
    results.append(_check("Background service", not error, error or "no errors recorded",
                          "Restart the assistant; if it happens again, the message above says what failed."))
    return results
