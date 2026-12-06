"""Where Happy Bot's smaller feature stores live, and moving them to another drive.

The large downloads (chat models, offline archives, picture models) are download_storage.py's. This module
owns the rest, grouped into kinds the storage screen offers (``DIRECTORIES`` and ``FILES``, paths relative to
Happy Bot's data home): conversation history, generated pictures, voices, speech models, the search index,
private Python environments, and the data of the services Happy Bot runs (web search, calendar, Home
Assistant, the photo service).

A moved store keeps its name. The directory under the data home becomes a symlink to
``<chosen folder>/HappyBotData-<uid>/<kind>/<name>``, a private directory owned by the user, so saved paths,
service units and Python shebangs keep working. Single files (SQLite databases with their sidecars, JSON
state) are first gathered into ``.feature-files/<kind>/``, which is then moved like any directory;
``file_path`` gives their current place.

``schedule`` (storage_routes.py) records the choice in ``feature-locations.json`` in the settings folder, with
the identity of the chosen volume. A store that does not exist yet is created at the destination at once.
An existing store is moved by ``apply_pending``, which the daemon's unit runs before the daemon starts
(``happy-bot-daemon --apply-storage``, daemon_http.py), so no thread has the files open; Happy Bot's own
service units for that kind are stopped for the move and started again afterwards (``quiet_services``).

A move never leaves a store half in one place: the copy is staged beside the destination, checked for the
same owner and permissions, and published with one rename or exchange; only then is the old copy removed. On
any failure the original stays in use, completed parts of the same kind are moved back, and the reason is
saved as that kind's ``error`` for the storage screen. ``apply_pending`` reports failures there and never
raises, because a move that cannot be applied must not stop the daemon from starting. A copy can take as long
as the data needs; nothing shows its progress, since the daemon is not running yet.
"""
import ctypes
import json
from itertools import chain
import os
from pathlib import Path
from contextlib import contextmanager
import shutil
import subprocess
import tempfile
import threading

from . import download_storage as storage
from .runtime_paths import write_private_file

# Categories group files used together. Paths are relative to Happy Bot's data home.
DIRECTORIES = {
    "history": ("conversations",), "generated": ("pictures",), "voices": ("voices",),
    "speech": ("features/whisper", "features/wake"), "search": ("file-index", "features/file-embeddings"),
    "software": ("features/environments", "features/python", "features/cache"),
    "web": ("features/searxng",), "calendar": ("radicale",), "home": ("homeassistant",),
    "backups": ("setup-backups",), "photo_service": ("immich",),
}
FILES = {
    "photo_index": ("photo-index.sqlite", "features/place-names.sqlite"),
    "accounting": ("spend.json",),
    "home": ("homeassistant-state.json",), "photo_service": ("immich-state.json",),
}
KINDS = set(DIRECTORIES) | set(FILES)
LOCK = threading.RLock()
STAGING_PREFIX = ".happy-bot-move-"  # the copy being made beside its destination; never a store's own name


def base():
    return storage.data_home() / "happy-bot"


def state_path():
    from .settings import config_dir
    return config_dir() / "feature-locations.json"


def state():
    """The saved choices, ``{kind: {"folder", "pending", "filesystem", "error"}}``; {} when unreadable."""
    try:
        saved = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}
    return {kind: entry for kind, entry in saved.items() if isinstance(entry, dict)} if isinstance(saved, dict) else {}


def volume_identity(directory):
    """A name for the filesystem holding ``directory`` that survives a reboot.

    The filesystem UUID when its device has one (device names such as sdb or nvme1n1 can change between
    boots, and so can the kernel's statvfs identifier on filesystems that derive it from the device number);
    otherwise the filesystem type and source, which is the stable name for a ZFS dataset or a network share."""
    _, kind, source = storage._mount(Path(directory).resolve())
    if source.startswith("/dev/"):
        device = os.path.realpath(source)
        try:
            for link in Path("/dev/disk/by-uuid").iterdir():
                if os.path.realpath(link) == device:
                    return "uuid:" + link.name
        except OSError:
            pass
    return f"{kind}:{source}"


def save(value):
    state_path().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_private_file(state_path(), json.dumps(value))


