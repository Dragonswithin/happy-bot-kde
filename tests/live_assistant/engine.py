"""Run the real daemon and model against disposable inputs in a network-isolated Linux namespace."""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import re
import shutil
import socketserver
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

from happy_bot import installed_models, local_chat, model_discovery, settings as settings_store, user_timers
from happy_bot.runtime_paths import default_port
from happy_bot.network import is_local_address, urlopen
from happy_bot.providers import ProviderError
from happy_bot.providers.openai_compatible import list_models

ROOT = Path(__file__).resolve().parents[2]
DEADLINE = 300


@functools.lru_cache(maxsize=1)
def _inventory():
    """Discover configured local aliases and physical downloads, without changing the user's setup."""
    settings = settings_store.load_settings()
    unit_dir = user_timers.default_unit_dir()
    machine = SimpleNamespace(settings=settings, unit_dir=unit_dir, state=SimpleNamespace(port=default_port()))
    managed = local_chat.endpoint(unit_dir)
    disk_rows = installed_models.inventory(machine)
    configured = {name: settings["models"][name] for name in settings["model_order"]
                  if is_local_address(settings["models"][name]["base_url"])}
    targets, metadata, advertised = {}, {}, {}

    def offered(base, entry):
        if base not in advertised:
            try:
                advertised[base] = {row["id"] for row in list_models(base, entry.get("api_key", ""),
                                          headers=entry.get("headers"), timeout=3)} if is_local_address(base) else set()
            except ProviderError:
                advertised[base] = set()
        return advertised[base]

    def add(name, entry, saved, installed):
        model, base = entry["model"], entry["base_url"]
        if model.endswith((":cloud", "-cloud")):
            return
        listing = offered(base, entry)
        ready = model in listing or model + ":latest" in listing
        if ready:
            parts = urlsplit(base)
            info = model_discovery._fetch_json(f"{parts.scheme}://{parts.netloc}/api/show", {"model": model}) or {}
            if isinstance(info, dict):
                caps = info.get("capabilities") or []
                if info.get("remote_model") or info.get("remote_host") or (caps and "completion" not in caps):
                    return
        targets[name] = entry
        metadata[name] = {"model": model, "vision": entry.get("vision", False), "router": entry.get("chat_router", False),
                          "available": ready, "configured": saved, "installed": installed}

    for name, entry in configured.items():
        add(name, entry, True, False)
    for row in disk_rows:
        endpoint = managed if row["source"] == "managed" else row["source"]
        aliases = installed_models._aliases(settings, endpoint, row["model"])
        if aliases:
            for name in aliases:
                if name in metadata:
                    metadata[name]["installed"] = True
            continue
        bases = [endpoint.rstrip("/") + suffix for suffix in ("/v1", "/engines/v1", "/api")] if endpoint else []
        base = next((candidate for candidate in bases if row["model"] in offered(candidate, {})),
                    bases[0] if bases else "")
        # Unknown server catalogs do not establish that weights are installed: inventory() already
        # limits these rows to physical manifests, Ollama tags or positively identified loaded models.
        model = row["model"]
        wanted = re.sub(r"[^A-Za-z0-9_.-]", "-", model)[:54] or "local-model"
        name = wanted
        serial = 2
        while name in targets or name in configured:
            name = f"{wanted}-{serial}"
            serial += 1
        entry = {"provider": "openai_compatible", "base_url": base, "model": model,
                 "vision": bool(base and model_discovery.sees_pictures(base, model))}
        add(name, entry, False, True)
    physical = sorted((r["source"], r["model"], r.get("digest", "")) for r in disk_rows)
    # Only the digest leaves this function. Include local destinations, routing profiles, generation
    # settings and the actual downloaded versions; a model label can stay the same across updates.
    identity = {"order": list(configured), "automatic": settings["auto_rank_models"],
                "entries": targets, "physical": physical}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return targets, metadata, settings["auto_rank_models"], digest


def models():
    return {name: dict(row) for name, row in _inventory()[1].items()}


def config_signature():
    return _inventory()[3]


def selection(model):
    """Preserve the configured local chain, including dead candidates, if any member can run."""
    targets, metadata, automatic = _inventory()[:3]
    names = [model] if model else [name for name, row in metadata.items() if row["configured"]]
    if not any(name in metadata and metadata[name]["available"] for name in names):
        return {}, automatic
    return {name: targets[name] if metadata[name]["available"] else {**targets[name], "_test_unavailable": True}
            for name in names}, automatic


