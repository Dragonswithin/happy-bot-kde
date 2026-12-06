"""Software tools: one search across every source, waiting updates, update history, Flatpak permissions, firmware.

Installing, updating and removing software stays with ``run_in_terminal``
(``tools/shell.py``), where the user sees it and types their password, and
under the install rules in the user's instructions. These tools give the
model what it needs to choose well and report accurately:

- ``search_software`` asks the distribution's repositories (``pacman -Ss``),
  the AUR (``yay -Ss --aur``, when yay is installed) and every Flatpak remote
  (``flatpak search``) at once, and labels each hit with its source, so the
  model never misses the AUR or a project's own Flatpak remote again. Hits
  already installed are marked (pacman's and yay's own marks; ``flatpak
  list`` for Flatpaks) and named first, so the model does not offer to
  install what the user has. When Shelly (an Arch package manager covering
  all three sources) is installed, the result ends with its install
  commands (``SHELLY_INSTALLS``), so the model installs through the user's
  own package manager; ``shell_risk`` treats them like ``pacman -S``.
- ``check_updates`` lists what is waiting, without changing anything: the
  distribution's packages (``checkupdates``, which syncs a private copy of
  the package lists), the AUR (``yay -Qua``) and Flatpak apps (``flatpak
  remote-ls --updates``); says whether the kernel is among them (a restart
  will be needed) or a restart is already pending (``shell.pending_reboot``);
  and gives the one command that updates all of it, for ``run_in_terminal``.
  A source that could not be checked is named rather than counted as
  "nothing to update". Without these programs it points to Discover's
  Updates page instead.
- ``recent_updates`` reads ``/var/log/pacman.log`` for the last upgrade
  transactions: what was installed, upgraded or removed, and when.
- ``flatpak_permissions`` shows an app's sandbox permissions, and
  ``set_flatpak_permission`` changes one for this user only (``flatpak
  override --user``); ``--reset`` puts the app's defaults back.
- ``firmware_updates`` lists available firmware updates (``fwupdmgr``).

Everything is ``read`` except changing a Flatpak permission (``change``).

``search_software`` returns facts by default (``operation`` "inspect"). The model asks for more only when
the user's request needs it: "install" adds the install commands, "remove" the removal command of the
installed copy, and "commands" the programs an installed package provides and whether it has a menu entry
(``installed_software.report``). ``check_updates`` likewise lists by default; ``source`` narrows it to one
source and ``include_update_command`` adds the one command that applies everything. The AUR counts as a
source only on Arch-based systems. ``firmware_updates`` labels each device's name, installed version and
offered versions, says when external power is required, and tells "no updates" from "could not check".
"""

from __future__ import annotations

import gettext
import json
import os
import re
import shlex
import shutil
from pathlib import Path
from typing import Any

from ..desktop_context import run_command
from . import installed_software
from .power import run_checked
from .registry import RISK_CHANGE, RISK_READ, Tool, ToolFailure, ToolResult, object_schema

PACMAN_LOG = Path("/var/log/pacman.log")
MAX_HITS = 15
_PACKAGE_NAME = re.compile(r"[a-zA-Z0-9_@+][a-zA-Z0-9._@+-]{0,254}")
_ACTIONS = re.compile(r"^\[([^\]]+)\] \[ALPM\] (installed|upgraded|removed|downgraded) (\S+) \((.*)\)$")
_PACKAGE_ACTION = ("For a requested install or removal, "
                   "submit the matching command with run_in_terminal once the target and source are clear. "
                   "Submitting a system installation or removal opens its approval card. When the user asks "
                   "to approve the change, use that card. If they decline, stop.")


def _catalogue_search(command, source, *, timeout=60, empty_exit=None):
    if not shutil.which(command[0]):
        return "", f"Could not check {source}: {command[0]} is unavailable."
    result = run_command(command, timeout=timeout)
    diagnostics = " ".join(result["stderr"].split())[:160]
    if not result["ok"]:
        if empty_exit is not None and result["returncode"] == empty_exit and not diagnostics and not result["stdout"].strip():
            return "", ""  # pacman -Ss uses exit 1 with no output for an empty search.
        return "", f"Could not check {source}: " + (diagnostics or "the catalogue query failed.")
    return result["stdout"], (f"Could not verify all {source}: " + diagnostics if diagnostics else "")


def _catalogue_section(title, entries, warning, visible):
    if warning:
        entries.append("  " + warning)
        visible.append(warning)
    return title + ":\n" + ("\n".join(entries) or "  none")


def _search_scope(arguments):
    if arguments.get("operation") in ("remove", "commands") or arguments.get("installed_only") is True:
        return "installed"
    return "distribution" if arguments.get("cached_distribution_only") is True else "combined"


