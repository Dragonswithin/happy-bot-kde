"""Token use and money spent on hosted models, per calendar month, with an optional limit per model.

A model entry may carry prices (``input_price`` and ``output_price``, in the
user's currency per million tokens, settings.py; both default to 0 = free,
as for a local model), and for a service with a prompt cache what reading from
and writing to it cost (``cache_read_price``, ``cache_write_price``; default the
input price). After every request ``record`` adds the tokens the
service reported (``TurnEnd`` in ``conversation.py``) and their cost to the
ledger, ``$XDG_DATA_HOME/happy-bot/spend.json`` (0600), kept as one
entry per month and model so it survives restarts but stays small.

Pictures from an online image service (pictures.py) are recorded by their cost alone
(``record_amount``, no tokens) under their own name, ``pictures:<service>:<model>``, and their own cap
is checked by pictures.py.

A model's ``monthly_cap`` (settings.py; 0 = no limit) stops new requests to
that model once its own spending this month reaches it (``over_cap``), and
the request goes on to the next AI in the user's order. Local and unpriced
models are never stopped. ``month_summary`` is what the CLI and the popup show.

The ledger is written under ``_lock``; a damaged file is started afresh.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from .runtime_paths import APP_DIR_NAME, write_private_file

_lock = threading.Lock()


def ledger_path() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    from .feature_locations import file_path
    return file_path("accounting", Path(base) / APP_DIR_NAME / "spend.json")


def _month() -> str:
    return time.strftime("%Y-%m")


def _read(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("expected a map of months")
    return data


def _load(path: Path) -> dict[str, Any]:
    try:
        return _read(path)
    except (OSError, ValueError):
        return {}


def cost(model: dict[str, Any], input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> float:
    """What a request cost. ``cache_read`` and ``cache_write`` are the parts of ``input_tokens`` the service read
    from or wrote to its prompt cache, priced at the model's ``cache_read_price`` and ``cache_write_price``
    (settings.py); a model without them prices them as ordinary input."""
    price_in = float(model.get("input_price", 0))
    uncached = max(0, input_tokens - cache_read - cache_write)
    return (uncached * price_in + cache_read * float(model.get("cache_read_price", price_in))
            + cache_write * float(model.get("cache_write_price", price_in))
            + output_tokens * float(model.get("output_price", 0))) / 1e6


def record(name: str, model: dict[str, Any], input_tokens: int, output_tokens: int, path: Path | None = None,
           cache_read: int = 0, cache_write: int = 0) -> float:
    """Add one request's tokens and cost; returns the cost. The cache counts are parts of ``input_tokens``
    (``cost``) and are kept in the ledger too, so the month shows how much the cache served."""
    target = path or ledger_path()
    spent = cost(model, input_tokens, output_tokens, cache_read, cache_write)
    with _lock:
        data = _load(target)
        entry = data.setdefault(_month(), {}).setdefault(name, {"input_tokens": 0, "output_tokens": 0, "cost": 0.0})
        entry["input_tokens"] += input_tokens
        entry["output_tokens"] += output_tokens
        if cache_read or cache_write:
            entry["cache_read_tokens"] = int(entry.get("cache_read_tokens", 0)) + cache_read
            entry["cache_write_tokens"] = int(entry.get("cache_write_tokens", 0)) + cache_write
        entry["cost"] = round(entry["cost"] + spent, 6)
        months = sorted(data)[-24:]
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private_file(target, json.dumps({month: data[month] for month in months}, indent=1))
    return spent


def record_amount(name: str, amount: float, path: Path | None = None) -> None:
    """Add a cost the service reported (or a fixed price), with no tokens: a picture, for example."""
    target = path or ledger_path()
    with _lock:
        data = _load(target)
        entry = data.setdefault(_month(), {}).setdefault(name, {"input_tokens": 0, "output_tokens": 0, "cost": 0.0})
        entry["cost"] = round(entry["cost"] + float(amount), 6)
        entry["pictures"] = int(entry.get("pictures", 0)) + 1
        months = sorted(data)[-24:]
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private_file(target, json.dumps({month: data[month] for month in months}, indent=1))


def clear_past_usage(path: Path | None = None) -> None:
    """Erase completed calendar months while preserving the ledger used for active spending caps."""
    target = path or ledger_path()
    with _lock:
        try:
            data = _read(target)
        except FileNotFoundError:
            return
        except ValueError as exc:
            raise OSError("Cannot read the model usage ledger.") from exc
        current = _month()
        past = [key for key in data if key < current and re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", key)]
        if past:
            for month in past:
                del data[month]
            write_private_file(target, json.dumps(data, indent=1))


def month_total(path: Path | None = None) -> float:
    with _lock:
        return round(sum(entry.get("cost", 0) for entry in _load(path or ledger_path()).get(_month(), {}).values()), 6)


def month_cost(name: str, path: Path | None = None) -> float:
    """What the model named ``name`` has cost this month."""
    with _lock:
        return round(float(_load(path or ledger_path()).get(_month(), {}).get(name, {}).get("cost", 0)), 6)


def over_cap(name: str, model: dict[str, Any], path: Path | None = None) -> bool:
    """Whether ``model`` must be skipped because its own spending this month reached its ``monthly_cap``."""
    cap = float(model.get("monthly_cap", 0) or 0)
    priced = float(model.get("input_price", 0)) > 0 or float(model.get("output_price", 0)) > 0
    return bool(cap) and priced and month_cost(name, path) >= cap


def month_summary(path: Path | None = None) -> dict[str, Any]:
    with _lock:
        models = _load(path or ledger_path()).get(_month(), {})
    return {"month": _month(), "models": models, "total_cost": round(sum(item.get("cost", 0) for item in models.values()), 4)}
