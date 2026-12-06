"""Keep the assistant's private stores outside model-facing file and shell operations."""

import os
import re
import shutil
from contextlib import contextmanager
import stat
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .network import local_only
from .runtime_paths import runtime_root


class PrivateStorageError(ValueError):
    pass


server_paths = ContextVar("happy_bot_private_paths", default=())

local_facts = ContextVar("happy_bot_local_facts", default=())
secret_values = ContextVar("happy_bot_secret_values", default=())


def credentials(settings, token):
    values = {token, settings.get("voice", {}).get("api_key", ""), settings.get("photos", {}).get("api_key", ""),
              settings.get("pictures", {}).get("api_key", "")}
    for model in settings.get("models", {}).values():
        values.add(model.get("api_key", ""))
        values.update(model.get("headers", {}).values())
    for account in (settings.get("pim") or {}).values():
        if isinstance(account, dict):
            values.add(account.get("password") or "")
    values.add((settings.get("home") or {}).get("token") or "")
    for server in settings.get("tool_servers", {}).values():
        values.update(server.get("headers", {}).values())
        values.update(server.get("env", {}).values())
    return tuple(sorted(filter(None, values), key=len, reverse=True))


def hide_values(text, values):
    for value in values:
        if value not in text:
            continue
        if len(value) >= 4:
            text = text.replace(value, "[hidden]")
        else:
            text = re.sub(r"(?<!\w)" + re.escape(value) + r"(?!\w)", "[hidden]", text)
    return text


def hide_json(value, values):
    if isinstance(value, str):
        return hide_values(value, values)
    if isinstance(value, list):
        return [hide_json(item, values) for item in value]
    if isinstance(value, dict):
        return {hide_values(key, values): hide_json(item, values) for key, item in value.items()}
    return value


def private_paths():
    from .semantic_search import directory as meaning_index
    from .settings import config_dir
    from .conversation_archive import archive_dir

    return {p.resolve() for p in (runtime_root(), config_dir(), archive_dir(), meaning_index(), *server_paths.get())}


def checked_path(path, *, tree=False):
    """Reject private stores, aliases and recursive operations which would contain them."""
    path = Path(path)
    resolved = path.resolve()
    protected = private_paths()
    if (resolved.is_relative_to("/proc") or resolved.is_relative_to("/dev/fd")
            or any(resolved.is_relative_to(root) or (tree and root.is_relative_to(resolved)) for root in protected)):
        raise PrivateStorageError("Happy Bot keeps this location private.")
    try:
        info = resolved.stat()
    except (FileNotFoundError, PermissionError):
        return path
    # A hard link has no canonical pathname. Check aliases only for multiply
    # linked files, so ordinary document reads do not have to walk the stores.
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        for root in protected:
            paths = root.rglob("*") if root.is_dir() else (root,)
            for candidate in paths:
                try:
                    if os.path.samestat(info, candidate.lstat()):
                        raise PrivateStorageError("Happy Bot keeps this file private.")
                except FileNotFoundError:
                    continue
    return path


def checked_kde_file(value):
    """The KDE settings file a tool was given: a file in the user's configuration folder, never elsewhere.

    kreadconfig6 and kwriteconfig6 resolve a relative name against that folder, so "../.bashrc" would read
    or write a file outside it. Such a name, and an absolute path elsewhere, is refused.
    """
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = config / path
    if not path.resolve().is_relative_to(config.resolve()) or path.resolve() == config.resolve():
        raise PrivateStorageError(f"{value} is not a settings file in {config}. Give a file name such as kwinrc.")
    return checked_path(path)


def check_tool_paths(arguments):
    """Check file arguments shared by desktop launchers, editors, phone sharing and integrations."""
    for key in ("path", "paths", "folder", "repository", "file_or_url", "location", "working_directory",
                "source", "destination", "output", "archive", "original_path"):
        items = arguments.get(key)
        for value in items if isinstance(items, list) else (items,):
            if not isinstance(value, str) or not value.strip():
                continue
            value = value.strip()
            if "://" in value:
                url = urlsplit(value)
                if url.scheme != "file":
                    continue
                value = unquote(url.path)
            checked_path(Path(value).expanduser())


def _bubblewrap():
    executable = shutil.which("bwrap", path=os.defpath)
    if not executable:
        raise PrivateStorageError("Install bubblewrap to run isolated commands.")
    return executable


# Session settings a desktop command needs; copied from Happy Bot's own environment when set.
DESKTOP_VARIABLES = ("WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE",
                     "XDG_SESSION_DESKTOP", "KDE_FULL_SESSION", "KDE_SESSION_VERSION", "XDG_DATA_DIRS",
                     "XDG_CONFIG_DIRS", "USER", "LOGNAME")