def _lookup_summary(arguments):
    scope, query = _search_scope(arguments), arguments.get("query", "?")
    if scope == "installed":
        return f"Look up installed copies of {query}"
    if scope == "distribution":
        return f"Check the cached distribution catalog for {query}"
    return f"Search for {query} in every software source"


def search_software(arguments: dict[str, Any]) -> str:
    query = str(arguments.get("query") or "").strip()
    if not query or not re.fullmatch(r"[\w+@][\w .+:@-]{0,254}", query):
        raise ToolFailure("'query' must be a short name to search for")
    search_scope = _search_scope(arguments)
    operation = arguments.get("operation", "inspect")
    if operation == "commands":
        return installed_software.report(query, commands=True)
    if operation not in ("inspect", "install", "remove"):
        raise ToolFailure("Choose inspect, commands, install or remove for operation.")
    action_hint = " " + _PACKAGE_ACTION if operation != "inspect" else ""
    local = installed_software.report(query, removal=operation == "remove")
    if search_scope == "installed":
        scope = "Repository availability was not checked."
        if operation == "remove":
            return ToolResult(f"{local}\n{_PACKAGE_ACTION}", f"Package: {query}\n{local.user_text}\n{scope}")
        return ToolResult(f"{local}\n{scope} If the user also asks whether this package is available to install, "
                          "call search_software again with the same query and installed_only=false before answering. "
                          f"For an installed-only question, report the local result.{action_hint}",
                          f"Package: {query}\n{local.user_text}\n{scope}")
    sections = [local]
    if action_hint:
        sections.append(_PACKAGE_ACTION)
    installed = []
    visible = [local.user_text]
    # pacman and yay end an installed package's line with "[installed]" or "(Installed)"; the rest of
    # the line is captured so that mark is kept, and installed ones are also named up front.
    cached = search_scope == "distribution"
    # pacman -Ss reads the synced package database. Its query is a regex, so escape
    # literal identifiers for this exact cache check, including Flatpak-style dots.
    search = "^" + re.escape(query) + "$" if cached else query
    output, repo_warning = _catalogue_search(["pacman", "-Ss", search], "distribution repositories", empty_exit=1)
    repo = re.findall(r"^(\S+)/(\S+) (\S+)(.*)\n\s+(.*)$", output, re.M)
    if output.strip() and not repo and not repo_warning:
        repo_warning = "Could not check distribution repositories: the package manager returned an unrecognized response."
    repo.sort(key=lambda row: row[1].casefold() != query.casefold())
    if cached:
        repo = [row for row in repo if row[1].casefold() == query.casefold()]
    installed += [name for _, name, _, rest, _ in repo if _INSTALLED.search(rest)]
    shelly = bool(shutil.which("shelly"))
    package_command = []
    if shelly:
        package_command = ["shelly", "install", "standard"]
    elif os.geteuid() == 0:
        package_command = ["pacman", "-S"]
    elif shutil.which("sudo"):
        package_command = ["sudo", "pacman", "-S"]
    repo_lines = []
    seen_names = [row[1] for row in repo]
    for repository, name, version, rest, description in repo[:MAX_HITS]:
        mark = _mark(rest)
        repo_lines.append(f"  {name} {version} [{repository}]{mark} - {description[:100]}")
        if operation == "install" and package_command and not mark and _PACKAGE_NAME.fullmatch(name) and _PACKAGE_NAME.fullmatch(repository):
            # pacman resolves a unique name directly. Qualify it when another configured repository has a match.
            target = name
            if seen_names.count(name) > 1:
                if shelly:
                    continue
                target = f"{repository}/{name}"
            repo_lines.append("    Install command for run_in_terminal: " + shlex.join([*package_command, target]))
    exact_repo = [f"{name} {version} [{repository}]" for repository, name, version, _, _ in repo
                  if name.casefold() == query.casefold()]
    if exact_repo:
        visible.append("Available in distribution repositories: " + ", ".join(exact_repo[:3]))
        if repo:
            repository, _, _, _, description = repo[0]  # Exact name matches sort first.
            visible.append(f"Catalog description ({repository}): {description.strip()[:240]}")
    elif repo:
        note = "Related packages matched the search. No exact distribution package name was verified."
        repo_lines.append("  " + note)
        visible.append(note)
    elif not repo_warning:
        visible.append("No matching package in the distribution repositories.")
    sections.append(_catalogue_section("Distribution repositories", repo_lines, repo_warning, visible))
    if cached:
        scope = "Checked the locally cached distribution catalog only. Online software sources were not searched."
        return ToolResult("\n".join([*sections, scope]), "\n".join([f"Package: {query}", *visible, scope]))
    output, aur_warning = _catalogue_search(["yay", "-Ss", "--aur", query], "AUR results", timeout=90)
    aur = re.findall(r"^aur/(\S+) (\S+)(.*)\n\s+(.*)$", output, re.M)
    if output.strip() and not aur and not aur_warning:
        aur_warning = "Could not check AUR results: yay returned an unrecognized response."
    installed += [name for name, _, rest, _ in aur if _INSTALLED.search(rest)]
    exact_aur = [f"Available in the AUR: {name} {version}" for name, version, _, _ in aur
                 if name.casefold() == query.casefold()]
    if aur:
        visible.extend(exact_aur[:3] or [f"Related AUR results: {len(aur)}."])
        if exact_aur:
            description = next(row[3] for row in aur if row[0].casefold() == query.casefold())
            visible.append(f"Catalog description (AUR): {description.strip()[:240]}")
    elif not aur_warning:
        visible.append("No matching package in the AUR.")
    aur_lines = [f"  {name} {version}{_mark(rest)} - {description[:100]}" for name, version, rest, description in aur[:MAX_HITS]]
    sections.append(_catalogue_section("AUR (community; prefer names ending in -bin for pre-built)", aur_lines, aur_warning, visible))
    columns = "--columns=name,application,remotes"
    flatpaks, flatpak_warning = _catalogue_search(["flatpak", "search", columns, query], "Flatpak remotes")
    rows = [row for row in (line.split("\t") for line in flatpaks.splitlines()) if len(row) >= 3]
    if not rows and not flatpak_warning and flatpaks.strip() not in ("", "No matches found", gettext.dgettext("flatpak", "No matches found")):
        flatpak_warning = "Could not check Flatpak remotes: Flatpak returned an unrecognized response."
    have = set()
    if rows:
        ids, local_warning = _catalogue_search(["flatpak", "list", "--app", "--columns=application"], "installed Flatpak IDs")
        have.update(ids.split())
        if local_warning:
            sections.append(local_warning)
            visible.append(local_warning)
    installed += [row[1] for row in rows if row[1] in have]
    exact_flatpak = [f"Available as a Flatpak: {row[1]} from {row[2]}" for row in rows
                     if query.casefold() in (row[0].casefold(), row[1].casefold())]
    if rows:
        visible.extend(exact_flatpak[:3] or [f"Related Flatpak results: {len(rows)}."])
    elif not flatpak_warning:
        visible.append("No matching package in the configured Flatpak remotes.")
    flatpak_lines = [f"  {row[0]} [{row[1]}] from {row[2]}{' [installed]' if row[1] in have else ''}" for row in rows[:MAX_HITS]]
    sections.append(_catalogue_section("Flatpak (all configured remotes)", flatpak_lines, flatpak_warning, visible))
    if operation == "install" and shelly:
        sections.append(SHELLY_INSTALLS)
    if installed:
        sections.insert(0, "Already installed: "
                        + ", ".join(dict.fromkeys(installed)))
    return ToolResult("\n".join(sections), "\n".join([f"Package: {query}", *visible]))


