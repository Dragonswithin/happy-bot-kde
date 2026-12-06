"""Opt-in meaning index of the user's documents: set up, kept current, and searched by passage.

The user chooses folders (the whole home folder is fine: what is not theirs to search is skipped on
its own, see ``sources``) and one of two small CPU embedding models (``semantic_model``); nothing is
indexed until they do. ``Index`` owns the background indexing: it installs the feature's runtime
and model on first use (``feature_runtime``; refused under Local only), walks the folders
(``sources``: visible, regular, single-link files of ``document_text.SUPPORTED`` types, no symbolic
links, plus the automatic exclusions), turns each changed document into passages (``document_text``)
and hands them to the private worker (``semantic_worker``), which embeds and stores them in a
database under the feature folder. Unchanged documents (same size and modification time) are not
read again. The chosen folders and model are saved when indexing starts, so the choice holds while
the first build runs or if it fails. ``Index.refresh_loop`` re-runs that pass
``REFRESH_DELAY_SECONDS`` after the daemon starts and every ``REFRESH_SECONDS`` after, so new and
edited documents are found and a run cut short by a restart carries on; a pause the user chose holds
until they resume or the daemon restarts. A run reports its progress (documents done of a counted
total, the one being read, the time left) and recovers from a worker that dies on a document by
skipping that document; a failed run is retried soon, and ``restart`` starts over (see ``Index``).

Searching (``passages``, ``matches``): the worker returns the nearest passages; each is kept only if
its file is still inside a chosen folder, a regular single-link file, and unchanged since it was
indexed. ``passages`` serves the chat's ``search_documents`` tool (``tools/document_search.py``)
with the passage text; ``matches`` serves Find a file's documents found by their contents
(``GET /search/documents``), one hit per file, its snippet cleaned by ``instant_search.readable_snippet``.
Without a local index, ``matches`` uses a connected LocalContext's hybrid search instead.

Threading: one indexing thread at a time (``Index.lock`` guards its state); searches run the worker
as a short subprocess on the caller's thread.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import stat
import tempfile
import threading
import time
from contextvars import copy_context
from pathlib import Path

from . import document_text, feature_runtime, semantic_model, system_monitor, tool_storage
from .instant_search import extract_hits, readable_snippet
from .network import is_local_address
from .tool_roles import call_role
from .runtime_paths import ensure_runtime_root

# What the user chose (Search my documents, in the setup wizard's File search step):
# - ocr: also read the text in pictures and scans (Tesseract). Off: pictures are left out and PDFs and
#   Word files give only their text layer.
# - max_file_mb: files larger than this many MB are left out; 0 (the default) means no limit.
# - max_chars: text read per document, MIN_CHARS to document_text.TEXT_CHARS_LIMIT (5,000,000, about 2,500
#   pages, by default).
# Changing ocr or max_chars re-reads the documents on the next pass (``read_mode``); max_file_mb adds or
# removes the files that cross it.
DEFAULTS = {"folders": [], "model": "", "ocr": True, "max_file_mb": 0, "max_chars": 5_000_000}
MAX_FILE_MB_LIMIT = 100_000
MIN_CHARS = 10_000
MAX_FOLDERS = 32
INSTALL_SPACE = 500 * 1024**2
# Folders whose contents are never the user's documents: dependencies, build output, system leftovers.
SKIPPED_FOLDERS = {"node_modules", "node_packages", "venv", "site-packages", "__pycache__", "build", "dist", "target",
                   "CMakeFiles", "lost+found", "core-dumps"}
REFRESH_DELAY_SECONDS = 120
REFRESH_SECONDS = 6 * 3600
RETRY_SECONDS = 10 * 60  # after a failed run, the next try (refresh_loop)
ATTEMPTS = 3  # worker restarts in one run, and quick retries after failed runs
ETA_AFTER_SECONDS = 20  # the time left is estimated once the pace has settled a little


def validated(raw):
    if not isinstance(raw, dict) or set(raw) - set(DEFAULTS):
        raise ValueError("Invalid file meaning search settings.")
    model = raw.get("model", "")
    folders = raw.get("folders", [])
    ocr = raw.get("ocr", True)
    if not isinstance(ocr, bool):
        raise ValueError("Choose whether to read text in pictures and scans.")
    max_file_mb = raw.get("max_file_mb", DEFAULTS["max_file_mb"])
    if type(max_file_mb) is not int or not 0 <= max_file_mb <= MAX_FILE_MB_LIMIT:
        raise ValueError(f"Choose a largest file size from 0 (no limit) to {MAX_FILE_MB_LIMIT} MB.")
    max_chars = raw.get("max_chars", DEFAULTS["max_chars"])
    if type(max_chars) is not int or not MIN_CHARS <= max_chars <= document_text.TEXT_CHARS_LIMIT:
        raise ValueError("Choose how much text to read from each document.")
    if (
        not isinstance(model, str)
        or model
        and model not in semantic_model.MODELS
        or not isinstance(folders, list)
        or len(folders) > MAX_FOLDERS
        or any(not isinstance(p, str) or not os.path.isabs(p) or "\0" in p for p in folders)
        or bool(model) != bool(folders)
    ):
        raise ValueError("Choose document folders and a supported file search model.")
    return {"folders": list(dict.fromkeys(folders)), "model": model, "ocr": ocr, "max_file_mb": max_file_mb,
            "max_chars": max_chars}


def read_mode(cfg):
    """How documents are read under ``cfg``, stored with each one: a change means read it again."""
    return f"ocr={int(cfg['ocr'])};chars={cfg['max_chars']}"


def directory():
    return feature_runtime.folder().parent / "file-index"


def _folder(value):
    path = Path(value)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("Choose a document folder directly.")
    if path.resolve() == Path("/"):
        raise ValueError("Choose your home folder or a folder of documents, not the whole computer.")
    # A folder that holds Happy Bot's private stores (the home folder does) is fine: indexing skips
    # them (``sources``). Only a folder inside one is refused.
    try:
        path = tool_storage.checked_path(path).resolve(strict=True)
    except tool_storage.PrivateStorageError as error:
        raise ValueError("That folder is part of Happy Bot's own private files. Choose your home folder or a "
                         "folder of documents.") from error
    if (
        not path.is_dir()
        or not os.access(path, os.R_OK | os.X_OK)
        or path.is_relative_to("/dev")
        or path.is_relative_to("/sys")
        or path.is_relative_to("/run/user")
        or any(part.startswith(".") for part in path.parts)
    ):
        raise ValueError("Choose a readable folder, such as your home folder or Documents.")
    return str(path)


def store(cfg):
    scope = json.dumps([cfg["model"], sorted(cfg["folders"])]).encode()
    return directory() / (hashlib.sha256(scope).hexdigest() + ".sqlite")


def owned_indexes():
    return [p for p in directory().glob("*.sqlite") if re.fullmatch(r"[a-f0-9]{64}\.sqlite", p.name)]


def _stopped(errors, fallback):
    """What to tell the user when the worker stopped answering: the last line of its error output (such
    as ``sqlite3.OperationalError: no such column``), or ``fallback`` when it wrote none."""
    errors.flush()
    errors.seek(0)
    lines = [line.strip() for line in errors.read()[-4000:].splitlines() if line.strip()]
    return f"{fallback} The engine said: {lines[-1]}" if lines else fallback


def worker_args(mode, cfg):
    return [
        str(feature_runtime.managed_python(semantic_model.PACKAGE)),
        "-I",
        str(Path(__file__).with_name("semantic_worker.py")),
        mode,
        str(semantic_model.model_dir(cfg["model"])),
        str(store(cfg)),
    ]


def worker_env():
    return {
        **os.environ,
        "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "LLM_LOAD_PLUGINS": "",
        "TOKENIZERS_PARALLELISM": "false",
        "OPENBLAS_NUM_THREADS": "1",
    }


def local_context(settings):
    for name, entry in settings.get("tool_servers", {}).items():
        if (
            not entry.get("read_only")
            or not entry.get("enabled")
            or entry.get("url")
            and not is_local_address(entry["url"])
        ):
            continue
        tools = entry.get("tools")
        if tools is None:
            if "localcontext" in (
                entry.get("command", "") + " " + " ".join(entry.get("args", []))
            ).lower().replace("-", ""):
                return name
        elif "machine_context_hybrid_search" in tools:
            return name
    return ""


def kde_exclusions(config=None):
    """What the user's KDE File Search leaves out (``baloofilerc``): excluded folders, and its filters that
    are plain names (no wildcard) such as ``node_modules``, which name folders it never indexes."""
    config = Path(config or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "baloofilerc")
    folders, names = set(), set()
    try:
        lines = config.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return folders, names
    for line in lines:
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("exclude folders"):
            for item in filter(None, (part.strip() for part in value.split(","))):
                expanded = item.replace("$HOME", str(Path.home()))
                if expanded.startswith("~"):
                    expanded = str(Path.home()) + expanded[1:]
                if os.path.isabs(expanded):
                    folders.add(Path(expanded).resolve())
        elif key == "exclude filters":
            names.update(part.strip() for part in value.split(",") if part.strip() and not set("*?[") & set(part))
    return folders, names


def sources(root, ocr=True, max_bytes=0):
    """The documents to index under ``root``, skipping on its own everything that is not the user's:
    hidden files and folders (settings, caches, the Trash), Happy Bot's private stores, dependency and build
    folders (``SKIPPED_FOLDERS``), what KDE File Search excludes (``kde_exclusions``), symbolic links, files
    with more than one name and anything that is not a supported document (pictures only with ``ocr``).
    Large files are kept unless the user set a largest size (``max_bytes``, 0 for none)."""
    wanted = document_text.SUPPORTED if ocr else document_text.SUPPORTED - document_text.IMAGE_TYPES
    excluded_folders, excluded_names = kde_exclusions()
    excluded_folders |= tool_storage.private_paths()
    skipped_names = SKIPPED_FOLDERS | excluded_names
    for folder, dirs, files, fd in os.fwalk(root, follow_symlinks=False):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in skipped_names
                   and Path(folder, d) not in excluded_folders]
        for name in files:
            if name.startswith(".") or Path(name).suffix.lower() not in wanted:
                continue
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and (not max_bytes or info.st_size <= max_bytes):
                    yield Path(folder) / name, fd, name, info
            except OSError:
                continue


def document(path, fd, name, expected, ocr=True, max_chars=document_text.MAX_TEXT_CHARS):
    """The passages of one document found by ``sources``, or [] when it cannot be read safely."""
    tool_storage.checked_path(path)
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as source:
        info = os.fstat(source.fileno())
        if not os.path.samestat(info, expected) or info.st_nlink != 1 or not stat.S_ISREG(info.st_mode):
            return []
        # Read from the checked open file: no size cap, document_text reads each format in bounded parts.
        text = document_text.extract(source, path.suffix, path.name, ocr=ocr, max_chars=max_chars)
    return document_text.passages(path.stem, text)


class WorkerStopped(ValueError):
    """The worker stopped answering; ``path`` is the document it was given then (``None`` before any)."""

    def __init__(self, message, path=None):
        super().__init__(message)
        self.path = path


def _fresh_state(phase, message):
    return {"phase": phase, "indexed": 0, "skipped": 0, "message": message, "total": None, "current": "",
            "started": time.time(), "problems": [], "attempt": 1}


class Index:
    """The background indexing job: one run at a time, its progress, and recovering when it fails.

    Progress (``state``, read by ``status``): ``indexed`` documents processed (read, kept unchanged or found
    unreadable) of ``total`` (counted by a stat-only walk running beside the indexing, ``None`` until it
    finishes), the ``current`` document, and ``eta_seconds`` worked out from the pace so far.

    Recovery: when the worker dies on a document (``WorkerStopped``), the run starts the worker again,
    records that document as unreadable (kept in ``problems``, so it is skipped until it changes) and goes
    on, at most ``ATTEMPTS`` times per run; what was already indexed is kept. A run that still fails is
    tried again by ``refresh_loop`` after ``RETRY_SECONDS``, at most ``ATTEMPTS`` times in a row, then at
    the usual ``REFRESH_SECONDS``. ``restart`` starts over: it deletes the index file (the user's choices
    stay) and builds it again.
    """

    def __init__(self):
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.worker = None
        self.state = _fresh_state("idle", "")
        self.paused = False  # the user paused; the refresh leaves it until they resume
        self.failures = 0  # failed runs in a row, for refresh_loop's quicker retries
        self.closing = threading.Event()  # the daemon is stopping: end refresh_loop

    def pause(self):
        self.paused = True
        self.stop.set()

    def refresh_loop(self, server):
        """Re-index the chosen folders now and then (new and edited documents) until ``closing`` is set;
        after a failed run, sooner (``RETRY_SECONDS``), a few times."""
        delay = REFRESH_DELAY_SECONDS
        while not self.closing.wait(delay):
            cfg = server.settings.get("semantic_search", DEFAULTS)
            with self.lock:
                busy = self.worker is not None and self.worker.is_alive()
            if cfg["folders"] and not busy and not self.paused:
                try:
                    self.start(server, cfg, refresh=True)
                except (ValueError, OSError):
                    pass  # a folder that went away shows when the user next opens the setup
            if self.worker:
                self.worker.join()
            delay = RETRY_SECONDS if 0 < self.failures < ATTEMPTS else REFRESH_SECONDS

    def status(self, server):
        with self.lock:
            state = dict(self.state)
        if state["phase"] == "indexing" and state["total"]:
            elapsed = time.time() - state["started"]
            pace = state["indexed"] / elapsed if elapsed > 0 else 0
            if elapsed >= ETA_AFTER_SECONDS and pace > 0:
                state["eta_seconds"] = int(max(0, state["total"] - state["indexed"]) / pace)
        if state["phase"] == "failed" and 0 < self.failures < ATTEMPTS and not self.paused:
            state["retry_in_minutes"] = RETRY_SECONDS // 60
        cfg = server.settings.get("semantic_search", DEFAULTS)
        mem = system_monitor.memory_info().get("MemAvailable", 0)
        location = next(p for p in (directory(), *directory().parents) if p.is_dir())
        free = shutil.disk_usage(location).free
        from . import starter_catalog
        catalog = starter_catalog.catalog(server.runtime_dir)
        preferred = (
            "potion-base-8M"
            if starter_catalog.fits(catalog["feature_thresholds"]["potion_8m"], mem, os.cpu_count() or 1, free)
            else "potion-base-2M"
        )
        choices = [
            {
                "id": model,
                "size": round((values[1] + semantic_model.TOKENIZER[1]) / 1e6, 1),
                "installed": (semantic_model.model_dir(model) / "model.safetensors").is_file(),
            }
            for model, values in semantic_model.MODELS.items()
        ]
        return {
            **cfg,
            **state,
            "choices": choices,
            "recommended": preferred,
            "free_gib": round(free / 1024**3, 1),
            "local_context": local_context(server.settings),
            "local_only": server.settings["agent"]["local_only"],
            "runtime_ready": (
                feature_runtime.managed_python(semantic_model.PACKAGE).parent.parent / ".ready"
            ).exists(),
        }

    def start(self, server, raw, refresh=False):
        cfg = validated(raw)
        if not cfg["folders"]:
            raise ValueError("Choose at least one document folder.")
        cfg["folders"] = list(dict.fromkeys(_folder(p) for p in cfg["folders"]))
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise ValueError("Indexing is running. Pause it before changing folders.")
            # The user's choice holds from now on, even while the first build is still downloading or
            # fails (refresh_loop retries it); only Clear forgets it.
            if server.settings.get("semantic_search") != cfg:
                server.mutate_settings(lambda settings: settings.update(semantic_search=cfg))
            self.stop.clear()
            self.paused = False
            self.state = _fresh_state("preparing", "Checking for new and changed documents" if refresh
                                      else "Preparing the file search model")
            self.worker = threading.Thread(
                target=copy_context().run, args=(self._run, server, cfg), daemon=True, name="meaning-index")
            self.worker.start()

    def restart(self, server):
        """Start over: delete the index (the chosen folders and options stay) and build it again."""
        cfg = server.settings.get("semantic_search", DEFAULTS)
        if not cfg["folders"]:
            raise ValueError("Choose at least one document folder.")
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise ValueError("Pause indexing and wait for it to stop first.")
            for path in owned_indexes():
                path.unlink()
            self.failures = 0
        self.start(server, cfg)

    def _count(self, cfg):
        """Count the documents to go through (a stat-only walk), for the progress total."""
        total = 0
        for folder in cfg["folders"]:
            try:
                for _ in sources(folder, cfg["ocr"], cfg["max_file_mb"] * 1024 * 1024):
                    total += 1
                    if self.stop.is_set():
                        return
            except OSError:
                continue
        with self.lock:
            self.state["total"] = max(total, self.state["indexed"])

    def _run(self, server, cfg):
        model = cfg["model"]
        try:

            def download_progress(done):
                if self.stop.is_set() or server.settings["agent"]["local_only"]:
                    raise ValueError("Model download stopped.")

            if not (feature_runtime.managed_python(semantic_model.PACKAGE).parent.parent / ".ready").exists():
                if server.settings["agent"]["local_only"]:
                    raise ValueError("Allow downloads in Privacy to install the optional file search engine.")
                parent = next(p for p in directory().parents if p.is_dir())
                if shutil.disk_usage(parent).free < INSTALL_SPACE:
                    raise ValueError("Free at least 500 MiB of space for the file search engine, then retry.")
                feature_runtime.install_python_package(semantic_model.PACKAGE)
            semantic_model.prepare(model, lambda: server.settings["agent"]["local_only"], download_progress)
            if self.stop.is_set():
                return
            from .feature_locations import managed_directory
            ensure_runtime_root(managed_directory("search", directory()))
            threading.Thread(target=copy_context().run, args=(self._count, cfg), daemon=True,
                             name="meaning-index-count").start()
            problems = set()
            for attempt in range(1, ATTEMPTS + 1):
                with self.lock:
                    self.state.update(attempt=attempt, indexed=0, skipped=0, started=time.time())
                try:
                    self._pass(cfg, problems)
                    break
                except WorkerStopped as stopped:
                    # The document it stopped on is skipped from now on; without one, the next try is the same.
                    if stopped.path is None or stopped.path in problems or attempt == ATTEMPTS:
                        raise
                    problems.add(stopped.path)
                    with self.lock:
                        self.state.update(problems=sorted(problems), message=(
                            f"The indexer stopped at {Path(stopped.path).name}; skipping it and carrying on "
                            f"(try {attempt + 1} of {ATTEMPTS})."))
            if self.stop.is_set():
                return
            self.failures = 0
            with self.lock:
                self.state.update(phase="ready", current="", message="Document index is ready." + (
                    f" {len(problems)} document(s) stopped the indexer and were left out." if problems else ""))
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            self.failures += 1
            with self.lock:
                self.state.update(phase="failed", current="", message=str(error))
        finally:
            if self.stop.is_set():
                with self.lock:
                    self.state.update(
                        phase="paused", current="", message="Indexing paused. Resume to finish these folders."
                    )

    def _pass(self, cfg, problems):
        """One pass of the worker over the chosen folders; raises ``WorkerStopped`` when it stops answering."""
        # The worker's own error output, so a worker that stops says why (`_stopped`).
        with tempfile.TemporaryFile("w+", dir=directory()) as errors, subprocess.Popen(
            worker_args("index", cfg),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
            env=worker_env(),
        ) as child:
            try:
                if child.stdout.readline().strip() != "ready":
                    raise WorkerStopped(_stopped(errors, "The local embedding engine could not open its index."))
                try:
                    known = json.loads(child.stdout.readline())["known"]
                except (ValueError, KeyError, TypeError) as error:
                    child.wait(timeout=5)
                    raise WorkerStopped(_stopped(errors, "The file search engine stopped while opening its index.")) \
                        from error
                mode = read_mode(cfg)
                for obsolete in owned_indexes():
                    if obsolete != store(cfg):
                        obsolete.unlink()
                with self.lock:
                    self.state.update(phase="indexing", message="Indexing documents")
                for folder in cfg["folders"]:
                    _folder(folder)
                    for path, fd, name, info in sources(folder, cfg["ocr"], cfg["max_file_mb"] * 1024 * 1024):
                        if self.stop.is_set():
                            return
                        # Unchanged, and read the way the user now wants (same OCR choice and text limit).
                        if (known.get(str(path)) or [])[:3] == [info.st_size, info.st_mtime_ns, mode]:
                            request = {"keep": str(path)}
                        else:
                            with self.lock:
                                self.state["current"] = str(path)
                            pieces = []
                            if str(path) not in problems:  # one that stopped the indexer is not read again
                                try:
                                    pieces = document(path, fd, name, info, cfg["ocr"], cfg["max_chars"])
                                except Exception:  # noqa: BLE001  a document that cannot be read is skipped
                                    pieces = []
                            if not pieces:  # nothing readable: remembered, so it is not read again
                                with self.lock:
                                    self.state["skipped"] += 1
                            request = {"path": str(path), "stamp": info.st_mtime_ns, "size": info.st_size,
                                       "mode": mode, "passages": pieces}
                        try:
                            child.stdin.write(json.dumps(request) + "\n")
                            child.stdin.flush()
                            answer = child.stdout.readline().strip()
                        except OSError:
                            answer = ""
                        if answer != "ok":
                            child.wait(timeout=5)
                            raise WorkerStopped(_stopped(
                                errors, "Indexing stopped before the document was saved."), request.get("path"))
                        with self.lock:
                            self.state["indexed"] += 1
                child.stdin.write('{"finish":true}\n')
                child.stdin.close()
                if child.wait(timeout=15):
                    raise ValueError(_stopped(
                        errors, "The embedding engine could not finish saving the index. Retry to resume."))
            finally:
                if child.poll() is None:
                    child.terminate()

    def clear(self, server):
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise ValueError("Pause indexing and wait for it to stop first.")
            server.mutate_settings(lambda settings: settings.update(semantic_search=dict(DEFAULTS)))
            for path in owned_indexes():
                path.unlink()
            self.failures = 0
            self.state = _fresh_state("idle", "")


def passages(settings, query, limit):
    """Passages of the local index nearest ``query``: ``[{"path", "title", "text", "score"}]``, best first.

    Only passages whose file is still in a chosen folder, readable, a regular single-link file and
    unchanged since indexing are returned. Raises ``ValueError`` when there is no usable index.
    """
    cfg = settings.get("semantic_search", DEFAULTS)
    if not cfg["folders"]:
        raise ValueError("Choose folders to set up meaning search first.")
    if not store(cfg).is_file():
        raise ValueError("The document index is not built yet. It is being built now, or indexing was paused "
                         "(resume it in Search my documents).")
    proc = subprocess.run(
        worker_args("search", cfg),
        env=worker_env(),
        text=True,
        capture_output=True,
        input=json.dumps({"query": query, "limit": limit}),
        timeout=20,
    )
    if proc.returncode:
        raise ValueError("The meaning index could not be opened. Resume indexing or choose folders again.")
    found = []
    for item in json.loads(proc.stdout):
        path = Path(item["path"])
        if path.resolve() != path or not any(path.is_relative_to(folder) for folder in cfg["folders"]):
            continue
        try:
            info = path.stat()
            tool_storage.checked_path(path)
            if (
                info.st_nlink != 1
                or not os.access(path, os.R_OK)
                or not stat.S_ISREG(info.st_mode)
                or info.st_size != item["size"]
                or info.st_mtime_ns != item["stamp"]
            ):
                continue
        except (ValueError, OSError):
            continue
        text = item["text"].partition("\n")[2] or item["text"]  # without the title line added for indexing
        found.append({"path": str(path), "title": path.name, "text": text, "score": round(item["score"], 3)})
        if len(found) >= limit:
            break
    return found


def matches(server, query, limit):
    """The file finder's "Find by meaning": one hit per document, with the best passage as its snippet."""
    cfg = server.settings.get("semantic_search", DEFAULTS)
    if not cfg["folders"]:
        name = local_context(server.settings)
        if not name:
            raise ValueError("Choose folders to set up meaning search first.")
        role = {
            "server": name,
            "tool": "machine_context_hybrid_search",
            "query_argument": "query",
            "arguments": {"limit": limit},
        }
        settings = {**server.settings, "roles": {**server.settings["roles"], "file_search": role}}
        result = call_role(server.mcp, settings, "file_search", query, 20)
        if result.is_error:
            raise ValueError("LocalContext could not search its index.")
        data = result.structured or json.loads(result.text)
        used = isinstance(data, dict) and (data.get("semantic") or {}).get("used") is True
        return extract_hits(result, limit), used
    hits = {}
    for item in passages(server.settings, query, limit * 4):
        if item["path"] not in hits:
            hits[item["path"]] = {"location": item["path"], "title": item["title"], "kind": "file",
                                  "source": "semantic", "snippet": readable_snippet(item["text"])}
    found = list(hits.values())[:limit]
    return found, bool(found)
