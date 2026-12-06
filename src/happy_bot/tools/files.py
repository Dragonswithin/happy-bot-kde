"""File tools that change the filesystem: write, create, move, copy and trash.

These are where the user's approval rule bites hardest, so each tool
classifies the specific call (docs/ROADMAP.md, Permission Gate):

- ``danger``: moving something to the trash; replacing the contents of an
  existing file; a move or copy that would land on an existing file; and any
  target under a system path (``shell_risk.SYSTEM_PATHS``).
- ``change``: creating a new file or folder, appending to a file, writing
  identical content, and moves or copies that overwrite nothing.

Writing distinguishes creation, replacement, append and create-or-replace.
A replacement needs an existing file. Legacy ``overwrite: true`` keeps
its create-or-replace behavior. The classifier and handler share the
destination identity so a change at that path invalidates approval.

There is no permanent-delete tool: ``trash_path`` moves to the desktop trash
so a mistake can be undone. Paths may start with ``~``. ``move_path`` refuses
a destination inside a trash folder (``TRASH_BY_MOVE``) and names
``trash_path``: a plain move there would delete without the user's approval
and without the record the trash needs to restore the item.

Every successful change is recorded in ``undo_journal`` with what is needed
to reverse it (``tools/undo.py``); a file about to be replaced is first
copied aside by ``undo_journal.back_up``.
"""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any

from .. import file_replace, file_transfer, undo_journal
from ..desktop_context import run_command
from ..shell_risk import SYSTEM_PATHS
from .. import tool_storage
from .project_workspace import PATH_DESCRIPTION, current_chat, project_path
from .registry import AssessedArguments, RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, ToolResult, object_schema

MAX_WRITE_CHARS = 2_000_000


def _path(arguments: dict[str, Any], name: str) -> Path:
    value = arguments.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ToolFailure(f"'{name}' is required and must be a path")
    return tool_storage.checked_path(Path(os.path.abspath(project_path(value.strip()))))


def _system_reason(path: Path) -> str:
    text = str(path.resolve())
    for root in SYSTEM_PATHS:
        if text == root or text.startswith(root + "/"):
            return f"{path} is a system location"
    return ""


# What move_path answers for a destination inside a trash folder.
TRASH_BY_MOVE = ("{path} is inside the trash. Moving something there deletes it without the record that lets it be "
                 "restored. Use trash_path, which asks the user first.")


def _in_trash(path: Path) -> bool:
    """Whether ``path`` lies in a desktop trash folder: the home trash, or a volume's ``.Trash`` or ``.Trash-UID``."""
    resolved = path.resolve()
    home_trash = (Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "Trash").resolve()
    return (resolved == home_trash or home_trash in resolved.parents
            or any(re.fullmatch(r"\.Trash(?:-\d+)?", part) for part in resolved.parts))


def _landing_path(source: Path, destination: Path) -> Path:
    """Where ``source`` ends up: inside ``destination`` if that is an existing folder."""
    return destination / source.name if destination.is_dir() else destination


def _destination_stamp(path):
    try:
        return file_replace.stamp(path.lstat())
    except FileNotFoundError:
        return None


def write_mode(arguments: dict[str, Any]) -> str:
    if "mode" in arguments:
        mode = arguments["mode"]
        if mode not in ("create", "replace", "append", "upsert"):
            raise ToolFailure("Choose create, replace, append, or upsert as the write mode.")
        if (arguments.get("append") and mode != "append"
                or arguments.get("overwrite") and mode not in ("replace", "upsert")):
            raise ToolFailure("The write mode conflicts with the supplied append or overwrite flag.")
        return mode
    if arguments.get("append"):
        return "append"
    return "upsert" if arguments.get("overwrite") else "create"


def _missing_replacement(path: Path) -> ToolFailure:
    reason = f"Cannot replace {path}: it does not exist. No file was created."
    chat = current_chat.get()
    if chat is not None and chat.workspace:
        candidate = project_path(path.name)
        if candidate != path and tool_storage.checked_path(candidate).is_file():
            return ToolFailure(f"{reason} The selected project contains {candidate}. "
                               f"If that is the requested file, pass its relative name {path.name!r}.")
    return ToolFailure(reason + " Use list_directory or search_project to locate the intended file.")


def _check_write(arguments: dict[str, Any]) -> None:
    if write_mode(arguments) == "replace":
        path = _path(arguments, "path")
        if _destination_stamp(path) is None:
            raise _missing_replacement(path)


def _write_summary(arguments: dict[str, Any]) -> str:
    action = {"create": "Create", "replace": "Replace", "append": "Append to", "upsert": "Write"}[write_mode(arguments)]
    path = _path(arguments, "path") if arguments.get("path") else "a file"
    return f"{action} {path}"