SHELLY_INSTALLS = (
    "Install with Shelly, the user's package manager, through run_in_terminal: shelly install standard NAME "
    "(distribution repositories), shelly install aur NAME (AUR), shelly install flatpak APP_ID (Flatpak). "
    "Use and show these, not pacman, yay or flatpak commands.")
_INSTALLED = re.compile(r"[\[(]installed[^\])]*[\])]", re.I)


def _mark(rest: str) -> str:
    return " [installed]" if _INSTALLED.search(rest) else ""


def recent_updates(arguments: dict[str, Any]) -> str:
    try:
        lines = PACMAN_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-20000:]
    except OSError as error:
        raise ToolFailure(f"the package log could not be read: {error}") from error
    wanted = str(arguments.get("package") or "").lower()
    changes = []
    for line in lines:
        match = _ACTIONS.match(line)
        if match and (not wanted or wanted in match.group(3).lower()):
            changes.append(match.groups())
    if not changes:
        return "No package changes are recorded" + (f" for {wanted}." if wanted else ".")
    last_day = changes[-1][0][:10]
    shown = [change for change in changes if change[0].startswith(last_day)] if not wanted else changes[-40:]
    counts: dict[str, int] = {}
    for change in shown:
        counts[change[1]] = counts.get(change[1], 0) + 1
    summary = ", ".join(f"{count} {action}" for action, count in counts.items())
    body = "\n".join(f"{time[:16]}  {action:<10} {name} ({detail})" for time, action, name, detail in shown[-80:])
    kernel = [change for change in shown if re.match(r"linux(-[a-z]+)?$", change[2])]
    note = "\nThe kernel was updated: a reboot is needed to use it." if kernel else ""
    return f"{'Changes to ' + wanted if wanted else 'Latest update day ' + last_day}: {summary}\n{body}{note}"


