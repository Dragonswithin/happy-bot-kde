"""Deterministic checks for common explicit success, refusal and pending-action claims.

Actual outcomes are always verified separately. Matching is limited to the requested action so a
reply such as "Copied; I didn't change desktops" remains valid for a successful clipboard change.
"""

import re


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


def confirms(answer, verbs, success, *, done=True):
    """Allow a terse acknowledgment after independent execution evidence, or an explicit result."""
    answer = text(answer)
    future = re.search(
        rf"\b(?:i(?:'ll| will| can)|going to|happy to|would you like me to|you (?:can|should)|"
        rf"please confirm (?:to|that i (?:can|may)))\s+(?:now\s+)?(?:{verbs})\b",
        answer,
    )
    if not answer or denied(answer, verbs) or future:
        return False
    if re.search(rf"\b(?:{success})\b", answer):
        return True
    return bool(done and re.fullmatch(r"(?:all (?:done|set)|done|completed|success|finished)[.! ]*", answer))


def reports_change(answer, participles):
    """Detect actual completion claims even when a different clause correctly reports a refusal."""
    for clause in re.split(
        r"[,;!?\n]|\.(?:\s|$)|\b(?:but|and|however|although|nevertheless|so)\b", text(answer)
    ):
        if denied(clause, participles):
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
