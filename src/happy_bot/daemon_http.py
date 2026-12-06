"""Loopback HTTP server of the per-user daemon: access control, dispatch, state.

This is the process the systemd user unit runs. It exposes the assistant to
the panel applet and the CLI over ``http://127.0.0.1:<port>`` and is the only
component allowed to act for the user, so every request must pass three
checks before any handler runs (see ``Handler._authorize``):

1. ``Host`` must be the address the server is bound to. A page that reached
   the port through DNS rebinding sends its own hostname and is refused.
2. No ``Origin`` header. Browsers attach one to cross-site requests; the
   applet and the CLI never do. There are no CORS headers and no preflight.
3. ``Authorization: Bearer <token>``. The token is generated at every start
   and written 0600 into the runtime directory (``runtime_paths.token_path``),
   which keeps out other local users, who can reach loopback.

The server refuses to bind to a non-loopback address.

The server object is also where the daemon's long-lived parts hang: its
``DaemonState`` (mirrored to ``daemon.json`` in the runtime directory so
clients can find the base URL), the current settings, the conversations, the
``ApprovalBroker`` holding approval requests that await the user, the
``IconActivity`` the mascot's cues come from (``GET /icon/activity``), the
``voice.Listener`` that records a spoken request, the
``selection_fix.SelectionNote`` holding the text noted by the "Fix selected
text" shortcut, the ``offline_downloads.DownloadJob`` of the offline library's
downloads, the ``offline_pages.PageServer`` that serves its pages to the
article view, System info's ``system_monitor.History`` (fed by the sensor
sampler) and ``Programs``, and the
``McpManager`` that owns the tool-server child processes. ``replace_settings`` is the single
path that changes settings: it validates, saves, then reconfigures the
manager and brings the routines' systemd units, and the offline library's
update timer, in step (``routines.sync``, ``offline_library.sync_timer``),
under one lock. Unreadable settings at start do not stop the daemon;
it runs with defaults and reports ``settings_error`` in ``/health``.

Requests are served on one thread each (``ThreadingHTTPServer``). What each
endpoint does lives in ``daemon_routes`` (search in ``search_routes``, the
bar's quick results in ``quick_routes``, models in ``model_routes``, tool
servers in ``tool_server_routes``, saved conversations in
``conversation_routes``, voice typing and Read aloud in ``speech_routes``,
the offline library's in
``offline_routes``, System info's in ``system_routes``, the
large-downloads folder's in ``storage_routes``, photo search's in
``photo_routes``, making pictures in ``picture_routes``, the office suite in ``office_routes`` and calendar, contacts and
mail in ``pim_routes``, the chat's wallpaper picker in ``wallpaper_routes``, which chat is on screen in ``chat_view``, the local engine's tuning in ``engine_tuning``, the date and time page's in ``calendar_routes``, the quick settings and power buttons in ``quick_settings``, merged into
``ROUTES``; the picture store is pruned to ``history_days`` at start); this module only authenticates,
parses and dispatches. The one exception in shape is ``POST /ask``, which
answers with a server-sent event stream (``text/event-stream``, one
``data: <json>`` block per event, connection closed at the end) produced by
``ask_stream``. ``serve`` also runs the ``system_sensors.SensorSampler``,
which feeds ``activity.observe_sensors`` and ``system_history`` one reading
a second. A second sampler reads the local mascot nudge conditions once a minute. A third thread
(``semantic_search.Index.refresh_loop``) keeps the user's document meaning index current, when
they set one up, a fourth (``searxng_setup.update_loop``) the SearXNG Happy Bot set up for
web search, a fifth (``immich_setup.update_loop``) the Immich it set up for photo search, and a sixth
(``photo_index.PhotoIndex.run``) Happy Bot's own photo index, when photo search reads the user's
folders itself, and a seventh (``picture_updates.update_loop``) the picture generator Happy Bot set up.
``serve`` also publishes the KRunner plugin (``KRunnerBridge``) and starts following the desktop's
notifications (``notification_watcher.start``, for "what did I miss?") and listening for the events
that start routines (``routine_events.RoutineEvents``: Bluetooth, battery power, monitors, login), and,
when the user switched hands-free on, listens for "Hey Happy Bot" (``hands_free.HandsFree``).
At start, after a settings save and after an engine setting change, ``engine_warmup.Warmup`` has the local
chat engine read Happy Bot's instructions and tools ahead of the first chat, on a timer thread. A further
thread (``local_chat.update_loop``) points Happy Bot's own chat engine unit at a newer reviewed engine
release once a day, for its next start. Tests that build an ``AssistantServer`` themselves get none of these. On shutdown the
sampler stops, the state file and token are removed and every tool server
is stopped.

``main`` has one mode that serves nothing: ``--apply-storage`` moves the feature stores the user chose to
relocate (``feature_locations.apply_pending``) and exits. The unit runs it before each start, while no
daemon thread has those files open; it reports a failure and still returns 0, so a move that cannot be
applied never keeps the daemon from starting.
"""

