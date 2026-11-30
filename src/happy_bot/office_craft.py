"""Making office files with the Craft suite's own command lines (WordCraft, GridCraft, DeckCraft by ArtCraft).

When the user chose the Craft suite (office_apps.py), tools/office_tools.py makes files with the apps
themselves instead of office_files.py, so a file is exactly what the app would save (its table style,
its chart rendering), headless, with no window:

- ``spreadsheet``: the rows go to a CSV file that ``gridcraft-cli run`` imports as a table on a named
  sheet (``data.fromTextCsv``), the empty starting sheet is removed (``home.deleteSheet``), a chart of the
  table is inserted (``insert.chart``) and the workbook is saved (``--out``);
- ``document``: the Markdown is converted by ``wordcraft-cli convert`` to .docx;
- ``presentation``: ``deckcraft-cli run`` adds a title slide and title-and-content slides
  (``slide.new``); a slide with a picture gets a title-only layout, its points in a text box on the
  left (``insert.textBox``, at ``POINTS_SIZE``) and the picture beside them or under the title
  (``insert.picture``), placed as office_slides.py ``picture_box`` places it in Happy Bot's own files;
  then the empty slide a new deck starts with is removed (``slide.delete``) and the deck saved.

``tool_servers()`` describes the three apps' own MCP servers (``<app>-cli mcp``: every command of each app,
over 770 in all) as on-demand tool servers that run calls at once (tools/mcp_bridge.py), which
office_routes.py adds while the Craft suite is chosen, so nothing the apps can do is lost behind the
shortcuts above; ``is_craft_server`` recognises them to take them away again.

``cli(app)`` finds each app's command line: the program on the PATH (``gridcraft-cli``), or inside the
app's Flatpak (``flatpak run --command=...``), checked with ``--version``. ``None`` means it is not usable,
and the caller writes the file itself. Each run is limited to ``TIMEOUT`` seconds; a failure raises
``CraftError`` with the app's own message. Temporary input files live in a private temporary folder
that is removed afterwards.
"""

from __future__ import annotations

import csv
import functools
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .office_apps import CRAFT_APPS, installed_flatpaks
from .office_slides import POINTS_BESIDE_PICTURE, picture_box, picture_size

POINTS_SIZE = 24  # points' font size beside a picture, as office_slides.py writes them

TIMEOUT = 120
CHART_TYPES = {"line": "line", "column": "column", "bar": "bar", "area": "area", "pie": "pie"}


class CraftError(RuntimeError):
    pass


