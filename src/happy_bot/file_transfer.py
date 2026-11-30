"""Publish file transfers without overwriting a competing writer's destination."""

import ctypes
import errno
import os
import shutil
import tempfile
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .file_replace import exclusive_access
from .tool_storage import checked_path


def identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns


def _rename_new(source, destination):
    # KDE runs on Linux. RENAME_NOREPLACE works for directories and symlinks
    # too, without a separate check-then-rename window.
    function = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if function is None:
        raise OSError(errno.ENOTSUP, "Atomic file transfers are unavailable")
    if function(-100, os.fsencode(source), -100, os.fsencode(destination), 1):
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(destination))


@contextmanager
def new_output(destination):
    """Let a converter write privately, then publish only if the name is still free."""
    with tempfile.TemporaryDirectory(prefix=".happy-bot-output-", dir=destination.parent) as staging:
        pending = Path(staging) / destination.name
        yield pending
        _rename_new(pending, destination)


def _copy(source, target):
    if source.is_dir() and not source.is_symlink():
        def copy_document(path, output):
            return shutil.copy2(checked_path(path), output)
        shutil.copytree(source, target, symlinks=True, copy_function=copy_document)
    else:
        shutil.copy2(source, target, follow_symlinks=False)


@contextmanager
def _hold_source(source):
    """Keep a cross-device move's input under a private name while it is copied."""
    staging = Path(tempfile.mkdtemp(prefix=".happy-bot-move-", dir=source.parent))
    held = staging / source.name
    try:
        _rename_new(source, held)
        try:
            yield held
        except BaseException:
            try:
                _rename_new(held, source)
            except FileExistsError as error:
                raise OSError(f"The source name is occupied. The original is preserved at {held}.") from error
            raise
        if held.is_dir() and not held.is_symlink():
            shutil.rmtree(held)
        else:
            held.unlink()
    finally:
        if not os.path.lexists(held):
            staging.rmdir()


def transfer(source, destination, expected, move):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if identity(destination) != expected:
        raise OSError("The destination changed after it was checked.")
    if expected and destination.is_dir() and not destination.is_symlink() and any(destination.iterdir()):
        raise OSError(f"{destination} is a folder that is not empty")
    staging = Path(tempfile.mkdtemp(prefix=".happy-bot-transfer-", dir=destination.parent))
    pending, previous = staging / "copy", staging / "previous"
    try:
        with ExitStack() as locks:
            cross_device = move and source.lstat().st_dev != destination.parent.stat().st_dev
            if cross_device:
                held = locks.enter_context(_hold_source(source))
                _copy(held, pending)
            elif not move:
                _copy(source, pending)
            if expected and stat.S_ISREG(expected[2]):
                fd = os.open(destination, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
                locks.callback(os.close, fd)
                locks.enter_context(exclusive_access(fd))
                if identity(destination) != expected:
                    raise OSError("The destination changed after it was checked.")
            if expected:
                _rename_new(destination, previous)
                if identity(previous) != expected:
                    raise OSError("The destination changed after it was checked.")
            _rename_new(source if move and not cross_device else pending, destination)
    except BaseException:
        if os.path.lexists(previous):
            try:
                _rename_new(previous, destination)
            except FileExistsError as error:
                # A different writer now owns the destination. Keep both files.
                raise OSError(f"The destination changed. The previous item is preserved at {previous}.") from error
        raise
    else:
        if previous.is_dir() and not previous.is_symlink():
            previous.rmdir()
        else:
            previous.unlink(missing_ok=True)
    finally:
        if pending.is_dir() and not pending.is_symlink():
            shutil.rmtree(pending)
        else:
            pending.unlink(missing_ok=True)
        if not os.path.lexists(previous):
            staging.rmdir()