# The API path each provider kind posts to, below the model's address (happy_bot/providers).
ENDINGS = {"openai_compatible": "/chat/completions", "openai_responses": "/responses", "anthropic": "/messages"}
_ANTHROPIC_VERSION = "2026-10-21"  # providers/anthropic_messages.py API_VERSION and BETA
_ANTHROPIC_BETAS = {"thinking-binding-controls-2026-08-01"}
_ANTHROPIC_BLOCKS = {"text", "image", "tool_use", "tool_result", "thinking", "redacted_thinking"}


def ending(provider):
    return ENDINGS.get(provider, "/chat/completions")


def _anthropic_body(body, model):
    """An Anthropic Messages request (providers/anthropic_messages.py): only inference fields and blocks."""
    fields = {"model", "max_tokens", "stream", "messages", "system", "tools", "cache_control", "thinking", "output_config"}
    if not isinstance(body, dict) or set(body) - fields or body.get("model") != model or body.get("stream") is not True:
        return False
    tools = body.get("tools", [])
    if not isinstance(tools, list) or any(not isinstance(tool, dict) or "type" in tool or set(tool) - {
            "name", "description", "input_schema", "cache_control"} for tool in tools):
        return False  # client tools only: a typed tool would be a server tool (web search, code execution)
    system = body.get("system", [])
    if not isinstance(system, list) or any(not isinstance(part, dict) or part.get("type") != "text" for part in system):
        return False
    if not isinstance(body.get("messages"), list):
        return False
    for message in body["messages"]:
        if not isinstance(message, dict) or message.get("role") not in ("user", "assistant") \
                or not isinstance(message.get("content"), list):
            return False
        for block in message["content"]:
            if not isinstance(block, dict) or block.get("type") not in _ANTHROPIC_BLOCKS:
                return False
            source = block.get("source")
            if block["type"] == "image" and not (isinstance(source, dict) and source.get("type") == "base64"):
                return False  # no URLs: the host would fetch them
    return True


def _inference_body(body, model, provider="openai_compatible"):
    if provider == "anthropic":
        return _anthropic_body(body, model)
    fields = {"model", "messages", "input", "stream", "store", "instructions", "stream_options",
              "chat_template_kwargs", "reasoning", "reasoning_effort", "max_tokens", "max_output_tokens", "tools"}
    if not isinstance(body, dict) or set(body) - fields or body.get("model") != model or body.get("stream") is not True:
        return False
    if body.get("store", False) is not False or not isinstance(body.get("tools", []), list):
        return False
    if any(not isinstance(tool, dict) or tool.get("type") != "function" for tool in body.get("tools", [])):
        return False
    messages = body.get("messages", body.get("input"))
    if not isinstance(messages, list):
        return False
    for item in messages:
        if not isinstance(item, dict) or item.get("type") not in (None, "message", "function_call", "function_call_output", "reasoning"):
            return False
        content = item.get("content", "")
        if content is None and item.get("role") == "assistant" and item.get("tool_calls"):
            continue
        if isinstance(content, str):
            continue
        if not isinstance(content, list):
            return False
        for part in content:
            if not isinstance(part, dict):
                return False
            if part.get("type") in ("text", "input_text", "output_text"):
                continue
            if part.get("type") not in ("image_url", "input_image"):
                return False
            url = part.get("image_url")
            if isinstance(url, dict):
                url = url.get("url")
            if not isinstance(url, str) or not re.fullmatch(r"data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+", url):
                return False
    return True


class ModelOffers:
    """Names of the functions in each actual provider request. Never retain inputs or messages."""
    def __init__(self):
        self.menus = []
        self.requests = []
        self.lock = threading.Lock()

    def record(self, alias, body):
        names = (tool.get("function", tool).get("name") for tool in body.get("tools", [])
                 if isinstance(tool.get("function", tool), dict))
        menu = sorted({name for name in names if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name)})
        with self.lock:
            if menu not in self.menus:
                self.menus.append(menu)
            self.requests.append({"model": alias, "tool_set": self.menus.index(menu)})

    def summary(self):
        with self.lock:
            by_model = {}
            for request in self.requests:
                by_model.setdefault(request["model"], set()).update(self.menus[request["tool_set"]])
            return {"offered": sorted({name for menu in self.menus for name in menu}),
                    "offered_by_model": {model: sorted(names) for model, names in by_model.items()},
                    "tool_sets": [list(menu) for menu in self.menus], "model_requests": list(self.requests)}