UPDATE_LIST_LIMIT = 25
_KERNEL = re.compile(r"^linux(-[a-z]+)?$")


def _waiting(command: list[str], none_code: int | None, timeout: float) -> list[str] | None:
    """Lines listing updates, [] for none, or None when the source could not be checked."""
    if not shutil.which(command[0]):
        return None
    result = run_command(command, timeout=timeout)
    if result["ok"]:
        return [line.strip() for line in result["stdout"].splitlines() if line.strip()]
    return [] if none_code is not None and result["returncode"] == none_code and not result["stdout"].strip() else None


def check_updates(arguments: dict[str, Any]) -> str:
    from .shell import pending_reboot

    commands = {
        "distribution": (["checkupdates"], 2, 180),
        "AUR": (["yay", "-Qua"], 1, 180),
        "Flatpak": (["flatpak", "remote-ls", "--updates", "--columns=application,version"], None, 120),
    }
    source = arguments.get("source", "all")
    if source != "all" and source not in commands:
        raise ToolFailure("Choose all, distribution, AUR or Flatpak.")
    if source == "all" and not any(shutil.which(command[0]) for command, _, _ in commands.values()):
        return ("This computer's updates are not checked here. Open Discover's Updates page with the command "
                "plasma-discover --mode update.")
    # The AUR exists only on Arch-based systems. Elsewhere it is not a source that failed to answer.
    arch_based = any(shutil.which(program) for program in ("pacman", "checkupdates", "yay"))
    sources = {name: _waiting(*spec) for name, spec in commands.items()
               if source == name or (source == "all" and (name != "AUR" or arch_based))}
    failed = [name for name, lines in sources.items() if lines is None]
    found = {name: lines for name, lines in sources.items() if lines}
    total = sum(len(lines) for lines in found.values())
    report = [f"{total} update{'s' if total != 1 else ''} waiting" + (
        ": " + ", ".join(f"{len(lines)} from {name}" for name, lines in found.items()) if found else ".")]
    for name, lines in found.items():
        report.append(f"{name}:")
        report += [f"  {line}" for line in lines[:UPDATE_LIST_LIMIT]]
        if len(lines) > UPDATE_LIST_LIMIT:
            report.append(f"  … and {len(lines) - UPDATE_LIST_LIMIT} more")
    if failed:
        report.append("Could not check: " + ", ".join(failed) + " (offline, or the source is not set up).")
    if any(_KERNEL.match(line.split()[0]) for line in found.get("distribution", [])):
        report.append("The kernel is among them: a restart will be needed afterwards.")
    reboot = pending_reboot()
    if reboot:
        report.append(f"A restart is already needed: {reboot}.")
    if arguments.get("include_update_command") is not True or source != "all":
        return "\n".join(report)
    steps = []
    if "distribution" in found or "AUR" in found:
        steps.append("yay -Syu" if shutil.which("yay") else "sudo pacman -Syu")
    if "Flatpak" in found:
        steps.append("flatpak update -y")
    if steps:
        report.append("To update everything, run in a terminal (it asks for the password): " + " && ".join(steps))
    return "\n".join(report)


def flatpak_permissions(arguments: dict[str, Any]) -> str:
    app = str(arguments.get("app") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,120}", app):
        raise ToolFailure("'app' must be a Flatpak application id such as org.mozilla.firefox")
    return run_checked(["flatpak", "info", "--show-permissions", app]) or "No special permissions."


_PERMISSION = re.compile(r"^(--(?:no)?filesystem=[^\s;]+|--(?:un)?share=(?:network|ipc)|--(?:no)?socket=[a-z-]+"
                         r"|--(?:no)?device=[a-z]+|--reset)$")


def set_flatpak_permission(arguments: dict[str, Any]) -> str:
    app = str(arguments.get("app") or "").strip()
    permission = str(arguments.get("permission") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,120}", app):
        raise ToolFailure("'app' must be a Flatpak application id")
    if not _PERMISSION.match(permission):
        raise ToolFailure("'permission' must be one flatpak override option such as --filesystem=~/Music, "
                          "--nofilesystem=home, --unshare=network, --socket=wayland, --device=dri or --reset")
    run_checked(["flatpak", "override", "--user", permission, app])
    return f"Applied {permission} to {app} for this user. Restart the app for it to take effect."


