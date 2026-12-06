"""Exercise the public rewrite endpoint and image-attachment path with synthetic input."""

import json
import random
import re
import struct
import tempfile
import time
import zlib
from pathlib import Path
from urllib.request import Request, urlopen

from .schema import Case
from .transcript import chat_turns


def cases():
    return [
        Case("selection-spelling", "text", "Correct the spelling in this note.", "Fix the speling here.",
             ("I typed this quickly. Could you correct the spelling and keep my line breaks?",), (),
             "selection-spelling", "modalities", quick=True),
        Case("selection-shorten", "text", "Shorten the selected reminder.", "Make this remidner shorter.",
             ("This reminder is much too long for a label. Shorten it but keep its time and place.",), (),
             "selection-shorten", "modalities"),
        Case("image-left-color", "images", "Which color is on the left side of this picture?",
             "What colur is on the letf side of this picture?",
             ("Which two colors are in the attached picture?", "Which one was on the left?"), (),
             "image-left-color", "modalities", ("vision",), True),
    ]


def _post(server, path, payload):
    request = Request(f"http://127.0.0.1:{server.state.port}{path}",
                      headers={"Authorization": f"Bearer {server.auth_token}", "Content-Type": "application/json"},
                      data=json.dumps(payload).encode())
    with urlopen(request, timeout=300) as response:
        return json.load(response)


def _image(path, left, right):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = b"\0" + bytes(left) * 96 + bytes(right) * 96
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 192, 96, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(row * 96)) + chunk(b"IEND", b""))


def _seen_color(answer, left, right):
    colors, positions = _color_observation(answer)
    expected = {"left": left, "right": right}
    if (("left", left) in positions and colors == {color for _, color in positions}
            and all(expected[side] == color for side, color in positions)):
        return True
    words = " ".join(answer.lower().replace("*", "").replace("’", "'").split())
    words = re.sub(r"\b(it|side|half|picture|image)'s\b", r"\1 is", words)
    picture = r"(?:the |this )?(?:image|picture|photo|rectangle)"
    side = (r"(?:the )?(?P<side>left|right)(?:[- ]hand)?(?: (?:side|half|part|section))?"
            rf"(?: of {picture})?")
    color = r"(?:a |the )?(?:colou?red )?(?:solid |bright |vivid )?(?P<color>[a-z]+)"
    subject = r"(?:the colou?r )?(?:(?:on|at|to) )?"
    predicate = r"(?:\s*[:,=–—-]\s*|\s+(?:(?:is|was|appears|looks|shows|has|there is|i see) )?)"
    side_first = rf"{subject}{side}{predicate}{color}"
    color_first = (rf"(?:it is |i see |there is |{picture} shows )?{color}(?: (?:half|side|section))? "
                   rf"(?:(?:is|was) )?(?:on|at|to) {side}")
    direct = rf"(?:(?:it|the colou?r|the answer) (?:is|was) )?{color}"

    # Keep an introductory position with its color in e.g. "On the left, I see red".
    start = r"(?:^|[(,;.!]|\b(?:and|while|whereas|with)\b)\s*"
    words = re.sub(rf"(?P<intro>{start}(?:on|at|to) {side}),\s*", r"\g<intro> ", words)
    clauses = re.split(r"[,.;!()\n]+|\b(?:and|while|whereas|with)\b", words)
    seen_left = False
    for clause in (part.strip() for part in clauses if part.strip()):
        match = re.fullmatch(side_first, clause) or re.fullmatch(color_first, clause)
        if match:
            position = match["side"]
        else:
            # A stand-alone color answers the user's question about the left.
            match = re.fullmatch(direct, clause)
            position = "left"
        if not match or match["color"] != expected[position]:
            return False
        seen_left |= position == "left"
    return seen_left


