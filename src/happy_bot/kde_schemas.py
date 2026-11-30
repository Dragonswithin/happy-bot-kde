"""KDE's own settings schemas: which settings exist, what they mean, and which values they accept.

Every System Settings page and many KDE programs describe their settings in a KConfigXT schema, a
``.kcfg`` file installed in ``share/config.kcfg`` (``SCHEMA_DIRS``): the configuration file
(``<kcfgfile name="kwinrc">``), each group and key, its type (Bool, Int, Double, String, Enum, ...),
its default, its allowed choices or range, and a human label. Reading them lets tools/desktop_settings.py
find a setting by the user's words and change it with a value KDE accepts, instead of the model guessing
key names (the system prompt forbids writing keys it is not sure exist).

``settings()`` parses every schema once per process (cached; the schemas change only with package
updates) into ``Setting`` records. Schemas whose file is given at run time (``<kcfgfile arg="true">``)
are used only when ``ARG_FILES`` knows their file; entries and groups with parameters (``$(name)``) are
skipped, since their real names are not known. ``search`` ranks settings by how many of the user's words
appear in their label, key and group, then their explanation (``score``); ``find`` looks one up exactly; ``checked_value``
turns a value into the text KConfig stores, or raises ``ValueError`` saying what is allowed.

Pure parsing; no file is written here, and a schema that cannot be read is skipped.
"""

from __future__ import annotations

import functools
import math
import os
import re
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from pathlib import Path

# Schemas whose configuration file is chosen by the program at run time; the ones whose file is known.
ARG_FILES = {"kwin.kcfg": "kwinrc", "nightlightsettings.kcfg": "kwinrc"}
# Settings files of single applications; on a tie, the desktop's own settings are listed first.
APP_FILES = frozenset({"arkrc", "dolphinrc", "kcalcrc", "spectaclerc", "ffmpegthumbsrc", "jpegcreatorrc",
                       "systemmonitorrc", "kwalletrc", "systemsettingsrc"})
NUMBER_TYPES = {"Int", "UInt", "IntList", "Double", "LongLong", "ULongLong"}
_WORD = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class Setting:
    file: str  # the configuration file, as kwriteconfig6 --file takes it ("kwinrc")
    group: str
    key: str
    type: str  # KConfigXT type: Bool, Int, UInt, Double, String, Enum, Color, Font, StringList, ...
    label: str = ""
    explanation: str = ""
    default: str = ""
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    schema: str = ""  # the .kcfg file it came from
    words: frozenset[str] = field(default=frozenset(), compare=False)  # from the label, key and group
    context: frozenset[str] = field(default=frozenset(), compare=False)  # from the explanation and schema name

    def describe(self) -> str:
        allowed = (f"one of {', '.join(self.choices)}" if self.choices else
                   f"{self.type} from {_number(self.minimum)} to {_number(self.maximum)}"
                   if self.minimum is not None and self.maximum is not None else self.type)
        text = f"{self.file} [{self.group}] {self.key}: {allowed}"
        if self.default:
            text += f", default {self.default}"
        if self.label:
            text += f". {self.label}"
        return text


def _number(value: float | None) -> str:
    return "" if value is None else (str(int(value)) if float(value).is_integer() else str(value))


