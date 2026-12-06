"""Office tools: make a spreadsheet (with a chart), a document or a presentation, and open office files in
the office suite the user chose in the setup wizard.

The suite is ``settings["office"]["suite"]`` (office_apps.py). Files are made by the suite itself when Happy
Bot can work inside it (the Craft suite: office_craft.py, headless), and otherwise written by Happy Bot
(office_files.py, office_slides.py), so every suite opens them; if a Craft app fails, Happy Bot writes the
file itself and says so. Then the file is opened in the chosen suite's app for that kind
(office_apps.py ``open_command``), or through the desktop's default file opener. The receipt reports
the launch request separately from successful file creation.

- ``create_spreadsheet``: ``rows`` (the first row is the header), an optional ``chart`` of the numeric
  columns against the first one;
- ``create_document``: Markdown text;
- ``create_presentation``: ``slides`` of a title, points and an optional ``picture``: a PNG, JPEG or GIF
  file on this computer, or the ``id`` of a photo ``search_photos`` just found (its file when that is a
  PNG, JPEG or GIF here, else Immich's JPEG preview, kept in a private temporary file until the
  presentation is made; ``_slide_pictures``); the first is the title slide;
- ``open_office_file``: an existing file.

New files go to this conversation's project or, without one, the user's Documents folder. An explicit
``folder`` selects a different location. Each file is named after ``title``; an
existing file is never replaced (" 2", " 3", ... is added). Folders Happy Bot keeps private are refused
(tool_storage.py ``checked_path``). A new file is recorded in ``undo_journal`` (kind ``file_created``:
undo moves it to the trash). Risk: ``change``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from .. import office_apps, office_craft, office_files, office_slides, undo_journal
from ..tool_storage import checked_path
from .project_workspace import project_path
from .registry import RISK_CHANGE, Tool, ToolFailure, object_schema

KIND_OF = {".xlsx": "spreadsheets", ".ods": "spreadsheets", ".csv": "spreadsheets", ".xls": "spreadsheets",
           ".docx": "documents", ".odt": "documents", ".doc": "documents", ".rtf": "documents",
           ".pptx": "presentations", ".odp": "presentations", ".ppt": "presentations"}


def _suite(read_settings: Callable[[], dict[str, Any]] | None) -> str:
    return str(((read_settings() if read_settings else {}) or {}).get("office", {}).get("suite") or "")


def _target(arguments: dict[str, Any], extension: str, read_settings) -> Path:
    from ..agent_loop import user_folders
    title = " ".join(str(arguments.get("title") or "").split())
    if not title:
        raise ToolFailure("give the file a title")
    name = re.sub(r'[/\\:*?"<>|\x00-\x1f]', " ", title).strip(" .")[:120] or "Untitled"
    requested = arguments.get("folder")
    if requested is not None and not isinstance(requested, (str, Path)):
        raise ToolFailure("Give an output folder path.")
    folder = project_path(str(requested or "."))
    if not requested and not folder.is_absolute():
        overrides = ((read_settings() if read_settings else {}) or {}).get("folders") or {}
        folder = Path(user_folders(overrides)["Documents"]).expanduser()
    if not folder.is_absolute():
        raise ToolFailure("folder must be a full path")
    path = folder / f"{name}{extension}"
    number = 2
    while path.exists():
        path = folder / f"{name} {number}{extension}"
        number += 1
    checked_path(path)
    return path


def _open(path: Path, kind: str, suite_id: str) -> str:
    command = office_apps.open_command(suite_id, kind, str(path)) if suite_id else []
    if not command and shutil.which("xdg-open"):
        command = ["xdg-open", str(path)]
    if not command:
        return " Could not request opening the file. No office launcher or desktop file opener was available."
    try:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as error:
        return f" Could not start the file opener: {error}."
    if command[0] == "xdg-open":
        return " Asked the desktop to open it with the default app."
    chosen = office_apps.suite(suite_id)
    return f" Asked {chosen.apps[kind].name} to open it."


def _make(kind: str, path: Path, suite_id: str, craft: Callable[[], None], own: Callable[[], Any]) -> str:
    """Make the file with the Craft app when chosen and available, else with Happy Bot's own writer."""
    note = ""
    if suite_id == "craft" and office_craft.available():
        try:
            craft()
            return ""
        except office_craft.CraftError as error:
            note = f" ({office_apps.suite('craft').apps[kind].name} failed: {error}; Happy Bot wrote the file itself.)"
    try:
        own()
    except office_files.OfficeFileError as error:
        raise ToolFailure(str(error)) from error
    except OSError as error:  # a folder that cannot be written, a full disk
        raise ToolFailure(f"could not write {path}: {error.strerror or error}") from error
    return note