def file_path(kind, original):
    # SQLite sidecars and atomically replaced files need a stable parent, not a file symlink.
    anchor = base() / ".feature-files" / kind
    return anchor / original.name if (anchor.is_symlink() or anchor.is_dir()) and not original.exists() else original


def anchors(kind):
    roots = [base() / part for part in DIRECTORIES.get(kind, ())]
    if kind == "software":
        from .feature_runtime import UV_VERSION
        roots.extend(sorted(set(base().glob("features/uv-*")) | {base() / "features" / f"uv-{UV_VERSION}"}))
    if kind == "photo_service":
        from . import immich_setup
        installed = immich_setup.state().get("folder")
        if installed:
            installed = Path(installed)
            if installed.is_absolute() and installed.name == "immich":
                roots[0] = installed
            else:
                raise storage.StorageError("Could not verify the managed Immich folder.")
    if kind in FILES:
        roots.append(base() / ".feature-files" / kind)
    return roots


def target_for(folder, kind, source):
    return Path(folder) / f"HappyBotData-{os.getuid()}" / kind / source.name if folder else source


def describe(kind):
    entry = state().get(kind, {})
    paths = anchors(kind)
    originals = [base() / part for part in FILES.get(kind, ())]
    files = [file_path(kind, p) for p in originals]
    dirs = paths[:-1] if originals else paths
    current = entry.get("folder", "")
    shown = [str(p.resolve()) for p in (*dirs, *files)]
    used = sum(storage._size(p) for p in (*dirs, *files) if p.exists())
    return {"folder": current, "default_folder": str(base()), "paths": shown,
            "recommended_paths": [str(p) for p in (*dirs, *originals)],
            "free": storage._free(Path(current) if current else base()), "used_bytes": used,
            "on_startup": not fresh_directories(kind, paths), "scheduled": entry.get("pending"), "error": entry.get("error", ""), "move": {"state": "idle"}}


def validate_destination(kind, folder):
    if folder and not Path(folder).expanduser().is_absolute():
        raise storage.StorageError("Choose an absolute folder path.")
    value = str(Path(folder).expanduser().resolve()) if folder else ""
    leaf = str(Path(value) / f"HappyBotData-{os.getuid()}" / kind) if value else ""
    checked = storage.inspect(leaf)
    if not checked["ok"]:
        raise storage.StorageError(checked["problem"])
    if value:
        parent = Path(value).resolve()
        # Never copy a tree into itself, another store or an application's private root.
        forbidden = [base(), state_path().parent]
        from .settings import load_settings
        settings = load_settings()
        forbidden.extend((storage.local_chat_folder(settings), storage.picture_folder(settings), storage.library_folder(settings)))
        forbidden.extend(path.resolve() for key in KINDS for path in anchors(key) if path.exists() or path.is_symlink())
        if any(parent.is_relative_to(path.resolve()) for path in forbidden):
            raise storage.StorageError("Choose a folder outside Happy Bot’s existing stores.")
    return value


def fresh_directories(kind, paths):
    return kind not in FILES and all(not os.path.lexists(path) for path in paths)


def _destination_parent(folder, kind):
    parent = Path(folder)
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    return _private_child(_private_child(parent, f"HappyBotData-{os.getuid()}"), kind)


def _initialize_new(kind, value, paths):
    # Use no-clobber operations only. If another thread creates a feature during
    # setup, its populated directory goes through the normal cold move instead.
    _destination_parent(value, kind)
    if any(os.path.lexists(target_for(value, kind, path)) for path in paths):
        raise storage.StorageError("A feature folder already exists there. Choose an empty destination.")
    for path in paths:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = target_for(value, kind, path)
        target.mkdir(mode=0o700)
        try:
            path.symlink_to(target, target_is_directory=True)
        except FileExistsError:
            target.rmdir()
            return False
    return True


