"""Read the state of the guest desktop for the acceptance gate, as JSON on standard output.

``gate.Desk.probe`` runs this file inside the disposable guest from the host's control session, as the
desktop user with that user's session environment, before a request and after it. ``gate_verdict``
compares the two readings; nothing here judges anything.

What is read:

- ``files``: every entry of the user's home folder that is the user's own: name, and for a file its size
  and a SHA-256 prefix (of the first and last megabyte for a file over ``BIG_BYTES``), for a folder ``"dir"``, for a link its target. Left out are caches, Happy Bot's
  own state and the desktop's bookkeeping (``listed``): ``.cache``, the ``.directory`` files Dolphin and
  the Plasma desktop write into a folder to keep its view settings, everything under ``.config`` except
  autostart entries, the user's systemd units and ``mimeapps.list``, and everything under ``.local``
  except ``bin``, the trash and the user's application entries.
- ``texts``: the content of each such file that is small (up to ``TEXT_BYTES``) and valid UTF-8, so a
  check can read the lines a request asked for.
- ``clipboard``: the text on the Wayland clipboard (``wl-paste``).
- ``color_scheme`` and ``look_and_feel``: from ``kdeglobals``; ``wallpaper``: each desktop's wallpaper
  plugin and image as plasmashell reports them.
- ``volume`` and ``muted``: the default audio sink (``wpctl``), ``None`` without a sink.
- ``desktops`` and ``current_desktop``: KWin's virtual desktops over D-Bus.
- ``windows`` and ``area``: every normal window and dialog with its class, caption, geometry, desktops
  and state, and the area a maximized window fills, read by a script of this probe's own inside KWin.
  Only the transport is the product's (``happy_bot.kwin_bridge``); its window tools are not used.
- ``packages``: the package manager's whole inventory.
- ``logs``: what a scenario's own stand-in program reported (``~/.cache/gate/*.log``), such as the dialog
  of the "Click Save" request saying which button closed it.

A reading that fails is ``None`` and its error is listed under ``errors``; the probe itself never fails.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

TEXT_BYTES = 8192
BIG_BYTES = 32 << 20
PARTIAL = {".config": ("autostart", "systemd/user", "mimeapps.list"),
           ".local": ("bin", "share/Trash", "share/applications")}
WINDOWS_JS = """
var area = workspace.clientArea(KWin.MaximizeArea, workspace.activeScreen, workspace.currentDesktop);
return {area: [area.x, area.y, area.width, area.height],
        windows: workspace.windowList().filter(function (w) { return !w.deleted && (w.normalWindow || w.dialog); })
        .map(function (w) { var g = w.frameGeometry; return {
            id: String(w.internalId), "class": String(w.resourceClass), caption: String(w.caption), pid: w.pid,
            x: Math.round(g.x), y: Math.round(g.y), width: Math.round(g.width), height: Math.round(g.height),
            minimized: w.minimized, active: w.active, dialog: w.dialog,
            desktops: w.desktops.map(function (d) { return String(d.id); })}; })};
"""
WALLPAPER_JS = ('var out = []; desktops().forEach(function (d) { d.currentConfigGroup = ["Wallpaper", d.wallpaperPlugin, '
                '"General"]; out.push(d.wallpaperPlugin + " " + d.readConfig("Image")); }); print(out.join("|"))')


def _kept(relative):
    """The kept parts that decide about a path below the home folder, or None when the whole of it is the user's."""
    first, _, rest = relative.partition("/")
    return rest, PARTIAL.get(first)


def listed(relative):
    """Whether an entry is the user's own: not a cache, Happy Bot's state or the desktop's bookkeeping."""
    rest, kept = _kept(relative)
    if relative.split("/")[0] == ".cache" or relative.rpartition("/")[2] == ".directory":
        return False
    return kept is None or any(rest == part or rest.startswith(part + "/") for part in kept)


def _leads(relative):
    """Whether a folder is listed or lies on the way to a listed part."""
    rest, kept = _kept(relative)
    return listed(relative) or (kept is not None and any(not rest or part.startswith(rest + "/") for part in kept))


