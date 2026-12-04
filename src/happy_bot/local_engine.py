"""Happy Bot's own local chat engine's settings, and what a model can be told about thinking.

The engine's settings (local_chat.py ``engine_settings``) apply to every model it runs: its context size,
how long a model stays loaded after a reply (``keep_alive``) and the memory saver (``memory_saver``: an
8-bit conversation cache with flash attention, about half the cache memory for a little quality).

The engine (local_chat.py) holds one context size for every model it runs (``OLLAMA_CONTEXT_LENGTH`` in
its unit), and Happy Bot's desktop tools alone take about 15,000 tokens of it, so a small size fills up
before the conversation does. A bigger size needs memory for the conversation's attention cache on top of
the model's weights. ``plan`` reads both from the engine (``/api/show`` for the model's layout,
``/api/tags`` for its size on disk), measures what this computer can give it (the GPU's memory, or its
RAM; setup_options.py ``gpu_plan``), and lists the sizes in ``CHOICES`` up to the model's own limit, each
with its memory and whether it fits. ``recommended`` is the largest that fits with room to spare, at most
``SPEED_CAP``: longer contexts are read more slowly, and that size already leaves plenty beside the tools.
When the model's layout cannot be read, sizes are listed without memory figures and the current one is
suggested. With the memory saver on, the cache figures are those of the 8-bit cache (``Q8_FACTOR``).

The cache per token (``cache_bytes_per_token``) is 2 bytes (16-bit) for each key and value number in each
layer that attends to the whole conversation: hybrid models such as Qwen 3.5 keep a full cache only on
every ``full_attention_interval``-th layer. It is an estimate; the engine's own overhead is
``OVERHEAD`` on top.

``apply`` writes the changed settings into the engine's unit and restarts it when it was running (it
reloads the model on its next request), then waits up to ``RESTART_SECONDS`` for it to answer again, so the
reply only comes once the engine works with the change; if it does not start, the previous settings are
written back and restarted, and the change is refused. A new context size is also set as
``context_window`` on every model the engine serves, so Happy Bot trims long conversations to the same size.

``thinking_levels`` says which thinking levels a model offers, for the model's "Thinking" setting
(providers/ sends it): an Ollama server lists them for each model in ``/api/show`` (``thinking.values``,
documented at docs.ollama.com, checked 2026-11-29), asked only for a model on this computer or the
user's own server; any other model gets ``GENERIC_LEVELS``.

``for_model`` also reports the engine's CPU threads (``threads``, 0 for llama.cpp's own choice), its GPU
backend (``backend``, "" for the build's own) and the last measurement of them (engine_tuning.py: ``tuning``, ``tuning_summary``, and ``tune``, a run's
progress).

``suggested_keep_alive`` is an hour when the recommended size needs at most ``ROOMY_SHARE`` of that memory
(keeping it loaded costs little there, and loading it again makes the next question wait half a minute),
else Ollama's 5 minutes. The memory saver stays off by default: measured on the maintainer's computer on
2026-11-30, it changed neither speed nor CPU (llama.cpp turns flash attention on by itself), only halving
the cache's memory for a little quality, which matters only where memory is short.

Setup (local_chat.py ``StarterJob``) uses ``recommended`` for a model it has just downloaded, and
``suggested_keep_alive`` when it creates the engine. Everything
here runs on the caller's thread; each server is asked with a ``TIMEOUT``-second limit.
"""

from __future__ import annotations

import json
import os
import math
from typing import TYPE_CHECKING, Any
from urllib.request import Request

from . import local_chat, setup_options, system_monitor
from .network import same_origin, urlopen

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

GIB = 1024 ** 3
CHOICES = (8192, 16384, 24576, 32768, 49152, 65536, 98304, 131072, 196608, 262144)
SPEED_CAP = 65536
Q8_FACTOR = 34 / 64  # an 8-bit cache stores 32 numbers in 34 bytes instead of 64
GENERIC_LEVELS = ["off", "low", "medium", "high"]
OVERHEAD = int(1.5 * GIB)  # the engine's own buffers, beyond weights and cache
MARGIN = 2 * GIB  # left for the desktop and other programs
# A model whose recommended size needs at most this share of the memory the computer can give it is kept
# loaded for an hour after a reply (``suggested_keep_alive``); otherwise Ollama's 5 minutes, freeing it sooner.
ROOMY_SHARE = 0.5
TIMEOUT = 10
RESTART_SECONDS = 60  # how long a change waits for the engine to answer again before putting the old settings back


