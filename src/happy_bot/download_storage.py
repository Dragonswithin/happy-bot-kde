"""Where Happy Bot keeps its large downloads, and moving them when the user picks another folder.

Three downloads run to tens or hundreds of gigabytes: the offline library's archives (offline_setup.py),
the local chat engine with its models (local_chat.py) and the picture generator with its models
(picture_setup.py). The ``storage`` settings section accepts separate models, archives and pictures folders with a legacy shared default,
``large_downloads``: ``""`` (the default) keeps them in Happy Bot's data folder,
``$XDG_DATA_HOME/happy-bot/library``, ``$XDG_DATA_HOME/happy-bot/features/local-chat`` and
``.../features/pictures``; a chosen folder holds them as ``<folder>/library``, ``<folder>/local-chat``
and ``<folder>/pictures``. ``library_folder``, ``local_chat_folder`` and ``picture_folder`` are where
everything else asks. Archives the Wikipedia-only version downloaded are in a ``wikipedia`` folder
beside it; while that still holds archives it stays the library's folder, and a move takes them to
``library`` in the new place. Other persistent feature stores use feature_locations.py to preserve the paths recorded in existing installations.

``inspect`` says whether a folder can be used, before anything is saved: it must be an absolute path to
a folder Happy Bot can write, not one of Happy Bot's private stores (tool_storage.py) and not a folder
a sync client uploads (Nextcloud, ownCloud, Syncthing or Dropbox, from their own settings files),
which would copy hundreds of gigabytes to the cloud. A removable or network drive is allowed with a
warning, since the offline library and local chat stop working while it is missing. It also reports the free
space there.

Changing the folder moves what is already downloaded (``MoveJob``, one at a time, in the daemon's
background; the settings page follows it through ``status``). It refuses while a library download
or local chat setup is running. The local chat engine is stopped during the move. Everything is moved
first, a rename on the same drive and a copy across drives; only then are the settings, the
library's reader and the local chat service pointed at the new folder and the old copies deleted. If
anything fails, what was moved is put back (renames undone, copies deleted) and nothing is changed.
"""

from __future__ import annotations

import configparser
import json
import os
import re
import shutil
import threading
import tempfile
import xml.etree.ElementTree as ElementTree
from contextlib import contextmanager
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import feature_runtime, tool_storage

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

DEFAULTS = {"large_downloads": ""}
SPACE_MARGIN = 1024**3  # left free on the new drive after a copy, in bytes
CHUNK = 8 * 1024**2
NETWORK_FILESYSTEMS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "sshfs", "fuse.sshfs", "davfs", "fuse.davfs2",
                       "fuse.rclone", "9p", "ceph", "glusterfs", "fuse.glusterfs"}


class StorageError(ValueError):
    """The folder cannot be used, or the move could not start; the message says why."""


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def validate_storage(raw: Any) -> dict[str, Any]:
    """The ``storage`` settings section, normalised; raises ``StorageError``."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise StorageError("storage must be an object")
    unknown = set(raw) - {"large_downloads", "models", "archives", "pictures"}
    if unknown:
        raise StorageError(f"storage: unknown setting {sorted(unknown)[0]!r}")
    result = {}
    for key, folder in (DEFAULTS | raw).items():
        if not isinstance(folder, str) or len(folder) > 4096 or "\0" in folder:
            raise StorageError(f"storage.{key} must be a folder path")
        folder = os.path.expanduser(folder.strip())
        if folder and not os.path.isabs(folder):
            raise StorageError(f"storage.{key} must be an absolute path")
        result[key] = os.path.normpath(folder) if folder else ""
    return result


def _chosen(settings, kind="large_downloads"):
    storage = (settings or {}).get("storage") or {}
    return storage.get(kind, storage.get("large_downloads", ""))


def destination(settings, kind, value):
    if kind not in ("models", "archives", "pictures", "large_downloads"):
        raise StorageError("Unknown download location.")
    locations = {} if kind == "large_downloads" else settings.get("storage", {})
    return {**settings, "storage": validate_storage({**locations, kind: value})}


def library_folder(settings: dict[str, Any] | None = None) -> Path:
    """Where Happy Bot downloads the offline library's archives (see the module docstring for ``wikipedia``)."""
    chosen = _chosen(settings, "archives")
    base = Path(chosen) if chosen else data_home() / "happy-bot"
    return base / "wikipedia" if library_files(base / "wikipedia") else base / "library"