def desktop_access():
    """bubblewrap arguments giving a sandboxed command the desktop, but not the runtime folder's files.

    ``/run`` is an empty tmpfs in the sandbox, hiding Happy Bot's runtime folder (its token) and every
    other app's. Only these are put back: the session and system message buses (D-Bus: Plasma, KWin,
    System Settings modules, NetworkManager, timedated, logind), the display (Wayland or X11) and sound
    (PipeWire, PulseAudio), plus systemd's "booted" marker that ``systemctl``/``timedatectl`` check.
    Without them no settings command could reach the desktop. A missing socket is skipped."""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    arguments = ["--setenv", "XDG_RUNTIME_DIR", runtime,
                 "--setenv", "DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime}/bus"]
    for name in DESKTOP_VARIABLES:
        if os.environ.get(name):
            arguments += ["--setenv", name, os.environ[name]]
    sockets = [f"{runtime}/bus", f"{runtime}/pipewire-0", f"{runtime}/pulse/native", "/run/dbus/system_bus_socket"]
    if os.environ.get("WAYLAND_DISPLAY"):
        sockets.append(os.path.join(runtime, os.environ["WAYLAND_DISPLAY"]))
    for socket in sockets:
        arguments += ["--bind-try", socket, socket]
    if os.environ.get("XAUTHORITY"):
        arguments += ["--ro-bind-try", os.environ["XAUTHORITY"], os.environ["XAUTHORITY"]]
    arguments += ["--ro-bind-try", "/run/systemd/system", "/run/systemd/system"]
    return arguments


def repository_command(command, directory, git_dirs):
    """Run Git with only its programs, libraries and the selected worktree and metadata mounted read-only.

    Git can invoke helpers configured by a repository. Keep those inside the same read-only filesystem,
    without desktop sockets, network or inherited credentials. Linked worktrees have separate metadata.
    """
    mounts = sorted({checked_path(path, tree=True).resolve() for path in (directory, *git_dirs)})
    options = [_bubblewrap(), "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
               "--clearenv", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8", "--dev", "/dev"]
    for system_dir in ("/usr", "/bin", "/lib", "/lib64"):
        options.extend(["--ro-bind-try", system_dir, system_dir])
    for mount in mounts:
        if not any(parent in mounts for parent in mount.parents):
            options.extend(["--ro-bind", str(mount), str(mount)])
    options.extend(_private_mounts(hidden_run=True))
    return [*options, "--chdir", str(directory), "--", *command]


def shell_command(command, directory):
    """Run shell code in a separate mount and PID namespace with private desktop state hidden.

    The desktop itself stays reachable (``desktop_access``); a command that becomes root cannot run here
    (tools/shell.py ``run_in_terminal`` runs an approved one outside)."""
    directory = checked_path(directory).resolve()
    command_line = [_bubblewrap(), "--die-with-parent", "--unshare-pid", "--unshare-ipc",
                    "--unshare-uts", "--new-session", "--cap-drop", "ALL",
                    "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev",
                    "--tmpfs", "/run", "--bind", "/tmp", "/tmp", "--clearenv",
                    "--setenv", "HOME", str(Path.home()), "--setenv", "PATH", "/usr/bin:/bin",
                    "--setenv", "LANG", "C.UTF-8", *desktop_access()]
    if local_only.get()():
        command_line.append("--unshare-net")
    if directory == Path("/") or any(directory.is_relative_to(root) for root in ("/proc", "/sys", "/dev", "/run")):
        raise PrivateStorageError("Choose a working folder for this command.")
    command_line.extend(["--bind", str(directory), str(directory)])
    # The bind of a working folder can contain a private store. Mount over each
    # store after binding it, even for custom daemon locations.
    command_line.extend(_private_mounts(hidden_run=True))
    command_line.extend(["--chdir", str(directory), "--", "/bin/bash", "--noprofile", "--norc", "-c", command])
    return command_line


def _private_mounts(*, hidden_run):
    command_line = []
    protected = private_paths()
    for target in sorted(protected):
        if any(parent in protected for parent in target.parents):
            continue
        if not target.exists():
            continue
        files = target.rglob("*") if target.is_dir() else (target,)
        for path in files:
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                raise PrivateStorageError("A private Happy Bot file has another hard link. Shell isolation is unavailable.")
        if hidden_run and target.is_relative_to("/run"):
            continue
        if target.is_dir():
            command_line.extend(["--tmpfs", str(target), "--remount-ro", str(target)])
        else:
            command_line.extend(["--ro-bind", "/dev/null", str(target)])
    return command_line


@contextmanager
def server_command(command, offline, environment):
    """Hide daemon storage in launched MCP servers. Offline servers also get an isolated network."""
    # These children outlive the request thread which starts them. Linux
    # parent-death signals track that thread, not the lifetime of the daemon.
    options = [_bubblewrap(), "--unshare-pid", "--unshare-ipc",
               "--cap-drop", "ALL", "--bind", "/", "/", "--proc", "/proc", "--dev", "/dev"]
    offline = offline or local_only.get()()
    if offline:
        options.extend(["--unshare-net", "--tmpfs", "/run"])
    options.extend(_private_mounts(hidden_run=offline))
    # Pass settings to the isolated program after its private mounts are in
    # place. Keep secret values out of both the launcher environment and argv.
    if not environment:
        yield [*options, "--", *command], ()
        return
    with os.fdopen(os.memfd_create("happy-bot-tool-env"), "w+b") as arguments:
        for key, value in environment:
            if not key or "=" in key or "\0" in key or "\0" in value:
                raise PrivateStorageError("Invalid tool environment variable.")
            arguments.write(b"--setenv\0" + os.fsencode(key) + b"\0" + os.fsencode(value) + b"\0")
        arguments.seek(0)
        fd = arguments.fileno()
        yield [*options, "--args", str(fd), "--", *command], (fd,)
