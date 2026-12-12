"""Adding an AI model with one press and placing it in the user's order of models to ask.

The setup wizard's Chat step choices all end here (``POST /models/use``): a model service found on this
computer, an online service picked from ``model_presets`` with the user's API key, a model on the
user's own server (``own_server``: found by own_server.py; it counts as private wherever it is, see
network.py), or an address typed by hand. ``use`` then:

1. builds the model entry: the preset's address (or the given one), the model id, the key, the
   context window the service reports for that model (``list_models``), else the preset's or the
   settings default, whether it can look at pictures when a service on this computer or the user's own
   server says so (``model_discovery.sees_pictures``; otherwise the earlier setting stays), and a suggested
   model's published prices, for the spending cap;
2. names it after the preset or the model id, reusing the name of an identical entry;
3. tests the candidate before adding it and saves the reply time and capability results.
   Its requested job sets its place in the manual list, also used to break automatic ties.

An own server reached by plain http over the internet is refused with ``confirm: "unencrypted"``
until the request says ``allow_unencrypted``: the page asks the user first. While an own server is
built and tested, its origin is let through Local only (``network.own_servers``), as it will be
once saved.
"""

from __future__ import annotations

import re
import threading
from typing import TYPE_CHECKING, Any

from .model_routing import profile_from_checks
from . import model_check, model_discovery, model_presets
from . import settings as settings_store
from .conversation import Message, TextDelta, ToolCallReady, ToolSpec
from .providers import ProviderError, create_provider
from .providers.openai_compatible import list_models
from .redaction import is_local_address
from . import network

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

JOBS = ("main", "backup", "none", "router")
_PROBE_TOOL = ToolSpec("confirm_ready", "Call this to confirm you can use tools.",
                       {"type": "object", "properties": {}, "required": []})


class ModelChoiceError(ValueError):
    """The model cannot be added as given; the message is shown to the user."""


def check_model(model: dict[str, Any]) -> dict[str, Any]:
    """``{"answers": True, "tools": bool, "reply"}``; raises ``ProviderError`` when the model does not answer."""
    messages = [
        Message("system", "You are being tested. Call the confirm_ready tool. Do not reply with text."),
        Message("user", "Call confirm_ready now."),
    ]
    called, text = False, ""
    for event in create_provider(model).stream(messages, [_PROBE_TOOL], threading.Event()):
        if isinstance(event, ToolCallReady) and event.call.name == "confirm_ready":
            called = True
        elif isinstance(event, TextDelta):
            text += event.text
    return {"answers": True, "tools": called, "reply": text[:200]}


def _entry(body: dict[str, Any], local_only: bool = False) -> tuple[str, dict[str, Any]]:
    preset = model_presets.find(str(body.get("preset") or ""))
    base_url = (preset["base_url"] if preset else str(body.get("base_url") or "")).strip().rstrip("/")
    model_id = str(body.get("model") or "").strip()
    api_key = str(body.get("api_key") or "").strip()
    if not base_url.startswith(("http://", "https://")):
        raise ModelChoiceError("The address must start with http:// or https://")
    own = body.get("own_server") is True and not preset
    if local_only and not (own or is_local_address(base_url)):
        raise ModelChoiceError("Hosted models are turned off by Local only.")
    if not model_id:
        raise ModelChoiceError("Choose a model first.")
    if preset and not api_key:
        raise ModelChoiceError(f"Paste your {preset['title']} API key first.")
    window = 0
    try:
        window = next((item["context_window"] for item in list_models(base_url, api_key)
                       if item["id"] == model_id), 0)
    except ProviderError:
        pass  # some services do not list models; the preset's or the default window is used
    entry = {"provider": (preset or {}).get("provider", "openai_compatible"), "base_url": base_url, "model": model_id, "api_key": api_key,
             "context_window": window or (preset or {}).get("context_window") or settings_store.DEFAULT_CONTEXT_WINDOW}
    if own:
        entry["own_server"] = True
    if (own or is_local_address(base_url)) and model_discovery.sees_pictures(base_url, model_id):
        entry["vision"] = True
    if preset:
        prices = model_presets.suggested(preset["id"], model_id)
        entry.update({key: prices[key] for key in ("input_price", "output_price", "cache_read_price", "cache_write_price")
                      if key in prices})
    # "claude-opus-5-5", not "claude-claude-opus-5-5": the service's name only when the id lacks it.
    base = f"{preset['id']}-{model_id}" if preset and not model_id.lower().startswith(preset["id"]) else model_id
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", base).strip("-")[:56] or "model", entry