class _Relay(BaseHTTPRequestHandler):
    """The guest may stream inference requests for selected models, in the shape of the model's provider kind
    (``_inference_body``; an Anthropic model's key goes as ``x-api-key`` with the guest's ``anthropic-version``
    and ``anthropic-beta`` passed on when they are the provider's own). All other routes are closed."""
    def log_message(self, *_):
        pass

    def do_POST(self):
        entry = self.server.routes.get(self.path)
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if not entry or not 0 < length <= 8_000_000:
            self.send_error(403)
            return
        payload = self.rfile.read(length)
        try:
            body = json.loads(payload)
        except (ValueError, UnicodeError, RecursionError):
            body = None
        provider = entry.get("provider", "openai_compatible")
        if not _inference_body(body, entry["model"], provider):
            self.send_error(403)
            return
        if hasattr(self.server, "offers"):
            self.server.offers.record(self.server.aliases[self.path], body)
        if entry.get("_test_unavailable"):
            self.send_error(503, "configured local model is unavailable")
            return
        headers = {**entry.get("headers", {}), "Content-Type": "application/json"}
        if provider == "anthropic":
            version, beta = self.headers.get("anthropic-version"), self.headers.get("anthropic-beta")
            if version != _ANTHROPIC_VERSION or (beta and beta not in _ANTHROPIC_BETAS):
                self.send_error(403)
                return
            headers["anthropic-version"] = version
            if beta:
                headers["anthropic-beta"] = beta
            if entry.get("api_key"):
                headers["x-api-key"] = entry["api_key"]
        elif entry.get("api_key"):
            headers["Authorization"] = "Bearer " + entry["api_key"]
        url = entry["base_url"].rstrip("/") + ending(provider)
        req = Request(url, data=payload, headers=headers)
        try:
            reply = urlopen(req, timeout=DEADLINE)
        except HTTPError as error:
            self.send_error(error.code, "local inference request rejected")
            error.close()
            return
        except OSError:
            self.send_error(502, "local inference service unavailable")
            return
        with reply:
            self.send_response(reply.status)
            self.send_header("Content-Type", reply.headers.get_content_type())
            self.end_headers()
            try:
                while chunk := reply.read1(65536):
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass


class _UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def _command(relay_dir):
    command = [shutil.which("bwrap"), "--unshare-all", "--new-session", "--die-with-parent",
               "--cap-drop", "ALL", "--clearenv", "--ro-bind", "/usr", "/usr",
               "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/tmp/home",
               "--dir", "/tmp/runtime", "--dir", "/tmp/workspace", "--dir", "/fixture/project", "--dir", "/etc", "--dir", "/run",
               "--ro-bind", str(ROOT / "tests"), "/suite/tests", "--ro-bind", str(ROOT / "src"), "/suite/src",
               "--ro-bind", str(relay_dir), "/relay", "--chdir", "/tmp/workspace"]
    for name in ("bin", "sbin", "lib", "lib64"):
        location = Path("/") / name
        if location.is_symlink():
            command += ["--symlink", os.readlink(location), str(location)]
        elif location.exists():
            command += ["--ro-bind", str(location), str(location)]
    for key, value in {"HOME": "/tmp/home", "LOGNAME": "tester", "USER": "tester", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                       "XDG_RUNTIME_DIR": "/tmp/runtime", "HAPPY_BOT_TEST_RUNTIME": "/tmp/runtime",
                       "XDG_CONFIG_HOME": "/tmp/home/.config", "XDG_DATA_HOME": "/tmp/home/.local/share",
                       "PYTHONPATH": "/suite/src:/suite/tests", "PYTHONDONTWRITEBYTECODE": "1"}.items():
        command += ["--setenv", key, value]
    return command + ["--", "/usr/bin/python3", "-m", "live_assistant.engine_worker"]


def _interrupted_evidence(stderr, offers, *, profile=""):
    from .engine_worker import _evidence
    if isinstance(stderr, bytes):
        stderr = stderr.decode(errors="replace")
    events = []
    for line in (stderr or "").splitlines():
        if line.startswith("HB-LIVE "):
            try:
                events.append(json.loads(line[8:]))
            except ValueError:
                continue  # the worker may have been interrupted while writing its final line
    return {**_evidence(events, profile=profile), **offers.summary()}


def classify_outage(result):
    """A gateway outage prevented an answer; it cannot establish an incorrect model answer."""
    evidence = result.get("evidence", {})
    errors = evidence.get("provider_errors", [])
    if result.get("status") == "failed" and not evidence.get("finished_model") and errors:
        if re.search(r"HTTP (502|503|504)\b|connection refused|connection reset", errors[-1], re.I):
            result.update(status="blocked", stage="model availability", reason=errors[-1])


def run(case, variant, model, seed, steps=None):
    """Run one check in the isolated worker. ``steps`` is the model requests one request may make; the
    matrix's ten when not given."""
    selected, automatic = selection(model)
    return _run_selected(case, variant, model, seed, selected, automatic, steps)


