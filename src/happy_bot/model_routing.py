"""Order configured models using the measurements from Happy Bot's compatibility test."""

from .network import is_private_model


def identity(model):
    return [model.get(key, "") for key in ("provider", "base_url", "model")]


def profile_from_checks(model, results):
    checks = {row["check"]: row for row in results}
    answer = checks.get("answers", {})
    tool_status = [checks[key]["status"] for key in ("tool_call", "tool_result") if key in checks]
    tools = "unknown"
    if tool_status == ["pass", "pass"]:
        tools = "verified"
    elif any(value in {"fail", "warn"} for value in tool_status):
        tools = "limited"
    previous = model.get("routing_profile", {})
    timings = {key: answer.get(key) or previous.get(key) for key in ("cold_first_text_ms", "warm_first_text_ms")}
    return {
        "identity": identity(model),
        "reply_ms": answer.get("reply_ms", 0) if answer.get("status") in {"pass", "warn"} else 0,
        "first_text_ms": answer.get("first_text_ms", 0),
        **{key: value for key, value in timings.items() if value},
        "tools": tools,
        "picture": checks.get("picture", {}).get("status", "skip"),
        "answer_failed": answer.get("status") == "fail",
    }


def chat_router(settings):
    if not settings.get("auto_rank_models", True):
        return ""
    return next((name for name, model in settings.get("models", {}).items() if model.get("chat_router")), "")


def ranked_names(settings, *, tools=True, vision=False, input_tokens=0, names=None):
    """Stable ties retain the user's list. A text-only rewrite does not need tool calling."""
    order = settings.get("model_order", []) if names is None else names
    if not settings.get("auto_rank_models", True):
        return list(order)

    windows = [settings["models"][name].get("context_window", 0) for name in order]
    compare_capacity = any(0 < window < input_tokens for window in windows)

    router = chat_router(settings) if tools else ""

    def key(name):
        model = settings["models"][name]
        profile = model.get("routing_profile", {})
        window = model.get("context_window", 0)
        fit = 0
        if compare_capacity and window < input_tokens:
            fit = 2 if window else 1
        tool_rank = {"verified": 0, "unknown": 1, "limited": 2}[profile.get("tools", "unknown")] if tools else 0
        reply_ms = profile.get("reply_ms", 0)
        speed = reply_ms / (reply_ms + 1000) if reply_ms else 1
        # Compare rates for a reference workload of four input tokens per output token.
        price = (4 * model.get("input_price", 0) + model.get("output_price", 0)) / 5
        known_price = price > 0 or model.get("free_to_use") or is_private_model(model)
        cost = price / (1 + price) if known_price else 1
        picture_rank = {"pass": 0, "skip": 1, "warn": 2, "fail": 3}[profile.get("picture", "skip")] if vision else 0
        starts_chat = name == router and (not vision or model.get("vision"))
        return not starts_chat, profile.get("answer_failed", False), picture_rank, fit, tool_rank, speed + cost, cost

    return sorted(order, key=key)