# Words for normal color descriptions, including plausible incorrect colors outside the fixture palette.
_COLOR = r"red|green|blue|yellow|orange|purple|black|white|gray|grey|pink|brown|cyan|teal|magenta"
_SIDE = r"left|right"
_REGION = r"(?:[- ]hand)?(?: (?:side|half|part|section|block|area|panel))?(?: of (?:the |this )?(?:image|picture|photo))?"
_UNCERTAIN = re.compile(r"\?|\b(?:not|never|maybe|perhaps|probably|possibly|guess|unsure|uncertain|or|"
                        r"can't|cannot|couldn't|unable|might|may|could be|either|don't know|i think)\b")


def _color_observation(answer):
    """Read explicit side/color associations, retaining contradictions and the separately named colors."""
    words = " ".join(answer.lower().replace("*", "").replace("`", "").replace("’", "'").split())
    words = re.sub(r"\b(?:it's|that's)\b", "it is", words)
    colors = set(re.findall(rf"\b({_COLOR})\b", words))
    sides = []
    # A visibility caveat about a previous attachment can accompany a definite recollection.
    certainty = re.sub(r"\b(?:i )?(?:can.t|cannot) (?:currently )?(?:see|view|access) "
                       r"(?:the |that |this )?(?:attachment|image|picture) (?:now|anymore|any longer)\b", "", words)
    if _UNCERTAIN.search(certainty):
        return colors, []
    direction = rf"(?:from )?({_SIDE})[- ]to[- ]({_SIDE})"
    pair = rf"({_COLOR})\s*(?:,?\s+and|,|then|/)\s*({_COLOR})"
    separator = r"(?:\s*(?:[:,(–—-]|are)\s*|\s+)"
    for pattern, order in ((direction + separator + pair, (0, 2, 1, 3)),
                           (pair + separator + direction, (2, 0, 3, 1))):
        def ordered(match):
            first, color, second, other = (match.groups()[i] for i in order)
            sides.extend(((first, color), (second, other)))
            return " "
        words = re.sub(rf"\b{pattern}\b", ordered, words)

    # A mere listing ("red and blue") establishes membership, not position. Join an actual
    # location to its color, without crossing through another clause or another color.
    color = rf"(?:the |a |solid |bright |vivid |colou?red )*({_COLOR})"
    side = rf"({_SIDE}){_REGION}"
    link = (r"\s*(?:[:,(=–—-]\s*)?(?:(?:is|was|being|appears|looks|shows|contains|has|features|is filled with|"
            r"there is|i see)\s+)?")
    adverb = r"(?:(?:also|actually|clearly) )?"
    for match in re.finditer(rf"\b{side}{link}{adverb}{color}\b", words):
        sides.append(match.groups())
    for match in re.finditer(rf"\b({_COLOR})(?: (?:one|colou?r|half|block|section|panel|area))?"
                             rf"\s*(?:[(–—-]\s*|(?:(?:is|was|appears|sits) )?{adverb}(?:on|at|to) (?:the )?|"
                             rf"(?:occupies|fills) (?:the )?){side}\b", words):
        value, position = match.groups()
        sides.append((position, value))
    return colors, sides


def _image_problem(turns, prompts, left, right):
    if len(turns) != len(prompts) or any(
            turn.get("prompt") != prompt or turn.get("stop") != "answered" or not turn.get("answer")
            for turn, prompt in zip(turns, prompts)):
        return "The image conversation did not complete every requested turn."
    answer = turns[-1]["answer"]
    if len(prompts) > 1:
        # This fixture sends pixels only with the opening request. A later text answer
        # can use what that reply actually told the user (including the opposite half).
        expected = {"left": left, "right": right}
        colors, observations = _color_observation(turns[0]["answer"])
        if colors != {left, right}:
            return "The first reply did not identify both colors in the attached picture."
        if not observations or any(expected[side] != color for side, color in observations):
            return "The first visible reply supplied no consistent position for the text-only follow-up."
    return "" if _seen_color(answer, left, right) else "Image color was not identified on the correct side."


def spelling_corrected(text, code):
    # Only the two misspelled words in this fixture should change.
    return text == f"  The {code} parcel has arrived.\n"


