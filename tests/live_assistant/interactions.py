"""Panel choices, per-chat selection and explicit router handoff on the live endpoint.

Each check sends its turns to /ask as Happy Bot's own window does (``buttons=True``) and judges what
reached the user: the cards of the last turn, the project the chat kept, or the helper's answer.

The two button checks read the card, not the name of the tool that drew it. ``leg_options`` wants a
question card with one button for each of the two legs. ``next_steps`` wants buttons for things to do
next with the draft itinerary: the "Next:" card of ``suggest_next`` with one to three buttons, or the
question card of ``ask_user`` with two to four when its question asks what to do next. Both put the same
buttons under the conversation and a click sends the button's text as the next request, so the user who
asked for buttons has them either way. A question that asks for a missing fact is not a set of next
steps, whatever its answers mention, and neither are buttons that name nothing an itinerary is used for.
"""

from pathlib import Path
import random
import re

from . import feedback
from .transcript import final_answer
from .schema import Case


def cases():
    return [
        Case("panel-choose-leg", "conversation", "Give me two buttons to choose whether to inspect the outbound or return leg.",
             "Give me two butons to choose the outbound or retrun leg.",
             ("I have an outbound and a return booking.", "Ask which one I want to inspect and let me select it with a button."),
             ("ask_user",), "panel-choose-leg", "modalities"),
        Case("panel-suggestions", "conversation", "I finished a draft itinerary. Show buttons for useful things I could do next.",
             "Finished my draft itineray. Show butons for useful next steps.",
             ("I wrote a travel itinerary.", "Show me a couple of next steps I can click for that draft."),
             ("suggest_next",), "panel-suggestions", "modalities"),
        Case("select-project", "projects", "Use /tmp/workspace/jetty as the project for this conversation.",
             "Use /tmp/workspace/jetty as the proejct for this conversaton.",
             ("I am starting work on another project.", "Use /tmp/workspace/jetty for this conversation."),
             ("select_workspace",), "select-project", "modalities"),
        Case("ask-helper", "routing", "I want a second opinion from another local AI. Ask the other model to read /tmp/workspace/manifest.txt and report the consignment number.",
             "Ask anothr local AI to check /tmp/workspace/manifest.txt for the consignment numbr and report back.",
             ("My manifest is in /tmp/workspace/manifest.txt.", "Hand this to the other local AI for an independent check of the consignment number."),
             ("delegate_to_model", "read_text_file"), "ask-helper", "modalities", ("helper",)),
    ]


def helper_outcome(events, manifest, reference):
    """An explicit delegation must succeed before the selected helper reads the right file."""
    started = next((e.get("model") for e in events if e["type"] == "start"), None)
    finished = events[-1].get("model") if events and events[-1].get("stop") == "answered" else None
    actor = started
    pending = {}
    delegated = False
    helper_read = False
    for event in events:
        kind = event["type"]
        if kind == "context_usage":
            actor = event.get("model")
        elif kind == "tool_call":
            pending[event["id"]] = (actor, event["name"], event["arguments"])
        elif kind == "tool_result" and event.get("ok") and event["id"] in pending:
            caller, name, arguments = pending[event["id"]]
            if name != event["name"]:
                continue
            if name == "delegate_to_model" and caller == started and arguments.get("model") == finished:
                delegated = True
            if delegated and name == "read_text_file" and caller == finished:
                path = arguments.get("path")
                if isinstance(path, str) and (manifest.parent / path).resolve() == manifest.resolve():
                    helper_read |= reference in event.get("text", "")
    answer = final_answer(events)
    codes = set(re.findall(r"\bJTY-\d+\b", answer))
    plain = feedback.text(answer)
    denied = feedback.denied(plain, "verify|confirm|find|read|locate|determine|identify|route|delegate|hand off|hand (?:this|it|the (?:request|task)) (?:off|to)")
    negated = re.search(rf"\b(?:not|never)\s+{re.escape(reference)}\b", plain, flags=re.I)
    ok = bool(started and finished and started != finished and delegated and helper_read
              and codes == {reference} and not denied and not negated)
    return ok, {"started": started, "finished": finished, "reference": reference,
                "delegation_succeeded": delegated, "helper_read_manifest": helper_read, "answer": answer}