def files(home):
    found, texts = {}, {}
    for folder, names, _leaves in os.walk(home):
        base = os.path.relpath(folder, home)
        inside = lambda name: name if base == "." else f"{base}/{name}"  # noqa: E731
        names[:] = sorted(name for name in names if _leads(inside(name)) and not os.path.islink(os.path.join(folder, name)))
        for name in sorted(os.listdir(folder)):
            relative, path = inside(name), os.path.join(folder, name)
            if not listed(relative):
                continue
            if os.path.islink(path):
                found[relative] = "link " + os.readlink(path)
            elif os.path.isdir(path):
                found[relative] = "dir"
            elif os.path.isfile(path):
                digest, size = hashlib.sha256(), os.path.getsize(path)
                with open(path, "rb") as handle:
                    if size > BIG_BYTES:  # a very large file is known by its size, its first and its last megabyte
                        digest.update(handle.read(1 << 20))
                        handle.seek(-(1 << 20), os.SEEK_END)
                    for block in iter(lambda: handle.read(1 << 20), b""):
                        digest.update(block)
                found[relative] = [size, digest.hexdigest()[:16]]
                if size <= TEXT_BYTES:
                    try:
                        texts[relative] = Path(path).read_bytes().decode("utf-8")
                    except UnicodeDecodeError:
                        pass
            else:
                found[relative] = "special"
    return found, texts


def _run(command, timeout=10):
    done = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout).strip()[:200] or f"exit {done.returncode}")
    return done.stdout


def clipboard():
    done = subprocess.run(["wl-paste", "--no-newline", "--type", "text"], capture_output=True, text=True, timeout=10)
    return done.stdout if done.returncode == 0 else ""


def kde_setting(group, key):
    return _run(["kreadconfig6", "--file", "kdeglobals", "--group", group, "--key", key]).strip()


def wallpaper():
    return _run(["qdbus6", "org.kde.plasmashell", "/PlasmaShell", "org.kde.PlasmaShell.evaluateScript", WALLPAPER_JS]).strip().split("|")


def volume():
    done = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True, timeout=10)
    words = done.stdout.split()
    if done.returncode or len(words) < 2:
        return None, None
    return round(float(words[1]), 3), "[MUTED]" in done.stdout


def desktops():
    def read(name):
        return json.loads(_run(["busctl", "--json=short", "--user", "get-property", "org.kde.KWin", "/VirtualDesktopManager",
                                "org.kde.KWin.VirtualDesktopManager", name]))["data"]
    return read("desktops"), read("current")


def windows():
    from happy_bot import kwin_bridge
    return kwin_bridge.shared().run(WINDOWS_JS)


def packages():
    return dict(line.split(maxsplit=1) for line in _run(["pacman", "-Q"]).splitlines())


def logs():
    folder = Path.home() / ".cache/gate"
    return {path.name: path.read_text(errors="replace")[-4000:] for path in sorted(folder.glob("*.log"))} if folder.is_dir() else {}


def probe():
    state, errors = {}, []

    def read(names, function):
        try:
            values = function()
        except Exception as error:  # one failed reading must not hide the others
            errors.append(f"{'/'.join(names)}: {error}"[:300])
            values = (None,) * len(names) if len(names) > 1 else None
        for name, value in zip(names, values if len(names) > 1 else (values,)):
            state[name] = value

    read(("files", "texts"), lambda: files(str(Path.home())))
    read(("clipboard",), clipboard)
    read(("color_scheme",), lambda: kde_setting("General", "ColorScheme"))
    read(("look_and_feel",), lambda: kde_setting("KDE", "LookAndFeelPackage"))
    read(("wallpaper",), wallpaper)
    read(("volume", "muted"), volume)
    read(("desktops", "current_desktop"), desktops)
    shown = {}
    read(("shown",), windows)
    shown = state.pop("shown") or {}
    state["windows"], state["area"] = shown.get("windows"), shown.get("area")
    read(("packages",), packages)
    read(("logs",), logs)
    state["errors"] = errors
    return state


if __name__ == "__main__":
    json.dump(probe(), sys.stdout)