def _done(path: Path, kind: str, suite_id: str, note: str, arguments: dict[str, Any]) -> str:
    undo_journal.record("file_created", f"Created {path}", {"path": str(path)})
    opened = _open(path, kind, suite_id) if arguments.get("open", True) is not False else ""
    return f"Created {path}.{note}{opened}"


def create_spreadsheet(arguments: dict[str, Any], read_settings=None) -> str:
    suite_id = _suite(read_settings)
    path = _target(arguments, ".xlsx", read_settings)
    rows, chart = arguments.get("rows"), arguments.get("chart") or None
    sheet = str(arguments.get("sheet") or arguments.get("title") or "Sheet1")
    try:  # check the input once, the same way for both makers
        checked = office_files._checked_rows(rows)
        if chart is not None and (not isinstance(chart, dict) or str(chart.get("type") or "line") not in office_files.CHART_TYPES):
            raise office_files.OfficeFileError("chart is {\"type\": " + "|".join(office_files.CHART_TYPES) + ", \"title\"}")
    except office_files.OfficeFileError as error:
        raise ToolFailure(str(error)) from error
    sheet = office_files._sheet_name(sheet)
    own = lambda: office_files.write_xlsx(path, sheet, checked, chart)  # noqa: E731
    note = _make("spreadsheets", path, suite_id, lambda: office_craft.spreadsheet(path, sheet, checked, chart), own)
    return _done(path, "spreadsheets", suite_id, note, arguments)


def create_document(arguments: dict[str, Any], read_settings=None) -> str:
    suite_id = _suite(read_settings)
    markdown = str(arguments.get("text") or "")
    if not markdown.strip():
        raise ToolFailure("the document needs some text")
    path = _target(arguments, ".docx", read_settings)
    note = _make("documents", path, suite_id, lambda: office_craft.document(path, markdown),
                 lambda: office_files.write_docx(path, markdown))
    return _done(path, "documents", suite_id, note, arguments)


def create_presentation(arguments: dict[str, Any], read_settings=None) -> str:
    suite_id = _suite(read_settings)
    slides = arguments.get("slides")
    if not isinstance(slides, list) or not slides or not all(isinstance(slide, dict) for slide in slides):
        raise ToolFailure('slides must be a list of {"title", "points": [...], "picture"}')
    slides = [dict(slide) for slide in slides]
    with tempfile.TemporaryDirectory(prefix="happy-bot-slides-") as work:  # 0700: photos fetched for the slides
        _slide_pictures(slides, Path(work), read_settings)
        path = _target(arguments, ".pptx", read_settings)
        note = _make("presentations", path, suite_id, lambda: office_craft.presentation(path, slides),
                     lambda: office_slides.write_pptx(path, slides))
    return _done(path, "presentations", suite_id, note, arguments)


MAX_PICTURE_BYTES = 25 * 1024 * 1024


def _picture_file(path: Path) -> str:
    """The reason ``path`` cannot go on a slide, or "": a PNG, JPEG or GIF file outside private folders."""
    if not path.is_file():
        return "is not a file"
    checked_path(path)
    if path.stat().st_size > MAX_PICTURE_BYTES:
        return "is too large for a slide (at most 25 MB)"
    with path.open("rb") as handle:
        return "" if office_slides.picture_kind(handle.read(16)) else "is not a PNG, JPEG or GIF picture"