def classify_write(arguments: dict[str, Any]) -> tuple[str, str]:
    path = _path(arguments, "path")
    stamp = _destination_stamp(path)
    if isinstance(arguments, AssessedArguments):
        arguments.destination_stamp = stamp
        arguments.destination_checked = True
    reason = _system_reason(path)
    if reason:
        return RISK_DANGER, reason
    if write_mode(arguments) in ("replace", "upsert") and stamp is not None:
        return RISK_DANGER, f"replaces the contents of the existing file {path}"
    return RISK_CHANGE, ""


def write_text_file(arguments: dict[str, Any]) -> str:
    path = _path(arguments, "path")
    content = arguments.get("content")
    if not isinstance(content, str):
        raise ToolFailure("'content' is required and must be text")
    if len(content) > MAX_WRITE_CHARS:
        raise ToolFailure("the content is too large to write in one call")
    if path.is_dir():
        raise ToolFailure(f"{path} is a folder")
    mode = write_mode(arguments)
    append = mode == "append"
    if isinstance(arguments, AssessedArguments):
        if not arguments.destination_checked:
            raise ToolFailure("The file could not be assessed. Try the request again.")
        expected = arguments.destination_stamp
    else:
        expected = _destination_stamp(path)
    existed = expected is not None
    if mode == "replace" and not existed:
        raise _missing_replacement(path)
    if mode == "create" and existed:
        raise ToolFailure(f"{path} already exists. Use mode='replace' to replace it or mode='append' to add to it.")
    if existed and not stat.S_ISREG(expected[2]):
        raise ToolFailure("Choose a regular file to write.")
    backup = ""
    previous_size = 0
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        if not existed:
            flags |= os.O_CREAT | os.O_EXCL
        if append:
            flags |= os.O_APPEND
        with os.fdopen(os.open(path, flags, 0o666), "w", encoding="utf-8") as handle:
            fd = handle.fileno()
            fcntl.flock(fd, fcntl.LOCK_EX)
            current = os.fstat(fd)
            if existed:
                if file_replace.stamp(current) != expected:
                    raise ToolFailure("The file changed after it was checked. Nothing was written.")
                previous_size = current.st_size
                if not append:
                    backup = undo_journal.back_up(path)
                    with file_replace.exclusive_access(fd):
                        if _destination_stamp(path) != expected or file_replace.stamp(os.fstat(fd)) != expected:
                            raise ToolFailure("The file changed after it was checked. Nothing was written.")
                        os.ftruncate(fd, 0)
                        handle.write(content)
                        handle.flush()
            if not existed or append:
                handle.write(content)
    except OSError as error:
        raise ToolFailure(f"could not write {path}: {error.strerror or error}") from error
    action = "Appended to" if append and existed else "Replaced" if existed else "Created"
    if append and existed:
        undo_journal.record("file_appended", f"Appended to {path}", {"path": str(path), "size": previous_size})
    elif existed:
        undo_journal.record("file_replaced", f"Replaced the contents of {path}", {"path": str(path), "backup": backup})
    else:
        undo_journal.record("file_created", f"Created {path}", {"path": str(path)})
    return ToolResult(f"{action} {path} ({len(content)} characters).", f"{action} {path.name}.")


def classify_edit(arguments: dict[str, Any]) -> tuple[str, str]:
    classify_write(arguments)  # keep the file identity seen when this edit was proposed
    before = arguments.get("old_text")
    after = arguments.get("new_text")
    if isinstance(before, str) and isinstance(after, str):
        return RISK_DANGER, f"Replace this passage:\n{before[:300]}\nWith:\n{after[:300]}"
    return RISK_DANGER, "edits an existing file"


