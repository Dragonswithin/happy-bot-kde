"""Freeze the working sources for one acceptance run, including inputs awaiting a commit."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile


# Tracked working files are project inputs. New source and fixture files are accepted only in project trees.
_UNTRACKED_SUFFIXES = {
    "src": {".py", ".json"}, "tests": {".py", ".qml", ".js"},
    "scripts": {".py", ".sh", ".qml"}, "plasmoid": {".qml", ".js", ".mjs", ".json", ".svg", ".png"},
    "launchers": {"", ".sh", ".py"}, "systemd": {".service", ".timer", ".socket", ".target"},
    "desktop": {".desktop", ".json"}, "krunner": {".py", ".desktop", ".service", ".json"},
    "packaging": {".sh", ".install", ".service", ".desktop"}, "po": {".po"},
}
_FIXTURE_SUFFIXES = {".json", ".txt", ".csv", ".xml", ".html", ".eml", ".ics", ".vcf", ".pdf", ".png"}
_PRIVATE_NAMES = {"credential", "credentials", "secret", "secrets", "password", "passwords", "token", "tokens",
                  "private-key", "private_key", "api-key", "api_key", "apikey"}


def _git(root, *args, data=None):
    env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    return subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.logAllRefUpdates=false",
                           "-C", str(root), *args],
                          input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, env=env).stdout


def _paths(root):
    def listed(*args):
        return {os.fsdecode(raw) for raw in _git(root, "ls-files", "-z", *args).split(b"\0") if raw}

    tracked = listed("--cached")
    untracked = listed("--others", "--exclude-standard", "--", *_UNTRACKED_SUFFIXES)
    for name in untracked:
        path = Path(name)
        if any(p.startswith(".") or p.casefold() in _PRIVATE_NAMES for p in path.parts):
            continue
        if path.stem.casefold() in _PRIVATE_NAMES:
            continue
        allowed = _UNTRACKED_SUFFIXES[path.parts[0]]
        if path.parts[:2] == ("tests", "fixtures"):
            allowed = allowed | _FIXTURE_SUFFIXES
        if path.suffix.lower() in allowed or (path.parts[0] == "packaging" and path.name == "PKGBUILD"):
            tracked.add(name)
    return sorted(tracked, key=os.fsencode)


def _collect(root, destination=None):
    """Walk from a directory FD so a replaced source directory cannot expose files elsewhere."""
    digest = hashlib.sha256()
    revision = _git(root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    for name in _paths(root):
        path = Path(name)
        if path.is_absolute() or any(p in ("..", ".git") for p in path.parts):
            raise ValueError(f"Invalid project input {name}")
        dfd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for parent in path.parts[:-1]:
                try:
                    child = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
                except NotADirectoryError as error:
                    raise ValueError(f"Refusing to follow a non-directory source component in {name}") from error
                os.close(dfd)
                dfd = child
            info = os.stat(path.name, dir_fd=dfd, follow_symlinks=False)
            output = destination / path if destination is not None else None
            if output is not None:
                output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(path.name, dir_fd=dfd)
                normalized = Path(os.path.normpath(path.parent / target))
                if os.path.isabs(target) or ".." in normalized.parts or ".git" in normalized.parts:
                    raise ValueError(f"Project symlink {name} points outside the snapshot inputs")
                contents = hashlib.sha256(os.fsencode(target)).digest()
                kind = b"link"
                if output is not None:
                    output.symlink_to(target)
            elif stat.S_ISREG(info.st_mode):
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
                with os.fdopen(fd, "rb") as source:
                    opened = os.fstat(fd)
                    if not stat.S_ISREG(opened.st_mode):
                        raise ValueError(f"Source file changed type while reading {name}")
                    mode = opened.st_mode & 0o777
                    kind = f"file:{mode:o}".encode()
                    if output is None:
                        contents = hashlib.file_digest(source, "sha256").digest()
                    else:
                        with output.open("xb") as copied:
                            shutil.copyfileobj(source, copied)
                        output.chmod(mode)
                        with output.open("rb") as copied:
                            contents = hashlib.file_digest(copied, "sha256").digest()
            else:
                raise ValueError(f"Unsupported project input type at {name}")
            digest.update(os.fsencode(name) + b"\0" + kind + b"\0" + contents)
        except FileNotFoundError:
            # A tracked file removed from the working tree should also be absent in the snapshot.
            continue
        finally:
            os.close(dfd)
    return {"revision": revision, "source_digest": digest.hexdigest()}


def source_stamp(root):
    return _collect(Path(root).resolve(strict=True))


def make_snapshot(root, destination, expected_stamp):
    """Atomically publish a private self-contained checkout matching the manifest, or reuse its verified copy."""
    root = Path(root).resolve(strict=True)
    destination = Path(destination).absolute()
    if destination.name == "..":
        raise ValueError("Invalid run snapshot directory")
    destination = destination.parent.resolve() / destination.name
    if destination.is_relative_to(root) or destination.is_symlink():
        raise ValueError("The run snapshot must be outside the project in a private run directory")
    if destination.exists():
        if not destination.is_dir() or destination.stat().st_mode & 0o077:
            raise ValueError("Existing run snapshot is not a private directory")
        if source_stamp(destination) != expected_stamp:
            raise ValueError("Existing run snapshot does not match its recorded source stamp")
        return destination
    if source_stamp(root) != expected_stamp:
        raise ValueError("Project sources changed before this run could freeze its inputs")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".snapshot-", dir=destination.parent) as folder:
        staging = Path(folder) / "source"
        staging.mkdir(mode=0o700)
        _git(staging, "init", "--quiet", "--template=")
        # A shallow local upload-pack fetch copies only the requested committed tree and its commit.
        # It never copies the host index, remote URLs, stashes, hooks, or unreferenced objects.
        revision = expected_stamp["revision"]
        _git(staging, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules",
             "--no-write-fetch-head", root.as_uri(), revision)
        _git(staging, "update-ref", "HEAD", revision)
        if _collect(root, staging) != expected_stamp:
            raise ValueError("Project sources changed while copying the run snapshot")
        # Build an isolated index from precisely the exported inputs (including newly written tests).
        _git(staging, "add", "--all", "--force", "--", ".")
        if source_stamp(staging) != expected_stamp or source_stamp(root) != expected_stamp:
            raise ValueError("Project sources changed while verifying the run snapshot")
        try:
            staging.rename(destination)
        except OSError:
            if destination.is_symlink() or not destination.is_dir() or source_stamp(destination) != expected_stamp:
                raise
    return destination
