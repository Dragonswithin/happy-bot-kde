"""Panel tools: see the desktop's panels and move or change one, the way Plasma itself does.

A panel's place and look belong to the running Plasma shell. Its configuration file
(``plasma-org.kde.plasma.desktop-appletsrc``) is the shell's own copy, written from memory: editing it
while the shell runs changes nothing on screen and is overwritten (a model that tried, on 2026-11-29,
also wrote a location number Plasma does not have). So these tools go through the shell's scripting
interface (``evaluateScript`` over DBus, as Plasma's own panel settings do), which changes the panel at
once with no restart:

- ``list_panels`` (``read``): each panel's ``id``, screen, edge (``location``), ``alignment``, ``height``
  (its thickness in pixels), ``floating``, ``hiding`` and how long it is (``lengthMode``), and how many
  widgets it holds.
- ``change_panel`` (``change``): any of those, for the panel named by ``id`` (or the only one). It then
  reads the panel back and reports what Plasma actually shows; a setting that did not take is a failure,
  so the model can never say a panel moved when it did not.

Plasma's scripting values are used as they are (``LOCATIONS``, ``ALIGNMENTS``, ``HIDING``,
``LENGTH_MODES``). The script is built from those checked values and numbers only, never from the
model's text. Calls block for at most ``TIMEOUT`` seconds per script.
"""

from __future__ import annotations

import json
import shutil
import time
from typing import Any

from ..desktop_context import run_command
from .registry import RISK_CHANGE, RISK_READ, Tool, ToolFailure, object_schema

TIMEOUT = 10
LOCATIONS = ("top", "bottom", "left", "right")
ALIGNMENTS = ("left", "center", "right")
HIDING = ("none", "autohide", "dodgewindows", "windowsgobelow")
LENGTH_MODES = ("fill", "fit", "custom")
HEIGHT_RANGE = (16, 200)
_READ = ("var out = []; panels().forEach(function (p) { out.push({id: p.id, screen: p.screen, location: p.location, "
         "alignment: p.alignment, height: p.height, floating: p.floating, hiding: p.hiding, "
         "lengthMode: p.lengthMode, widgets: p.widgets().length}); }); print(JSON.stringify(out));")


def _evaluate(script: str) -> str:
    if not shutil.which("qdbus6"):
        raise ToolFailure("qdbus6 is not installed, so the Plasma shell cannot be reached")
    result = run_command(["qdbus6", "org.kde.plasmashell", "/PlasmaShell", "org.kde.PlasmaShell.evaluateScript", script],
                         timeout=TIMEOUT)
    if not result["ok"]:
        raise ToolFailure("the Plasma shell did not answer: " + (result.get("stderr") or result.get("stdout") or "").strip()[:200])
    return result["stdout"].strip()


def panels() -> list[dict[str, Any]]:
    try:
        found = json.loads(_evaluate(_READ) or "[]")
    except ValueError as error:
        raise ToolFailure("the Plasma shell's answer about its panels could not be read") from error
    return found if isinstance(found, list) else []


def _describe(panel: dict[str, Any]) -> str:
    return (f"panel {panel['id']} on screen {panel['screen']}: {panel['location']} edge, {panel['alignment']}-aligned, "
            f"{panel['height']} px thick, {'floating' if panel['floating'] else 'not floating'}, hiding "
            f"{panel['hiding']}, length {panel['lengthMode']}, {panel['widgets']} widgets")


def list_panels(arguments: dict[str, Any]) -> str:
    found = panels()
    return "\n".join(_describe(panel) for panel in found) if found else "There are no panels."


def _choose(found: list[dict[str, Any]], wanted: Any) -> dict[str, Any]:
    if wanted is None or wanted == "":
        if len(found) == 1:
            return found[0]
        raise ToolFailure("there are several panels; give the id of one (list_panels shows them)")
    match = next((panel for panel in found if str(panel["id"]) == str(wanted)), None)
    if match is None:
        raise ToolFailure(f"there is no panel {wanted}; list_panels shows the panels")
    return match


def change_panel(arguments: dict[str, Any]) -> str:
    found = panels()
    if not found:
        raise ToolFailure("there are no panels")
    panel = _choose(found, arguments.get("panel"))
    changes: dict[str, Any] = {}
    for key, choices in (("location", LOCATIONS), ("alignment", ALIGNMENTS), ("hiding", HIDING),
                         ("lengthMode", LENGTH_MODES)):
        value = arguments.get(key)
        if value is not None:
            if value not in choices:
                raise ToolFailure(f"{key} must be one of {', '.join(choices)}")
            changes[key] = value
    if arguments.get("floating") is not None:
        if not isinstance(arguments["floating"], bool):
            raise ToolFailure("floating must be true or false")
        changes["floating"] = arguments["floating"]
    if arguments.get("height") is not None:
        height = arguments["height"]
        if isinstance(height, bool) or not isinstance(height, int) or not HEIGHT_RANGE[0] <= height <= HEIGHT_RANGE[1]:
            raise ToolFailure(f"height must be a whole number of pixels from {HEIGHT_RANGE[0]} to {HEIGHT_RANGE[1]}")
        changes["height"] = height
    if not changes:
        raise ToolFailure("say what to change: location, alignment, height, floating, hiding or lengthMode")
    assignments = " ".join(f"p.{key} = {json.dumps(value)};" for key, value in changes.items())
    _evaluate(f"panels().forEach(function (p) {{ if (p.id == {int(panel['id'])}) {{ {assignments} }} }});")
    for _ in range(10):  # the shell applies some changes (moving to another edge) a moment later
        after = _choose(panels(), panel["id"])
        if all(after.get(key) == value for key, value in changes.items()):
            return "Done. Plasma now shows " + _describe(after) + "."
        time.sleep(0.2)
    missed = ", ".join(f"{key} is {after.get(key)!r}, not {value!r}" for key, value in changes.items()
                       if after.get(key) != value)
    raise ToolFailure(f"Plasma did not apply all of it: {missed}. Now: {_describe(after)}")


def panel_tools() -> list[Tool]:
    return [
        Tool("list_panels", "List the desktop's panels: which edge each is on, alignment, thickness, floating, "
             "auto-hide and length. Use this before change_panel.",
             object_schema({}, []), RISK_READ, list_panels, summarize=lambda a: "List the panels"),
        Tool("change_panel", "Move a panel to another screen edge or change how it looks or hides, the way Plasma's "
             "own panel settings do; applies at once, with no restart. Never edit Plasma's configuration files for "
             "this. The result says what Plasma shows afterwards.",
             object_schema({
                 "panel": {"type": "string", "description": "The panel's id from list_panels; optional with one panel"},
                 "location": {"type": "string", "enum": list(LOCATIONS), "description": "The screen edge"},
                 "alignment": {"type": "string", "enum": list(ALIGNMENTS)},
                 "height": {"type": "integer", "description": f"Thickness in pixels, {HEIGHT_RANGE[0]} to {HEIGHT_RANGE[1]}"},
                 "floating": {"type": "boolean", "description": "Float the panel away from the screen edge"},
                 "hiding": {"type": "string", "enum": list(HIDING),
                            "description": "none, autohide, dodgewindows (hide when a window covers it) or windowsgobelow"},
                 "lengthMode": {"type": "string", "enum": list(LENGTH_MODES),
                                "description": "fill the whole edge, fit its widgets, or a custom length"},
             }, []),
             RISK_CHANGE, change_panel,
             summarize=lambda a: "Change the panel: " + ", ".join(f"{k} {v}" for k, v in a.items() if k != "panel")),
    ]