class EngineError(ValueError):
    """A setting cannot be read or changed; the message says why."""


def _ask(endpoint: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    request = Request(endpoint + path, data=json.dumps(body).encode() if body is not None else None,
                      headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    with urlopen(request, timeout=TIMEOUT) as response:
        return json.load(response)


def cache_bytes_per_token(info: dict[str, Any]) -> int:
    """Attention-cache bytes per token of context, from the engine's ``model_info``; 0 when unknown."""
    arch = info.get("general.architecture")
    if not arch:
        return 0

    def value(key: str) -> Any:
        found = info.get(f"{arch}.{key}")
        return max(found) if isinstance(found, list) and found else found

    layers, heads, kv_heads = value("block_count"), value("attention.head_count"), value("attention.head_count_kv")
    if not (isinstance(layers, int) and layers > 0):
        return 0
    kv_heads = kv_heads if isinstance(kv_heads, int) and kv_heads > 0 else heads
    key = value("attention.key_length")
    if not isinstance(key, int) and isinstance(value("embedding_length"), int) and isinstance(heads, int) and heads:
        key = value("embedding_length") // heads
    if not (isinstance(kv_heads, int) and isinstance(key, int)):
        return 0
    val = value("attention.value_length")
    val = val if isinstance(val, int) else key
    interval = value("full_attention_interval")
    full_layers = math.ceil(layers / interval) if isinstance(interval, int) and interval > 1 else layers
    return full_layers * kv_heads * (key + val) * 2


def available_memory() -> int:
    """Bytes this computer can give the engine: the GPU's usable memory, or else its free RAM."""
    available = system_monitor.memory_info().get("MemAvailable", 0)
    _, budget, *_ = setup_options.gpu_plan(system_monitor.gpu_info(for_setup=True), available)
    return int(budget) if budget else int(available)


def plan(endpoint: str, model: str, engine: dict[str, Any], memory: int | None = None) -> dict[str, Any]:
    """``{"current", "max", "weights_gib", "memory_gib", "choices": [{"tokens", "memory_gib", "fits"}],
    "recommended", "suggested_keep_alive", "keep_alive", "memory_saver"}`` for ``model`` on the engine at
    ``endpoint`` with its
    settings ``engine`` (local_chat.py ``engine_settings``)."""
    current = engine["context"]
    try:
        shown = _ask(endpoint, "/api/show", {"model": model})
        tags = _ask(endpoint, "/api/tags")
    except (OSError, ValueError) as error:
        raise EngineError(f"The local chat engine did not answer: {error}") from error
    info = shown.get("model_info") or {}
    arch = info.get("general.architecture", "")
    limit = info.get(f"{arch}.context_length")
    limit = limit if isinstance(limit, int) and limit > 0 else max(CHOICES)
    weights = next((item.get("size", 0) for item in tags.get("models", []) if model in (item.get("name"), item.get("model"))), 0)
    per_token = cache_bytes_per_token(info) * (Q8_FACTOR if engine.get("memory_saver") else 1)
    memory = available_memory() if memory is None else memory
    choices = []
    for tokens in sorted({*(size for size in CHOICES if size <= limit), current}):
        needed = weights + OVERHEAD + per_token * tokens if per_token and weights else 0
        choices.append({"tokens": tokens, "memory_gib": round(needed / GIB, 1) if needed else None,
                        "fits": not needed or needed + MARGIN <= memory})
    fitting = [choice["tokens"] for choice in choices if choice["fits"] and choice["memory_gib"] is not None]
    recommended = max((tokens for tokens in fitting if tokens <= SPEED_CAP), default=current if not fitting else min(fitting))
    chosen = next((choice for choice in choices if choice["tokens"] == recommended), None)
    roomy = bool(chosen and chosen["memory_gib"] and chosen["memory_gib"] * GIB <= memory * ROOMY_SHARE)
    return {"current": current, "keep_alive": engine.get("keep_alive", "5m"), "memory_saver": bool(engine.get("memory_saver")),
            "max": limit, "weights_gib": round(weights / GIB, 1), "memory_gib": round(memory / GIB, 1),
            "choices": choices, "recommended": recommended, "suggested_keep_alive": "1h" if roomy else "5m"}


def served_models(settings: dict[str, Any], endpoint: str) -> list[str]:
    """The names of the models the engine at ``endpoint`` serves."""
    return [name for name, model in settings.get("models", {}).items()
            if same_origin(model.get("base_url", ""), endpoint)]


def for_model(server: "AssistantServer", name: str) -> dict[str, Any]:
    """``plan`` for a model on Happy Bot's engine; raises ``EngineError`` for any other model."""
    endpoint = local_chat.endpoint(server.unit_dir)
    model = server.settings.get("models", {}).get(name)
    if not endpoint or not model or name not in served_models(server.settings, endpoint):
        raise EngineError("Only models on Happy Bot's own local chat engine have engine settings.")
    engine = local_chat.engine_settings(server.unit_dir)
    from . import engine_tuning
    found = engine_tuning.record(server.settings)
    return {**plan(endpoint, model["model"], engine), "threads": engine["threads"], "backend": engine["backend"],
            "loaded": local_chat.model_loaded(endpoint, model["model"]),
            "cpu_threads": os.cpu_count() or 1,
            "tuning": found, "tuning_summary": engine_tuning.summary(found) if found else "",
            "tune": server.engine_tuning.status()}


def apply(server: "AssistantServer", context: Any = None, keep_alive: Any = None, memory_saver: Any = None) -> dict[str, Any]:
    """Change the engine's settings (those given); restarts a running engine. A new context size is used
    for every model the engine serves."""
    if context is not None and (not isinstance(context, int) or isinstance(context, bool)
                                or not 4096 <= context <= 1_048_576 or context % 1024):
        raise EngineError("Choose a context size from the list.")
    if keep_alive is not None and keep_alive not in local_chat.KEEP_ALIVE:
        raise EngineError("Choose how long the model stays loaded from the list.")
    if memory_saver is not None and not isinstance(memory_saver, bool):
        raise EngineError("The memory saver is on or off.")
    if context is None and keep_alive is None and memory_saver is None:
        raise EngineError("Nothing to change.")
    endpoint = local_chat.endpoint(server.unit_dir)
    if not endpoint:
        raise EngineError("Happy Bot's local chat engine is not set up.")
    previous = local_chat.engine_settings(server.unit_dir)
    running = local_chat.pause(server.unit_dir)
    local_chat.write_engine(server.unit_dir, running, context=context, keep_alive=keep_alive, memory_saver=memory_saver)
    if running and not local_chat.answering(endpoint, RESTART_SECONDS):
        # It did not come back with these settings: put the previous ones back rather than leave chat broken.
        local_chat.pause(server.unit_dir)
        local_chat.write_engine(server.unit_dir, True, **previous)
        local_chat.answering(endpoint, RESTART_SECONDS)
        raise EngineError("The engine did not start again with that change, so the previous settings were put back.")
    if context is not None:
        def change(settings: dict[str, Any]) -> None:
            for name in served_models(settings, endpoint):
                settings["models"][name]["context_window"] = context

        server.mutate_settings(change)
    warmup = getattr(server, "engine_warmup", None)
    if running and warmup is not None:
        warmup.last = ""  # the engine forgot what it read; read the instructions and tools again ahead
        warmup.request()
    said = []
    if context is not None:
        said.append(f"The context size is now {context:,} tokens.")
    if keep_alive is not None:
        said.append({"5m": "Models are freed 5 minutes after a reply.", "1h": "Models stay loaded for an hour after a reply.",
                     "-1": "Models stay loaded.", "0": "Models are freed right after each reply."}[keep_alive])
    if memory_saver is not None:
        said.append("The memory saver is on." if memory_saver else "The memory saver is off.")
    return {"ok": True, "restarted": running,
            "message": " ".join(said) + (" The engine restarted with it." if running else "")}


def thinking_levels(model: dict[str, Any]) -> dict[str, Any]:
    """``{"levels", "default", "known"}``: the thinking levels ``model`` offers ("off" first when it can stop
    thinking). ``known`` is false when they could not be read and ``GENERIC_LEVELS`` are given."""
    from .network import is_private_model, origin

    where = origin(str(model.get("base_url") or ""))
    if where and is_private_model(model):
        root = f"{where[0]}://{where[1]}:{where[2]}"
        try:
            thinking = _ask(root, "/api/show", {"model": model.get("model", "")}).get("thinking") or {}
        except (OSError, ValueError):
            thinking = {}
        values = thinking.get("values")
        if isinstance(values, list) and values:
            levels = ["off" if value is False else str(value) for value in values if value is not True]
            default = thinking.get("default")
            return {"levels": levels, "default": "off" if default is False else str(default or ""), "known": True}
    return {"levels": list(GENERIC_LEVELS), "default": "", "known": False}