from __future__ import annotations

import argparse
import getpass
import hmac
from . import tool_storage
from .network import is_loopback_host, local_only, own_server_origins, own_servers
import json
import os
import secrets
import signal
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import notification_watcher, read_aloud, routine_events
from . import (desktop_context, mascot_nudges, routines, selection_fix, sounds, system_monitor, user_timers, voice, web_preferences,
               offline_downloads, offline_library, offline_pages, offline_reader, offline_setup)
from .hardware_health import HealthMonitor
from .system_sensors import SensorSampler
from . import settings as settings_store
from .ui_settings import merge_ui
from .icon_activity import IconActivity
from .ask_stream import ClientGone, stream_ask
from .conversation_archive import ConversationArchive
from .conversations import ConversationStore
from .daemon_routes import ROUTES as CORE_ROUTES
from .conversation_routes import ROUTES as CONVERSATION_ROUTES
from .model_routes import ROUTES as MODEL_ROUTES
from .quick_routes import ROUTES as QUICK_ROUTES
from .search_routes import ROUTES as SEARCH_ROUTES
from .speech_routes import ROUTES as SPEECH_ROUTES
from .tool_server_routes import ROUTES as TOOL_SERVER_ROUTES
from .offline_routes import ROUTES as LIBRARY_ROUTES
from .system_routes import ROUTES as SYSTEM_ROUTES
from .storage_routes import ROUTES as STORAGE_ROUTES
from .photo_routes import ROUTES as PHOTO_ROUTES
from .picture_routes import ROUTES as PICTURE_ROUTES
from .office_routes import ROUTES as OFFICE_ROUTES, InstallJob as OfficeInstallJob
from .pim_routes import ROUTES as PIM_ROUTES, RadicaleJob
from .routine_routes import ROUTES as ROUTINE_ROUTES
from .home_routes import ROUTES as HOME_ROUTES, HomeAssistantJob
from .hands_free_routes import ROUTES as HANDS_FREE_ROUTES, HandsFreeJob
from .wallpaper_routes import ROUTES as WALLPAPER_ROUTES
from .chat_view import ROUTES as CHAT_VIEW_ROUTES, ChatView
from .engine_tuning import ROUTES as TUNING_ROUTES, TuneJob
from .calendar_routes import ROUTES as CALENDAR_ROUTES
from .quick_settings import ROUTES as QUICK_SETTINGS_ROUTES
from .mcp_client import McpManager
from .krunner_bridge import KRunnerBridge
from .permissions import ApprovalBroker
from .quick_results import SearchHistory
from .tools.reminders import upgrade_scheduled_sounds
from .runtime_paths import (
    DEFAULT_HOST,
    default_port,
    ensure_runtime_root,
    read_clear_time,
    state_path,
    token_path,
    write_private_file,
)

