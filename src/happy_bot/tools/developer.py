"""Power-user tools: the system journal, user services, processes, Git, containers, network checks, the editor.

Each is a bounded, structured wrapper so a small model gets a short, readable
answer instead of composing a shell pipeline:

- ``read_journal``: ``journalctl`` for this boot or a time window, one unit
  (user or system), a minimum priority and a text filter, newest last.
- ``user_services`` / ``user_service_action``: ``systemctl --user`` units,
  with the user's timers, the unit each starts and its next run.
  System units are not changed here (they need root; see the broker rule).
- ``processes``: the top processes by CPU or memory (``ps``);
  ``stop_process`` ends one by pid or name and is ``danger``, because the
  program's unsaved work is lost.
- ``git_summary``: a repository's branch, changed files, and recent or
  today's commits (read only).
- ``containers``: Docker or Podman containers and the end of one's log.
- ``network_check``: ping, DNS lookup and a TCP port check for a host.
- ``open_in_editor``: open a file at a line in the user's editor (Kate when
  installed, else the default application through ``xdg-open``, whose failure
  is reported instead of "Opened"), or a PDF, EPUB or DjVu document at a page
  in Okular.

All are ``read`` except the service actions and opening the editor
(``change``) and ``stop_process`` (``danger``). Output is cut to keep the
model's context small.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .. import tool_storage
from ..desktop_context import run_command
from .power import run_checked
from .project_workspace import project_path
from .registry import AssessedArguments, RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, ToolResult, object_schema

MAX_LINES = 120
_UNIT = re.compile(r"^[A-Za-z0-9@:._-]{1,120}$")
_PATCH_COMMAND = {"Staged": "`git diff --cached` for staged changes", "Unstaged": "`git diff` for unstaged changes"}


# What journalctl prints when a filter or a unit has no entries.
NO_ENTRIES = "-- No entries --"


def read_journal(arguments: dict[str, Any]) -> str:
    command = ["journalctl", "--no-pager", "-o", "short-iso", "-n", str(min(int(arguments.get("lines") or 80), MAX_LINES))]
    since = str(arguments.get("since") or "").strip()
    command += ["--since", since] if since else ["-b"]
    if since and not re.fullmatch(r"[0-9: -]{4,19}|today|yesterday|-?\d+ ?(min|h|hours?|days?) ago", since):
        raise ToolFailure("'since' must be like 2026-11-23 14:00, today, yesterday or '2h ago'")
    unit = str(arguments.get("unit") or "").strip()
    if unit and not _UNIT.match(unit):
        raise ToolFailure("'unit' must be a unit name")
    filters = []
    priority = arguments.get("priority")
    if priority:
        if priority not in ("emerg", "alert", "crit", "err", "warning", "notice", "info", "debug"):
            raise ToolFailure("'priority' must be err, warning, notice, info, ...")
        filters += ["-p", priority]
    grep = str(arguments.get("contains") or "").strip()
    if grep:
        filters += ["--grep", grep, "--case-sensitive=false"]

    def entries(scope: list[str]) -> str:
        output = run_command(command + scope + filters, timeout=30)
        return (output["stdout"] or output["stderr"]).strip()

    if not unit:
        return entries([]) or "No matching journal entries."
    # A system service and one of the user's own are logged under different options, and a request seldom
    # says which the service is. Unless the call does, the system's is read first and then the user's.
    chosen = arguments.get("user_unit")
    scopes = [["--user-unit", unit]] if chosen is True else [["-u", unit]] if chosen is False else \
        [["-u", unit], ["--user-unit", unit]]
    text = ""
    for scope in scopes:
        text = entries(scope)
        if text and text != NO_ENTRIES:
            return text
    return text or "No matching journal entries."


def _user_timers() -> list[str]:
    """One line per user timer: the unit it starts and when it next runs. [] when systemd cannot list them as JSON."""
    listing = run_command(["systemctl", "--user", "list-timers", "--all", "--no-pager", "--output=json"], timeout=15)
    try:
        timers = json.loads(listing["stdout"]) if listing["ok"] else []
    except ValueError:
        return []
    lines = []
    for timer in timers if isinstance(timers, list) else []:
        if not isinstance(timer, dict) or not timer.get("unit"):
            continue
        due = timer.get("next")  # microseconds since the epoch; absent or 0 when nothing is scheduled
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(due / 1e6)) if isinstance(due, (int, float)) and due else ""
        lines.append(f"{timer['unit']} starts {timer.get('activates') or 'its unit'}, "
                     + (f"next run {when}" if when else "no run scheduled"))
    return lines


def user_services(arguments: dict[str, Any]) -> str:
    output = run_checked(["systemctl", "--user", "list-units", "--type=service", "--all", "--no-pager", "--no-legend"])
    failed = [line for line in output.splitlines() if " failed " in line]
    running = [line.split()[0] for line in output.splitlines() if " running " in line]
    timers = _user_timers()
    return (f"Running: {', '.join(running) or 'none'}\nFailed: " + ("\n".join(failed) or "none")
            + ("\nTimers:\n" + "\n".join(timers) if timers else ""))


def user_service_action(arguments: dict[str, Any]) -> str:
    unit, action = str(arguments.get("unit") or "").strip(), arguments.get("action")
    if action not in ("start", "stop", "restart", "status"):
        raise ToolFailure("'action' must be start, stop, restart or status")
    if not _UNIT.match(unit):
        raise ToolFailure("'unit' must be a unit name")
    if action == "status":
        return run_command(["systemctl", "--user", "status", "--no-pager", "-n", "15", unit], timeout=15)["stdout"]
    run_checked(["systemctl", "--user", action, unit], timeout=60)
    return f"{action.capitalize()}ed {unit}." if action != "stop" else f"Stopped {unit}."


def processes(arguments: dict[str, Any]) -> str:
    sort = "-%mem" if arguments.get("sort") == "memory" else "-%cpu"
    output = run_checked(["ps", "-eo", "pid,user,%cpu,%mem,rss,comm", f"--sort={sort}"])
    lines = output.splitlines()
    return "\n".join(lines[:1 + min(int(arguments.get("limit") or 15), 40)])


def _matching_processes(target: str) -> list[tuple[int, str]]:
    if target.isdigit():
        output = run_command(["ps", "-o", "pid=,comm=", "-p", target], timeout=5)["stdout"]
    else:
        output = run_command(["ps", "-u", str(os.getuid()), "-o", "pid=,comm="], timeout=5)["stdout"]
    found = []
    for line in output.splitlines():
        pid, _, name = line.strip().partition(" ")
        if pid.isdigit() and (target.isdigit() or target.lower() in name.lower()):
            found.append((int(pid), name.strip()))
    return found


def stop_process(arguments: dict[str, Any]) -> str:
    target = str(arguments.get("process") or "").strip()
    if not target:
        raise ToolFailure("'process' is required: a pid or program name")
    found = [item for item in _matching_processes(target) if item[0] != os.getpid()]
    if not found:
        raise ToolFailure(f"no process of yours matches '{target}'")
    if len(found) > 5 and not target.isdigit():
        raise ToolFailure(f"{len(found)} processes match '{target}'; give a pid")
    for pid, _ in found:
        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            continue
        except PermissionError as error:
            raise ToolFailure(f"process {pid} belongs to another user") from error
    return "Asked to stop: " + ", ".join(f"{name} ({pid})" for pid, name in found)


def _git_worktree(selected: Path) -> tuple[Path, list[str]]:
    # rev-parse only resolves paths. Commands that inspect files or consult repository helpers run in isolation.
    location = run_command(["git", "-C", str(selected), "rev-parse", "--show-toplevel", "--absolute-git-dir",
                            "--path-format=absolute", "--git-common-dir"], timeout=10)
    paths = location["stdout"].splitlines()
    if not location["ok"] or len(paths) != 3:
        raise ToolFailure(f"{selected} is not a Git repository with a working tree.")
    root, metadata, common = map(Path, paths)
    command = ["git", "--no-optional-locks", "--literal-pathspecs", "-c", "core.fsmonitor=false",
               "-c", "core.quotePath=true"]
    return root, tool_storage.repository_command(command, root, (metadata, common))


def _status_sections(status: str) -> tuple[str, str, bool]:
    branch = {}
    groups = {name: [] for name in ("Staged", "Unstaged", "Untracked", "Conflicts")}
    actions = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed", "C": "copied", "T": "type changed"}
    for line in status.splitlines():
        if line.startswith("# branch."):
            key, _, value = line[len("# branch."):].partition(" ")
            branch[key] = value
        elif line.startswith("? "):
            groups["Untracked"].append(line[2:])
        elif line.startswith("u "):
            groups["Conflicts"].append(line.split(" ", 10)[10])
        elif line.startswith(("1 ", "2 ")):
            # Porcelain v2 uses '.' for a clean column, and quotes unusual path characters.
            # Only split the fixed fields. The path itself may have leading or embedded spaces.
            fields = line.split(" ", 9 if line.startswith("2 ") else 8)
            path, _, original = fields[-1].partition("\t")
            for group, code in zip(("Staged", "Unstaged"), fields[1]):
                if code != ".":
                    name = f"{original} -> {path}" if code in ("R", "C") and original else path
                    groups[group].append(f"{actions.get(code, code)} {name}")

    head = branch["head"]
    if head == "(detached)":
        head = f"detached HEAD at {branch['oid'][:12]}"
    lines = [f"Branch: {head}"]
    if "upstream" in branch:
        upstream = branch["upstream"]
        if "ab" in branch:
            ahead, behind = branch["ab"].split()
            upstream += f" (ahead {ahead[1:]}, behind {behind[1:]})"
        lines.append(f"Upstream: {upstream}")
    for group, entries in groups.items():
        lines.append(f"{group}: {len(entries) or 'none'}")
        for entry in entries[:12]:
            lines.append("  " + (entry[:200] + "…" if len(entry) > 200 else entry))
        if len(entries) > 12:
            lines.append(f"  … {len(entries) - 12} more")
    commands = [command for group, command in _PATCH_COMMAND.items() if groups[group]]
    if commands:
        lines.append("Status counts paths. The changed lines and values are in the patches.")
        lines.append("For manual inspection in the project folder, run " + " and ".join(commands) + ".")
    counts = " · ".join(f"{group}: {len(entries)}" for group, entries in groups.items() if entries)
    return "\n".join(lines), f"Branch: {head}\n" + (counts or "Working tree clean."), branch["oid"] != "(initial)"


def git_summary(arguments: dict[str, Any]) -> str:
    selected = project_path(str(arguments.get("repository") or "."))
    if not selected.is_absolute() and not arguments.get("repository"):
        raise ToolFailure("Choose a project folder or give the path to the Git repository.")
    if not selected.is_dir():
        raise ToolFailure(f"{selected} is not a folder")
    root, git = _git_worktree(selected.absolute())
    if isinstance(arguments, AssessedArguments):
        arguments.git_context = (selected.resolve(), root)
    status = run_command([*git, "status", "--porcelain=v2", "--branch", "--ahead-behind", "--untracked-files=all"],
                         timeout=20)
    if not status["ok"]:
        raise ToolFailure(status["stderr"].strip() or "Git could not read the working tree status.")
    summary, user_summary, has_commits = _status_sections(status["stdout"])
    since = ["--since=midnight"] if arguments.get("today") else ["-n", "10"]
    history = "none"
    if has_commits:
        log = run_command([*git, "log", "--no-patch", "--no-show-signature", "--date=short", "--pretty=%h %ad %s",
                           *since], timeout=20)
        history = (log["stdout"].strip() or "none") if log["ok"] else "Could not read the commit log."
    return ToolResult(f"{summary}\nCommits{' today' if arguments.get('today') else ''}:\n{history}", user_summary)


def git_diff(arguments: dict[str, Any]) -> str:
    selected = project_path(str(arguments.get("repository") or "."))
    if not selected.is_absolute() or not selected.is_dir():
        raise ToolFailure("Give the full path to the repository folder.")
    root, git = _git_worktree(selected)
    if isinstance(arguments, AssessedArguments):
        arguments.git_context = (selected.resolve(), root)
    scope = arguments.get("scope", "unstaged")
    if scope not in ("staged", "unstaged", "both"):
        raise ToolFailure("Choose staged, unstaged or both.")
    file = arguments.get("file")
    if file is not None:
        if not isinstance(file, str) or not file or Path(file).is_absolute() or ".." in Path(file).parts:
            raise ToolFailure("Give a file relative to the repository root.")
        tool_storage.checked_path(root / file)
    scopes = ("staged", "unstaged") if scope == "both" else (scope,)
    headings = {"staged": "Staged changes (HEAD to index)", "unstaged": "Unstaged changes (index to working tree)"}
    sections = []
    observations = []
    for side in scopes:
        command = [*git, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all"]
        if scope == "both":
            command.append("--unified=0")  # Separate comparisons; omit surrounding unchanged lines.
        if side == "staged":
            command.append("--cached")
        command.append("--")
        if file is not None:
            command.append(file)
        patch = _read_patch(command, 3650 if scope == "both" else 7500)
        sections.append(f"{headings[side]}:\n" + (patch or f"No {side} changes to tracked files."))
        observations.append(f"{side.capitalize()}: " + ("changes found" if patch else "no changes"))
    if scope != "both":
        other = "Unstaged" if scope == "staged" else "Staged"
        sections.append(f"Only the {scope} patch was read. Lines prefixed with a space are unchanged context. "
                        f"In the project folder, run {_PATCH_COMMAND[other]}.")
    return ToolResult("\n\n".join(sections), f"Compared {file or root.name or root}.\n" + " · ".join(observations))


def _read_patch(command: list[str], limit: int) -> str:
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        timer = threading.Timer(20, proc.kill)
        timer.start()
        try:
            raw = proc.stdout.read(limit + 1)
            if len(raw) > limit:
                proc.kill()
                return raw[:limit].decode(errors="replace") + "\n[Diff truncated. Choose a file for a narrower diff.]"
            if proc.wait() != 0:
                raise ToolFailure(raw.decode(errors="replace").strip() or "Git could not finish reading the diff.")
        finally:
            timer.cancel()
    return raw.decode(errors="replace").rstrip("\n")


def containers(arguments: dict[str, Any]) -> str:
    engine = "docker" if shutil.which("docker") else "podman" if shutil.which("podman") else ""
    if not engine:
        raise ToolFailure("neither Docker nor Podman is installed")
    name = str(arguments.get("logs_of") or "").strip()
    if name:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name):
            raise ToolFailure("'logs_of' must be a container name")
        result = run_command([engine, "logs", "--tail", "60", name], timeout=20)
        return ((result["stdout"] + result["stderr"]).strip() or "No log output.")[-8000:]
    return run_checked([engine, "ps", "-a", "--format", "{{.Names}}\t{{.Status}}\t{{.Image}}"]) or "No containers."


def network_check(arguments: dict[str, Any]) -> str:
    host = str(arguments.get("host") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", host):
        raise ToolFailure("'host' must be a host name or address")
    from ..network import local_only, is_loopback_host
    if local_only.get()():
        if not is_loopback_host(host):
            raise ToolFailure("Local only is enabled. Remote network checks are disabled.")
        if host == "localhost":
            host = "127.0.0.1"
    lines = []
    try:
        addresses = sorted({item[4][0] for item in socket.getaddrinfo(host, None)})
        lines.append(f"DNS: {host} is {', '.join(addresses[:4])}")
    except socket.gaierror as error:
        return f"DNS: {host} could not be resolved ({error})."
    ping = run_command(["ping", "-c", "3", "-W", "2", host], timeout=15)
    summary = [line for line in ping["stdout"].splitlines() if "packet loss" in line or "rtt" in line]
    lines.append("Ping: " + (" / ".join(summary) or "no reply"))
    port = arguments.get("port")
    if port is not None:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ToolFailure("'port' must be a number from 1 to 65535")
        started = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=4):
                lines.append(f"Port {port}: open ({(time.monotonic() - started) * 1000:.0f} ms)")
        except OSError as error:
            lines.append(f"Port {port}: closed or unreachable ({error})")
    return "\n".join(lines)


def open_in_editor(arguments: dict[str, Any]) -> str:
    path = os.path.abspath(os.path.expanduser(str(arguments.get("path") or "")))
    if not os.path.exists(path):
        raise ToolFailure(f"{path} does not exist")
    line = arguments.get("line")
    if line is not None and (isinstance(line, bool) or not isinstance(line, int) or line < 1):
        raise ToolFailure("'line' must be a line number")
    if path.lower().endswith((".pdf", ".epub", ".djvu")) and shutil.which("okular"):
        command = ["okular", "--page", str(line), path] if line else ["okular", path]
    elif shutil.which("kate"):
        command = ["kate", "--line", str(line), path] if line else ["kate", path]
    else:
        # xdg-open hands the file to the desktop's opener and returns: its exit status says whether any
        # application took the file, which "Opened" must not claim otherwise.
        if not shutil.which("xdg-open"):
            raise ToolFailure("no editor is installed (neither Kate nor xdg-open was found)")
        try:
            done = subprocess.run(["xdg-open", path], stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                                  start_new_session=True)
        except subprocess.TimeoutExpired:
            done = None  # still starting the application: it took the file
        if done is not None and done.returncode != 0:
            detail = (done.stderr or done.stdout).decode(errors="replace").strip()
            raise ToolFailure(f"no application could open {path}" + (f" ({detail[:200]})" if detail else ""))
        return f"Opened {path}" + (" (the opener cannot go to a line)." if line else ".")
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return f"Opened {path}" + (f" at line {line}." if line else ".")


def developer_tools() -> list[Tool]:
    text = {"type": "string"}
    return [
        Tool("read_journal", "Read the system log (journal): this boot or since a time, optionally one service, a "
             "minimum priority (err, warning) and text to look for. Use it to explain what went wrong. A Docker or "
             "Podman container keeps its own log: use containers for that.",
             object_schema({"since": text, "unit": text,
                            "user_unit": {"type": "boolean", "description": "true for one of the user's own services "
                                          "(those user_services lists), false for a system service. Leave it out "
                                          "to look in both."}, "priority": text,
                            "contains": text, "lines": {"type": "integer"}}), RISK_READ, read_journal,
             summarize=lambda a: "Read the system log"),
        Tool("user_services", "The user's background services: which run and which failed, and the timers that "
             "start services on a schedule with their next run. A program that runs in Docker or Podman is not "
             "listed here: use containers.", object_schema(),
             RISK_READ, user_services, summarize=lambda a: "List background services", allow_repeated_calls=True),
        Tool("user_service_action", "Start, stop, restart or show the status of one of the user's services.",
             object_schema({"unit": text, "action": {"type": "string", "enum": ["start", "stop", "restart", "status"]}},
                           ["unit", "action"]), RISK_CHANGE, user_service_action,
             summarize=lambda a: f"{str(a.get('action', '?')).capitalize()} the service {a.get('unit', '?')}"),
        Tool("processes", "The programs using the most CPU or memory.",
             object_schema({"sort": {"type": "string", "enum": ["cpu", "memory"]}, "limit": {"type": "integer"}}),
             RISK_READ, processes, summarize=lambda a: "Check running programs", allow_repeated_calls=True),
        Tool("stop_process", "Stop a program of the user's by pid or name. Its unsaved work is lost.",
             object_schema({"process": text}, ["process"]), RISK_DANGER, stop_process,
             classify=lambda a: (RISK_DANGER, "the program's unsaved work is lost"),
             summarize=lambda a: f"Stop {a.get('process', '?')}"),
        Tool("git_summary", "Show the branch, staged, unstaged and untracked paths, and recent or today's commits. "
             "To answer a question about staged and unstaged lines or values, inspect them with git_diff scope both. "
             "Give terminal instructions when the user asks how to inspect the changes.",
             object_schema({"repository": text, "today": {"type": "boolean"}}), RISK_READ,
             git_summary, summarize=lambda a: f"Check the repository {a.get('repository', '?')}"),
        Tool("git_diff", "Read changed lines and values. When comparing staged and unstaged changes, use scope "
             "both for the two labeled patches in one call. Use staged for the index alone or unstaged for "
             "the working tree alone. Optionally narrow to a file.",
             object_schema({"repository": text, "scope": {"type": "string", "enum": ["unstaged", "staged", "both"]},
                            "file": {"type": "string", "description": "Path relative to the repository root"}}), RISK_READ, git_diff, summarize=lambda a: "Read repository changes"),
        Tool("containers", "Docker or Podman containers and their state, or the end of one container's log.",
             object_schema({"logs_of": text}), RISK_READ, containers, summarize=lambda a: "Check containers"),
        Tool("network_check", "Check a host: DNS lookup, ping, and optionally whether a TCP port answers.",
             object_schema({"host": text, "port": {"type": "integer"}}, ["host"]), RISK_READ, network_check,
             summarize=lambda a: f"Check the connection to {a.get('host', '?')}"),
        Tool("open_in_editor", "Open a file in the text editor at a line, or a PDF or e-book in the document "
             "viewer at a page (pass the page as 'line').",
             object_schema({"path": text, "line": {"type": "integer"}}, ["path"]), RISK_CHANGE, open_in_editor,
             summarize=lambda a: f"Open {a.get('path', '?')} in the editor"),
    ]