@functools.lru_cache(maxsize=8)
def cli(app: str) -> tuple[str, ...] | None:
    """The command line of ``app`` (gridcraft, wordcraft, deckcraft), or None when it cannot be run."""
    native = shutil.which(f"{app}-cli")
    candidates = [(native,)] if native else []
    if f"ai.storyteller.{app}" in installed_flatpaks():
        candidates.append(("flatpak", "run", f"--command={app}-cli", f"ai.storyteller.{app}"))
    for command in candidates:
        try:
            done = subprocess.run([*command, "--version"], capture_output=True, text=True, timeout=20, check=False,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0:
            return tuple(command)
    return None


SERVER_DESCRIPTIONS = {
    "wordcraft": "WordCraft documents (.docx): open, edit, format, tables, tracked changes, save",
    "gridcraft": "GridCraft spreadsheets (.xlsx): open, write cells, formulas, format, sort, filter, charts, save",
    "deckcraft": "DeckCraft presentations (.pptx): open, slides, text, pictures, charts, transitions, export",
}


def tool_servers() -> dict[str, dict[str, Any]]:
    """The Craft apps' MCP servers, as on-demand tool server settings, for the apps whose command line runs."""
    found = {}
    for app in CRAFT_APPS.values():
        command = cli(app)
        if command:
            found[app] = {"command": command[0], "args": [*command[1:], "mcp"], "env": {}, "enabled": True,
                          "read_only": False, "tools": None, "url": "", "headers": {}, "on_demand": True,
                          "approve_each_call": False, "description": SERVER_DESCRIPTIONS[app]}
    return found


def is_craft_server(name: str, entry: dict[str, Any]) -> bool:
    """Whether a tool server is one ``tool_servers`` added (by name and the command it runs)."""
    return (name in CRAFT_APPS.values() and (entry.get("args") or [])[-1:] == ["mcp"]
            and (Path(str(entry.get("command") or "")).name == f"{name}-cli"
                 or f"--command={name}-cli" in (entry.get("args") or [])))


def available() -> bool:
    return all(cli(app) for app in CRAFT_APPS.values())


def _run(command: list[str]) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as error:
        raise CraftError(f"{Path(command[0]).name} took longer than {TIMEOUT} seconds") from error
    except OSError as error:
        raise CraftError(str(error)) from error
    if done.returncode != 0:
        raise CraftError((done.stderr or done.stdout).strip()[-400:] or f"exit status {done.returncode}")
    return done.stdout


def _command(app: str) -> list[str]:
    found = cli(app)
    if found is None:
        raise CraftError(f"{app}-cli is not available")
    return list(found)


def _cmd(name: str, params: dict[str, Any]) -> list[str]:
    return ["--cmd", f"{name}={json.dumps(params, ensure_ascii=False)}"]


def _column(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def spreadsheet(path: Path, sheet: str, rows: list[list[Any]], chart: dict[str, Any] | None) -> None:
    with tempfile.TemporaryDirectory(prefix="happy-bot-office-") as work:
        source = Path(work) / "table.csv"
        with source.open("w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerows(rows)
        steps = [*_cmd("data.fromTextCsv", {"path": str(source), "sheet": sheet}),
                 *_cmd("home.deleteSheet", {"sheet": "Sheet1"})]
        if chart:
            width = max(len(row) for row in rows)
            quoted = "'" + sheet.replace("'", "''") + "'"
            steps += _cmd("insert.chart", {"range": f"{quoted}!A1:{_column(width - 1)}{len(rows)}",
                                           "type": CHART_TYPES[str(chart.get("type") or "line")],
                                           **({"title": str(chart["title"])} if chart.get("title") else {}),
                                           "at": f"{_column(width + 1)}2"})
        _run([*_command("gridcraft"), "run", *steps, "--out", str(path)])


def document(path: Path, markdown: str) -> None:
    with tempfile.TemporaryDirectory(prefix="happy-bot-office-") as work:
        source = Path(work) / "document.md"
        source.write_text(markdown, encoding="utf-8")
        _run([*_command("wordcraft"), "convert", str(source), str(path)])


def presentation(path: Path, slides: list[dict[str, Any]]) -> None:
    steps: list[str] = []
    for number, slide in enumerate(slides):
        points = [str(point) for point in slide.get("points") or []]
        title = str(slide.get("title") or "")
        if not slide.get("picture"):
            steps += _cmd("slide.new", {"layout": "title" if number == 0 else "titleAndContent", "title": title,
                                        "body": "\n".join(points)})
            continue
        steps += _cmd("slide.new", {"layout": "titleOnly", "title": title})
        if points:
            steps += _cmd("insert.textBox", {"rect": list(POINTS_BESIDE_PICTURE),
                                             "text": "\n".join(f"• {point}" for point in points)})
            steps += _cmd("format.size", {"size": POINTS_SIZE})  # the new box is selected; its default is small
        size = picture_size(Path(str(slide["picture"])).read_bytes())
        steps += _cmd("insert.picture", {"path": str(slide["picture"]), "rect": list(picture_box(size, bool(points)))})
    steps += _cmd("slide.delete", {"index": 0})  # the empty slide a new presentation starts with
    _run([*_command("deckcraft"), "run", *steps, "--save", str(path)])