def _new_library(settings: dict[str, Any] | None = None) -> Path:
    """Where the archives go when the large downloads move: ``library``, never the older ``wikipedia``."""
    chosen = _chosen(settings, "archives")
    return (Path(chosen) if chosen else data_home() / "happy-bot") / "library"


def local_chat_folder(settings: dict[str, Any] | None = None) -> Path:
    """Where the local chat engine, its models and its home folder live."""
    chosen = _chosen(settings, "models")
    return Path(chosen) / "local-chat" if chosen else feature_runtime.folder() / "local-chat"


def picture_folder(settings: dict[str, Any] | None = None) -> Path:
    """Where the picture generator and its models live (picture_setup.py)."""
    chosen = _chosen(settings, "pictures")
    return Path(chosen) / "pictures" if chosen else feature_runtime.folder() / "pictures"


def _existing(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def sync_folders(home: Path | None = None) -> list[Path]:
    """Folders a sync client on this computer uploads, from the clients' own settings files."""
    home = home or Path.home()
    found: list[Path] = []
    for config in (".config/Nextcloud/nextcloud.cfg", ".config/ownCloud/owncloud.cfg",
                   ".var/app/com.nextcloud.desktopclient.nextcloud/config/Nextcloud/nextcloud.cfg"):
        try:
            text = (home / config).read_text(errors="replace")
        except OSError:
            continue
        found += [Path(value.strip()) for value in re.findall(r"^\S*localPath=(.+)$", text, re.M)]
    for config in (".local/state/syncthing/config.xml", ".config/syncthing/config.xml"):
        try:
            tree = ElementTree.parse(home / config)
        except (OSError, ElementTree.ParseError):
            continue
        found += [Path(os.path.expanduser(item.get("path", ""))) for item in tree.iter("folder") if item.get("path")]
    try:
        info = json.loads((home / ".dropbox/info.json").read_text())
        found += [Path(account["path"]) for account in info.values() if isinstance(account, dict) and account.get("path")]
    except (OSError, ValueError, AttributeError):
        pass
    return [path for path in found if path.is_absolute()]


def _mount(path: Path, mountinfo: str = "/proc/self/mountinfo") -> tuple[str, str, str]:
    """``(mount point, filesystem type, source)`` of the mount holding ``path``."""
    best = ("/", "", "")
    try:
        lines = Path(mountinfo).read_text().splitlines()
    except OSError:
        return best
    for line in lines:
        fields, _, rest = line.partition(" - ")
        parts, tail = fields.split(), rest.split()
        if len(parts) < 5 or len(tail) < 2:
            continue
        point = parts[4].replace("\\040", " ")
        if (path == Path(point) or path.is_relative_to(point)) and len(point) >= len(best[0]):
            best = (point, tail[0], tail[1])
    return best


def _removable(source: str) -> bool:
    """Whether the block device ``source`` (``/dev/sdb1``) is marked removable; a partition's own folder in
    sysfs sits inside its disk's, so ``..`` reaches the disk's flag."""
    name = os.path.basename(source)
    for flag in (f"/sys/class/block/{name}/removable", f"/sys/class/block/{name}/../removable"):
        try:
            return Path(flag).read_text().strip() == "1"
        except OSError:
            continue
    return False


def inspect(folder: str, home: Path | None = None) -> dict[str, Any]:
    """``{"ok", "folder", "free", "problem", "warning"}``: whether ``folder`` can hold the large downloads."""
    result = {"ok": False, "folder": folder, "free": 0, "problem": "", "warning": ""}
    if not folder:
        result.update(ok=True, folder="", free=_free(data_home()))
        return result
    path = Path(os.path.expanduser(folder))
    if not path.is_absolute():
        result["problem"] = "Choose a folder on this computer."
        return result
    path = path.resolve()
    result["folder"] = str(path)
    try:
        tool_storage.checked_path(path, tree=True)
    except tool_storage.PrivateStorageError:
        result["problem"] = "Happy Bot keeps this location private. Choose another folder."
        return result
    for synced in sync_folders(home):
        if path == synced or path.is_relative_to(synced):
            result["problem"] = (f"{synced} is uploaded by a sync client; large downloads there would be copied "
                                 "to the cloud. Choose a folder outside it.")
            return result
    existing = _existing(path)
    if path.exists() and not path.is_dir():
        result["problem"] = "That is a file, not a folder."
        return result
    if not os.access(existing, os.W_OK | os.X_OK):
        result["problem"] = "Happy Bot cannot write there. Choose a folder in your home or on a drive you own."
        return result
    point, kind, source = _mount(existing)
    if kind in NETWORK_FILESYSTEMS:
        result["warning"] = "Files stored on this network drive are unavailable when it is disconnected."
    elif point.startswith(("/run/media/", "/media/")) or _removable(source):
        result["warning"] = "Files stored on this removable drive are unavailable when it is unplugged."
    result.update(ok=True, free=_free(existing))
    return result


def _free(path: Path) -> int:
    try:
        return shutil.disk_usage(_existing(path)).free
    except OSError:
        return 0


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for parent, _, files in os.walk(path):
        for name in files:
            try:
                total += (Path(parent) / name).lstat().st_size
            except OSError:
                pass
    return total


def library_files(folder: Path) -> list[Path]:
    """The archives Happy Bot downloaded into ``folder``, finished or not."""
    try:
        return sorted(path for path in folder.iterdir()
                      if path.is_file() and (path.name.endswith(".zim") or path.name.endswith(".zim.partial")))
    except OSError:
        return []


def held(settings: dict[str, Any], kind="large_downloads") -> list[Path]:
    """What is in the large-downloads folder now: offline archives and the local chat and picture folders."""
    folders = {"models": local_chat_folder(settings), "pictures": picture_folder(settings)}
    archives = library_files(library_folder(settings)) if kind in ("archives", "large_downloads") else []
    return archives + [f for key, f in folders.items() if kind in (key, "large_downloads") and f.is_dir() and any(f.iterdir())]


def _moves(current: dict[str, Any], new: dict[str, Any]) -> list["_Move"]:
    moves = [_Move(path, _new_library(new) / path.name) for path in library_files(library_folder(current))
             if _chosen(current, "archives") != _chosen(new, "archives")]
    chat = local_chat_folder(current)
    if chat.is_dir() and any(chat.iterdir()):
        moves.append(_Move(chat, local_chat_folder(new)))
    drawing = picture_folder(current)
    if drawing.is_dir() and any(drawing.iterdir()):
        moves.append(_Move(drawing, picture_folder(new)))
    return [move for move in moves if move.source != move.target]


class _Move:
    """One file or folder moved to ``target``: a rename on the same drive, else a copy (``finish`` deletes
    the original). ``undo`` puts things back as they were."""

    def __init__(self, source: Path, target: Path) -> None:
        self.source, self.target = source, target
        self.renamed = False

    def run(self, progress: Callable[[int], None], cancel: threading.Event) -> None:
        if os.path.lexists(self.target):
            raise StorageError(f"{self.target} already exists. Move or delete it, then try again.")
        self.target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.stat(self.source).st_dev == os.stat(self.target.parent).st_dev:
            os.rename(self.source, self.target)
            self.renamed = True
            progress(_size(self.target))
            return
        # Stage a cross-volume copy beside its destination. Failed and cancelled copies
        # are removed here, leaving the original usable and the same destination retryable.
        with tempfile.TemporaryDirectory(dir=self.target.parent) as temporary:
            staged = Path(temporary) / "copy"
            if self.source.is_file():
                self._copy_file(self.source, staged, progress, cancel)
            else:
                def copy(source, target):
                    self._copy_file(Path(source), Path(target), progress, cancel)
                    return target
                shutil.copytree(self.source, staged, symlinks=True, copy_function=copy)
            if cancel.is_set():
                raise StorageError("The move was stopped; nothing was changed.")
            staged.rename(self.target)

    @staticmethod
    def _copy_file(source: Path, target: Path, progress: Callable[[int], None], cancel: threading.Event) -> None:
        with source.open("rb") as reading, target.open("xb") as writing:
            while chunk := reading.read(CHUNK):
                if cancel.is_set():
                    raise StorageError("The move was stopped; nothing was changed.")
                writing.write(chunk)
                progress(len(chunk))
        shutil.copystat(source, target)

    def finish(self) -> None:
        if not self.renamed:
            shutil.rmtree(self.source) if self.source.is_dir() else self.source.unlink()

    def undo(self) -> None:
        if self.renamed:
            os.rename(self.target, self.source)
        elif self.target.is_dir():
            shutil.rmtree(self.target, ignore_errors=True)
        elif self.target.exists():
            self.target.unlink()


@contextmanager
def starting_download(server, kind, error_type):
    job = getattr(server, "download_storage", None)
    if job is None:
        yield
        return
    with job.lock:
        if job.running and job.state.get("kind", "large_downloads") in (kind, "large_downloads"):
            raise error_type("Wait for the storage move to finish before starting this download.")
        yield


class MoveJob:
    """Changing the large-downloads folder, moving what is there, in the background (see the module docstring)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.state: dict[str, Any] = {"state": "idle"}
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def status(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.state)

    def _set(self, **changes: Any) -> None:
        with self.lock:
            self.state.update(changes)

    def start(self, server: "AssistantServer", folder: str, kind="large_downloads") -> dict[str, Any]:
        """Use ``folder`` (``""`` for the default) for large downloads; returns the job's state."""
        value = validate_storage({"large_downloads": folder})["large_downloads"]
        checked = inspect(value)
        if not checked["ok"]:
            raise StorageError(checked["problem"])
        value = checked["folder"]
        with self.lock:
            if self.running:
                raise StorageError("The downloads are already being moved.")
            if kind in ("archives", "large_downloads") and server.library_download.running:
                raise StorageError("Wait for the library download to finish, or stop it, before changing the folder.")
            worker = server.local_chat_setup.worker
            if kind in ("models", "large_downloads") and worker and worker.is_alive():
                raise StorageError("Wait for local chat setup to finish before changing the folder.")
            picture_job = getattr(server, "picture_setup", None)
            if kind in ("pictures", "large_downloads") and picture_job and picture_job.status()["state"] == "working":
                raise StorageError("Wait for image generation setup to finish before changing the folder.")
            new = destination(server.settings, kind, value)
            roots = [local_chat_folder(new), picture_folder(new), _new_library(new)]
            if any(a.resolve().is_relative_to(b.resolve()) for i, a in enumerate(roots) for j, b in enumerate(roots) if i != j):
                raise StorageError("Choose a folder outside the other download locations.")
            moves = _moves(server.settings, new)
            if any(move.target.resolve().is_relative_to(move.source.resolve()) for move in moves):
                raise StorageError("Choose a folder outside the downloads being moved.")
            total = sum(_size(move.source) for move in moves)
            self.cancel.clear()
            self.state = {"state": "moving", "kind": kind, "folder": value, "done_bytes": 0, "total_bytes": total, "message": ""}
            self._thread = threading.Thread(target=copy_context().run, args=(self._run, server, new, kind, moves, total),
                                            daemon=True, name="download-storage-move")
            self._thread.start()
        return self.status()

    def _run(self, server: "AssistantServer", new_settings: dict, kind: str, moves: list[_Move], total: int) -> None:
        from . import local_chat, offline_setup, picture_setup

        done = 0

        def progress(count: int) -> None:
            nonlocal done
            done += count
            self._set(done_bytes=min(done, total))

        archives_changed = _chosen(server.settings, "archives") != _chosen(new_settings, "archives")
        old_library, new_library = str(library_folder(server.settings)), str(_new_library(new_settings))
        old_chat, new_chat = local_chat_folder(server.settings), local_chat_folder(new_settings)
        old_drawing, new_drawing = picture_folder(server.settings), picture_folder(new_settings)
        drawing_paused = drawing_moved = False
        units = server.manage_units
        finished: list[_Move] = []
        paused = rewritten = False
        try:
            crossing = [move for move in moves
                        if os.stat(move.source).st_dev != os.stat(_existing(move.target.parent)).st_dev]
            needed = sum(_size(move.source) for move in crossing)
            if needed and _free(crossing[0].target.parent) < needed + SPACE_MARGIN:
                raise StorageError("There is not enough free space there for what is already downloaded.")
            if units and any(move.source == old_chat for move in moves):
                paused = local_chat.pause(server.unit_dir)
            if units and any(move.source == old_drawing for move in moves):
                drawing_paused = picture_setup.pause(server.unit_dir)
            for move in moves:
                move.run(progress, self.cancel)
                finished.append(move)
            if units and old_chat != new_chat:
                local_chat.relocate(server.unit_dir, new_chat, restart=False)
                rewritten = True
            if units and old_drawing != new_drawing:
                picture_setup.relocate(server.unit_dir, new_drawing, restart=False)
                drawing_moved = True

            def change(settings: dict[str, Any]) -> None:
                settings["storage"] = new_settings["storage"]
                if archives_changed:
                    offline_setup.point_reader(settings, old_library, new_library)

            server.mutate_settings(change)
        except Exception as error:  # noqa: BLE001  any failure puts things back; the job never stays "moving"
            for move in reversed(finished):
                try:
                    move.undo()
                except OSError:
                    pass
            if rewritten or paused:
                try:
                    local_chat.relocate(server.unit_dir, old_chat, restart=paused)
                except local_chat.SetupError:
                    pass
            if drawing_moved or drawing_paused:
                try:
                    picture_setup.relocate(server.unit_dir, old_drawing, restart=drawing_paused)
                except picture_setup.SetupError:
                    pass
            self._set(state="failed", message=f"The folder was not changed. {error}")
            return
        library = server.settings["library"]
        if archives_changed and new_library in library.get("folders", []) and old_library != new_library and library.get("server"):
            server.mcp.restart(library["server"])
        problem = ""
        if paused:
            try:
                local_chat.relocate(server.unit_dir, new_chat, restart=True)
            except local_chat.SetupError as error:
                problem = f" {error}"
        if drawing_paused:
            try:
                picture_setup.relocate(server.unit_dir, new_drawing, restart=True)
            except picture_setup.SetupError as error:
                problem += f" {error}"
        for move in finished:
            try:
                move.finish()
            except OSError as error:
                problem += f" The old copy of {move.source.name} could not be deleted: {error}"
        label = {"models": "Chat models", "archives": "Library archives", "pictures": "Image models"}.get(kind, "Large downloads")
        where = _chosen(new_settings, kind) or "Happy Bot's own folder"
        self._set(state="done", done_bytes=total, message=f"{label} now go to {where}."
                  + (" What was already downloaded was moved." if moves else "") + problem)


def status(server: "AssistantServer", kind="large_downloads") -> dict[str, Any]:
    """The settings page's view: the folder in use, its free space, what it holds and any move under way."""
    folder = _chosen(server.settings, kind)
    checked = inspect(folder)
    stores = {"models": local_chat_folder, "archives": library_folder, "pictures": picture_folder}
    current = stores[kind](server.settings) if kind in stores else Path(folder or data_home() / "happy-bot")
    default = stores[kind]({}) if kind in stores else data_home() / "happy-bot"
    return {"folder": folder, "default_folder": str(default), "paths": [str(current)], "recommended_paths": [str(default)],
            "free": checked["free"],
            "warning": checked["warning"], "used_bytes": sum(_size(path) for path in held(server.settings, kind)), "library": str(library_folder(server.settings)),
            "local_chat": str(local_chat_folder(server.settings)), "move": server.download_storage.status()}
