"""Desktop settings tools: find any KDE setting by the user's words, change it the way KDE accepts, or
open the System Settings page for it.

Happy Bot has dedicated tools for common switches (night light, do not disturb, themes, input devices,
...); this covers the long tail without the model guessing key names. The settings come from KDE's own
schemas (kde_schemas.py: every System Settings page's settings, with types, choices and ranges) plus
KWin's desktop effects (``effects``: ``kwinrc`` ``[Plugins] <effect>Enabled``, from KWin's own list on
DBus):

- ``find_desktop_setting`` (``read``): the settings matching the words, each with its file, group, key,
  allowed values, default and current value, and the System Settings pages whose name or description
  matches (``pages``: ``kcmshell6 --list``).
- ``change_desktop_setting`` (``change``): only a setting found that way. The value is checked against the
  schema (kde_schemas.py ``checked_value``), written with ``kwriteconfig6 --notify`` (programs that watch
  their settings, which Plasma and KWin do, apply it at once), followed by the reload step its file
  needs (``RELOADS``: KWin's ``reconfigure`` for ``kwinrc`` and the window decoration's ``breezerc``, the
  screen locker's ``configure``), then read back. The result says when it applies (``WHEN``: at next
  login for the session's own files, when the program next starts for an application's). The previous
  value goes to ``undo_journal`` (kind ``kde_setting``, reversed by tools/undo.py).
- ``open_settings_page`` (``change``: it opens a window): System Settings at a page given by its id or
  words, for anything no setting covers (sleep timers, fonts, shortcuts) or for the user to finish.

``write_kde_setting`` (tools/system.py) stays for keys outside the schemas; the system prompt tells the
model to look here first.
"""

from __future__ import annotations

import functools
import re
import shutil
import subprocess
from typing import Any

from .. import kde_schemas, undo_journal
from ..desktop_context import run_command
from ..tool_storage import checked_kde_file
from .registry import RISK_CHANGE, RISK_READ, Tool, ToolFailure, object_schema
from .system import read_kde_value

KWIN_RECONFIGURE = ["qdbus6", "org.kde.KWin", "/KWin", "org.kde.KWin.reconfigure"]
RELOADS = {
    "kwinrc": KWIN_RECONFIGURE,
    "breezerc": KWIN_RECONFIGURE,
    "kscreenlockerrc": ["qdbus6", "org.freedesktop.ScreenSaver", "/ScreenSaver", "org.kde.screensaver.configure"],
}
NEXT_LOGIN = {"ksmserverrc", "plasma-localerc", "ksplashrc", "kxkbrc", "kaccessrc"}
WHEN = {
    **{file: "It applies at once." for file in RELOADS},
    **{file: "It applies the next time the user logs in." for file in NEXT_LOGIN},
}
_WORD = re.compile(r"[a-z0-9]+")


def _qdbus(*arguments: str) -> str:
    if not shutil.which("qdbus6"):
        return ""
    result = run_command(["qdbus6", *arguments], timeout=5)
    return result["stdout"] if result["ok"] else ""


# Word endings in KWin's run-together effect names ("wobblywindows", "fadingpopups", "dimscreen").
_EFFECT_ENDINGS = ("windows", "window", "desktop", "popups", "screen", "cursor", "changes", "clicker", "lamp")


def _effect_words(name: str) -> set[str]:
    words = {name.lower(), "effect", "effects", "animation"}
    for ending in _EFFECT_ENDINGS:
        if name.lower().endswith(ending) and len(name) > len(ending):
            words |= {name.lower()[:-len(ending)], ending}
    return words


def effects() -> tuple[kde_schemas.Setting, ...]:
    """KWin's desktop effects as switchable settings (``kwinrc`` ``[Plugins] <name>Enabled``)."""
    names = _qdbus("org.kde.KWin", "/Effects", "org.kde.kwin.Effects.listOfEffects").split()
    return tuple(kde_schemas.Setting(file="kwinrc", group="Plugins", key=f"{name}Enabled", type="Bool",
                                     label=f"{name} desktop effect", schema="KWin effects",
                                     words=frozenset(_effect_words(name)))
                 for name in names if re.fullmatch(r"[A-Za-z0-9_]+", name))


@functools.lru_cache(maxsize=1)
def pages() -> tuple[tuple[str, str], ...]:
    """System Settings pages: ``(id, description)`` from ``kcmshell6 --list``."""
    if not shutil.which("kcmshell6"):
        return ()
    found = []
    for line in run_command(["kcmshell6", "--list"], timeout=15)["stdout"].splitlines():
        match = re.match(r"^(kcm_\S+)\s+-\s+(.*)$", line.strip())
        if match:
            found.append((match.group(1), match.group(2).strip()))
    return tuple(found)


def matching_pages(words: str, limit: int = 4) -> list[tuple[str, str]]:
    wanted = {word[:-1] if word.endswith("s") and len(word) > 3 else word for word in _WORD.findall(words.lower())}
    scored = []
    for ident, description in pages():
        text = set(_WORD.findall(f"{ident.removeprefix('kcm_')} {description}".lower()))
        text |= {word[:-1] for word in text if word.endswith("s") and len(word) > 3}
        hits = len(wanted & text)
        if hits:
            scored.append((-hits, ident, description))
    return [(ident, description) for _, ident, description in sorted(scored)[:limit]]


