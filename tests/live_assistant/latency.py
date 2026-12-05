"""Acceptance timings are measured at the request client, grouped by the scheduled model selection."""

from collections import Counter
import math
import statistics


def _measured(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _chat_sample(turn):
    first = turn.get("first_text_seconds")
    if _measured(first):
        return "chat_text", first
    if turn.get("stop") == "cancelled":
        return "cancelled_without_text", None
    if "first_choices_seconds" in turn and turn.get("stop") == "answered":
        return "interactive_without_text", None
    return ("no_text" if turn.get("stop") not in (None, "incomplete") else "unmeasured"), None


def samples(row, case):
    """Yield (kind, seconds, legacy) without converting old case-level values into per-turn observations."""
    evidence = row.get("evidence", {})
    if evidence.get("entrypoint") == "/selection/rewrite" or case in ("selection-spelling", "selection-shorten"):
        value = row.get("rewrite_response_seconds", row.get("first_response_seconds"))
        yield ("rewrite_response" if _measured(value) else "unmeasured_rewrite"), value, "first_response_seconds" in row
    elif "chat_turns" in evidence:
        if not evidence["chat_turns"]:
            yield "unmeasured", None, False
        for turn in evidence["chat_turns"]:
            kind, value = _chat_sample(turn)
            yield kind, value, False
    else:
        first = evidence.get("first_text_seconds", row.get("first_response_seconds"))
        if _measured(first):
            yield "chat_text", first, True
        elif evidence.get("cancellation_receipts"):
            yield "cancelled_without_text", None, True
        elif evidence.get("cards"):
            yield "interactive_without_text", None, True
        elif "first_text_seconds" in evidence and not evidence.get("answer"):
            yield "no_text", None, True
        else:
            yield "unmeasured", None, "first_text_seconds" in evidence or "first_response_seconds" in row


def summarize(samples):
    counts = Counter(kind for kind, _, _ in samples)
    result = {"counts": dict(counts), "legacy_case_samples": sum(legacy for _, _, legacy in samples)}
    for kind in ("chat_text", "rewrite_response"):
        values = [value for name, value, _ in samples if name == kind]
        result[kind + "_seconds_median"] = round(statistics.median(values), 2) if values else None
    return result
