"""The daemon's endpoints for finding, adding, checking and tuning the user's AI models, kept apart from
``daemon_routes`` and merged into its ``ROUTES`` by ``daemon_http``.

Happy Bot's own engine (the setup wizard's Chat step; ``setup_options``, ``server.local_chat_setup``):

- ``GET /setup/options``: the starter models offered for this computer, with the setup's progress;
  ``POST /setup/options/refresh`` downloads the current catalog (refused while Local only is on).
- ``POST /models/starter`` ``{"model"}`` starts installing one, ``GET /models/starter`` follows it and
  ``POST /models/starter/stop`` stops it.
- ``GET``/``POST /models/local-engine``: the engine's context sizes with the memory each needs, how long
  models stay loaded and the memory saver, and changing them (``local_engine``).
- ``POST /models/local-engine/restart``: restart the engine after it got stuck (``local_chat.restart``),
  the button on the chat's "got stuck" card; ``{"ok": true}`` once it answers again, 409 ``not_set_up``
  without the engine, 502 ``restart_failed`` when it does not come back.
- ``GET /models/thinking?name=``: the thinking levels a model offers.

Other models:

- ``POST /models/discover``: model services running on this computer (``model_discovery``), each model
  marked with the name it is configured as, if any.
- ``POST /models/probe``: the models a service offers, also trying ``<base_url>/v1`` so a bare address
  works; a saved model's key is reused only for the same origin.
- ``POST /models/own-server``: the model server at the address the user typed (``own_server``), for "Use
  my own server".
- ``POST /models/test``: check that a configured model answers and can call tools
  (``model_setup.check_model``); sends one small request to the model.
- ``POST /models/check``: the full compatibility check of a configured model (``model_check``: answering,
  one and two tool calls, its tool results, continuing another AI's conversation, pictures),
  ``{"name", "results", "passed", "message"}``; the result's routing profile is saved on the model while it
  is still the same model (``model_routing.identity``).
- ``GET /models/presets``: the online AI services setup offers, with where to get a key (``model_presets``).
- ``POST /models/use``: add a model (found, from a preset with a key, or by address), test it and make it the
  main model or the backup, undoing it if it does not answer (``model_setup``).

Hosted models are refused with 403 ``local_only`` while Local only is on. Errors are
``{"ok": false, "error", "code"}``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from . import model_check, model_discovery, model_presets, model_setup, settings as settings_store, setup_options
from .model_routing import identity, profile_from_checks, ranked_names
from .network import is_local_address, is_private_model, same_origin
from .providers import ProviderError
from .providers.openai_compatible import list_models

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
Route = Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]


def _error(status: int, message: str, code: str) -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def local_chat_root(server):
    from . import local_chat
    return local_chat.root(server.settings)


def starter_options(server, query, body) -> Reply:
    return 200, {**setup_options.options(server.runtime_dir, chat_folder=local_chat_root(server)), "local_setup": server.local_chat_setup.status()}


def installed_chat_models(server, query, body) -> Reply:
    from . import installed_models
    return 200, {"models": installed_models.inventory(server)}


def delete_installed_model(server, query, body) -> Reply:
    from . import installed_models
    from .feature_runtime import SetupError
    try:
        return 200, installed_models.delete(server, body)
    except (SetupError, OSError, ValueError, KeyError, TypeError) as error:
        return _error(400, str(error) or "Could not delete this download.", "delete_failed")


def local_starter(server, query, body) -> Reply:
    from .feature_runtime import SetupError
    try:
        state = server.local_chat_setup.start(server, str(body.get("model") or ""), router=body.get("router") is True,
                                              specialist=body.get("specialist") is True)
    except SetupError as error:
        return _error(400, str(error), "setup_failed")
    return 200, {"ok": True, **state}


def starter_status(server, query, body) -> Reply:
    return 200, {"ok": True, **server.local_chat_setup.status()}


def stop_starter(server, query, body) -> Reply:
    server.local_chat_setup.stop.set()
    return starter_status(server, query, body)


def refresh_starter_options(server, query, body) -> Reply:
    if server.settings.get("agent", {}).get("local_only"):
        return _error(403, "Online recommendation updates are disabled by Local only.", "local_only")
    return 200, {**setup_options.options(server.runtime_dir, refresh=True, force=body.get("force") is True,
                                       chat_folder=local_chat_root(server)),
                 "local_setup": server.local_chat_setup.status()}


def discover_models(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    def key(base_url: str, model_id: str) -> tuple[str, str]:
        # The same service may be stored with or without its /v1 suffix.
        return base_url.rstrip("/").removesuffix("/v1"), model_id

    configured = {key(model["base_url"], model["model"]): name for name, model in server.settings["models"].items()}
    services = model_discovery.discover_local(skip_ports=(server.state.port,))
    for service in services:
        for model in service["models"]:
            model["configured_as"] = configured.get(key(service["base_url"], model["id"]))
    return 200, {"ok": True, "services": services}


def probe_models(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """List models at ``base_url``, also trying ``<base_url>/v1`` so a bare address works."""
    base_url = str(body.get("base_url") or "").strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        return _error(400, "The address must start with http:// or https://", "invalid")
    if server.settings.get("agent", {}).get("local_only") and not is_local_address(base_url):
        return _error(403, "Hosted models are turned off by Local only.", "local_only")
    api_key = body.get("api_key")
    if api_key is None and body.get("name"):
        saved = server.settings.get("models", {}).get(str(body["name"]), {})
        if same_origin(base_url, saved.get("base_url")):
            api_key = saved.get("api_key", "")
    headers = body.get("headers") if isinstance(body.get("headers"), dict) else {}
    headers = {str(key): str(value) for key, value in headers.items()}
    candidates = [base_url] if base_url.endswith("/v1") else [base_url, f"{base_url}/v1"]
    failure = ""
    for candidate in candidates:
        try:
            models = list_models(candidate, str(api_key or ""), headers=headers)
        except ProviderError as exc:
            failure = failure or str(exc)
            continue
        return 200, {"ok": True, "base_url": candidate, "models": models}
    return _error(502, failure, "unreachable")


def find_own_server(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """``{"base_url", "models", "unencrypted"}`` for the model server at the address the user typed
    (own_server.py), for "Use my own server"."""
    from . import own_server
    try:
        return 200, {"ok": True, **own_server.probe(str(body.get("address") or ""), str(body.get("api_key") or ""))}
    except own_server.ServerError as error:
        return _error(400, str(error), "invalid")


def local_engine_plan(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """The settings of Happy Bot's own engine for one of its models: context sizes with the memory each
    needs here and the one suggested, how long models stay loaded and the memory saver (local_engine.py)."""
    from . import local_engine
    try:
        return 200, {"ok": True, **local_engine.for_model(server, (query.get("name") or [""])[0])}
    except local_engine.EngineError as error:
        return _error(400, str(error), "invalid")


def set_local_engine(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """Change any of ``{"context", "keep_alive", "memory_saver"}`` for the engine (local_engine.py ``apply``)."""
    from . import local_chat, local_engine
    from .settings import SettingsError
    try:
        return 200, local_engine.apply(server, body.get("context"), body.get("keep_alive"), body.get("memory_saver"))
    except (local_engine.EngineError, local_chat.SetupError, SettingsError) as error:
        return _error(400, str(error), "invalid")


def restart_local_engine(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """Restart Happy Bot's own engine after it got stuck; blocks until it answers again (local_chat.py)."""
    from . import local_chat
    if not local_chat.endpoint(server.unit_dir):
        return _error(409, "Happy Bot's local chat engine is not set up.", "not_set_up")
    try:
        local_chat.restart(server.unit_dir)
    except local_chat.SetupError as error:
        return _error(502, str(error), "restart_failed")
    return 200, {"ok": True}