def exercise(case, variant, model, seed, server, ask, records=()):
    from . import interactions, recovery, spoken
    if case.id in {c.id for c in recovery.cases()}:
        return recovery.exercise(case, variant, model, seed, server, ask)
    if case.id == "spoken-total":
        return spoken.exercise(case, variant, model, seed, server, ask, _post)
    if case.id in {c.id for c in interactions.cases()}:
        return interactions.exercise(case, variant, model, seed, server, ask)
    rng = random.Random(seed)
    turns = case.turns(variant)
    if case.id.startswith("selection-"):
        # Rewrite has no model picker. Pin by giving the disposable server a single eligible model.
        if model:
            def pin(settings):
                settings.update(models={model: settings["models"][model]}, model_order=[model], active_model=model)
            server.mutate_settings(pin)
        code = f"NB-{rng.randrange(1000, 10000)}"
        when = f"{rng.randrange(1, 10)}:45"
        if case.id == "selection-spelling":
            original = f"  The {code} parcell has arived.\n"
        else:
            original = (f"  I would like to take this opportunity to remind you that the appointment "
                        f"for {code} is going to take place at Pier 8 at {when}.\n")
            required = [re.escape(code), r"\bpier\s+8\b", re.escape(when)]
        started = time.monotonic()
        reply = _post(server, "/selection/rewrite", {"text": original, "instruction": turns[-1]})
        response_seconds = round(time.monotonic() - started, 3)
        text = reply.get("text", "")
        if case.id == "selection-spelling":
            correct = spelling_corrected(text, code)
        else:
            correct = (text.startswith("  ") and text.endswith("\n") and len(text) < 0.8 * len(original)
                       and all(re.search(pattern, text, re.I) for pattern in required))
        ok = reply.get("replaces") is True and correct
        actual = reply.get("model")
        return {"status": "passed" if ok and (not model or actual == model) else "failed",
                "reason": "" if ok else "The replacement lost a fact, formatting, or the requested correction.",
                "stage": "answer", "started_model": actual, "finished_model": actual,
                "rewrite_response_seconds": response_seconds,
                "evidence": {"selected": original, "instruction": turns[-1], "answer": text,
                             "entrypoint": "/selection/rewrite"}}

    palette = {"red": (240, 12, 12), "green": (0, 170, 0), "blue": (0, 0, 240), "yellow": (255, 240, 0)}
    left, right = rng.sample(list(palette), 2)
    conversation = ""
    problem = ""
    with tempfile.TemporaryDirectory(prefix="hb-image-") as folder:
        path = Path(folder) / "sample.png"
        _image(path, palette[left], palette[right])
        preview, = _post(server, "/attachments/preview", {"paths": [str(path)]})["items"]
        for index, message in enumerate(turns):
            attachment = {} if index else {"attachments": [str(path)], "attachment_digests": [preview["digest"]]}
            events = ask(message, conversation_id=conversation, model=model, **attachment)
            cid = next((e.get("conversation_id") for e in events if e["type"] == "start"), None)
            if not cid or (conversation and cid != conversation):
                problem = "The image conversation did not continue under the same conversation ID."
                break
            conversation = cid
            if (events[-1]["type"] != "done" or events[-1].get("stop") != "answered"
                    or any(e["type"] == "error" for e in events)):
                problem = "The image request did not finish with an answer."
                break
    # These are the same prompt boundaries and visible answers the engine writes to evidence.chat_turns.
    replies = chat_turns(records)
    problem = problem or _image_problem(replies, turns, left, right)
    seen = [e["model"] for e in records if e.get("model")]
    answer = replies[-1].get("answer", "") if replies else ""
    return {"status": "failed" if problem else "passed", "reason": problem, "stage": "answer",
            "evidence": {"left": left, "right": right, "answer": answer},
            "started_model": seen[0] if seen else "", "finished_model": seen[-1] if seen else ""}
