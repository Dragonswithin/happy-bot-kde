"""``rename_paths``: rename or move several files in one call, after the user has seen the whole list.

The maintainer's rule (2026-12-06, docs/ROADMAP.md, Permission Gate): renaming or moving several files
at once previews the change and asks first. This tool is how a model does that. It takes the complete list of
``{source, destination}`` pairs, so the approval card (``summarize``) can show the old and new names before
anything changes, and its classifier (``classify_renames``) makes two or more renames ``danger``, which the
permission gate always asks about. A single rename is an ordinary ``change``, like ``move_path``.

Each pair is carried out by ``files.move_path``'s own implementation (``files._transfer``), so the safety
rules are the same (system paths, a destination inside the trash, a folder into itself) and each move is
recorded in ``undo_journal`` and can be undone. The list is checked as a whole before the first move
(``check_renames``, run before approval is asked): every source exists, no two files get the same new name,
no destination exists already and no destination is another source in the list (a chain or swap would
depend on the order). If a move then fails part way, the reply lists what was renamed and the error, so
nothing is reported as done that was not.

``permissions.repeated_move`` is the backstop for a model that renames one file at a time with
``move_path`` instead.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .files import TRASH_BY_MOVE, _in_trash, _landing_path, _path, _transfer, classify_transfer
from .project_workspace import PATH_DESCRIPTION
from .registry import RISK_CHANGE, RISK_DANGER, Tool, ToolFailure, ToolResult, object_schema

MAX_RENAMES = 200
# Renames listed on the approval card before "and N more"; the card shows six lines (TranscriptEntry.qml).
CARD_RENAMES = 4


def _pairs(arguments: dict[str, Any]) -> list[tuple[Path, Path]]:
    renames = arguments.get("renames")
    if not isinstance(renames, list) or not renames:
        raise ToolFailure("'renames' must be a list of {source, destination} pairs")
    if len(renames) > MAX_RENAMES:
        raise ToolFailure(f"give at most {MAX_RENAMES} renames in one call")
    pairs = []
    for item in renames:
        if not isinstance(item, dict):
            raise ToolFailure("each rename must be an object with 'source' and 'destination'")
        source = _path(item, "source")
        pairs.append((source, _landing_path(source, _path(item, "destination"))))
    return pairs


def check_renames(arguments: dict[str, Any]) -> None:
    """The whole list is possible and unambiguous; raised before the user is asked."""
    pairs = _pairs(arguments)
    sources = {source for source, _ in pairs}
    if len(sources) != len(pairs):
        raise ToolFailure("a file is listed twice. Give each file once.")
    seen: set[Path] = set()
    for source, landing in pairs:
        if not source.exists() and not source.is_symlink():
            raise ToolFailure(f"{source} does not exist. Check the folder with list_directory.")
        if landing == source:
            raise ToolFailure(f"{source} already has that name. Leave it out of the list.")
        if landing in seen:
            raise ToolFailure(f"two files would both become {landing}. Give each a different name.")
        if landing in sources:
            raise ToolFailure(f"{landing} is also renamed in this list. Rename in two steps, through a temporary name.")
        if landing.exists() or landing.is_symlink():
            raise ToolFailure(f"{landing} already exists. Choose a name that is not taken.")
        if _in_trash(landing):
            raise ToolFailure(TRASH_BY_MOVE.format(path=landing))
        seen.add(landing)


def classify_renames(arguments: dict[str, Any]) -> tuple[str, str]:
    pairs = _pairs(arguments)
    for source, landing in pairs:
        risk, reason = classify_transfer({"source": str(source), "destination": str(landing)}, move=True)
        if risk == RISK_DANGER:
            return risk, reason
    if len(pairs) > 1:
        return RISK_DANGER, f"renames or moves {len(pairs)} files at once"
    return RISK_CHANGE, ""


def summarize_renames(arguments: dict[str, Any]) -> str:
    try:
        pairs = _pairs(arguments)
    except ToolFailure:
        return "Rename several files"
    lines = [f"{source.name} → {landing.name if landing.parent == source.parent else landing}"
             for source, landing in pairs[:CARD_RENAMES]]
    if len(pairs) > CARD_RENAMES:
        lines.append(f"…and {len(pairs) - CARD_RENAMES} more")
    folder = pairs[0][0].parent
    where = f" in {folder}" if all(source.parent == folder for source, _ in pairs) else ""
    return "\n".join([f"Rename {len(pairs)} file{'s' if len(pairs) != 1 else ''}{where}:", *lines])


def rename_paths(arguments: dict[str, Any]) -> ToolResult:
    check_renames(arguments)  # again: the folder may have changed while the user was deciding
    done: list[str] = []
    for source, landing in _pairs(arguments):
        try:
            _transfer({"source": str(source), "destination": str(landing)}, move=True)
        except ToolFailure as error:
            renamed = "; ".join(done) or "nothing"
            raise ToolFailure(f"stopped at {source.name}: {error}. Renamed before that: {renamed}.") from error
        done.append(f"{source.name} → {landing.name if landing.parent == source.parent else landing}")
    listing = "\n".join(done)
    return ToolResult(f"Renamed {len(done)} files:\n{listing}", f"Renamed {len(done)} files.")


def rename_tools() -> list[Tool]:
    path = {"type": "string", "description": PATH_DESCRIPTION}
    pair = {"type": "object", "properties": {"source": path, "destination": {
        "type": "string", "description": "New path, or an existing folder to put it in"}},
        "required": ["source", "destination"], "additionalProperties": False}
    return [Tool(
        "rename_paths", "Rename or move several files or folders in one step. Use this instead of move_path "
        "whenever more than one item changes name or place: the user sees the whole list of old and new names "
        "before anything changes. List every item with its full new path.",
        object_schema({"renames": {"type": "array", "items": pair, "minItems": 1, "maxItems": MAX_RENAMES}},
                      ["renames"]),
        RISK_DANGER, rename_paths, classify=classify_renames, precheck=check_renames, summarize=summarize_renames)]
