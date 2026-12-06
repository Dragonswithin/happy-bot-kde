"""Refresh first-run suggestions as data. No account, hardware or settings leave the machine."""
import json
from http.client import HTTPException
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler

from .runtime_paths import ensure_runtime_root, write_private_file

BUNDLED = Path(__file__).with_name("starter_models.json")
FEED = "https://raw.githubusercontent.com/Dragonswithin/happy-bot-kde/main/src/happy_bot/starter_models.json"
REGISTRY = "https://registry.ollama.ai/v2/library/"
DAY = 24 * 3600
_lock = threading.Lock()


def thresholds(document):
    defaults = json.loads(BUNDLED.read_bytes())["feature_thresholds"]
    choices = document.get("feature_thresholds", defaults)
    if not isinstance(choices, dict) or set(choices) != set(defaults):
        raise ValueError("Invalid feature recommendations")
    for item in choices.values():
        if not isinstance(item, dict) or set(item) != {"ram_mib", "disk_mib", "threads"}:
            raise ValueError("Invalid feature requirements")
        for key, cap in (("ram_mib", 1048576), ("disk_mib", 1048576), ("threads", 256)):
            if type(item[key]) is not int or not 1 <= item[key] <= cap:
                raise ValueError("Invalid feature requirement")
    return choices


def fits(rule, ram, threads, disk):
    return (ram is not None and ram >= rule["ram_mib"] * 1024**2 and threads >= rule["threads"]
            and (disk is None or disk >= rule["disk_mib"] * 1024**2))


class _DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch(url):
    # Fixed publishers, bounded metadata only. A model tag is validated before use in a URL or command.
    req = Request(url, headers={"Accept": "application/json, application/vnd.docker.distribution.manifest.v2+json"})
    with build_opener(_DirectOnly()).open(req, timeout=4) as reply:
        body = reply.read(65537)
    if len(body) > 65536:
        raise ValueError("Catalog response is too large")
    return json.loads(body)


def checked(document):
    if not isinstance(document, dict) or document.get("schema") != 1:
        raise ValueError("Unsupported model catalog")
    revision = document.get("revision", 0)
    if type(revision) is not int or revision < 0:
        raise ValueError("Invalid catalog revision")
    models = document.get("models")
    if not isinstance(models, list) or not 1 <= len(models) <= 128:
        raise ValueError("Invalid model list")
    seen = set()
    for entry in models:
        if not isinstance(entry, dict):
            raise ValueError("Invalid catalog entry")
        tag = entry.get("model")
        if not isinstance(tag, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}:[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", tag) or tag in seen:
            raise ValueError("Invalid model tag")
        seen.add(tag)
        if "everyday_rocm_target" in entry and (not isinstance(entry["everyday_rocm_target"], str)
                or not re.fullmatch(r"[0-9]{5,6}", entry["everyday_rocm_target"])):
            raise ValueError("Invalid everyday GPU target")
        if type(entry.get("ssd_offload", False)) is not bool:
            raise ValueError("Invalid SSD offload capability")
        if type(entry.get("harder_questions", False)) is not bool:
            raise ValueError("Invalid harder questions capability")
        for key, maximum in (("download_gb", 1024), ("memory_gib", 2048)):
            value = entry.get(key)
            if type(value) not in (int, float) or not 0 < value <= maximum:
                raise ValueError("Invalid model size")
        if type(entry.get("cpu_threads")) is not int or not 0 <= entry["cpu_threads"] <= 256 or type(entry.get("vision")) is not bool:
            raise ValueError("Invalid model capability")
    return models


def _size(entry):
    family, tag = entry["model"].split(":")
    try:
        manifest = _fetch(f"{REGISTRY}{family}/manifests/{tag}")
    except HTTPError as error:
        with error:
            if error.code == 404:
                return None
            raise
    layers = manifest.get("layers") if isinstance(manifest, dict) else None
    if not isinstance(layers, list) or not layers or not all(isinstance(x, dict) and type(x.get("size")) is int and x["size"] >= 0 for x in layers):
        raise ValueError("Invalid model manifest")
    return {**entry, "download_gb": round(sum(x["size"] for x in layers) / 1e9, 1)}


def catalog(root=None, *, refresh=False, force=False):
    path = ensure_runtime_root(root) / "starter-catalog.json"
    bundled = json.loads(BUNDLED.read_bytes())
    # Atomic replacement lets the UI show its last good copy during a refresh.
    def read():
        try:
            saved = json.loads(path.read_bytes())
            checked(saved)
            if saved.get("revision", 0) < bundled.get("revision", 0):
                raise ValueError("Installed recommendations are newer than the cache")
            saved["feature_thresholds"] = thresholds(saved)
            if not all(type(saved.get(key)) is int and 0 <= saved[key] <= time.time() for key in ("checked_at", "attempted_at")):
                raise ValueError("Invalid timestamp")
            return saved
        except (OSError, ValueError):
            return {**bundled, "models": checked(bundled), "feature_thresholds": thresholds(bundled),
                    "checked_at": 0, "attempted_at": 0, "source": "bundled"}

    state = read()
    if not refresh:
        return state
    with _lock:
        now = int(time.time())
        state = read()
        if not force and (now - state["checked_at"] < DAY or now - state["attempted_at"] < 3600):
            return state
        try:
            source = "project"
            try:
                feed = _fetch(FEED)
                models = checked(feed)
                revision = feed.get("revision", 0)
                if revision < state.get("revision", 0):
                    raise ValueError("Published recommendations are older than this copy")
                requirements = thresholds(feed)
            except HTTPError as error:
                with error:
                    if error.code != 404:
                        raise
                # Also works before the first public catalog is published.
                source = "registry"
                models = state["models"]
                requirements = state["feature_thresholds"]
                revision = state.get("revision", 0)
            with ThreadPoolExecutor(max_workers=4) as pool:
                updated = [entry for entry in pool.map(_size, models) if entry]
            checked({"schema": 1, "models": updated})
            state = {"schema": 1, "revision": revision, "models": updated, "source": source, "checked_at": now, "feature_thresholds": requirements}
        except (OSError, ValueError, HTTPException, RecursionError) as error:
            state["update_failed"] = True
            if isinstance(error, HTTPError):
                error.close()
        state["attempted_at"] = now
        write_private_file(path, json.dumps(state))
        return state
