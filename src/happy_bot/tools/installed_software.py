"""Read installed package databases and resolve launcher names to their owning packages.

``report`` lists the installed packages that match a name or launcher, each with the database that recorded
it; a local package database does not say which repository a copy came from, and the result says so. With
``removal`` it adds each copy's removal command and the cautions that go with it. With ``commands`` it lists
the programs the package installs into the command directories and whether it ships a menu entry, read from
the package manager's file list (pacman, rpm or dpkg).
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from dataclasses import dataclass

from ..desktop_context import run_command
from .apps import installed_applications, match_applications
from .registry import ToolResult


@dataclass(frozen=True)
class Package:
    database: str
    name: str
    version: str
    display: str = ""
    installation: str = ""
    ref: str = ""
    origin: str = ""


_NAME = re.compile(r"[a-zA-Z0-9_+@][a-zA-Z0-9._+:@-]{0,254}")
_FLATPAK_COLUMNS = "--columns=application:f,name:f,version:f,installation:f,ref:f,origin:f"


def _packages(database, output):
    for line in output.splitlines():
        if database == "pacman":
            fields = line.split(maxsplit=1)
            if len(fields) == 2 and _NAME.fullmatch(fields[0]):
                yield Package(database, *fields)
        elif database == "dpkg-query":
            fields = line.split("\t")
            if len(fields) == 3 and fields[0] == "installed" and _NAME.fullmatch(fields[1]):
                yield Package(database, fields[1], fields[2])
        elif database == "rpm":
            fields = line.split("\t")
            if len(fields) == 2 and _NAME.fullmatch(fields[0]):
                yield Package(database, *fields)
        else:
            fields = line.split("\t")
            if len(fields) == 6:
                name, display, version, installation, ref, origin = fields
                parts = ref.removeprefix("app/").split("/")
                if len(parts) == 3 and parts[0] == name and all(_NAME.fullmatch(part) for part in parts):
                    yield Package(database, name, version, display, installation, "app/" + "/".join(parts), origin)


def _launcher_owners(database, paths):
    if not paths or database == "flatpak":
        return set()
    query = {"pacman": ["pacman", "-Qqo", "--"], "dpkg-query": ["dpkg-query", "-S", "--"],
             "rpm": ["rpm", "-qf", "--qf", "%{NAME}.%{ARCH}\\n", "--"]}[database]
    # A mix of owned and unowned launchers can produce a nonzero exit and valid owners in stdout.
    output = run_command([*query, *paths], timeout=12)["stdout"]
    if not isinstance(output, str):
        return set()
    owners = set()
    for line in output.splitlines():
        if database == "dpkg-query":
            name, sep, path = line.rpartition(": ")
            if sep and path in paths:
                owners.update(name.split(", "))
        else:
            owners.add(line)
    return owners


def _remove(package, shelly, duplicates):
    """Return an interactive command for this exact installed copy, or explain what prevents one."""
    if package.database == "flatpak":
        scope = package.installation
        if scope not in ("user", "system") and not _NAME.fullmatch(scope):
            return "The installation scope could not be verified."
        option = f"--{scope}" if scope in ("user", "system") else f"--installation={scope}"
        if shelly:
            if scope not in ("user", "system") or duplicates:
                return "Shelly cannot select this exact installation or ref. Confirm a scoped Flatpak removal separately."
            words = ["shelly", "remove", "flatpak", package.name, option]
        else:
            words = ["flatpak", "uninstall", option, package.ref]
    else:
        if duplicates:
            return "Multiple installed versions share this package name. Select an exact version before removal."
        if package.database == "pacman" and shelly:
            words = ["shelly", "remove", "standard", package.name]
        else:
            if package.database == "pacman":
                words = ["pacman", "-R", package.name]
            else:
                choices = ("apt-get", "apt") if package.database == "dpkg-query" else ("dnf", "dnf5", "zypper")
                manager = next((candidate for candidate in choices if shutil.which(candidate)), "")
                if not manager:
                    return "No supported removal command is available for this package database."
                words = [manager, "remove", package.name]
            if os.geteuid() != 0:
                if not shutil.which("sudo"):
                    return "Administrative access is required and sudo is unavailable."
                words.insert(0, "sudo")
    return "Remove via run_in_terminal: " + shlex.join(words)


def _command_paths(package):
    queries = {"pacman": ["pacman", "-Qlq"], "rpm": ["rpm", "-ql"],
               "dpkg-query": ["dpkg-query", "-L"]}
    if package.database not in queries:
        return "Host command paths are unavailable for this installation."
    result = run_command([*queries[package.database], "--", package.name], timeout=15)
    if not result["ok"]:
        return "Could not read the installed package file list."
    files = result["stdout"].splitlines()
    desktop_entries = [path for path in files if "/share/applications/" in path and path.endswith(".desktop")]
    launcher = ("Desktop entry files listed: " + ", ".join(desktop_entries[:5]) if desktop_entries else
                "No application menu entry file listed in this package.")
    paths = sorted({path for path in files
                    if re.fullmatch(r"/(?:usr/)?s?bin/[^/]+", path)})
    if not paths:
        return "No files listed in standard command directories. " + launcher
    limit = 30
    extra = f" (+{len(paths) - limit} more)" if len(paths) > limit else ""
    return "Package files in command directories: " + ", ".join(paths[:limit]) + extra + "\n    " + launcher


def report(query, *, removal=False, commands=False):
    """Local inventory only. A search result or a .desktop ID alone cannot establish installation or ownership."""
    query = query.casefold().removesuffix(".desktop")
    matches = match_applications(query, installed_applications())
    paths = list(dict.fromkeys(app["path"] for app in matches[:20]))
    exact_launcher = any(query in (app["name"].casefold(), app["id"].casefold().removesuffix(".desktop"))
                         for app in matches)
    inventory = {
        "pacman": ["pacman", "-Q"],
        "dpkg-query": ["dpkg-query", "-W", "-f=${db:Status-Status}\\t${binary:Package}\\t${Version}\\n"],
        "rpm": ["rpm", "-qa", "--qf", "%{NAME}.%{ARCH}\\t%{VERSION}-%{RELEASE}\\n"],
        "flatpak": ["flatpak", "list", "--app", _FLATPAK_COLUMNS],
    }
    found, errors, checked = [], [], []
    words = query.split()
    exact = set()
    for database, args in inventory.items():
        if not shutil.which(database):
            continue
        result = run_command(args, timeout=20)
        if not result["ok"]:
            errors.append(database)
            continue
        checked.append(database)
        owners = _launcher_owners(database, paths)
        if database == "dpkg-query":
            owners |= {name.partition(":")[0] for name in owners}
        for package in _packages(database, result["stdout"]):
            searchable = f"{package.name} {package.display}".casefold()
            if package.name in owners or all(word in searchable for word in words):
                name = package.name.casefold()
                if database == "rpm":
                    name = name.rpartition(".")[0]
                elif database == "dpkg-query":
                    name = name.partition(":")[0]
                if (exact_launcher and package.name in owners
                        or query in (name, package.name.casefold(), package.display.casefold())):
                    exact.add(package)
                found.append(package)
    lines, visible = [], []
    if found:
        lines.append("Verified installed packages:")
        if removal and len(found) > 1:
            lines.append("Resolve which installed copy the user means before removing anything when several fit.")
        if not exact:
            lines.append("Only related names matched.")
            if removal:
                lines.append("Confirm the exact package with the user before removal.")
        if commands and exact:
            found = [package for package in found if package in exact]
        found.sort(key=lambda package: package not in exact)
        shelly = bool(shutil.which("shelly"))
        for package in found[:15]:
            source = package.database
            if source == "flatpak":
                source = f"Flatpak {package.installation}, {package.ref}" + (f", origin {package.origin}" if package.origin else "")
            display = f" ({package.display})" if package.display else ""
            provenance = " — installation source unknown" if package.database != "flatpak" else ""
            lines.append(f"  {package.name} {package.version} [{source}]{display}{provenance}")
            if package in exact and len(visible) < 3:
                recorded_by = source if package.database == "flatpak" else f"local {source} database"
                # The provenance note is for the model, which otherwise names a repository; the user's
                # card states what was verified and nothing more.
                visible.append(f"Installed: {package.name} {package.version} [{recorded_by}]")
            if commands:
                lines.append("    " + _command_paths(package))
            if removal:
                copies = [p for p in found if p.database == package.database and p.name == package.name
                          and p.installation == package.installation]
                lines.append("    " + _remove(package, shelly, len(copies) > 1))
        if any(package.database != "flatpak" for package in found):
            lines.append("The bracketed local package manager records the installed version. "
                         "A matching catalog entry shows where a copy is available today. Even an identical version "
                         "does not establish where the installed copy came from.")
        if len(found) > 15:
            lines.append(f"  … {len(found)-15} more. Search with a more specific name.")
        if not exact:
            visible.append("Only related installed package names matched the search.")
        elif len(exact) > len(visible):
            visible.append(f"{len(exact) - len(visible)} additional installed matches.")
    elif checked:
        lines.append("No matching installed package found in " + ", ".join(checked) + ".")
        visible.append(lines[-1])
    if errors:
        lines.append("Could not check installed packages in " + ", ".join(errors) + ".")
        visible.append(lines[-1])
    if not checked and not errors:
        lines.append("No supported local package database was found.")
        visible.append(lines[-1])
    return ToolResult("\n".join(lines), "\n".join(visible))