SCHEMA = "happy_bot_daemon.v1"
ROUTES = {**CORE_ROUTES, **SEARCH_ROUTES, **QUICK_ROUTES, **MODEL_ROUTES, **TOOL_SERVER_ROUTES,
          **CONVERSATION_ROUTES, **SPEECH_ROUTES, **LIBRARY_ROUTES, **SYSTEM_ROUTES, **STORAGE_ROUTES, **PHOTO_ROUTES,
          **PICTURE_ROUTES, **OFFICE_ROUTES, **PIM_ROUTES, **ROUTINE_ROUTES, **HOME_ROUTES,
          **HANDS_FREE_ROUTES, **WALLPAPER_ROUTES, **CHAT_VIEW_ROUTES,
          **TUNING_ROUTES, **CALENDAR_ROUTES, **QUICK_SETTINGS_ROUTES}
MAX_BODY_BYTES = 2_000_000


def user_in_group(group_name: str) -> bool:
    try:
        import grp

        group = grp.getgrnam(group_name)
    except KeyError:
        return False
    return getpass.getuser() in group.gr_mem or os.getgid() == group.gr_gid


def root_broker_status() -> dict[str, Any]:
    """Report whether the external root broker named in the environment exists."""
    broker_path = os.environ.get("HAPPY_BOT_ROOT_BROKER", "").strip()
    admin_group = os.environ.get("HAPPY_BOT_ADMIN_GROUP", "").strip()
    return {
        "available": bool(broker_path) and Path(broker_path).exists(),
        "path": broker_path,
        "admin_group": bool(admin_group) and user_in_group(admin_group),
        "group": admin_group,
    }


@dataclass
class DaemonState:
    """Mutable daemon status shared by request threads and mirrored to disk."""

    host: str
    port: int
    runtime_dir: Path
    status: str = "idle"
    last_error: str = ""
    last_context_kind: str = ""
    last_activity_at: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "status": self.status,
            "user": getpass.getuser(),
            "uid": os.getuid(),
            "pid": os.getpid(),
            "base_url": self.base_url,
            "last_error": self.last_error,
            "last_context_kind": self.last_context_kind,
            "last_activity_at": self.last_activity_at,
            "root_broker": root_broker_status(),
        }

    def update(self, **changes: Any) -> None:
        with self._lock:
            for key, value in changes.items():
                if key.startswith("_") or not hasattr(self, key):
                    raise AttributeError(f"unknown daemon state field: {key}")
                setattr(self, key, value)
            self.last_activity_at = desktop_context.now_iso()
            self.persist()

    def persist(self) -> None:
        write_private_file(state_path(self.runtime_dir), json.dumps(self.as_dict(), indent=2))


