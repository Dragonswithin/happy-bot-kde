"""Office suites Happy Bot can make documents, spreadsheets and presentations for: which exist, which are
installed, which one the user chose, how to open a file in it and how to install one.

The user chooses one suite in the setup wizard (OfficeSetup.qml, office_routes.py); it is saved as
``settings["office"]["suite"]`` (``DEFAULTS``, ``validate_office``). ``SUITES`` lists the suites Happy Bot
knows, each with its program for documents, spreadsheets and presentations (``KINDS``) found as a program
on the PATH or as a Flatpak:

- the Craft suite (WordCraft, GridCraft, DeckCraft, by ArtCraft): the recommended one (the maintainer's
  choice, 2026-11-29) and the only suite Happy Bot works inside, through each app's command line
  (office_craft.py); not on Flathub, so it installs per user from each app's own signed Flatpak bundle
  on GitHub (``install_command``);
- LibreOffice, Collabora Office, ONLYOFFICE, Calligra (KDE's own) and WPS Office: installed per user from
  Flathub, with no administrator rights;
- Nextcloud Office Desktop (built on Euro-Office, released November 2026): DEB and RPM packages only, so
  Happy Bot links to its download page instead of installing it.

For any suite but Craft, Happy Bot writes the file itself (office_files.py: .docx, .xlsx with a chart,
.pptx), which every suite here opens, and then opens it in the chosen suite (``open_command``; a Flatpak
gets the file through ``--file-forwarding``). ``installed()`` checks programs and installed Flatpaks
(``flatpak list``, at most ``FLATPAK_TIMEOUT`` seconds); it changes nothing.
"""

from __future__ import annotations

import shlex
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

KINDS = ("documents", "spreadsheets", "presentations")
EXTENSIONS = {"documents": ".docx", "spreadsheets": ".xlsx", "presentations": ".pptx"}
FLATPAK_TIMEOUT = 10
DEFAULTS: dict[str, Any] = {"suite": ""}  # "" until the user chooses one of SUITES
RECOMMENDED = "craft"


class OfficeError(ValueError):
    pass


@dataclass(frozen=True)
class App:
    name: str
    programs: tuple[str, ...] = ()  # program names on the PATH, the first found is used
    flatpak: str = ""


@dataclass(frozen=True)
class Suite:
    id: str
    name: str
    about: str
    apps: dict[str, App]  # by kind
    install: str  # "craft", "flathub" or "link"
    flathub: str = ""  # the Flathub app id, for "flathub"
    link: str = ""  # the download page, for "link"
    controlled: bool = False  # Happy Bot works inside it (office_craft.py)


def _same(app: App) -> dict[str, App]:
    return {kind: app for kind in KINDS}


CRAFT_APPS = {"documents": "wordcraft", "spreadsheets": "gridcraft", "presentations": "deckcraft"}
CRAFT_RELEASES = "https://api.github.com/repos/storytold/{app}/releases/latest"
SUITES: tuple[Suite, ...] = (
    Suite("craft", "Craft suite", "WordCraft, GridCraft and DeckCraft: free, open-source Word, Excel and PowerPoint "
          "alternatives. Happy Bot works inside them to make and change files.",
          {kind: App(app.capitalize().replace("craft", "Craft"), (app,), f"ai.storyteller.{app}")
           for kind, app in CRAFT_APPS.items()}, "craft", controlled=True),
    Suite("libreoffice", "LibreOffice", "The most complete free office suite on Linux.",
          _same(App("LibreOffice", ("libreoffice", "soffice"), "org.libreoffice.LibreOffice")), "flathub",
          flathub="org.libreoffice.LibreOffice"),
    Suite("collabora", "Collabora Office", "LibreOffice-based, with the simpler look of Collabora Online.",
          _same(App("Collabora Office", ("collaboraoffice",), "com.collaboraoffice.Office")), "flathub",
          flathub="com.collaboraoffice.Office"),
    Suite("onlyoffice", "ONLYOFFICE", "Looks like Microsoft Office and keeps its formats closely.",
          _same(App("ONLYOFFICE", ("onlyoffice-desktopeditors",), "org.onlyoffice.desktopeditors")), "flathub",
          flathub="org.onlyoffice.desktopeditors"),
    Suite("nextcloud", "Nextcloud Office Desktop", "Euro-Office on the desktop, working with your Nextcloud.",
          _same(App("Nextcloud Office", ("nextcloud-office-nextcloudoffice",))), "link",
          link="https://nextcloud.com/office/"),
    Suite("calligra", "Calligra", "KDE's own office suite.",
          {"documents": App("Calligra Words", ("calligrawords",), "org.kde.calligra"),
           "spreadsheets": App("Calligra Sheets", ("calligrasheets",), "org.kde.calligra"),
           "presentations": App("Calligra Stage", ("calligrastage",), "org.kde.calligra")}, "flathub",
          flathub="org.kde.calligra"),
    Suite("wps", "WPS Office", "A free (not open-source) suite close to Microsoft Office.",
          {"documents": App("WPS Writer", ("wps",), "com.wps.Office"),
           "spreadsheets": App("WPS Spreadsheets", ("et",), "com.wps.Office"),
           "presentations": App("WPS Presentation", ("wpp",), "com.wps.Office")}, "flathub", flathub="com.wps.Office"),
)


