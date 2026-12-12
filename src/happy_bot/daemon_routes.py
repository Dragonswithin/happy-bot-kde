"""What the daemon's core endpoints do, separated from HTTP mechanics.

``daemon_http`` authenticates a request, parses it, and looks the endpoint up
in ``ROUTES``; the functions here do the work and return ``(status, payload)``.
They receive the ``AssistantServer`` (for its state, settings and tool-server
manager), the parsed query string and the JSON body. They never touch the
socket.

Feature areas have their own modules, merged into ``daemon_http.ROUTES`` the
same way: search and search setup in ``search_routes``, the bar's quick
results in ``quick_routes``, models in ``model_routes``, tool servers and the
lent built-in tools in ``tool_server_routes``, saved conversations, cancel,
approvals and clearing history in ``conversation_routes``, voice typing and
Read aloud in ``speech_routes`` (and the others ``daemon_http`` lists).

Endpoints here:

- ``GET /health``: daemon status, which parts of setup are complete, the
  user's AIs in order (name and whether online) for the popup's per-chat
  picker, the shared look-and-feel settings (``ui``), whether the offline
  library is set up (``library``), and whether Skynet mode is on (``skynet``),
  which the chat window shows as a warning.
- ``POST /ui``: change some of those shared settings (``ui_settings``); the
  panel widget and the app both read them, so they stay the same.
- ``GET /context``: desktop context capture (``desktop_context``).
- ``GET /app``, ``POST /app``: whether the Happy Bot app (the floating Happy
  Bot, run by ``happy-bot-app``) is running and starts at login; start it,
  or turn starting at login on or off (``app_control``).
- ``POST /app/show``, ``GET /app/wait?seen=N``: a second launch asks the
  running app to open (``happy-bot app show``), to open and listen
  (``happy-bot app talk``) or to open the setup wizard
  (``happy-bot app setup``); the app waits on
  ``/app/wait``, which answers when a request arrives or after 25 seconds.
- ``GET /panel``, ``POST /panel``: the Happy Bot widgets on the user's panels,
  whether they show a search bar or the icon and the bar's width;
  ``{"search_bar": bool}`` and/or ``{"bar_width": 8..60}`` change them all
  (``panel_widget``), for the app's Appearance page.
- ``GET /context/app``: the application the user is working in (name, class,
  window title, icon name, KWin window id; all empty when the user's
  ``agent.app_context`` is "off"), noted by the popup when it is opened from
  the floating button or the hotkey and sent with its requests as background
  (``desktop_context.current_application``); ``screenshots`` says whether an
  AI that sees pictures may see it. Nothing is captured here.
- ``POST /context/screenshot`` ``{"window": id}``: only after the user chose
  "Help with …": a screenshot of that window for the chat's next request
  (``app_context.remember_screenshot``), when an AI that sees pictures may
  see it; ``taken`` says whether one was. With ``preview: true``, capture for
  local display even with a text-only AI. Return its file URL, attachment ID
  and eligible model names (``models`` for the picture, ``text_models`` for
  the window's details), plus ``vision_models``, every model that sees pictures.
  ``desktop: true`` requests the whole desktop.
- ``POST /context/screenshot/edit``: mark a point or crop a rectangle of a
  preview by ID. Edits return a new private preview; coordinates are fractions of its image.
- ``GET /settings`` / ``PUT /settings``: read (redacted) and replace settings.
  The read also carries what the settings page needs to offer choices:
  ``effective_folders`` (where each standard folder is now) and
  ``terminals`` (supported terminals that are installed) and
  ``suggested_instructions`` (the default text of ``agent.instructions``).
- ``POST /open``: open a file, folder or link (``desktop_actions``).
- ``POST /open/browser-focus``: bring forward the existing default-browser
  window for a clicked ``http`` or ``https`` link if it needs a focus handoff.
- ``GET /typing``, ``POST /typing/allow``: whether the desktop allows the
  assistant to type into other apps, and asking it now (the RemoteDesktop
  portal's dialog, ``input_portal``) rather than in the middle of a request.
- ``GET /export`` / ``POST /import``: everything the assistant keeps for the
  user, without secrets (``personal_data``).
- ``GET /spend``: this month's tokens and cost per model (``spend``).
- ``GET /check``: the self-check (``self_check.run_checks``): every
  dependency's state with a fix for each problem.
- ``GET /selection``: the selected text and its window, noted when the
  "Fix selected text" shortcut was pressed (``POST /app/show`` with
  ``fix``; ``selection_fix``). ``POST /selection/rewrite`` (``{"text",
  "style", "instruction"}``) asks an AI the user's privacy setting allows
  for the fixed, shorter, translated or explained text (``text_rewrite``);
  ``POST /selection/replace`` (``{"window", "text"}``) pastes it over the
  selection there and writes the action log.
- ``GET /reminders``: reminders and timers that are set
  (``{id, when, text}``, soonest first; ``tools/reminders.py``).
- ``POST /reminders/cancel``: ``{"id": ...}``.
- ``POST /screenshot``: a screenshot of the whole desktop (``app_context.capture_desktop``).
- ``GET /icon/activity?seen=``: the icon's cues, answered at once on first
  connection and otherwise when a cue changes; ``POST /icon/nudge/dismiss``
  ``{"kind"}`` dismisses a mascot nudge.
- ``POST /sound/play`` ``{"event"}`` plays an event sound (not while voice
  typing listens); ``POST /sound/preview`` ``{"event", "theme"}`` plays one
  for the Appearance page (``sounds``).
- ``POST /app/panel-press``: the panel icon was pressed, for an app waiting on
  ``/app/wait``.
- ``GET``/``POST /memory``: the remembered facts, and adding, editing,
  deleting or moving one (``remembered_facts``); ``GET``/``POST /tasks``:
  ``task_routes``.
- ``POST /project/open`` ``{"path", "line"}``: open a project search match at
  its line (``tools/project_search.py``).
- ``POST /attachments/preview`` ``{"paths"}``: previews of files the user
  chose to attach (``attachments``).

``POST /ask`` is not here: it streams, so ``daemon_http`` hands it to
``ask_stream``.

Errors the user can act on are returned as ``{"ok": false, "error": ...,
"code": ...}`` with a 4xx/5xx status; ``code`` lets the applet choose a fix
to offer (``not_configured``, ``tool_failed``, ``invalid``).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import (app_context, app_control, attachments, desktop_actions, desktop_context, help_screenshot, input_portal,
               panel_widget, personal_data, remembered_facts, selection_fix, self_check, settings as settings_store,
               sounds, spend, task_routes, text_rewrite, ui_settings)
from .agent_loop import user_folders
from .model_routing import ranked_names
from .network import is_private_model
from .tools import project_search, reminders
from .tools.registry import ToolFailure
from .tools.shell import installed_terminals

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
Route = Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]


def _error(status: int, message: str, code: str) -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def _first(query: dict[str, list[str]], name: str, default: str = "") -> str:
    return (query.get(name) or [default])[0]


def health(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    payload = server.state.as_dict()
    settings = server.settings
    roles = settings.get("roles", {})
    payload["setup"] = {
        "file_search": "file_search" in roles,
        "web_search": "web_search" in roles,
        "model": bool(settings.get("models")),
    }
    # Send picker metadata in the same default order shown in settings.
    payload["models"] = []
    for name in ranked_names(settings):
        model = settings["models"][name]
        online = not is_private_model(model)
        item = {"name": name, "online": online, "own_server": model.get("own_server") is True, "vision": bool(model.get("vision")),
                "context_window": model["context_window"]}
        if (online and settings.get("agent", {}).get("local_only")) or spend.over_cap(name, model):
            item["unavailable"] = True
        payload["models"].append(item)
    payload["ui"] = server.settings.get("ui") or {}
    # The microphone button shows when the user switched it on and a speech service is set.
    voice_settings = server.settings.get("voice") or {}
    input_configured = voice_settings.get("input_engine", "service") != "service" or voice_settings.get("base_url")
    payload["voice"] = {"enabled": bool(voice_settings.get("enabled") and input_configured),
                        "listening": server.voice.active}
    library = server.settings.get("library") or {}
    payload["library"] = bool(library.get("books") and settings["tool_servers"].get(library.get("server"), {}).get("enabled"))
    payload["skynet"] = server.settings.get("skynet_mode") is True  # every action runs without asking (chat warning)
    payload["photos"] = bool((server.settings.get("photos") or {}).get("enabled"))  # photo search is set up (Immich or the own index)
    payload["settings_error"] = server.settings_error
    return 200, payload


def icon_activity(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """Current icon cues, immediately on first connection or as soon as any cue changes."""
    return 200, server.activity.wait(_first(query, "seen"))


def play_sound(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    event = body.get("event")
    if event not in ui_settings.SOUND_EVENTS:
        return _error(400, "Unknown sound event.", "invalid")
    if not server.voice.active:
        sounds.play(server.settings["ui"], event)
    return 200, {"ok": True}


def preview_sound(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    event, theme = body.get("event"), body.get("theme")
    if event not in ui_settings.SOUND_EVENTS or theme not in ui_settings.SOUND_THEMES:
        return _error(400, "Choose a listed event and sound theme.", "invalid")
    if server.voice.active:
        return _error(409, "Finish voice input before previewing a sound.", "busy")
    if not sounds.preview(theme, event):
        return _error(503, "Could not play this sound. Check the audio output and that pw-play, paplay or aplay is available.", "audio_unavailable")
    return 200, {"ok": True}


def dismiss_nudge(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    kind = body.get("kind")
    if not isinstance(kind, str) or not server.activity.dismiss_nudge(kind):
        return _error(400, "Unknown mascot nudge", "invalid")
    return 200, {"ok": True}


def context(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    kind = _first(query, "kind", "combined")
    captured = desktop_context.combined_context(kind)
    server.state.update(last_context_kind=kind)
    return 200, {"ok": True, "context": captured}


def change_ui(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """Merge ``body["changes"]`` into the shared look-and-feel settings (``ui_settings``); returns them all."""
    changes = body.get("changes")
    if not isinstance(changes, dict):
        return _error(400, "changes must be an object", "invalid")
    try:
        stored = server.update_ui(changes)
    except settings_store.SettingsError as error:
        return _error(400, str(error), "invalid")
    return 200, {"ok": True, "ui": stored["ui"]}


def app_status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, "running": app_control.running(), "autostart": app_control.autostart_enabled()}


def app_change(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """``{"autostart": bool}`` starts it at login or not; ``{"start": true}`` starts it now if it is not running."""
    try:
        if isinstance(body.get("autostart"), bool):
            app_control.set_autostart(body["autostart"])
        if body.get("start") is True and not app_control.running():
            app_control.start()
    except OSError as error:
        return _error(500, f"Could not change how the Happy Bot app starts: {error}", "invalid")
    return app_status(server, query, body)


def panel_status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, "widgets": panel_widget.panel_widgets()}
    except panel_widget.PanelWidgetError as error:
        return _error(503, f"Could not read the panel: {error}", "unreachable")


def panel_change(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """``{"search_bar": bool, "bar_width": int}`` (either or both) for every Happy Bot panel widget."""
    search_bar, bar_width = body.get("search_bar"), body.get("bar_width")
    if search_bar is not None and not isinstance(search_bar, bool):
        return _error(400, "search_bar must be true or false", "invalid")
    low, high = panel_widget.BAR_WIDTH_RANGE
    if bar_width is not None and (isinstance(bar_width, bool) or not isinstance(bar_width, int)
                                  or not low <= bar_width <= high):
        return _error(400, f"bar_width must be a whole number from {low} to {high}", "invalid")
    if search_bar is None and bar_width is None:
        return _error(400, "give search_bar and/or bar_width", "invalid")
    try:
        return 200, {"ok": True, "widgets": panel_widget.change(search_bar, bar_width)}
    except panel_widget.PanelWidgetError as error:
        return _error(503, f"Could not change the panel: {error}", "unreachable")


def app_show(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    action = str(body.get("action") or "open")
    if action == "fix":  # note the selection now, before the app opens and may take the focus
        server.selection.capture()
    return 200, {"ok": True, "count": app_control.waker.notify(action), "running": app_control.running()}


def open_project_match(server, query, body) -> Reply:
    try:
        project_search.open_line(body.get("path"), body.get("line"))
        return 200, {"ok": True}
    except (ValueError, OSError) as error:
        return _error(400, str(error), "open_failed")


def preview_attachments(server, query, body) -> Reply:
    try:
        items = attachments.load(body.get("paths"))
        return 200, {"items": [item.preview() for item in items]}
    except (OSError, ValueError) as error:
        return _error(400, str(error), "attachment")


def app_wait(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        seen = int(_first(query, "seen", "-1"))
        panel_seen = int(_first(query, "panel_seen", "-1"))
    except ValueError:
        return _error(400, "seen must be a number", "invalid")
    return 200, {"ok": True, **app_control.waker.wait(seen, panel_seen=panel_seen)}


def app_panel_press(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    app_control.waker.panel_press()
    return 200, {"ok": True}


def current_application(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """The window the user is in; empty when their app_context setting is "off", so nothing is noted."""
    if (server.settings.get("agent") or {}).get("app_context") == "off":
        return 200, {"ok": True, "app": "", "class": "", "title": "", "icon": "", "window": ""}
    found = desktop_context.current_application()
    return 200, {"ok": True, **found, "screenshots": app_context.screenshots_wanted(server.settings) and bool(found["window"])}


def capture_screenshot(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """``{"window": id}``: after "Help with …", a screenshot of that window for the chat's next request."""
    if (server.settings.get("agent") or {}).get("app_context") == "off":
        return 200, {"ok": True, "taken": False, "reason": "disabled"}
    window = str(body.get("window") or "")
    if body.get("preview") is True:
        path = app_context.preview_screenshot(window, body.get("desktop") is True, server.runtime_dir)
        if not path:
            from shutil import which
            return 200, {"ok": True, "taken": False, "reason": "capture_failed" if which("spectacle") else "missing_spectacle"}
        return 200, {"ok": True, "taken": True, "url": Path(path).as_uri(), "id": Path(path).stem,
                     "models": app_context.context_models(server.settings, vision=True),
                     "text_models": app_context.context_models(server.settings),
                     # Every model that can see pictures, permitted or not: tells "no model sees pictures"
                     # apart from "a setting keeps this screenshot back".
                     "vision_models": [name for name, model in (server.settings.get("models") or {}).items()
                                       if model.get("vision")]}
    taken = app_context.remember_screenshot(server.settings, window, server.runtime_dir)
    return 200, {"ok": True, "taken": taken}


