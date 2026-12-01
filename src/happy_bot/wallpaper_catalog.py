"""The wallpapers on this computer, one entry each, for the chat's wallpaper picker.

Asked for by the maintainer on 2026-11-30, after a model answered "show me my wallpapers" with a list of
file paths: KDE's wallpapers are folder packages (``/usr/share/wallpapers/Next``) holding one picture per
screen size, so a plain file search lists each of them several times by a size such as
``5120x2880.png``. ``choices`` reads them the way System Settings' Wallpaper page does:

- the ``wallpapers`` folder of every XDG data directory (``~/.local/share/wallpapers`` first, then
  ``XDG_DATA_DIRS``, by default ``/usr/local/share`` and ``/usr/share``), plus ``Wallpapers`` in the
  user's Pictures folder;
- a package (a folder with ``metadata.json`` and ``contents/images``) is one entry, named by its
  ``KPlugin.Name`` and set as the package itself (``target``), so Plasma picks the picture for each
  screen; its ``preview`` is the picture nearest ``PREVIEW_SIZE``, which is enough for a thumbnail and
  much cheaper to load than the largest;
- any other picture (loose in those folders, or in a plain folder inside them, up to ``MAX_DEPTH`` levels)
  is an entry of its own, named from its file name.

Each entry is ``{"name", "target", "preview", "current"}``; ``current`` marks the one the desktop shows
(``tools.appearance.current_wallpaper``). Packages come first, then pictures, each by name; at most
``MAX_CHOICES``. ``allowed(target)`` says whether a path is one of today's choices, so the picker's
"set" request (wallpaper_routes.py) can set nothing else. Reading is cached for ``CACHE_SECONDS``.
Nothing is written.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".jxl")
PREVIEW_SIZE = (1920, 1080)  # the package picture nearest this is the thumbnail's source
MAX_DEPTH = 2  # plain folders inside a wallpapers folder are read this deep
MAX_CHOICES = 120
CACHE_SECONDS = 30.0
_SIZE_NAME = re.compile(r"^(\d+)x(\d+)$")
_cache: tuple[float, list[dict[str, Any]]] | None = None
_lock = threading.Lock()


def folders() -> list[Path]:
    """Where wallpapers are kept, the user's own first."""
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    data_dirs = [Path(entry) for entry in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
                 if entry]
    from .pictures import pictures_folder
    found: list[Path] = []
    for folder in [data_home / "wallpapers", pictures_folder().parent / "Wallpapers",
                   *(entry / "wallpapers" for entry in data_dirs)]:
        if folder.is_dir() and folder.resolve() not in [seen.resolve() for seen in found]:
            found.append(folder)
    return found


def _package_name(folder: Path) -> str:
    try:
        name = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))["KPlugin"]["Name"]
    except (OSError, ValueError, KeyError, TypeError):
        name = ""
    return str(name).strip() or folder.name


def _preview(images: Path) -> str:
    """The package picture whose size is nearest ``PREVIEW_SIZE`` (landscape preferred), or ""."""
    best: tuple[tuple[int, int], str] | None = None
    for picture in images.iterdir():
        if picture.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        size = _SIZE_NAME.match(picture.stem)
        width, height = (int(size[1]), int(size[2])) if size else PREVIEW_SIZE
        key = (0 if width >= height else 1, abs(width - PREVIEW_SIZE[0]) + abs(height - PREVIEW_SIZE[1]))
        if best is None or key < best[0]:
            best = (key, str(picture))
    return best[1] if best else ""


def _picture_name(path: Path) -> str:
    return " ".join(re.sub(r"[_-]+", " ", path.stem).split()) or path.name


def _read() -> list[dict[str, Any]]:
    packages: dict[str, dict[str, Any]] = {}
    pictures: dict[str, dict[str, Any]] = {}

    def walk(folder: Path, depth: int) -> None:
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(".") or entry.is_symlink() and not entry.exists():
                continue
            if entry.is_dir():
                images = entry / "contents" / "images"
                if (entry / "metadata.json").is_file() and images.is_dir():
                    preview = _preview(images)
                    if preview and entry.name not in packages:  # the user's own copy of a package wins
                        packages[entry.name] = {"name": _package_name(entry), "target": str(entry),
                                                "preview": preview}
                elif depth < MAX_DEPTH:
                    walk(entry, depth + 1)
            elif entry.suffix.lower() in IMAGE_EXTENSIONS and str(entry) not in pictures:
                pictures[str(entry)] = {"name": _picture_name(entry), "target": str(entry), "preview": str(entry)}

    for root in folders():
        walk(root, 1)
    ordered = sorted(packages.values(), key=lambda item: item["name"].lower()) + \
        sorted(pictures.values(), key=lambda item: item["name"].lower())
    return ordered[:MAX_CHOICES]


def _same(first: str, second: str) -> bool:
    return bool(first) and os.path.realpath(first.rstrip("/")) == os.path.realpath(second.rstrip("/"))


def choices(*, current: str | None = None) -> list[dict[str, Any]]:
    """The wallpapers to choose from (see the module docstring). ``current`` is the wallpaper shown, when
    the caller read it already; otherwise it is read from the desktop."""
    global _cache
    with _lock:
        if _cache is None or time.monotonic() - _cache[0] > CACHE_SECONDS:
            _cache = (time.monotonic(), _read())
        found = [dict(item) for item in _cache[1]]
    if current is None:
        from .tools.appearance import current_wallpaper
        current = str(current_wallpaper().get("image") or "")
    for item in found:
        item["current"] = _same(current, item["target"])
    return found


def allowed(target: str) -> bool:
    """Whether ``target`` is one of the wallpapers ``choices`` offers now."""
    return any(_same(target, item["target"]) for item in choices(current=""))


def clear_cache() -> None:
    global _cache
    with _lock:
        _cache = None