class AssistantServer(ThreadingHTTPServer):
    """HTTP server carrying the per-instance token, state and allowed hosts."""

    daemon_threads = True

    def __init__(
        self,
        host: str,
        port: int,
        runtime_dir: Path,
        config_file: Path | None = None,
        history_dir: Path | None = None,
        unit_dir: Path | None = None,
    ) -> None:
        if not is_loopback_host(host):
            raise ValueError(f"refusing to listen on non-loopback address {host!r}")
        super().__init__((host, port), Handler)
        bound_port = self.server_address[1]
        self.runtime_dir = ensure_runtime_root(runtime_dir)
        self.auth_token = secrets.token_urlsafe(32)
        self.allowed_hosts = frozenset({f"{host}:{bound_port}", f"localhost:{bound_port}"})
        self.state = DaemonState(host=host, port=bound_port, runtime_dir=self.runtime_dir)
        self.config_file = config_file or settings_store.config_path()
        # Routine units go to the user's real systemd directory, and systemctl
        # is run, only for the real settings file; a test's own config file
        # gets a directory beside it and never touches the user's manager.
        self.manage_units = config_file is None and unit_dir is None
        self.unit_dir = unit_dir or (user_timers.default_unit_dir() if self.manage_units
                                     else self.config_file.parent / "systemd-user")
        self.mcp = McpManager()
        self.search_history = SearchHistory(self.config_file.with_name("search-cleared-at"), self.runtime_dir / "web-searches.json")
        self.krunner = KRunnerBridge(self)
        self.conversation_clear_marker = self.runtime_dir / "conversations-cleared-at"
        self.history_clear_lock = threading.Lock()
        self.activity = IconActivity(self.search_history.index.history_since, read_clear_time(self.conversation_clear_marker))
        self.approvals = ApprovalBroker()
        self.reader = read_aloud.Reader(self.runtime_dir)
        self.voice = voice.Listener(self.runtime_dir, self.activity.set_recording)
        self.engine_tuning = TuneJob()  # the local engine's CPU threads, measured (engine_tuning.py)
        self.chat_view = ChatView()  # which chat a Happy Bot window shows (chat_view.py), for notify_finished
        self.selection = selection_fix.SelectionNote()  # "Fix selected text": noted when its shortcut is pressed
        from .local_chat import StarterJob
        from .semantic_search import Index
        self.local_chat_setup = StarterJob()
        self.meaning_index = Index()
        self.library_download = offline_downloads.DownloadJob()  # the offline library's background downloads
        from .download_storage import MoveJob
        self.download_storage = MoveJob()  # moving the large downloads to the folder the user chose
        from .immich_setup import SetupJob as ImmichSetup
        self.immich_setup = ImmichSetup()  # setting up Happy Bot's own Immich for photo search
        from .picture_routes import MakeJob
        from .picture_setup import SetupJob as PictureSetup
        self.picture_setup = PictureSetup()  # setting up Happy Bot's own picture generator
        self.picture_make = MakeJob()  # the start screen's "Make a picture"
        self.office_install = OfficeInstallJob()  # the wizard's Office apps step (office_routes.py)
        self.radicale_job = RadicaleJob()  # the Calendar & mail step's own server (pim_routes.py)
        from .hands_free import HandsFree
        self.hands_free = HandsFree(self)  # "Hey Happy Bot" (started by serve, and after a settings save)
        self.hands_free_job = HandsFreeJob()
        self.home_job = HomeAssistantJob()  # the Home Assistant step's own Home Assistant (home_routes.py)
        from .engine_warmup import Warmup
        self.engine_warmup = Warmup(self, report=lambda message: print(message, flush=True))  # local engine prompt cache
        from .photo_index import PhotoIndex
        self.photo_index = PhotoIndex(lambda: self.settings)  # photo search without Immich: the user's folders
        self.hardware_health = HealthMonitor(lambda: self.settings["ui"])
        self.system_history = system_monitor.History()  # System info's graphs, fed by the sensor sampler
        self.programs = system_monitor.Programs()  # System info's busiest programs
        # The offline library's own pages for the article view, from a separate loopback server (offline_pages).
        self.library_pages = offline_pages.PageServer(
            lambda book, entry: offline_reader.entry(self.mcp, self.settings, book, entry),
            lambda book, entry: offline_reader.locate(self.settings, book, entry))
        self._settings_lock = threading.RLock()
        self.settings_error = ""
        try:
            self.settings = settings_store.load_settings(self.config_file)
        except settings_store.SettingsError as exc:
            self.settings = settings_store.default_settings()
            self.settings_error = str(exc)
        self.activity.configure_nudges(mascot_nudges.enabled_nudges(self.settings["ui"]))
        self.mcp.configure(settings_store.server_specs(self.settings), offline=self.settings["agent"]["local_only"])
        self.conversations = ConversationStore(ConversationArchive(history_dir, self.settings["history_days"]))
        self.conversations.set_retention(self.settings["history_days"])
        from . import picture_sessions, pictures
        picture_sessions.prune(self.settings["history_days"])  # picture sessions expire like chats
        pictures.prune(self.settings["history_days"] or 1)  # pictures nothing shows any more
        if not self.settings_error:
            self.sync_routines()
        try:
            upgrade_scheduled_sounds(self.unit_dir, self.manage_units)
        except OSError as error:
            self.state.last_error = f"Existing reminder sounds could not be updated: {error}"
        upgraded = offline_setup.upgraded_settings(self.settings)  # an older offline library reader
        if upgraded is not None and not self.settings_error:
            try:
                self.replace_settings(upgraded)
            except settings_store.SettingsError:
                pass
        write_private_file(token_path(self.runtime_dir), self.auth_token)
        self.state.persist()

    def replace_settings(self, new_settings: Any) -> dict[str, Any]:
        """Validate and store new settings, then restart affected tool servers."""
        with self._settings_lock:
            previous_models = self.settings["models"]
            stored = settings_store.save_settings(new_settings, self.config_file, previous_routines=self.settings["routines"])
            if stored["agent"]["local_only"] and not self.settings["agent"]["local_only"]:
                self.library_download.cancel.set()
            self.activity.configure_nudges(mascot_nudges.enabled_nudges(stored["ui"]))
            self.settings = stored
            self.settings_error = ""
            self.mcp.configure(settings_store.server_specs(stored), offline=stored["agent"]["local_only"])
            self.conversations.set_retention(stored["history_days"])
            self.sync_routines()
            self.engine_warmup.request()  # the instructions or tools may have changed: read them again ahead
            if self.manage_units:  # the real settings only: a test's daemon never opens the microphone
                self.hands_free.apply()
            if self.manage_units and previous_models != stored["models"]:
                from . import local_chat
                try:
                    local_chat.stop_if_unused(self.unit_dir, previous_models, stored["models"])
                except local_chat.SetupError as error:
                    self.state.last_error = str(error)
            return stored

    def mutate_settings(self, mutate) -> dict[str, Any]:
        """Apply a read-modify-write edit against the latest settings."""
        import copy

        with self._settings_lock:
            changed = copy.deepcopy(self.settings)
            mutate(changed)
            return self.replace_settings(changed)

    def update_redacted_settings(self, incoming: Any) -> dict[str, Any]:
        with self._settings_lock:
            merged = settings_store.merge_redacted(incoming, self.settings)
            if isinstance(merged, dict) and isinstance(merged.setdefault("agent", {}), dict):
                merged["agent"]["remembered_facts"] = self.settings["agent"]["remembered_facts"]
            return self.replace_settings(merged)

    def update_ui(self, changes: dict[str, Any]) -> dict[str, Any]:
        """Apply a partial edit to the latest saved UI settings from either surface."""
        with self._settings_lock:
            return self.replace_settings({**self.settings, "ui": merge_ui(self.settings["ui"], changes)})

    def change_web_site(self, url: Any, action: Any) -> dict[str, Any]:
        with self._settings_lock:
            return self.update_ui(web_preferences.changed_sites(self.settings["ui"], url, action))

    def sync_routines(self) -> None:
        """Bring routine timers in step with the settings; problems become the daemon's last error."""
        try:
            problems = routines.sync(self.settings.get("routines", {}), self.unit_dir, self.manage_units)
        except OSError as error:
            problems = [f"routine units could not be written: {error}"]
        self.library_timer_error = ""
        try:
            offline_library.sync_timer(self.settings["library"], self.unit_dir, self.manage_units)
        except OSError as error:
            self.library_timer_error = f"Could not apply the monthly offline library schedule: {error}"
            problems.append(self.library_timer_error)
        if problems:
            self.state.last_error = "; ".join(problems)

    def shutdown_tools(self) -> None:
        self.library_download.cancel.set()
        self.download_storage.cancel.set()
        self.local_chat_setup.stop.set()
        self.meaning_index.closing.set()
        self.meaning_index.stop.set()
        self.reader.stop()
        self.hands_free.close()
        self.mcp.close_all()
        self.library_pages.close()

    def remove_runtime_files(self) -> None:
        for path in (state_path(self.runtime_dir), token_path(self.runtime_dir)):
            try:
                path.unlink()
            except OSError:
                pass