def model_thinking(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """The thinking levels a model offers, for its "Thinking" setting (local_engine.py ``thinking_levels``)."""
    from . import local_engine
    model = server.settings.get("models", {}).get((query.get("name") or [""])[0])
    if not model:
        return _error(404, "There is no such model.", "not_found")
    return 200, {"ok": True, **local_engine.thinking_levels(model)}


def test_model(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """Ask the named (or active) model to call a trivial tool; report whether it did (``model_setup.check_model``)."""
    name = str(body.get("name") or next(iter(ranked_names(server.settings)), ""))
    model = server.settings.get("models", {}).get(name)
    if model is None:
        return _error(404, f"no model named '{name}' is set up", "invalid")
    if server.settings.get("agent", {}).get("local_only") and not is_private_model(model):
        return _error(403, "Hosted models are turned off by Local only.", "local_only")
    try:
        result = model_setup.check_model(model)
    except ProviderError as exc:
        return _error(502, str(exc), "unreachable")
    return 200, {"ok": True, "name": name, **result}


def check_model_route(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """The named (or first) model's compatibility check (``model_check.run``); blocks while it runs."""
    name = str(body.get("name") or next(iter(ranked_names(server.settings)), ""))
    model = server.settings.get("models", {}).get(name)
    if model is None:
        return _error(404, f"no model named '{name}' is set up", "invalid")
    if server.settings.get("agent", {}).get("local_only") and not is_private_model(model):
        return _error(403, "Hosted models are turned off by Local only.", "local_only")
    results = model_check.run(model)
    profile = profile_from_checks(model, results)
    def remember_check(settings):
        current = settings["models"].get(name)
        if current and identity(current) == identity(model):
            current["routing_profile"] = profile
    server.mutate_settings(remember_check)
    passed, message = model_check.summary(name, results)
    return 200, {"ok": True, "name": name, "results": results, "passed": passed, "message": message}


def model_presets_route(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, "presets": model_presets.listing()}


def use_model(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    result = model_setup.use(server, body)
    if not result["ok"]:
        return _error(400, result["error"], "invalid")
    return 200, {**result, "settings": settings_store.redacted(server.settings)}


ROUTES: dict[tuple[str, str], Route] = {
    ("GET", "/models/installed"): installed_chat_models,
    ("POST", "/models/installed/delete"): delete_installed_model,
    ("GET", "/setup/options"): starter_options,
    ("POST", "/models/starter"): local_starter,
    ("GET", "/models/starter"): starter_status,
    ("POST", "/models/starter/stop"): stop_starter,
    ("POST", "/setup/options/refresh"): refresh_starter_options,
    ("POST", "/models/discover"): discover_models,
    ("POST", "/models/probe"): probe_models,
    ("POST", "/models/own-server"): find_own_server,
    ("GET", "/models/local-engine"): local_engine_plan,
    ("POST", "/models/local-engine"): set_local_engine,
    ("POST", "/models/local-engine/restart"): restart_local_engine,
    ("GET", "/models/thinking"): model_thinking,
    ("POST", "/models/test"): test_model,
    ("POST", "/models/check"): check_model_route,
    ("GET", "/models/presets"): model_presets_route,
    ("POST", "/models/use"): use_model,
}
