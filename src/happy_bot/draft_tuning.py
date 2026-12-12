"""Tuning how far ahead Happy Bot's local chat engine drafts each reply, for models that draft (MTP).

Some models carry their own drafting layers (multi-token prediction): while the model writes, a cheap
pass guesses the next few tokens and one full pass checks them all, so each accepted guess saves a full
pass. Ollama runs this as llama-server's ``draft-mtp`` with ``draft_num_predict`` tokens drafted per step
(the model's parameter; 0 turns drafting off). Each extra drafted token costs another sequential pass
whether or not it is accepted, and later guesses are accepted far less often, so the best length depends
on the model, the GPU and the kind of text written. Measured on the maintainer's computer on 2026-12-07
(qwen4 35B-A3B on a Radeon 8060S): the package's 4 gave 55 tokens a second, 2 gave 68 to 72, 1 gave 66,
with positions 3 and 4 accepted 11% and 2% of the time. The length changes only speed: every drafted
token is checked by the model itself, so replies are the same as without drafting.

``supported`` tells from ``/api/show`` whether a model drafts (its ``draft_num_predict`` parameter, or
drafting layers in its metadata). ``measure`` loads the model with each length in ``LENGTHS`` (Ollama's
``draft_num_predict`` option restarts its llama-server, like ``num_thread``) and times ``PROMPTS``, which
are like Happy Bot's replies (prose, a list, code, tool-call JSON), with the model's own sampling and a
fixed seed: greedy decoding would accept more guesses than a chat does and favour longer drafts.
``choose`` keeps the fastest, or a shorter length within ``TOLERANCE`` of it (a tie: less GPU work for the
same speed); the margin is narrower than the threads' because here the speed is the point (live on
2026-12-07, 1 token came within 5% of 2 in one run but was 9% slower over twelve replies), and ``apply`` saves it as the model's parameter (``/api/create`` from the model itself,
which keeps its other parameters), so chats, which cannot pass Ollama options through ``/v1``, use it.

engine_tuning.py ``TuneJob`` calls ``tune`` after choosing the backend and threads, on the engine
restarted with them; ``check`` raises ``engine_tuning.Stopped`` when a chat starts, and nothing is saved
until every length was measured. Blocking HTTP to the engine; run it off the request threads.
"""

from __future__ import annotations

import json
from typing import Any, Callable
from urllib.request import Request

from .network import urlopen

PARAMETER = "draft_num_predict"
LENGTHS = (0, 1, 2, 3, 4)  # 0 is drafting off
OUTPUT_TOKENS = 160  # per prompt: long enough for drafting to settle
REQUEST_SECONDS = 600
SEED = 1
TOLERANCE = 0.02  # lengths this close to the fastest count as a tie
PROMPTS = (
    "Explain in two short paragraphs how a heat pump warms a house in winter.",
    "List eight practical tips for keeping a laptop cool, one line each.",
    "Write a Python function that returns the weekday name of an ISO 8601 date, with a docstring.",
    'Reply with only JSON: {"name": "find_files", "arguments": {...}} to find PDF files about taxes from 2025.',
)


def _post(endpoint: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
    request = Request(endpoint + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=REQUEST_SECONDS) as response:
        return json.load(response)


def current(shown: dict[str, Any]) -> int | None:
    """The model's ``draft_num_predict`` from an ``/api/show`` reply, or None when it sets none."""
    for line in str(shown.get("parameters") or "").splitlines():
        name, _, value = line.strip().partition(" ")
        if name == PARAMETER:
            try:
                return int(value.strip())
            except ValueError:
                return None
    return None


def supported(shown: dict[str, Any]) -> bool:
    """Whether the model drafts: it sets ``draft_num_predict``, or its metadata has drafting layers."""
    if current(shown) is not None:
        return True
    return any(key.endswith("nextn_predict_layers") and value for key, value in (shown.get("model_info") or {}).items())


def measure(endpoint: str, model: str, length: int, check: Callable[[], None]) -> dict[str, Any]:
    """Writing speed with ``length`` drafted tokens: all of ``PROMPTS``' tokens over their writing time."""
    options = {PARAMETER: length, "seed": SEED}
    _post(endpoint, "/api/generate", {"model": model, "prompt": "hi", "stream": False, "think": False,
                                       "options": {**options, "num_predict": 1}})  # loads it with this length
    tokens, seconds = 0, 0.0
    for prompt in PROMPTS:
        check()
        reply = _post(endpoint, "/api/generate", {"model": model, "prompt": prompt, "stream": False, "think": False,
                                                   "options": {**options, "num_predict": OUTPUT_TOKENS}})
        tokens += reply["eval_count"]
        seconds += reply["eval_duration"] / 1e9
    return {"length": length, "write_per_second": round(tokens / max(seconds, 1e-9), 1)}


def choose(results: list[dict[str, Any]], tolerance: float = TOLERANCE) -> dict[str, Any]:
    """The shortest length whose writing speed is within ``tolerance`` of the fastest."""
    fastest = max(result["write_per_second"] for result in results)
    near = [result for result in results if result["write_per_second"] >= fastest * (1 - tolerance)]
    return min(near, key=lambda result: result["length"])


def apply(endpoint: str, model: str, length: int) -> None:
    """Save ``length`` as the model's ``draft_num_predict``; its other parameters stay."""
    reply = _post(endpoint, "/api/create", {"model": model, "from": model, "parameters": {PARAMETER: length},
                                            "stream": False})
    if reply.get("status") != "success":
        raise ValueError(f"the engine did not save the drafting length: {reply.get('error') or reply}")


def tune(endpoint: str, model: str, check: Callable[[], None], progress: Callable[[str], None]) -> dict[str, Any] | None:
    """Measure every length, save the best on the model, and return ``{"length", "previous", "results"}``;
    None when the model does not draft."""
    shown = _post(endpoint, "/api/show", {"model": model})
    if not supported(shown):
        return None
    results = []
    for length in LENGTHS:
        check()
        progress("Measuring drafting turned off" if length == 0
                 else f"Measuring drafting {length} token{'s' if length > 1 else ''} ahead")
        results.append(measure(endpoint, model, length, check))
    chosen = choose(results)
    previous = current(shown)
    if chosen["length"] != previous:
        apply(endpoint, model, chosen["length"])
    return {"length": chosen["length"], "previous": previous, "results": results}


def summary(found: dict[str, Any]) -> str:
    """One sentence on a drafting tuning, for the user."""
    by_length = {item["length"]: item["write_per_second"] for item in found["results"]}
    chosen = by_length[found["length"]]
    text = ("Drafting ahead is off, the fastest here" if found["length"] == 0
            else f"It drafts {found['length']} token{'s' if found['length'] > 1 else ''} ahead "
                 f"({chosen:g} tokens a second)")
    previous = found.get("previous")
    if previous is not None and previous != found["length"] and by_length.get(previous):
        faster = round(100 * (chosen / by_length[previous] - 1))
        if faster > 0:
            text += f", {faster}% faster than the model's own setting of {previous}"
    return text + "."