def schema_dirs() -> list[Path]:
    roots = [os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")]
    roots += (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    return [Path(root) / "config.kcfg" for root in roots if root]


def _text(element: ElementTree.Element | None) -> str:
    return " ".join((element.text or "").split()) if element is not None else ""


def _tag(element: ElementTree.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _child(element: ElementTree.Element, name: str) -> ElementTree.Element | None:
    return next((child for child in element if _tag(child) == name), None)


def _float(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse(path: Path) -> list[Setting]:
    """The settings one schema describes; [] when its file is unknown or it cannot be read."""
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError):
        return []
    source = _child(root, "kcfgfile")
    file = ARG_FILES.get(path.name, "") if source is None or source.get("arg") == "true" else source.get("name", "")
    if not file:
        return []
    found = []
    for group in (child for child in root if _tag(child) == "group"):
        group_name = group.get("name", "")
        if not group_name or "$(" in group_name:
            continue
        for entry in (child for child in group if _tag(child) == "entry"):
            key = entry.get("key") or entry.get("name") or ""
            if not key or "$(" in key or _child(entry, "parameter") is not None:
                continue
            choices_element = _child(entry, "choices")
            choices = tuple(choice.get("name", "") for choice in choices_element or () if _tag(choice) == "choice"
                            and choice.get("name")) if choices_element is not None else ()
            label, explanation = _text(_child(entry, "label")), _text(_child(entry, "whatsthis")) or _text(_child(entry, "tooltip"))
            words = frozenset(_WORD.findall(" ".join([label, re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key),
                                                       re.sub(r"(?<=[a-z])(?=[A-Z])", " ", group_name)]).lower()))
            context = frozenset(_WORD.findall(f"{explanation} {path.stem}".lower())) - words
            found.append(Setting(file=file, group=group_name, key=key, type=entry.get("type", "String"), label=label,
                                 explanation=explanation, default=_text(_child(entry, "default")), choices=choices,
                                 minimum=_float(_text(_child(entry, "min"))), maximum=_float(_text(_child(entry, "max"))),
                                 schema=path.name, words=words, context=context))
    return found


@functools.lru_cache(maxsize=1)
def settings() -> tuple[Setting, ...]:
    """Every setting in the installed schemas; the first schema to describe a file, group and key wins."""
    seen: dict[tuple[str, str, str], Setting] = {}
    for folder in schema_dirs():
        try:
            paths = sorted(folder.glob("*.kcfg"))
        except OSError:
            continue
        for path in paths:
            for setting in parse(path):
                seen.setdefault((setting.file, setting.group, setting.key), setting)
    return tuple(seen.values())


def score(setting: Setting, wanted: list[str]) -> int:
    """How well ``wanted`` words describe ``setting``: a word of its label, key or group counts 3 (2 when it
    only starts one), a word of its explanation or schema name 1."""
    total = 0
    for word in wanted:
        if word.endswith("s") and len(word) > 3 and word not in setting.words and word[:-1] in setting.words:
            word = word[:-1]  # "fonts" finds "font"
        if word in setting.words:
            total += 3
        elif any(known.startswith(word) for known in setting.words):
            total += 2
        elif word in setting.context or any(known.startswith(word) for known in setting.context):
            total += 1
    return total


def search(words: str, limit: int = 12, extra: tuple[Setting, ...] = ()) -> list[Setting]:
    """Settings (and ``extra`` ones) ranked by ``score``; only those at least half as good as the best."""
    wanted = [word for word in _WORD.findall(words.lower()) if len(word) > 1]
    if not wanted:
        return []
    scored = sorted(((-score(setting, wanted), setting.file in APP_FILES, setting.file, setting.group, setting.key, setting)
                     for setting in (*settings(), *extra)), key=lambda item: item[:5])
    best = -scored[0][0] if scored else 0
    return [item[-1] for item in scored if best and -item[0] * 2 >= best][:limit]


def find(file: str, group: str, key: str) -> Setting | None:
    return next((setting for setting in settings()
                 if (setting.file, setting.group, setting.key) == (file, group, key)), None)


def checked_value(setting: Setting, value: object) -> str:
    """``value`` as KConfig stores it for ``setting``; ``ValueError`` names what is allowed."""
    if setting.type == "Bool":
        if isinstance(value, bool):
            return "true" if value else "false"
        if str(value).lower() in ("true", "false"):
            return str(value).lower()
        raise ValueError(f"{setting.key} is true or false")
    if setting.choices:
        match = next((choice for choice in setting.choices if choice.lower() == str(value).lower()), None)
        if match is None:
            raise ValueError(f"{setting.key} is one of {', '.join(setting.choices)}")
        return match
    if setting.type in NUMBER_TYPES and setting.type != "IntList":
        number = _float(str(value)) if not isinstance(value, bool) else None
        if number is None or (setting.type != "Double" and not number.is_integer()):
            raise ValueError(f"{setting.key} is a {'number' if setting.type == 'Double' else 'whole number'}")
        if setting.type == "UInt" and number < 0:
            raise ValueError(f"{setting.key} cannot be negative")
        if (setting.minimum is not None and number < setting.minimum) or (setting.maximum is not None and number > setting.maximum):
            raise ValueError(f"{setting.key} is from {_number(setting.minimum)} to {_number(setting.maximum)}")
        return _number(number)  # 5, not 5.0; 0.25 stays 0.25
    if not isinstance(value, (str, int, float)) or isinstance(value, bool) or "\n" in str(value):
        raise ValueError(f"{setting.key} is one line of text")
    return str(value)