def _handoff_entries(router, helper):
    settings = settings_store.load_settings()
    entries = settings["models"]
    if router == helper or router not in entries or helper not in entries:
        raise ValueError("Choose two distinct configured model aliases.")
    if not models().get(router, {}).get("available"):
        raise ValueError("Choose an available local router.")
    if not is_local_address(entries[helper]["base_url"]) and settings["agent"].get("local_only"):
        raise ValueError("Online helpers are disabled in local-only mode.")
    return {router: {**entries[router], "chat_router": True}, helper: {**entries[helper], "chat_router": False}}


def _handoff_signature(selected):
    return hashlib.sha256(json.dumps(list(selected.items()), sort_keys=True).encode()).hexdigest()


def handoff_plan(router, helper):
    return {"router": router, "helper": helper, "signature": _handoff_signature(_handoff_entries(router, helper))}


def handoff(router, helper, variant, seed, signature=None):
    """Run one synthetic handoff with explicitly selected aliases, independent of desktop routing."""
    from .interactions import cases
    selected = _handoff_entries(router, helper)
    if signature is not None and _handoff_signature(selected) != signature:
        raise ValueError("The selected handoff models changed since the schedule was saved.")
    case = next(c for c in cases() if c.id == "ask-helper")
    case = dataclasses.replace(case, prompt=case.prompt.replace("another local AI", "another AI"),
                               typo=case.typo.replace("local AI", "AI"),
                               conversation=tuple(t.replace("other local AI", "other AI") for t in case.conversation))
    return _run_selected(case, variant, None, seed, selected, True)


def _run_selected(case, variant, model, seed, selected, automatic, steps=None):
    if not selected:
        return {"status": "blocked", "reason": "A required configured or installed local model is unavailable.",
                "stage": "model availability", "evidence": {}}
    if "helper" in case.requires and (model or len(selected) < 2 or not automatic or not any(row.get("chat_router") for row in selected.values())):
        return {"status": "unsupported" if model else "blocked", "reason": "Delegation requires a configured router and helper.",
                "stage": "model capability", "evidence": {}}
    if "vision" in case.requires and not any(row.get("vision") and not row.get("_test_unavailable") for row in selected.values()):
        return {"status": "unsupported" if model else "blocked", "reason": "This model does not accept images.",
                "stage": "model capability", "evidence": {}}
    if not shutil.which("bwrap"):
        return {"status": "blocked", "reason": "Linux Bubblewrap is required for the isolated run.", "evidence": {}}
    with tempfile.TemporaryDirectory(prefix="hb-relay-") as temp, _UnixServer(temp + "/model", _Relay) as relay:
        raw = {}
        relay.routes = {}
        relay.aliases = {}
        relay.offers = ModelOffers()
        for index, (name, entry) in enumerate(selected.items()):
            proxy = f"/model/{index}"
            raw[name] = {**entry, "base_url": proxy, "api_key": "", "headers": {}}
            raw[name].pop("_test_unavailable", None)
            if raw[name].get("routing_profile", {}).get("identity"):
                raw[name]["routing_profile"] = {**raw[name]["routing_profile"], "identity": [entry["provider"], proxy, entry["model"]]}
            endpoint = ending(entry["provider"])
            relay.routes[proxy + endpoint] = entry
            relay.aliases[proxy + endpoint] = name
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        # A turn allowed more model requests than the matrix's ten may take longer in proportion.
        limit = DEADLINE * len(case.turns(variant)) * max(1, (steps or 0) // 20)
        try:
            payload = {"case": dataclasses.asdict(case), "model": model, "models": raw, "auto_rank_models": automatic,
                       "seed": seed, "variant": variant, "steps": steps}
            proc = subprocess.run(_command(temp), input=json.dumps(payload), text=True, capture_output=True,
                                  timeout=limit)
        except subprocess.TimeoutExpired as exc:
            return {"status": "failed", "reason": f"The live request exceeded {limit} seconds.", "stage": "timeout",
                    "evidence": _interrupted_evidence(exc.stderr, relay.offers, profile=case.profile)}
        finally:
            relay.shutdown()
    if proc.returncode:
        diagnostic = "\n".join(line for line in proc.stderr.splitlines() if not line.startswith("HB-LIVE "))
        timeout = "TimeoutError" in diagnostic
        return {"status": "failed" if timeout else "blocked", "stage": "timeout" if timeout else "fixture",
                "reason": "Isolated worker could not finish: " + diagnostic[-1000:],
                "evidence": _interrupted_evidence(proc.stderr, relay.offers, profile=case.profile)}
    result = json.loads(proc.stdout)
    if case.id != "outage-fallback":
        classify_outage(result)
    evidence = result.setdefault("evidence", {})
    evidence["announced_tools"] = evidence.get("offered", [])
    evidence.update(relay.offers.summary())
    return result
