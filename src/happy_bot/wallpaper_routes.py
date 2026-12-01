"""The daemon's wallpaper picker endpoint (wallpaper_catalog.py), merged into its ``ROUTES``.

- ``POST /wallpapers/set`` (``{"target"}``): a click in the chat's wallpaper card (WallpapersCard.qml, from
  the ``wallpaper_choices`` tool in tools/appearance.py) sets that wallpaper. Only a ``target`` that
  ``wallpaper_catalog.allowed`` lists is accepted, so the request can do no more than the click could.
  It runs ``set_wallpaper`` through the tool registry, so a user who switched the appearance tools off
  gets an error rather than a change; the click is the user's consent to that one change, as for an
  instant command (quick_commands.py), and it is written to the action log
  (``permissions.append_audit``). ``set_wallpaper`` checks that the desktop shows it and records the
  previous wallpaper for undo. Replies ``{"ok": true, "message"}``, or ``{"ok": false, "error", "code":
  "invalid"}`` (400) with the reason.

The request blocks while Plasma applies the wallpaper (a second or two).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Callable

from . import wallpaper_catalog

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]


def _invalid(message: str) -> Reply:
    return 400, {"ok": False, "error": message, "code": "invalid"}


def set_wallpaper(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from .permissions import append_audit
    from .tools.catalog import builtin_tools
    from .tools.registry import ToolRegistry

    target = str(body.get("target") or "").strip()
    if not target or not wallpaper_catalog.allowed(target):
        return _invalid("That is not one of the wallpapers on this computer.")
    registry = ToolRegistry(builtin_tools(server.settings.get("agent")))
    if registry.get("set_wallpaper") is None:
        return _invalid("Changing the wallpaper is switched off in Happy Bot's settings.")
    arguments = {"image": target}
    ok, report = registry.run("set_wallpaper", arguments)
    append_audit(server.runtime_dir, {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": "set_wallpaper",
                                      "risk": "change", "arguments": str(arguments)[:2000],
                                      "outcome": "ran from the wallpaper picker" if ok
                                      else "failed from the wallpaper picker"})
    if not ok:
        return _invalid(report)
    return 200, {"ok": True, "message": report}


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("POST", "/wallpapers/set"): set_wallpaper,
}