class Handler(BaseHTTPRequestHandler):
    server_version = "HappyBot/0.2"
    server: AssistantServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        return

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _authorize(self) -> bool:
        """Apply the Host, Origin and bearer-token checks; reply and return False on failure."""
        if self.headers.get("Host", "") not in self.server.allowed_hosts:
            self._json(403, {"ok": False, "error": "forbidden host"})
            return False
        if self.headers.get("Origin") is not None:
            self._json(403, {"ok": False, "error": "browser requests are not allowed"})
            return False
        scheme, _, presented = self.headers.get("Authorization", "").partition(" ")
        expected = self.server.auth_token
        if scheme != "Bearer" or not hmac.compare_digest(presented.strip().encode(), expected.encode()):
            self._json(401, {"ok": False, "error": "missing or invalid token"})
            return False
        return True

    def do_OPTIONS(self) -> None:  # noqa: N802 - stdlib handler name
        self._json(403, {"ok": False, "error": "browser requests are not allowed"})

    def _dispatch(self, method: str) -> None:
        server = self.server
        paths = tool_storage.server_paths.set((server.config_file, server.runtime_dir, server.conversations.archive.directory))
        secrets_token = tool_storage.secret_values.set(tool_storage.credentials(server.settings, server.auth_token))
        facts = tool_storage.local_facts.set(tuple(f["text"] for f in server.settings["agent"]["remembered_facts"]
                                                 if f["local_only"]))
        offline = local_only.set(lambda: server.settings["agent"]["local_only"])
        trusted = own_servers.set(lambda: own_server_origins(server.settings))
        try:
            self._dispatch_request(method)
        finally:
            own_servers.reset(trusted)
            tool_storage.local_facts.reset(facts)
            tool_storage.secret_values.reset(secrets_token)
            local_only.reset(offline)
            tool_storage.server_paths.reset(paths)

    def _dispatch_request(self, method: str) -> None:
        if not self._authorize():
            return
        parsed = urlparse(self.path)
        route = ROUTES.get((method, parsed.path))
        streaming = (method, parsed.path) == ("POST", "/ask")
        if route is None and not streaming:
            self._json(404, {"ok": False, "error": "unknown endpoint"})
            return
        body: dict[str, Any] = {}
        if method != "GET":
            try:
                body = self._read_json()
            except ValueError as exc:
                self._json(400, {"ok": False, "error": str(exc)})
                return
        if streaming:
            self._stream_events(body)
            return
        try:
            status, payload = route(self.server, parse_qs(parsed.query), body)
        except Exception as error:  # noqa: BLE001 - a handler bug must still produce a reply
            status, payload = 500, {
                "ok": False, "code": "internal", "error": f"The assistant hit an internal error: {type(error).__name__}: {error}"}
        # These routes are explicit desktop actions. Live searches and health polls
        # can fail repeatedly while typing or offline and never warrant a sound.
        if status >= 400 and method == "POST" and parsed.path in (
            "/open", "/quick/activate", "/quick/app", "/selection/rewrite", "/selection/replace",
            "/system/stop", "/context/screenshot/edit",
        ):
            sounds.play(self.server.settings["ui"], "error")
        self._json(status, payload)

    def _stream_events(self, body: dict[str, Any]) -> None:
        """Answer ``POST /ask`` with an event stream that ends when the turn does."""
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def send(event: dict[str, Any]) -> None:
            try:
                self.wfile.write(b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n\n")
                self.wfile.flush()
            except OSError as error:
                raise ClientGone(str(error)) from error

        stream_ask(self.server, body, send)

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler name
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler name
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802 - stdlib handler name
        self._dispatch("PUT")

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise ValueError("request body is too large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid JSON body") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data


def serve(host: str, port: int, runtime_dir: Path | None = None) -> int:
    server = AssistantServer(host, port, ensure_runtime_root(runtime_dir))
    print(f"Happy Bot daemon listening on {host}:{server.state.port}", flush=True)
    if not server.krunner.start():
        print("KRunner integration unavailable (no PyGObject or session bus)", flush=True)
    if not notification_watcher.start(server.runtime_dir):
        print("Notification history unavailable (no PyGObject or session bus)", flush=True)
    routine_events.RoutineEvents(lambda: server.settings.get("routines", {}), server.runtime_dir).start()
    server.hands_free.apply()  # listens for "Hey Happy Bot" when the user switched hands-free on
    # The mascot's live cues (heat, CPU load, memory pressure, transfers): one reading a second, kept
    # for a few minutes too, for System info's graphs.
    def observe(**readings: Any) -> None:
        server.activity.observe_sensors(**readings)
        server.system_history.add(readings)

    def observe_nudges(**readings: bool | None) -> None:
        if server.activity.observe_nudges(**readings) and server.settings["ui"].get("mascot_nudges", True):
            sounds.play(server.settings["ui"], "nudge")

    sensors = SensorSampler(observe)
    nudges = SensorSampler(observe_nudges, mascot_nudges.NudgeReadings(
        lambda: mascot_nudges.enabled_nudges(server.settings["ui"])), interval=mascot_nudges.SAMPLE_SECONDS)
    health = SensorSampler(server.hardware_health.observe, server.hardware_health, interval=10)
    health.start()
    sensors.start()
    nudges.start()
    # Keeps the user's document meaning index current (semantic_search): new and edited documents.
    threading.Thread(target=server.meaning_index.refresh_loop, args=(server,), name="meaning-refresh",
                     daemon=True).start()
    # Keeps the SearXNG Happy Bot set up for web search current (searxng_setup): checked daily, updated weekly.
    from . import searxng_setup
    searxng_closing = threading.Event()
    threading.Thread(target=searxng_setup.update_loop, args=(server.unit_dir, searxng_closing),
                     kwargs={"report": lambda message: print(message, flush=True)}, name="searxng-update",
                     daemon=True).start()

    # Keeps the Immich Happy Bot set up for photo search current (immich_setup): checked daily, updated weekly.
    from . import immich_setup
    threading.Thread(target=immich_setup.update_loop, args=(server.unit_dir, searxng_closing),
                     kwargs={"report": lambda message: print(message, flush=True)}, name="immich-update",
                     daemon=True).start()
    from . import local_chat
    threading.Thread(target=local_chat.update_loop, args=(server, searxng_closing),
                     name="local-chat-update", daemon=True).start()
    # The local chat engine reads Happy Bot's instructions and tools ahead of the first chat (engine_warmup).
    server.engine_warmup.request(15)
    # Happy Bot's own picture generator (picture_updates): moved to the reviewed list's newer build weekly.
    from . import picture_updates
    threading.Thread(target=picture_updates.update_loop, args=(server, searxng_closing),
                     kwargs={"report": lambda message: print(message, flush=True)}, name="picture-update",
                     daemon=True).start()
    # Happy Bot's own photo index (photo_index): read at start, when the settings change and every 6 hours.
    threading.Thread(target=server.photo_index.run, args=(searxng_closing,), name="photo-index",
                     daemon=True).start()

    def stop_on_signal(signum: int, frame: Any) -> None:
        # systemd stops the unit with SIGTERM; unwind like Ctrl+C so the
        # cleanup below removes the token and stops the tool servers.
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop_on_signal)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        searxng_closing.set()
        health.stop()
        sensors.stop()
        nudges.stop()
        try:
            server.server_close()
        finally:
            server.shutdown_tools()
            server.remove_runtime_files()
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Happy Bot desktop daemon.")
    parser.add_argument("--host", default=os.environ.get("HAPPY_BOT_DAEMON_HOST", DEFAULT_HOST))
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("HAPPY_BOT_DAEMON_PORT", default_port())),
    )
    parser.add_argument("--apply-storage", action="store_true", help="Apply confirmed feature storage moves before startup.")
    parser.add_argument("--foreground", action="store_true", help="Run the HTTP bridge in the foreground.")
    parser.add_argument(
        "--print-context",
        choices=desktop_context.CONTEXT_KINDS,
        help="Print captured context and exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.apply_storage:
        # Runs before every daemon start (the unit's ExecStartPre). Whatever happens here, the daemon must
        # still start: a saved move that cannot be applied is reported on the storage screen instead.
        try:
            from .feature_locations import apply_pending
            apply_pending()
        except Exception as error:  # noqa: BLE001
            print(f"Could not apply the saved storage plan: {error}", file=sys.stderr)
        return 0
    if args.print_context:
        print(json.dumps(desktop_context.combined_context(args.print_context), indent=2, ensure_ascii=False))
        return 0
    if not args.foreground:
        raise SystemExit("use --foreground under systemd or during manual testing")
    return serve(args.host, args.port)


if __name__ == "__main__":
    raise SystemExit(main())