def suite(suite_id: str) -> Suite | None:
    return next((item for item in SUITES if item.id == suite_id), None)


def validate_office(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise OfficeError("'office' must be an object")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise OfficeError(f"'office': unknown setting {sorted(unknown)[0]!r}")
    chosen = raw.get("suite", "")
    if not isinstance(chosen, str) or (chosen and suite(chosen) is None):
        raise OfficeError("'office': suite must be one of " + ", ".join(item.id for item in SUITES))
    return {"suite": chosen}


def installed_flatpaks() -> set[str]:
    if not shutil.which("flatpak"):
        return set()
    try:
        listed = subprocess.run(["flatpak", "list", "--app", "--columns=application"], capture_output=True, text=True,
                                timeout=FLATPAK_TIMEOUT, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {line.strip() for line in listed.stdout.splitlines() if line.strip()}


def launcher(app: App, flatpaks: set[str]) -> list[str]:
    """How to start ``app``: its program, or ``flatpak run`` with file forwarding; [] when not installed."""
    program = next((found for found in (shutil.which(name) for name in app.programs) if found), "")
    if program:
        return [program]
    if app.flatpak and app.flatpak in flatpaks:
        return ["flatpak", "run", "--file-forwarding", app.flatpak]
    return []


def installed(flatpaks: set[str] | None = None) -> list[dict[str, Any]]:
    """Each suite with which of its apps are installed: ``{"id", "name", "about", "kinds", "complete", ...}``."""
    flatpaks = installed_flatpaks() if flatpaks is None else flatpaks
    found = []
    for item in SUITES:
        kinds = [kind for kind in KINDS if launcher(item.apps[kind], flatpaks)]
        found.append({"id": item.id, "name": item.name, "about": item.about, "kinds": kinds,
                      "installed": bool(kinds), "complete": len(kinds) == len(KINDS), "controlled": item.controlled,
                      "install": item.install, "link": item.link, "recommended": item.id == RECOMMENDED,
                      "apps": {kind: item.apps[kind].name for kind in KINDS}})
    return found


def open_command(suite_id: str, kind: str, path: str, flatpaks: set[str] | None = None) -> list[str]:
    """The command that opens ``path`` in the chosen suite's app for ``kind``; [] when it is not installed."""
    chosen = suite(suite_id)
    if chosen is None or kind not in KINDS:
        return []
    start = launcher(chosen.apps[kind], installed_flatpaks() if flatpaks is None else flatpaks)
    if not start:
        return []
    return [*start, "@@", path, "@@"] if start[0] == "flatpak" else [*start, path]


def install_command(suite_id: str) -> str:
    """A shell command that installs the suite for this user only (no administrator rights), shown and run
    in a terminal the user watches; "" for a suite Happy Bot cannot install (Nextcloud: its download page)."""
    chosen = suite(suite_id)
    if chosen is None or chosen.install == "link":
        return ""
    if chosen.install == "flathub":
        return f"flatpak install --user -y flathub {shlex.quote(chosen.flathub)}"
    # Craft: each app's own signed Flatpak bundle from its latest GitHub release, for this user.
    steps = ['set -e', 'work=$(mktemp -d)', 'trap \'rm -rf "$work"\' EXIT',
             'flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo']
    for app in CRAFT_APPS.values():
        api = CRAFT_RELEASES.format(app=app)
        steps += [f'echo "Downloading {app}…"',
                  f'url=$(curl -fsSL {shlex.quote(api)} | grep -o \'"browser_download_url": *"[^"]*-linux-x86_64\\.flatpak"\' '
                  '| head -n1 | sed \'s/.*"\\(https[^"]*\\)"/\\1/\')',
                  'test -n "$url"',
                  f'curl -fL --proto =https -o "$work/{app}.flatpak" "$url"',
                  f'flatpak install --user -y "$work/{app}.flatpak"']
    return "\n".join(steps)