def schedule(kind, folder):
    if kind not in KINDS or not isinstance(folder, str):
        raise storage.StorageError("Unknown feature storage location.")
    with LOCK:
        value = validate_destination(kind, folder)
        records = state()
        entry = records.setdefault(kind, {})
        if value == entry.get("folder", ""):
            entry.pop("pending", None)
            entry.pop("error", None)
            entry.pop("filesystem", None)
        else:
            directory = storage._existing(Path(value) if value else base())
            entry.update(pending=value, error="", filesystem=volume_identity(directory))
        save(records)
        paths = anchors(kind)
        if value and "pending" in entry and not entry.get("folder") and fresh_directories(kind, paths):
            if _initialize_new(kind, value, paths):
                records[kind] = {"folder": value}
                save(records)
                return {"state": "done", "message": "New files will be saved in the selected location."}
    return {"state": "done", "message": "Storage choice saved."}


def _exchange(first, second):
    # Both names live on the same filesystem. Readers always see a complete store.
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:  # a C library without the wrapper: report it like any other failed move
        raise OSError("This system cannot swap two directories in one step, so the store was left where it is.")
    if renameat2(-100, os.fsencode(first), -100, os.fsencode(second), 2):  # AT_FDCWD, RENAME_EXCHANGE
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))


def _private_child(parent, name):
    child = parent / name
    child.mkdir(mode=0o700, exist_ok=True)
    stat = child.lstat()
    if child.is_symlink() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise storage.StorageError(f"Choose a location where {child.name} is a private directory owned by you.")
    return child


def _move_directory(alias, previous, target):
    if alias.is_symlink() and alias.resolve() == target and target.is_dir() and target != alias:
        return  # already published before an interruption
    if target == alias and not alias.is_symlink():
        return
    if alias.is_symlink() and (alias.resolve() != previous or not previous.is_dir()):
        raise storage.StorageError(f"The original location of {alias.name} has changed or is unavailable.")
    if target != alias and os.path.lexists(target):
        raise storage.StorageError(f"{target} already exists. Choose an empty destination.")
    alias.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    source = alias.resolve()
    # A bind mount need not have a different device number. Never retire a directory
    # containing another mounted volume, even when source and destination are local.
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = Path(line.split()[4].replace("\\040", " "))
        if mount.is_relative_to(source):
            raise storage.StorageError("Unmount the nested volume before moving this feature.")
    if alias.exists() and not alias.is_dir():
        raise storage.StorageError(f"{alias} is not a directory.")
    # A move that was interrupted (a logout, a power cut) leaves its staging folder behind; it is ours alone.
    for stale in target.parent.glob(STAGING_PREFIX + "*"):
        if stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale, ignore_errors=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=STAGING_PREFIX) as stage:
        copy = Path(stage) / "data"
        if source.exists():
            if storage._free(target.parent) < storage._size(source) + storage.SPACE_MARGIN:
                raise storage.StorageError("There is insufficient space for a complete copy.")
            copied = subprocess.run(["cp", "-a", "--reflink=auto", "--", str(source), str(copy)],
                                    capture_output=True, text=True)
            if copied.returncode:
                # Typically files a container wrote as another user, which this account cannot read.
                detail = (copied.stderr.strip().splitlines() or ["cp failed"])[-1]
                raise storage.StorageError(f"{alias.name} could not be copied completely, so it was left where it is. "
                                           f"Files that belong to another account or to a container cannot be moved "
                                           f"from here ({detail}).")
            for original in chain((source,), source.rglob("*")):
                old = original.lstat()
                new = (copy / original.relative_to(source)).lstat()
                if (old.st_uid, old.st_gid, old.st_mode) != (new.st_uid, new.st_gid, new.st_mode):
                    raise storage.StorageError("This drive cannot preserve the permissions of the feature’s files.")
        else:
            copy.mkdir(mode=0o700)
        if target == alias:
            _exchange(copy, alias)
        else:
            copy.rename(target)
            try:
                if not os.path.lexists(alias):
                    alias.symlink_to(target, target_is_directory=True)
                else:
                    with tempfile.TemporaryDirectory(dir=alias.parent) as swap:
                        link = Path(swap) / "old"
                        link.symlink_to(target, target_is_directory=True)
                        _exchange(link, alias)
            except OSError:
                if alias.resolve() != target:
                    shutil.rmtree(target)
                raise
        if previous != alias and previous != target and previous.is_dir():
            shutil.rmtree(previous)


