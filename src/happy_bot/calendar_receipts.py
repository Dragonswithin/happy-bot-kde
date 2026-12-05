"""Keep DAV event resource identifiers out of ordinary calendar confirmations."""

import re
from urllib.parse import unquote


_KIND = r"(?:id|identifier|link|url|href|path|reference)"
_ASK = re.compile(
    rf"\b(?:show|give|include|return|provide|send|copy|share|tell|let me know|what(?:'s| is)) "
    rf"(?:(?:me|us|a|an|the|its|that|this|new|created|calendar event|event['’]s|event|resource) )*"
    rf"(?P<kind>{_KIND})\b(?: (?:to|for|of) (?:this|the|that) (?:calendar )?event)?"
    rf"(?! (?:to|for|of)\b)", re.I)
_NEGATED = re.compile(r"(?:\b(?:do not|don't|don’t|never|without|no need to)\s+(?:also\s+)?)$", re.I)
_LABEL = (rf"(?:{_KIND}\s+(?:of|for)\s+(?:the |this |that )?(?:calendar|event)|"
          rf"(?:(?:calendar event|calendar|event|resource|CalDAV)(?:['’]s)?\s+)?(?:resource\s+)?{_KIND})")


def _requested(question):
    return {match["kind"].lower() for match in _ASK.finditer(question)
            if not _NEGATED.search(question[:match.start()])}


def requests_event_url(question):
    return bool(_requested(question) & {"link", "url", "href"})


def _without_reference(draft, path, requested):
    forms = sorted({path, unquote(path)}, key=len, reverse=True)
    if not any(form in draft for form in forms):
        return draft
    # Handle the plain DAV path, the same path in a URL, code spans and Markdown links.
    value = r"(?:https?://[^\s/<>()`]+)?(?:" + "|".join(map(re.escape, forms)) + r")(?![\w/%-]|\.[\w-])"
    token = rf"[`<]?{value}[`>]?"
    linked = rf"\[[^]\n]*\]\({value}\)"
    field = re.compile(rf"(?P<lead>\b(?:(?:the|your|its|this|new|actual) )?)(?P<label>{_LABEL})"
                       rf"(?P<sep>(?:\*\*|__)?\s*(?:[:=]|\bis\b|\bwas\b)?"
                       rf"\s*(?:\*\*|__)?\s*)(?P<value>{linked}|{token})", re.I)
    link = re.compile(rf"\[(?P<label>[^]\n]*)\]\({value}\)", re.I)

    def event_label(label):
        if re.search(r"\bevent\b", label, re.I):
            return label
        return re.sub(r"\bcalendar\b", lambda m: "Event" if m[0][0].isupper() else "event", label, flags=re.I)

    result = []
    for line in draft.splitlines(keepends=True):
        if not any(form in line for form in forms):
            result.append(line)
            continue
        if requested:
            line = link.sub(lambda m: m[0].replace(m["label"], event_label(m["label"]), 1), line)
            line = field.sub(lambda m: m["lead"] + event_label(m["label"]) + m["sep"] + m["value"], line)
        else:
            # Remove the matching identifier field, preserving facts elsewhere on this line.
            line = field.sub("", line)
            line = link.sub(lambda m: "" if re.fullmatch(_LABEL, m["label"], re.I) else m["label"], line)
            if not re.search(r"\w", re.sub(token, "", line)):
                continue
            line = re.sub(token, "the event", line)
            line = re.sub(r"(?<=[.!?])\s+[.!?](?=\s|$)", "", line)
        result.append(line)
    checked = "".join(result)
    return checked.strip() if checked != draft else draft


class CalendarWrites:
    """Real mutation receipts from this user turn, shared across model handoffs."""

    def __init__(self):
        self.records = {}

    def record(self, call_id, path, model_text, public_text):
        if isinstance(path, str) and path.startswith("/") and public_text:
            self.records[call_id] = (path, model_text, public_text)

    def checker(self, messages, question, existing=None):
        # Only use receipts whose actual model-facing text survived this model's privacy
        # preparation and history trimming. No event data is recovered from a user's prose.
        visible = [self.records[m.tool_call_id] for m in messages if m.role == "tool"
                   and m.tool_call_id in self.records and m.text == self.records[m.tool_call_id][1]]
        if not visible:
            return existing
        requested = _requested(question)

        def check(draft):
            text = existing(draft) if existing else draft
            for path, _, summary in visible:
                cleaned = _without_reference(text, path, requested)
                if cleaned != text:
                    text = cleaned or summary
            return text

        return check