def _name_for(wanted: str, entry: dict[str, Any], models: dict[str, Any]) -> str:
    for name, existing in models.items():
        if existing["base_url"].rstrip("/") == entry["base_url"] and existing["model"] == entry["model"]:
            return name
    name, number = wanted, 2
    while name in models:
        name, number = f"{wanted}-{number}", number + 1
    return name


def use(server: "AssistantServer", body: dict[str, Any], *, before_save=None, runtime_context: int = 0) -> dict[str, Any]:
    job = str(body.get("job") or "main")
    if job not in JOBS:
        return {"ok": False, "error": f"unknown job '{job}'"}
    own = body.get("own_server") is True
    address = str(body.get("base_url") or "")
    if own and network.plain_internet_address(address) and body.get("allow_unencrypted") is not True:
        return {"ok": False, "confirm": "unencrypted",
                "error": "This server is on the internet without encryption (http): anyone on the way could read "
                         "your chats and its key. Use https or a VPN if you can."}
    if own and network.origin(address):
        previous_servers = network.own_servers.get()
        trusted = network.own_servers.set(lambda: previous_servers() | {network.origin(address)})
    else:
        trusted = None
    try:
        return _use(server, body, job, before_save, runtime_context)
    finally:
        if trusted is not None:
            network.own_servers.reset(trusted)


def _use(server, body, job, before_save, runtime_context):
    try:
        wanted, entry = _entry(body, bool(server.settings.get("agent", {}).get("local_only")))
    except ModelChoiceError as error:
        return {"ok": False, "error": str(error)}
    if runtime_context:
        entry["context_window"] = min(entry["context_window"] or runtime_context, runtime_context)
    previous = server.settings
    name = _name_for(wanted, entry, previous["models"])
    kept = previous["models"].get(name, {})
    if not entry["api_key"] and kept.get("api_key"):
        entry["api_key"] = kept["api_key"]  # re-adding a stored model without retyping its key
    if not entry["context_window"] and kept.get("context_window"):
        entry["context_window"] = kept["context_window"]
    try:
        candidate = settings_store.validate_settings({"models": {name: {**kept, **entry}}})["models"][name]
    except settings_store.SettingsError as error:
        return {"ok": False, "error": str(error)}
    if runtime_context:
        from . import local_chat
        endpoint = candidate["base_url"].removesuffix("/v1")
        results = model_check.run(candidate, loaded=lambda: local_chat.model_loaded(endpoint, candidate["model"]))
    else:
        results = model_check.run(candidate)
    answered = next((item for item in results if item["check"] == "answers"), None)
    if answered is None or answered["status"] == "fail":
        reason = answered["detail"] if answered else "no answer"
        return {"ok": False, "error": f"It did not answer, so it was not added: {reason}"}
    candidate["routing_profile"] = profile_from_checks(candidate, results)

    if job == "router" and candidate["routing_profile"]["tools"] != "verified":
        return {"ok": False, "error": "The model could not reliably call tools and use their results. Choose another router."}

    def add_to_current(settings):
        if before_save:
            before_save()
        if settings["models"].get(name) != previous["models"].get(name):
            raise settings_store.SettingsError("This model changed during the test. Try adding it again.")
        if job == "router":
            for model in settings["models"].values():
                model["chat_router"] = False
            candidate["chat_router"] = True
            settings["auto_rank_models"] = True
        settings["models"][name] = candidate
        order = list(settings.get("model_order", []))
        if job in ("main", "backup"):
            order = [other for other in order if other != name]
            order.insert(0 if job == "main" else 1, name)
        elif name not in order:
            order.append(name)
        settings.update(model_order=order, active_model=order[0])

    try:
        server.mutate_settings(add_to_current)
    except settings_store.SettingsError as error:
        return {"ok": False, "error": str(error)}
    passed, message = model_check.summary(name, results)
    tools = any(item["check"] == "tool_call" and item["status"] == "pass" for item in results)
    return {"ok": True, "name": name, "tools": tools, "passed": passed, "results": results, "message": message}