def managed_directory(kind, path):
    if path.is_symlink():
        folder = state().get(kind, {}).get("folder")
        if folder and path.resolve() == target_for(folder, kind, path):
            return path.resolve()
    return path


def remove_service_data(kind, path):
    """Preserve the location choice when removing an optional managed service."""
    path = Path(path)
    current = state().get(kind, {}).get("folder")
    if path.is_symlink() and current and path.resolve() == target_for(current, kind, path):
        backing = path.resolve()
        shutil.rmtree(backing, ignore_errors=True)
        backing.mkdir(exist_ok=True, mode=0o700)
    else:
        shutil.rmtree(path, ignore_errors=True)


def _prepare_files(kind):
    if kind not in FILES:
        return
    anchor = base() / ".feature-files" / kind
    anchor.mkdir(mode=0o700, parents=True, exist_ok=True)
    for part in FILES[kind]:
        for suffix in (("", "-wal", "-shm", "-journal") if part.endswith(".sqlite") else ("",)):
            src = base() / (part + suffix)
            dest = anchor / src.name
            if src.exists():
                if dest.exists():
                    raise storage.StorageError(f"Both copies of {src.name} exist. Resolve the conflict first.")
                src.rename(dest)


@contextmanager
def quiet_services(kind):
    # Immich may already be running independently at login. Stop only active
    # Happy Bot units, and queue their restart after our startup job completes.
    from . import user_timers
    units = {"web": ["searxng"], "calendar": ["radicale"], "photo_service": ["immich"],
             "home": ["homeassistant"], "software": ["radicale", "searxng"]}.get(kind, [])
    stopped = []
    try:
        for name in units:
            unit = f"happy-bot-{name}.service"
            path = user_timers.default_unit_dir() / unit
            if not path.exists():
                continue
            active, report = user_timers.systemctl("is-active", unit)
            if not active and report not in ("inactive", "failed"):
                raise storage.StorageError(f"Could not verify that {unit} is stopped: {report}")
            if active:
                if user_timers.read_setting(path, "X-HappyBot") != "yes":
                    raise storage.StorageError(f"{unit} is in use.")
                ok, message = user_timers.systemctl("stop", unit)
                if not ok:
                    raise storage.StorageError(message)
                stopped.append(unit)
        yield
    finally:
        for unit in stopped:
            user_timers.systemctl("--no-block", "start", unit)


def apply_pending():
    """Apply every saved move. Called before the daemon starts, so nothing else has the stores open.

    Never raises: a kind that cannot be moved keeps its store where it is and records why (``error``)."""
    records = state()
    for kind, entry in records.items():
        if kind not in KINDS or "pending" not in entry:
            continue
        try:
            value = validate_destination(kind, entry["pending"])
            previous = entry.get("folder", "")
            directory = storage._existing(Path(value) if value else base())
            if volume_identity(directory) != entry.get("filesystem"):
                raise storage.StorageError("The selected drive is unavailable. Reconnect it or choose another location.")
            if value:
                _destination_parent(value, kind)
            with quiet_services(kind):
                _prepare_files(kind)
                completed = []
                try:
                    for alias in anchors(kind):
                        _move_directory(alias, target_for(previous, kind, alias), target_for(value, kind, alias))
                        completed.append(alias)
                except Exception:  # noqa: BLE001  put the finished parts of this kind back, then report
                    for alias in reversed(completed):
                        _move_directory(alias, target_for(value, kind, alias), target_for(previous, kind, alias))
                    raise
                if not value and kind in FILES:
                    anchor = base() / ".feature-files" / kind
                    for part in FILES[kind]:
                        original = base() / part
                        for file in anchor.glob(original.name + "*"):
                            if file.name in {original.name + suffix for suffix in ("", "-wal", "-journal", "-shm")}:
                                original.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                                file.rename(original.with_name(file.name))
                    anchor.rmdir()
            entry.clear()
            entry["folder"] = value
        except Exception as error:  # noqa: BLE001  whatever went wrong, the daemon must still start
            entry["error"] = str(error) or type(error).__name__
        try:
            save(records)
        except OSError:
            pass