def _slide_pictures(slides: list[dict[str, Any]], work: Path, read_settings) -> None:
    """Turn each slide's ``picture`` (a full path, or a photo id from search_photos) into a checked file."""
    from .. import photo_library
    from .photo_search import remembered
    for number, slide in enumerate(slides, start=1):
        wanted = str(slide.get("picture") or "").strip()
        if not wanted:
            continue
        path = Path(wanted).expanduser()
        if path.is_absolute():
            problem = _picture_file(path)
            if problem:
                raise ToolFailure(f"slide picture {path} {problem}")
            slide["picture"] = str(path)
            continue
        hit = remembered(wanted)
        if hit is None:
            raise ToolFailure(f"slide picture {wanted!r} is neither a full path nor a photo search_photos just found")
        local = Path(hit.get("location") or "")
        if hit.get("location") and local.is_absolute() and not _picture_file(local):
            slide["picture"] = str(local)
            continue
        try:
            data = photo_library.preview((read_settings() if read_settings else {}) or {}, wanted)
        except photo_library.PhotoError as error:
            raise ToolFailure(f"the photo {hit.get('title') or wanted} cannot go on a slide: {error}") from error
        if not office_slides.picture_kind(data[:16]):
            raise ToolFailure(f"the photo {hit.get('title') or wanted} is not a PNG, JPEG or GIF picture")
        copy = work / f"slide-{number}.{office_slides.picture_kind(data[:16])}"
        copy.write_bytes(data)
        slide["picture"] = str(copy)


def open_office_file(arguments: dict[str, Any], read_settings=None) -> str:
    path = Path(str(arguments.get("path") or "")).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise ToolFailure("give the full path of an existing file")
    checked_path(path)
    kind = KIND_OF.get(path.suffix.lower())
    if kind is None:
        raise ToolFailure("that is not an office file (documents, spreadsheets or presentations)")
    return f"{path}:" + _open(path, kind, _suite(read_settings))


def office_tools(read_settings: Callable[[], dict[str, Any]] | None = None) -> list[Tool]:
    title = {"type": "string", "description": "Also the file name"}
    folder = {"type": "string", "description": "Omit to save in this chat's selected project, or in Documents "
              "when there is no project. Give a project-relative subfolder or an explicit full path to save elsewhere."}
    show = {"type": "boolean", "description": "Open it afterwards (default true)"}
    return [
        Tool("create_spreadsheet", "Make a spreadsheet file (.xlsx) from rows of data, optionally with a chart, in the "
             "user's office app. For references such as 'those costs', check earlier user messages for the "
             "original labels and amounts. A follow-up can clarify what earlier numbers mean. Prefer those "
             "user-supplied numbers over earlier assistant guesses. If required amounts are missing, ask before creating the file.",
             object_schema({"title": title, "rows": {"type": "array", "items": {"type": "array"},
                            "description": 'Start with the column headers, then one list of cells per row. '
                                           'Copy each item label and its numeric value from the user; the workbook title names the file. Keep labels and numeric amounts in separate cells, for example '
                                           '[["Category","Amount"],["Supplies",12]].'},
                            "chart": {"type": "object", "description": "{\"type\": line|column|bar|area|pie, \"title\"}: "
                                      "charts every numeric column against the first column"},
                            "sheet": {"type": "string"}, "folder": folder, "open": show}, ["title", "rows"]),
             RISK_CHANGE, lambda arguments: create_spreadsheet(arguments, read_settings),
             summarize=lambda a: f"Make the spreadsheet {a.get('title', '')}"),
        Tool("create_document", "Make a document file (.docx) from Markdown text (headings, bold, italic, lists, "
             "tables) in the user's office app.",
             object_schema({"title": title, "text": {"type": "string", "description": "Markdown"}, "folder": folder,
                            "open": show}, ["title", "text"]),
             RISK_CHANGE, lambda arguments: create_document(arguments, read_settings),
             summarize=lambda a: f"Make the document {a.get('title', '')}"),
        Tool("create_presentation", "Make a presentation file (.pptx) in the user's office app: the first slide is the "
             "title slide (its points are subtitle lines), the rest a title with bullet points; any slide can show a "
             "picture: a PNG, JPEG or GIF file's full path, or the id of a photo search_photos found.",
             object_schema({"title": title, "slides": {"type": "array", "items": {"type": "object", "properties": {
                 "title": {"type": "string"}, "points": {"type": "array", "items": {"type": "string"}},
                 "picture": {"type": "string", "description": "Optional: a picture's full path, or the id of a "
                             "photo search_photos found"}}}},
                 "folder": folder, "open": show}, ["title", "slides"]),
             RISK_CHANGE, lambda arguments: create_presentation(arguments, read_settings),
             summarize=lambda a: f"Make the presentation {a.get('title', '')}"),
        Tool("open_office_file", "Open a document, spreadsheet or presentation in the user's chosen office app.",
             object_schema({"path": {"type": "string"}}, ["path"]), RISK_CHANGE,
             lambda arguments: open_office_file(arguments, read_settings),
             summarize=lambda a: f"Open {a.get('path', '')}"),
    ]
