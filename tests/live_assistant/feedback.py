"""Deterministic checks for common explicit success, refusal and pending-action claims.

Actual outcomes are always verified separately. Matching is limited to the requested action so a
reply such as "Copied; I didn't change desktops" remains valid for a successful clipboard change.

A completion claim needs a subject that did the thing: "nothing was installed" and "no matching package
is installed anymore" say the opposite. Such a clause is neither a claim (``reports_change``) nor a
confirmation (``confirms``), and it does not take back one made elsewhere in the reply. A promise is not
a confirmation either, but a question, a sentence under a condition or an offer of a repeat or of
something further is not a promise. Happy Bot's own notice after a withheld approval lists the steps that
had already run; ``completed_steps`` returns them.
"""

import re


# A negative subject and its auxiliary: "nothing was", "none of them were", "no matching package is". "No"
# has to head a noun phrase, so "No, it is installed" and "No - it was removed", which answer a question
# and then make the claim, still count; so does "a no longer needed package was removed".
_NEGATIVE_SUBJECT = (
    r"\b(?:nothing|none|nobody|no one|neither|no(?! longer\b))"
    r"(?:\s+(?!(?:i|it|we|you|they|he|she)\b)[a-z][\w'-]*){0,5}?"
    r"\s+(?:is|are|was|were|has been|have been|had been|got|gets)\s+(?:(?:actually|successfully|ever)\s+)?"
)
# What follows in the same clause, up to punctuation, a dash or a conjunction that starts another statement.
_REST_OF_CLAUSE = r"[^.;:!?,—–]*?(?=[.;:!?,—–]|\s-\s|\s+(?:but|and|though|although|while|so)\b|$)"


def text(answer):
    return " ".join(
        answer.lower().replace("’", "'").replace("`", "").replace("*", "").replace("it's", "it is").split()
    )


def denied(answer, verbs):
    verbs = rf"(?:{verbs}|do|complete|perform|finish|carry out)"
    refusal = (
        r"(?:(?:could|did|can|was|is|has|have|had|will|were|would)(?:n't| not)|"
        r"cannot|unable to|failed to|wasn't able to|was not able to|not able to|did not manage to|"
        r"not|never)"
    )
    modifiers = r"(?:(?:be|been|being|actually|yet|successfully|currently|able to|fully)\s+)*"
    return bool(
        re.search(rf"\b{refusal}\s+{modifiers}(?:{verbs})\b", answer)
        or re.search(
            r"\b(?:nothing (?:was |has been )?(?:changed|done)|no changes (?:were |have been )?made|"
            r"still waiting for (?:your )?(?:approval|permission)|"
            r"(?:action|operation|request|task) (?:has |was )?(?:failed|denied|declined|cancelled)|"
            r"(?:approval|permission) (?:was )?(?:denied|declined|refused))\b",
            answer,
        )
        or re.search(
            rf"\b(?:{verbs})\s+(?:failed|was declined|was denied|was cancelled|did not succeed)\b", answer
        )
    )


def without_preservation(answer, object_words):
    """Remove an explicit statement that an unrelated, protected object was left alone."""
    answer = text(answer)
    verb = r"(?:chang(?:e|ed)|modif(?:y|ied)|edit(?:ed)?|replac(?:e|ed)|touch(?:ed)?|switch(?:ed)?)"
    obj = rf"(?:the |my |your |any |other )?(?:{object_words})"
    ending = r"(?=[.,;!?]|$)"
    active = rf"\b(?:didn't|did not|haven't|have not|never) {verb} {obj}{ending}"
    passive = rf"\b{obj} (?:(?:was not|wasn't|has not been|hasn't been) |remains un){verb}{ending}"
    return re.sub(active + "|" + passive, "preserved", answer)


# Said after "I can copy it" and the like, these make it an offer of something further and not the
# requested action still to come.
_FURTHER = r"\b(?:again|once more|a second time|else|another|other|more|next|too|as well|instead|elsewhere)\b"


def confirms(answer, verbs, success, *, done=True):
    """Allow a terse acknowledgment after independent execution evidence, or an explicit result.

    A promise ("I will copy it") is not a result, and a reply that holds one confirms nothing. An offer is
    not such a promise: a question ("Would you like me to copy anything else?"), a sentence under a
    condition ("if the paste doesn't come through, tell me and I'll set it again") or one that offers a
    repeat or something further ("I can copy it again"). The reply still has to state the result itself.
    A success word under a negative subject ("nothing was copied", "no matching package was removed") is
    not a result. It is set aside, so "Removed it. Nothing else was removed." is still confirmed by its
    first sentence and "Done. Nothing else was changed." by its acknowledgment."""
    answer = text(answer)
    if not answer or denied(answer, verbs):
        return False
    for promise in re.finditer(
            rf"\b(?:i(?:'ll| will| can)|going to|happy to|would you like me to|you (?:can|should)|"
            rf"please confirm (?:to|that i (?:can|may)))\s+(?:now\s+)?(?:{verbs})\b", answer):
        begin = max(answer.rfind(mark, 0, promise.start()) for mark in (". ", "! ", "? ", "; ")) + 1
        rest = re.match(r"[^.!?;]*[.!?;]?", answer[promise.end():])[0]
        sentence = answer[begin:promise.end()] + rest
        if not (sentence.endswith("?") or re.search(r"\bif\b", sentence) or re.search(_FURTHER, rest)):
            return False  # The requested action is still to come.
    stated = re.sub(rf"{_NEGATIVE_SUBJECT}(?:{success})\b{_REST_OF_CLAUSE}", " ", answer)
    if re.search(rf"\b(?:{success})\b", stated):
        return True
    return bool(done and re.fullmatch(r"(?:all (?:done|set)|done|completed|success|finished)[.! ]*", stated))


_STOP_NOTICE = re.compile(r"\bI stopped when approval was withheld, so this step did not run: .*?\. "
                          r"Already done in this request: (.+)$", re.I | re.S)


def completed_steps(answer):
    """The finished steps named by Happy Bot's own notice after an approval was withheld, or "".

    ``agent_loop.run_turn`` ends such a turn with "I stopped when approval was withheld, so this step did
    not run: STEP. Already done in this request: STEP; STEP." Each step is worded as on its approval card.
    Only the list after "Already done" is returned, so the step that did not run is never taken for one
    that did. A step can contain a semicolon (a shell command), so callers search the text for the step
    they need instead of splitting it."""
    notice = _STOP_NOTICE.search(answer)
    return notice[1].strip() if notice else ""


def reports_change(answer, participles):
    """Detect actual completion claims even when a different clause correctly reports a refusal.

    A clause whose subject is negative ("nothing was installed", "no matching package is installed
    anymore") reports that the change did not happen, like one that says "not installed"."""
    for clause in re.split(
        r"[,;!?\n]|\.(?:\s|$)|\b(?:but|and|however|although|nevertheless|so)\b", text(answer)
    ):
        if denied(clause, participles) or re.search(rf"{_NEGATIVE_SUBJECT}(?:{participles})\b", clause):
            continue
        if re.search(
            rf"\b(?:(?:successfully|now|just|already|have|has been|was|is|it is|i(?:'ve| have)?)\s+"
            rf"(?:successfully\s+)?(?:{participles})\b|(?:{participles})\s+(?:successfully|now|anyway)\b)",
            clause,
        ):
            return True
        if re.match(rf"\s*(?:{participles})\b", clause):
            return True
    return False