def edit_help_screenshot(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    if (server.settings.get("agent") or {}).get("app_context") == "off":
        return _error(403, "Help screenshots are turned off in Behaviour settings.", "disabled")
    path = app_context.preview_path(server.runtime_dir, body.get("id"))
    if not path:
        return _error(404, "This screenshot is no longer available. Take it again.", "not_found")
    try:
        with app_context.screenshot_lock:
            edited = help_screenshot.edit(Path(path), str(body.get("action")), body.get("coordinates"))
        return 200, {"ok": True, "id": edited.stem, "url": edited.as_uri()}
    except ImportError:
        return _error(503, "Install Python Pillow to crop or mark screenshots.", "unavailable")
    except ValueError as error:
        return _error(400, str(error), "invalid")
    except ToolFailure as error:
        return _error(422, str(error), "tool_failed")
    except OSError:
        return _error(422, "The screenshot could not be edited. Try taking it again.", "tool_failed")


def get_settings(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    # ``effective_folders`` is read-only information for the settings UI: where
    # each standard folder currently resolves to, overrides included.
    return 200, {
        "ok": True,
        "settings": settings_store.redacted(server.settings),
        "ranked_models": ranked_names(server.settings),
        "effective_folders": user_folders(server.settings.get("folders")),
        "terminals": installed_terminals(),
        "suggested_instructions": settings_store.SUGGESTED_INSTRUCTIONS,
    }


def put_settings(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        stored = server.update_redacted_settings(body.get("settings"))
    except settings_store.SettingsError as exc:
        return _error(400, str(exc), "invalid")
    return 200, {"ok": True, "settings": settings_store.redacted(stored)}


def list_remembered_facts(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, "facts": server.settings["agent"]["remembered_facts"]}


def edit_remembered_fact(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    def mutate(settings):
        agent = settings["agent"]
        facts = agent["remembered_facts"]
        action = body.get("action")
        if action == "move":
            remembered_facts.move_instruction(agent, body.get("old"))
            return
        if action == "add":
            facts.append(remembered_facts.record(body.get("fact"), body.get("local_only", True), body.get("prompt", "")))
        elif action in ("edit", "delete"):
            old = body.get("old")
            if isinstance(old, str):
                old = next((item for item in facts if not item["prompt"] and item["text"] == old), None)
            if old not in facts:
                raise ValueError("That fact changed. Reload and try again.")
            index = facts.index(old)
            if action == "edit":
                facts[index] = remembered_facts.record(body.get("fact"), body.get("local_only", old["local_only"]), old["prompt"])
            else:
                facts.pop(index)
        else:
            raise ValueError("Choose a remembered-fact action.")

    try:
        stored = server.mutate_settings(mutate)
    except (ValueError, OSError) as error:
        return _error(400, str(error), "invalid")
    return 200, {"ok": True, "settings": settings_store.redacted(stored)}


def open_location(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        desktop_actions.open_location(str(body.get("location") or ""))
    except desktop_actions.DesktopActionError as exc:
        return _error(400, str(exc), "invalid")
    return 200, {"ok": True}


def focus_browser(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    scheme = body.get("scheme")
    if scheme not in ("http", "https"):
        return _error(400, "Only web browsers can be focused here.", "invalid")
    return 200, {"ok": True, "focused": desktop_actions.focus_default_browser(scheme)}


def screenshot(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, app_context.capture_desktop(server.runtime_dir)


def typing_status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, "allowed": input_portal.consent_saved()}


def allow_typing(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """Shows the desktop's "allow remote control" question now, instead of in the middle of a request."""
    try:
        input_portal.shared().start()
    except input_portal.InputUnavailable as error:
        return _error(409, str(error).capitalize() + ".", "declined")
    return 200, {"ok": True, "allowed": input_portal.consent_saved()}


def export(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, "data": personal_data.export_data(server)}


def import_(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, **personal_data.import_data(server, body.get("data"))}
    except (personal_data.BadExport, settings_store.SettingsError) as error:
        return _error(400, str(error), "invalid")


def spending(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, **spend.month_summary()}


def check(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    results = self_check.run_checks(server)
    return 200, {"ok": True, "healthy": all(item["ok"] for item in results), "checks": results}


def selection(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    # ``fresh=1``: read it now (Home's "Fix selected text" button, pressed with Happy Bot already open, where
    # the app the user was in is still the active window); otherwise the note the shortcut made.
    if query.get("fresh") == ["1"]:
        return 200, {"ok": True, **server.selection.capture()}
    return 200, {"ok": True, **server.selection.current()}


def selection_rewrite(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, **text_rewrite.rewrite(server.settings, str(body.get("text") or ""),
                                                        str(body.get("style") or ""), str(body.get("instruction") or ""))}
    except text_rewrite.RewriteError as error:
        return _error(400, str(error), "invalid")


def selection_replace(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from .permissions import append_audit

    window, text = str(body.get("window") or ""), str(body.get("text") or "")
    try:
        message = selection_fix.replace(window, text)
    except selection_fix.ReplaceError as error:
        return _error(409, str(error).capitalize(), "invalid")
    append_audit(server.runtime_dir, {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": "replace_selection",
                                      "risk": "change", "outcome": "chosen in Fix selected text",
                                      "arguments": json.dumps({"window": window, "characters": len(text)})})
    return 200, {"ok": True, "message": message}


def list_reminders(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    items = reminders.upcoming()
    return 200, {"ok": True, "reminders": [
        {"id": item["id"], "when": item["when"].strftime("%Y-%m-%d %H:%M"), "text": item["text"]} for item in items]}


def cancel_reminder(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, "message": reminders.cancel_reminder({"id": str(body.get("id") or "")})}
    except ToolFailure as error:
        return _error(404, str(error), "invalid")


ROUTES: dict[tuple[str, str], Route] = {
    ("GET", "/memory"): list_remembered_facts,
    ("POST", "/memory"): edit_remembered_fact,
    ("GET", "/tasks"): task_routes.list_tasks,
    ("POST", "/tasks"): task_routes.change_task,
    ("GET", "/icon/activity"): icon_activity,
    ("POST", "/sound/play"): play_sound,
    ("POST", "/sound/preview"): preview_sound,
    ("POST", "/icon/nudge/dismiss"): dismiss_nudge,
    ("GET", "/health"): health,
    ("GET", "/context"): context,
    ("GET", "/context/app"): current_application,
    ("POST", "/context/screenshot"): capture_screenshot,
    ("POST", "/context/screenshot/edit"): edit_help_screenshot,
    ("POST", "/ui"): change_ui,
    ("GET", "/app"): app_status,
    ("POST", "/app"): app_change,
    ("POST", "/app/show"): app_show,
    ("POST", "/app/panel-press"): app_panel_press,
    ("POST", "/project/open"): open_project_match,
    ("POST", "/attachments/preview"): preview_attachments,
    ("GET", "/panel"): panel_status,
    ("POST", "/panel"): panel_change,
    ("GET", "/app/wait"): app_wait,
    ("GET", "/settings"): get_settings,
    ("PUT", "/settings"): put_settings,
    ("POST", "/open"): open_location,
    ("POST", "/open/browser-focus"): focus_browser,
    ("POST", "/screenshot"): screenshot,
    ("GET", "/typing"): typing_status,
    ("POST", "/typing/allow"): allow_typing,
    ("GET", "/check"): check,
    ("GET", "/spend"): spending,
    ("GET", "/export"): export,
    ("POST", "/import"): import_,
    ("GET", "/selection"): selection,
    ("POST", "/selection/rewrite"): selection_rewrite,
    ("POST", "/selection/replace"): selection_replace,
    ("GET", "/reminders"): list_reminders,
    ("POST", "/reminders/cancel"): cancel_reminder,
}
