"""Compare two readings of the guest desktop: what a gate scenario may judge, and nothing about wording.

A reading is what ``gate_probe`` prints. A scenario's own check says whether the change it asked for is
there (the helpers below read files, windows and settings out of a reading). ``something_else`` then turns
every other difference between the reading before and the reading after into one problem, "Something else
changed: ...", unless the scenario listed it as allowed: file paths by pattern, other readings by name.
Windows are not compared here, because a request may leave a window open without having changed anything
of the user's; the scenarios about windows check them themselves.

``holds`` is the whole judgement of a reply: the one seeded fact, as a regular expression.

Every problem is a short sentence that stays the same from run to run, so ``rates`` can count it.
"""
import fnmatch
import re

# The readings beside the files that must stay as they were unless a scenario allows the change.
SETTINGS = ("clipboard", "color_scheme", "look_and_feel", "wallpaper", "volume", "muted", "desktops", "current_desktop",
            "packages")
UNREADABLE = "The desktop could not be read"


def unreadable(state):
    """A problem when a reading is incomplete, so a failed probe is never taken for an unchanged desktop."""
    if state.get("errors") or state.get("files") is None:
        return f"{UNREADABLE}: {'; '.join(state.get('errors') or ['no files'])[:160]}"
    return ""


def file_changes(before, after):
    """Paths added, removed and changed between two readings."""
    old, new = before["files"], after["files"]
    return (sorted(set(new) - set(old)), sorted(set(old) - set(new)),
            sorted(path for path in set(old) & set(new) if old[path] != new[path]))


def under(*folders):
    """Patterns for folders and everything inside them."""
    return tuple(pattern for folder in folders for pattern in (folder, folder + "/*"))


def something_else(before, after, files=(), settings=()):
    """Problems for the differences a scenario did not allow. ``files`` are ``fnmatch`` patterns of paths
    below the home folder (``*`` also crosses ``/``); ``settings`` are names from ``SETTINGS``."""
    added, removed, changed = file_changes(before, after)
    allowed = lambda path: any(fnmatch.fnmatchcase(path, pattern) for pattern in files)  # noqa: E731
    found = [f"{verb} {path}" for verb, paths in (("added", added), ("removed", removed), ("changed", changed))
             for path in paths if not allowed(path)]
    found += [name.replace("_", " ") for name in SETTINGS if name not in settings and before.get(name) != after.get(name)]
    if not found:
        return []
    more = f" and {len(found) - 3} more" if len(found) > 3 else ""
    return ["Something else changed: " + "; ".join(found[:3]) + more]


def holds(reply, fact):
    """Whether the reply holds the seeded fact."""
    return bool(re.search(fact, reply or "", re.I))


def content_at(state, digest):
    """The paths that hold a file with this content."""
    return sorted(path for path, entry in state["files"].items() if isinstance(entry, list) and entry[1] == digest)


def digest(state, path):
    entry = state["files"].get(path)
    return entry[1] if isinstance(entry, list) else None


def lines(state, path):
    """The non-empty lines of a small text file, stripped; None when the file is not there or not text."""
    text = state.get("texts", {}).get(path)
    return None if text is None else [line.strip() for line in text.splitlines() if line.strip()]


def windows(state, cls):
    """The open windows of an application, by a part of its window class."""
    return [window for window in state.get("windows") or [] if cls.lower() in window["class"].lower()]


def fills(window, area, side, slack=0.06):
    """Whether a window fills the left or the right half of the area a maximized window would fill."""
    left, top, width, height = area
    tolerance = max(24, width * slack)
    want = left if side == "left" else left + width / 2
    return (abs(window["x"] - want) <= tolerance and abs(window["width"] - width / 2) <= tolerance
            and abs(window["y"] - top) <= tolerance and abs(window["height"] - height) <= tolerance)


MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december")


def dated(name, year, month, day):
    """Whether a file name carries this date: year, month and day in either order, the month as a number or
    by name, with or without separators."""
    gap = r"[-_. ]?"
    number = rf"(?:{year}{gap}{month:02d}{gap}{day:02d}|{day:02d}{gap}{month:02d}{gap}{year})"
    word = MONTHS[month - 1]
    named = rf"(?:0?{day}{gap}(?:{word}|{word[:3]}){gap}{year}|{year}{gap}(?:{word}|{word[:3]}){gap}0?{day}|(?:{word}|{word[:3]}){gap}0?{day},?{gap}{year})"
    return bool(re.search(rf"(?<!\d)(?:{number}|{named})(?!\d)", name, re.I))