def _setting(file: str, group: str, key: str) -> kde_schemas.Setting:
    found = kde_schemas.find(file, group, key) or next(
        (item for item in effects() if (item.file, item.group, item.key) == (file, group, key)), None)
    if found is None:
        raise ToolFailure(f"{file} [{group}] {key} is not a setting KDE describes; find it with find_desktop_setting first")
    return found


def find_desktop_setting(arguments: dict[str, Any]) -> str:
    words = str(arguments.get("words") or "").strip()
    if not words:
        raise ToolFailure("say what the setting is about, such as \"animation speed\"")
    lines = []
    loaded: set[str] | None = None
    for setting in kde_schemas.search(words, 10, extra=effects()):
        current = read_kde_value(setting.file, setting.group, setting.key)
        if setting.schema == "KWin effects":  # an effect's default differs per effect: say what KWin runs
            if loaded is None:
                loaded = set(_qdbus("org.kde.KWin", "/Effects", "org.kde.kwin.Effects.loadedEffects").split())
            current = "on" if setting.key.removesuffix("Enabled") in loaded else "off"
        lines.append(f"- {setting.describe()}. Now: {current if current is not None else 'the default'}")
    found = matching_pages(words)
    if found:
        lines.append("System Settings pages: " + "; ".join(f"{ident} ({description})" for ident, description in found))
    return "\n".join(lines) if lines else f"No KDE setting or System Settings page matches {words!r}."


def change_desktop_setting(arguments: dict[str, Any]) -> str:
    file, group, key = (str(arguments.get(name) or "").strip() for name in ("file", "group", "key"))
    setting = _setting(file, group, key)
    try:
        value = kde_schemas.checked_value(setting, arguments.get("value"))
    except ValueError as error:
        raise ToolFailure(str(error)) from error
    checked_kde_file(file)
    if not shutil.which("kwriteconfig6"):
        raise ToolFailure("kwriteconfig6 is not installed")
    previous = read_kde_value(file, group, key)
    command = ["kwriteconfig6", "--notify", "--file", file, "--group", group, "--key", key]
    if setting.type == "Bool":
        command += ["--type", "bool"]
    written = run_command([*command, value], timeout=10)
    if not written["ok"]:
        raise ToolFailure("kwriteconfig6 failed: " + (written["stderr"] or written["stdout"]).strip()[:200])
    undo_journal.record("kde_setting", f"Set [{group}] {key} in {file}",
                        {"file": file, "group": group, "key": key, "previous": previous})
    now = read_kde_value(file, group, key)
    if now != value:
        raise ToolFailure(f"the setting reads {now!r} after writing {value!r}")
    reload = RELOADS.get(file)
    if reload and shutil.which(reload[0]):
        run_command(reload, timeout=10)
    when = WHEN.get(file) or ("It applies when that application starts next." if file in kde_schemas.APP_FILES else
                              "Plasma and KDE programs that watch it apply it at once; others when they start next.")
    return f"Set {file} [{group}] {key} = {value} (was {previous if previous is not None else 'the default'}). {when}"


def open_settings_page(arguments: dict[str, Any]) -> str:
    wanted = str(arguments.get("page") or "").strip()
    known = dict(pages())
    page = wanted if wanted in known else (matching_pages(wanted, 1) or [("", "")])[0][0]
    if not page:
        raise ToolFailure(f"no System Settings page matches {wanted!r}")
    program = shutil.which("systemsettings") or shutil.which("kcmshell6")
    if not program:
        raise ToolFailure("System Settings is not installed")
    try:
        subprocess.Popen([program, page], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as error:
        raise ToolFailure(f"could not open System Settings: {error}") from error
    return (f"Opened System Settings at {page} ({known.get(page, '')}). The user can change it there, or operate the page "
            "with ui_snapshot and ui_press.")


def desktop_settings_tools() -> list[Tool]:
    return [
        Tool("find_desktop_setting", "Find KDE settings by words (\"animation speed\", \"single click\", \"wobbly windows\", "
             "\"lock screen timeout\"): each with its file, group, key, allowed values and current value, from KDE's own "
             "settings descriptions, and the matching System Settings pages. Use before change_desktop_setting.",
             object_schema({"words": {"type": "string"}}, ["words"]), RISK_READ, find_desktop_setting,
             summarize=lambda a: f"Look for the setting: {a.get('words', '')}"),
        Tool("change_desktop_setting", "Preferred for changing KDE settings described by KDE, including "
             "single-click opening in kdeglobals. Takes the file, group, key, and value directly when known. "
             "The value is checked, applied the way KDE applies it, and read back.",
             object_schema({"file": {"type": "string"}, "group": {"type": "string"}, "key": {"type": "string"},
                            "value": {"type": ["string", "number", "boolean"]}}, ["file", "group", "key", "value"]),
             RISK_CHANGE, change_desktop_setting,
             summarize=lambda a: f"Set {a.get('key', '')} to {a.get('value', '')}"),
        Tool("open_settings_page", "Open System Settings at a page (an id such as kcm_fonts from find_desktop_setting, or "
             "words such as \"power management\"), for settings no tool changes or for the user to finish.",
             object_schema({"page": {"type": "string"}}, ["page"]), RISK_CHANGE, open_settings_page,
             summarize=lambda a: f"Open System Settings: {a.get('page', '')}"),
    ]