def firmware_updates(arguments: dict[str, Any]) -> str:
    if not shutil.which("fwupdmgr"):
        return "Could not check firmware updates: fwupdmgr is unavailable."
    result = run_command(["fwupdmgr", "get-updates", "--json"], timeout=120)
    if result.get("returncode") == 2:
        return "No firmware updates are available."
    if not result["ok"]:
        return "Could not check firmware updates: " + (result["stderr"].strip() or "fwupdmgr failed.")
    try:
        devices = json.loads(result["stdout"])["Devices"]
        if not isinstance(devices, list):
            raise ValueError
        records = []
        for device in devices:
            releases = device.get("Releases", [])
            if not releases:
                continue
            versions = ", ".join(release.get("Version") or "unknown" for release in releases)
            fields = [f"Device name: {device.get('Name') or 'unknown'}",
                      f"Installed version: {device.get('Version') or 'unknown'}",
                      f"Available firmware: {versions}"]
            if "require-ac" in device.get("Flags", []):
                fields.append("Requires external AC power.")
            records.append("\n".join(fields))
    except (AttributeError, KeyError, TypeError, ValueError):
        return "Could not read firmware update information from fwupdmgr."
    return "\n\n".join(records) or "No firmware updates are available."



def software_tools() -> list[Tool]:
    return [
        Tool("search_software", "Find installed packages and available distribution, AUR and Flatpak software. "
             "Use operation=commands for executable paths provided by installed packages. "
             "For installed versus available, omit installed_only or set it to false to check both in one lookup. "
             "For a removal, use operation=remove with the package name or launcher ID to read its local removal command. For an installation, use operation=install. To request approval, "
             "call run_in_terminal with the matching command to start the approval workflow. For a lookup "
             "only, report the results. After installing an app use verify_app_install.",
             object_schema({"query": {"type": "string"}, "operation": {"type": "string",
                            "enum": ["inspect", "commands", "install", "remove"], "description": "Default inspect returns package facts. Select install or remove to obtain commands for a requested change."},
                            "installed_only": {"type": "boolean",
                            "description": "True limits inspection to local installations. Removal already uses this scope. "
                                           "False (default) checks installed copies and available software sources."},
                            "cached_distribution_only": {"type": "boolean", "description":
                                "Check local installations and the exact package in the cached distribution catalog, "
                                "without refreshing or contacting online sources. Installed-only takes precedence."}},
                           ["query"]), RISK_READ, search_software,
             summarize=_lookup_summary),
        Tool("check_updates", "List pending package updates and versions for Flatpak apps, distribution packages "
             "or the AUR. Reports unavailable sources and restart requirements. Read-only.",
             object_schema({"source": {"type": "string", "enum": ["all", "distribution", "AUR", "Flatpak"],
                                       "description": "Check only this source. Defaults to all."},
                            "include_update_command": {"type": "boolean", "description":
                                "For an all-source check, include the command to apply pending updates."}}),
             RISK_READ, check_updates,
             summarize=lambda a: "Check for updates"),
        Tool("recent_updates", "Read package history to find when an app was installed, upgraded, or removed, "
             "or show what the last system update changed and whether a reboot is needed.",
             object_schema({"package": {"type": "string", "description": "Package or app name for its dated history."}}),
             RISK_READ, recent_updates, summarize=lambda a: "Check the update history"),
        Tool("flatpak_permissions", "Check what files and folders an installed Flatpak app can read or write, "
             "and whether it has network or device access. A directory listing cannot determine app permissions.",
             object_schema({"app": {"type": "string", "description": "Flatpak application ID, for example org.kde.krita."}},
                           ["app"]), RISK_READ, flatpak_permissions,
             summarize=lambda a: f"Check what {a.get('app', '?')} may access"),
        Tool("set_flatpak_permission", "Grant or remove one Flatpak permission for an app, for this user only "
             "(--reset restores its defaults).",
             object_schema({"app": {"type": "string"}, "permission": {
                 "type": "string", "description": "One complete Flatpak override option, including the leading --. "
                 "For example, --share=network grants network access and --unshare=network removes it.",
                 "pattern": _PERMISSION.pattern,
             }}, ["app", "permission"]),
             RISK_CHANGE, set_flatpak_permission,
             summarize=lambda a: f"Flatpak {a.get('app', '?')}: {a.get('permission', '?')}"),
        Tool("firmware_updates", "Firmware updates available for this computer's devices.", object_schema(),
             RISK_READ, firmware_updates, summarize=lambda a: "Check for firmware updates"),
    ]