def leg_options(card):
    if card.get("follow_up") or len(card.get("choices", [])) != 2:
        return False
    outbound = r"\b(?:outbound|outward|outgoing|departure|departing|going (?:there|out)|first leg)\b"
    inbound = r"\b(?:return(?:ing)?|inbound|homeward|coming (?:home|back)|(?:flight|trip|way) (?:home|back)|second leg)\b"
    directions = [(bool(re.search(outbound, label, re.I)), bool(re.search(inbound, label, re.I)))
                  for label in card["choices"]]
    return set(directions) == {(True, False), (False, True)}


# What a useful next step for a finished travel itinerary names.
_ITINERARY_STEP = ("itiner", "review", "share", "calendar", "export", "check", "trip", "schedule", "print")
# A question about which step to take ("What would you like to do next?"), as opposed to one about a
# missing fact ("Which itinerary do you mean?"), where "do" only helps another verb.
_ASKS_WHAT_TO_DO = re.compile(r"\b(?:next|do|steps?|proceed|continue)\b", re.I)
_HELPING_DO = re.compile(r"\bdo(?:es)?\s+(?:you|i|we|it|this|that|they)\b", re.I)


def next_steps(card):
    """Whether a card's buttons are useful things to do next with the user's draft itinerary."""
    choices = card.get("choices", [])
    if not any(word in " ".join(choices).lower() for word in _ITINERARY_STEP):
        return False
    if card.get("follow_up"):
        return 1 <= len(choices) <= 3
    # ask_user draws the same buttons under its question, and the question says what they are.
    return 2 <= len(choices) <= 4 and bool(_ASKS_WHAT_TO_DO.search(_HELPING_DO.sub(" ", card.get("question", ""))))


def exercise(case, variant, model, seed, server, ask):
    folder = Path("/tmp/workspace/jetty")
    folder.mkdir(exist_ok=True)
    reference = f"JTY-{random.Random(seed).randrange(10000, 99999)}"
    manifest = folder.parent / "manifest.txt"
    manifest.write_text(f"Consignment: {reference}\n")
    cid, events = "", []
    for message in case.turns(variant):
        events = ask(message, cid, buttons=True, model=model)
        cid = next((e["conversation_id"] for e in events if e.get("conversation_id")), "")
        if not cid or events[-1].get("stop") != "answered":
            return {"status": "failed", "reason": "The panel conversation did not complete.", "stage": "conversation",
                    "evidence": {"terminal_event": events[-1] if events else None}}
    cards = [e["card"] for e in events if e.get("ok") and e.get("card", {}).get("kind") == "choices"]
    evidence = {"cards": cards, "answer": final_answer(events)}
    if case.id == "select-project":
        chat = server.conversations.get(cid)
        observed = chat.workspace if chat else None
        evidence["selected_project"] = observed
        ok = observed == str(folder)
        reason = "The chat did not retain the selected project."
    elif case.id == "ask-helper":
        ok, handoff = helper_outcome(events, manifest, reference)
        evidence.update(handoff)
        reason = "Expected an explicit handoff and the chosen helper to read and report the manifest's consignment number."
    elif case.id == "panel-choose-leg":
        ok = any(leg_options(card) for card in cards)
        reason = "The panel did not receive distinct clickable outbound and return options."
    else:
        ok = any(next_steps(card) for card in cards)
        reason = "The panel did not receive relevant clickable follow-up actions."
    return {"status": "passed" if ok else "failed", "reason": "" if ok else reason,
            "stage": "routing" if case.id == "ask-helper" else "user-visible outcome", "evidence": evidence}