def edit_text_file(arguments: dict[str, Any]) -> str:
    """Replace one unambiguous literal using the same assessed write and undo path as a full replacement."""
    if arguments.get("mode", "replace") != "replace":
        raise ToolFailure("A passage edit only supports replace. Give old_text and new_text.")
    path = _path(arguments, "path")
    before, after = arguments.get("old_text"), arguments.get("new_text")
    if not isinstance(before, str) or not before or not isinstance(after, str):
        raise ToolFailure("Give the exact old_text and its new_text.")
    if isinstance(arguments, AssessedArguments) and not arguments.destination_checked:
        raise ToolFailure("The file could not be assessed. Try the request again.")
    expected = arguments.destination_stamp if isinstance(arguments, AssessedArguments) else _destination_stamp(path)
    if not expected or not stat.S_ISREG(expected[2]):
        raise ToolFailure("Choose an existing regular text file.")
    # Read without newline translation so bytes outside the edit survive exactly.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as source:
        if file_replace.stamp(os.fstat(source.fileno())) != expected:
            raise ToolFailure("The file changed. Read it again before editing.")
        raw = source.read(MAX_WRITE_CHARS * 4 + 1)
    if len(raw) > MAX_WRITE_CHARS * 4 or b"\0" in raw:
        raise ToolFailure("Choose a UTF-8 text file within the text editing limit.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ToolFailure("This file is not UTF-8 text.") from error
    start = text.find(before)
    if start < 0 or text.find(before, start + 1) >= 0:
        raise ToolFailure("The old text must match exactly once. Read the file and include more surrounding text.")
    change = AssessedArguments(path=str(path), overwrite=True, content=text[:start] + after + text[start + len(before):])
    change.destination_stamp = expected
    change.destination_checked = True
    return write_text_file(change)


def _directory_identity(path: Path):
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return (path, info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None


def classify_make_directory(arguments: dict[str, Any]) -> tuple[str, str]:
    path = _path(arguments, "path")
    if isinstance(arguments, AssessedArguments):
        arguments.existing_directory = _directory_identity(path)
        if arguments.existing_directory is not None:
            return RISK_READ, f"{path} is already a folder."
    reason = _system_reason(path)
    return (RISK_DANGER, reason) if reason else (RISK_CHANGE, "")


def make_directory(arguments: dict[str, Any]) -> str:
    path = _path(arguments, "path")
    if isinstance(arguments, AssessedArguments) and arguments.existing_directory is not None:
        # This call was allowed as a read. It must never reach mkdir, even if the name changed hands.
        if _directory_identity(path) != arguments.existing_directory:
            raise ToolFailure(f"{path} is no longer the existing folder that was checked. Nothing was created.")
        return f"{path} already exists."
    if path.is_dir():
        return f"{path} already exists."
    topmost = path
    while not topmost.parent.exists():
        topmost = topmost.parent
    try:
        path.mkdir(parents=True)
    except OSError as error:
        raise ToolFailure(f"could not create {path}: {error.strerror or error}") from error
    undo_journal.record("folder_created", f"Created folder {path}", {"path": str(path), "topmost": str(topmost)})
    return f"Created folder {path}."


def classify_transfer(arguments: dict[str, Any], *, move: bool = False) -> tuple[str, str]:
    source = _path(arguments, "source")
    landing = _landing_path(source, _path(arguments, "destination"))
    stamp = file_transfer.identity(landing)
    if isinstance(arguments, AssessedArguments):
        arguments.destination_checked = True
        arguments.destination_stamp = (landing, stamp)
    for candidate in (landing, source) if move or arguments.get("_move") else (landing,):
        reason = _system_reason(candidate)
        if reason:
            return RISK_DANGER, reason
    if arguments.get("overwrite") and stamp is not None and landing != source:
        return RISK_DANGER, f"replaces the existing {'folder' if landing.is_dir() else 'file'} {landing}"
    return RISK_CHANGE, ""


def _transfer(arguments: dict[str, Any], move: bool) -> str:
    source = _path(arguments, "source")
    landing = _landing_path(source, _path(arguments, "destination"))
    tool_storage.checked_path(source, tree=source.is_dir())
    tool_storage.checked_path(landing, tree=landing.is_dir())
    if not source.exists() and not source.is_symlink():
        raise ToolFailure(f"{source} does not exist")
    if landing == source:
        raise ToolFailure("the source and destination are the same")
    if move and _in_trash(landing):
        raise ToolFailure(TRASH_BY_MOVE.format(path=landing))
    if isinstance(arguments, AssessedArguments):
        if not arguments.destination_checked or arguments.destination_stamp[0] != landing:
            raise ToolFailure("The destination changed after it was checked.")
        expected = arguments.destination_stamp[1]
    else:
        expected = file_transfer.identity(landing)
    replaced = expected is not None
    if replaced and not arguments.get("overwrite"):
        raise ToolFailure(f"{landing} already exists. Pass overwrite=true to replace it.")
    if source.is_dir() and landing.resolve().is_relative_to(source.resolve()):
        raise ToolFailure("Choose a destination outside the source folder.")
    try:
        file_transfer.transfer(source, landing, expected, move)
    except OSError as error:
        raise ToolFailure(f"could not {'move' if move else 'copy'} {source}: {error.strerror or error}") from error
    if move:
        undo_journal.record("moved", f"Moved {source} to {landing}",
                            {"source": str(source), "landing": str(landing), "replaced": replaced})
    else:
        undo_journal.record("copied", f"Copied {source} to {landing}", {"copy": str(landing), "replaced": replaced})
    action = "Moved" if move else "Copied"
    return ToolResult(f"{action} {source} to {landing}.", f"{action} {source.name} to {landing}.")


def move_path(arguments: dict[str, Any]) -> str:
    return _transfer(arguments, move=True)


def copy_path(arguments: dict[str, Any]) -> str:
    return _transfer(arguments, move=False)


def trash_path(arguments: dict[str, Any]) -> str:
    path = _path(arguments, "path")
    tool_storage.checked_path(path, tree=path.is_dir())
    if not path.exists() and not path.is_symlink():
        raise ToolFailure(f"{path} does not exist")
    if not shutil.which("gio"):
        raise ToolFailure("the 'gio' command is not installed, so the trash cannot be used")
    result = run_command(["gio", "trash", "--", str(path)], timeout=60.0)
    if not result["ok"]:
        raise ToolFailure(result["stderr"].strip() or f"could not move {path} to the trash")
    undo_journal.record("trashed", f"Moved {path} to the trash", {"path": str(path)})
    return ToolResult(f"Moved {path} to the trash. It can be restored from there.",
                      f"Moved {path.name} to the trash.")


def _require_exists(name: str):
    def check(arguments: dict[str, Any]) -> None:
        path = _path(arguments, name)
        if not path.exists() and not path.is_symlink():
            raise ToolFailure(f"{path} does not exist. Check the folder with list_directory or search for the file.")

    return check


def _check_move(arguments: dict[str, Any]) -> None:
    """Before any approval is asked: the source exists, and the move is not a deletion in disguise."""
    _require_exists("source")(arguments)
    landing = _landing_path(_path(arguments, "source"), _path(arguments, "destination"))
    if _in_trash(landing):
        raise ToolFailure(TRASH_BY_MOVE.format(path=landing))


def file_tools() -> list[Tool]:
    path = {"type": "string", "description": PATH_DESCRIPTION}
    overwrite = {"type": "boolean", "description": "Replace an existing file. Needs the user's approval."}
    transfer = object_schema({"source": path, "destination": {
        "type": "string", "description": "New path, or an existing folder to put it in"}, "overwrite": overwrite},
        ["source", "destination"])
    return [
        Tool("write_text_file", "Create a new text file directly with mode='create'. Its missing parent folders "
             "are created automatically. To replace an existing file, use mode='replace'. "
             "A bare filename refers to the selected project.",
             object_schema({"path": path, "content": {"type": "string"},
                            "mode": {"type": "string", "enum": ["create", "replace", "append", "upsert"],
                                     "description": "Create a new file, replace an existing file only, or append to the end. "
                                     "Use upsert only when asked to create or replace."}},
                           ["path", "content", "mode"]), RISK_CHANGE, write_text_file, classify=classify_write,
             precheck=_check_write, summarize=_write_summary),
        Tool("edit_text_file", "Edit one passage of an existing UTF-8 text or source file. Read the file first, "
             "then give an exact, unique match and the replacement. The edit can be undone.",
             object_schema({"path": path, "old_text": {"type": "string"}, "new_text": {"type": "string"},
                            "mode": {"type": "string", "enum": ["replace"], "description": "Optional. Replaces only the exact old passage."}},
                           ["path", "old_text", "new_text"]), RISK_DANGER, edit_text_file, classify=classify_edit,
             summarize=lambda a: f"Edit the text in {a.get('path', '')}"),
        Tool("make_directory", "Create a folder, with any missing parent folders.",
             object_schema({"path": path}, ["path"]), RISK_CHANGE, make_directory, classify=classify_make_directory,
             summarize=lambda a: f"Create folder {a.get('path', '')}"),
        Tool("move_path", "Move or rename a file or folder.", transfer, RISK_CHANGE, move_path,
             classify=lambda a: classify_transfer(a, move=True), precheck=_check_move,
             summarize=lambda a: f"Move {a.get('source', '')} to {a.get('destination', '')}"),
        Tool("copy_path", "Copy a file or folder.", transfer, RISK_CHANGE, copy_path, classify=classify_transfer,
             precheck=_require_exists("source"),
             summarize=lambda a: f"Copy {a.get('source', '')} to {a.get('destination', '')}"),
        Tool("trash_path", "Move a file or folder to the trash. This is how to delete something; it can be restored.",
             object_schema({"path": path}, ["path"]), RISK_DANGER, trash_path,
             classify=lambda a: (RISK_DANGER, "moves it to the trash"), precheck=_require_exists("path"),
             summarize=lambda a: f"Move to trash: {a.get('path', '')}"),
    ]
