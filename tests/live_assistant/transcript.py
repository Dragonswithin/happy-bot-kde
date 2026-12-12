"""Public request and reply evidence for conversations in the isolated acceptance fixtures."""

FIXTURE_RECEIPT_TOOLS = {
    "services": {"list_mail", "read_mail", "agenda", "add_event", "change_event", "delete_event", "git_summary",
                 "git_diff", "run_command", "run_in_terminal", "research_web", "read_web_page"},
    "workspace-real": {"run_in_terminal"},
    "guest": {"run_in_terminal", "search_software"},
}

_PUBLIC_FIELDS = {
    "ask_started": ("prompt",),
    "fixture_mail_draft": ("text",),
    "start": ("model", "tools"),
    "text_delta": ("text", "source_check"),
    "tool_call": ("id", "name", "arguments", "risk", "origin"),
    "tool_result": ("id", "name", "ok", "reason", "repeat_count", "show_text"),
    "approval_required": ("id", "call_id", "risk", "tool"),
    "approval_resolved": ("id", "decision"),
    "notice": ("message",),
    "done": ("model", "stop"),
    "error": ("message",),
}


def matched_receipts(calls, results, *, include_errors=False):
    """Pair calls with their outcomes. Old rows without IDs must be unambiguous by name."""
    for result in results:
        if not include_errors and not result['ok']:
            continue
        matches = [c for c in calls if c['name'] == result['name'] and c.get('id') == result.get('id')]
        if len(matches) == 1 and (result.get('id') or sum(r['name'] == result['name'] for r in results) == 1):
            yield matches[0], result


def turn_evidence(evidence, final=""):
    calls, results = evidence.get("calls", []), evidence.get("results", [])
    turns = evidence.get("chat_turns") or [{}]
    for index, turn in enumerate(turns):
        last = index == len(turns) - 1
        if "call_indices" in turn and "result_indices" in turn:
            receipts = matched_receipts([calls[i] for i in turn["call_indices"]], [results[i] for i in turn["result_indices"]])
        else:
            # Legacy receipts have no turn boundaries. They can support the final reply only.
            receipts = matched_receipts(calls, results) if last else ()
        yield turn.get("answer") or turn.get("partial_text") or (final if last else ""), receipts


def public_event(event, *, service_results=False):
    """Persist only the public fixture fields needed by the evidence and timeout graders."""
    kind = event["type"]
    if kind not in _PUBLIC_FIELDS:
        return None
    public = {key: event[key] for key in ("type", "seconds", *_PUBLIC_FIELDS[kind]) if key in event}
    if kind == "tool_result":
        if service_results:
            public["text"] = event.get("text", "")
        if (event.get("card") or {}).get("kind") == "choices":
            public["card"] = {"kind": "choices"}
    return public


# Tools offered after an answer (happy_bot.tools.choices ``suggest_next``): the model writes its answer and then
# calls one in the same message, so the answer comes before its result.
FOLLOW_UP_TOOLS = {"suggest_next"}


def final_answer(events):
    """Text from the last assistant message after the final tool result, excluding tool output and thinking.
    A follow-up's result (``FOLLOW_UP_TOOLS``) does not end the answer: the text before it is the answer."""
    last_tool = max((i for i, event in enumerate(events)
                     if event["type"] == "tool_result" and event.get("name") not in FOLLOW_UP_TOOLS), default=-1)
    return "".join(event["text"] for event in events[last_tool + 1:] if event["type"] == "text_delta").strip()


def _requests(records):
    boundary = "ask_started" if any(event["type"] == "ask_started" for event in records) else "start"
    prompt, events = None, []
    opened = False
    for event in records:
        if event["type"] == boundary:
            if opened or events:
                yield prompt, events
            prompt, events = event.get("prompt"), []
            opened = True
        elif event["type"] != "thinking":
            events.append(event)
    if opened or events:
        yield prompt, events


def chat_turns(records):
    turns = []
    call_index = result_index = 0
    for prompt, events in _requests(records):
        turn = {"prompt": prompt, "first_text_seconds": None, "stop": "incomplete",
                "call_indices": [], "result_indices": []}
        for event in events:
            kind = event["type"]
            seconds = event.get("seconds")
            if kind == "tool_call":
                turn["call_indices"].append(call_index)
                call_index += 1
            elif kind == "tool_result":
                turn["result_indices"].append(result_index)
                result_index += 1
            if kind == "text_delta" and event["text"].strip() and turn["first_text_seconds"] is None:
                turn["first_text_seconds"] = seconds
            elif kind == "approval_required" or (kind == "tool_result" and event.get("ok") and
                                                 (event.get("card") or {}).get("kind") == "choices"):
                interaction = "approval" if kind == "approval_required" else "choices"
                turn.setdefault(f"first_{interaction}_seconds", seconds)
                if "interaction" not in turn:
                    turn.update(interaction=interaction, first_interaction_seconds=seconds)
            elif kind in ("done", "error"):
                turn.update(stop=event.get("stop", "error"), end_seconds=seconds)
            if kind == "text_delta" and event.get("source_check"):
                turn["source_check"] = event["source_check"]
            elif kind == "fixture_mail_draft":
                turn.setdefault("corrected_drafts", []).append(event["text"])
        text = final_answer(events)
        if turn["stop"] == "answered":
            turn["answer"] = text
        elif text:
            turn["partial_text"] = text
        turns.append(turn)
    return turns
