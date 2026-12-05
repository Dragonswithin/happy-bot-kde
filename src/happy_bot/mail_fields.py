"""Ground a mail search result or an attributed date in an actual mailbox receipt.

Only complete MIME excerpts from read_mail can supply a field. The transcript stores character
ranges and account-bound digests, never another copy of the document. Ordinary answers, including
ones for complex document layouts, remain with the configured model.
"""

from __future__ import annotations

import calendar
import datetime
import hashlib
import json
import re
from dataclasses import dataclass


def account_key(account):
    keys = ("imap_host", "imap_port", "imap_security", "user", "address")
    return json.dumps([account.get(key) for key in keys], ensure_ascii=False)


def _digest(account, excerpt):
    return hashlib.sha256((account + "\0" + excerpt).encode()).hexdigest()


def receipt_spans(result, evidence, envelope=""):
    """Bind the genuine MIME envelope and excerpts to the redacted, size-limited receipt."""
    if not evidence:
        return ()
    account, excerpts = evidence
    headers = [(0, len(envelope), _digest(account, envelope))] if envelope and result.startswith(envelope) else []
    spans = []
    for excerpt in excerpts:
        start = result.find(excerpt)
        if start < 0 or result.find(excerpt, start + 1) >= 0:
            return tuple(headers)
        spans.append((start, len(excerpt), _digest(account, excerpt)))
    return tuple(headers + spans)


_FIELD = re.compile(r"([^\W\d_][\w /'().’–-]{0,60}):(?:\s+(.*)|$)")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_ASK = re.compile(r"^(?:when(?: and where)?|where(?: and when)?|what (?:time|day|date|place|location)"
                  r"(?: and (?:time|day|date|place|location))?) (?:is|are|do|does|will) (.+?)\??$", re.I)
_STOP = set("the a an my our their its your of for on in at we i they you be go meet meeting take place".split())
_ACTION = re.compile(r"\b(?:and|or|then|also|please|add|create|remind|send|book|change|move|"
                     r"compare|calculate|explain|summarize|open|search|check|instead)\b", re.I)
_MONTHS = {word.lower(): month for month in range(1, 13)
           for word in (calendar.month_name[month], calendar.month_abbr[month])}
_MONTHS["sept"] = 9
_MONTH = "(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATES = re.compile(
    rf"\b(?:(?P<iso>\d{{4}}[-/]\d{{1,2}}[-/]\d{{1,2}})|(?P<numeric>\d{{1,2}}[/-]\d{{1,2}}(?:[/-]\d{{2,4}})?)|"
    rf"(?P<month>{_MONTH})\s+(?P<day>{_DAY})|(?P<first>{_DAY})\s+(?P<last>{_MONTH}))"
    r"(?:,?\s+(?P<year>\d{4}))?\b", re.I)
_WEEKDAYS = {word.casefold(): day for day in range(7)
             for word in (calendar.day_name[day], calendar.day_abbr[day])}
_RELATIVE = r"\bon (?:the |your |our )?\w+ (?:day|date)\b|\bon the day of \w+\b"
_OTHER_DAY = re.compile(r"\b(?:" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) +
                        r"|today|tomorrow|yesterday)\b|" + _RELATIVE, re.I)
_GENERIC = {"date", "day", "time", "place", "location", "venue"}
_UNCERTAIN = re.compile(r"\b(?:does(?:n['’]t| not)|did(?:n['’]t| not)|cannot|can['’]t) "
                        r"(?:say|specify|state|confirm|determine|tell|establish|indicate) "
                        r"(?:whether|if|that)\b[^,;.!?]{0,120}$", re.I)


def _dates(text):
    """Calendar dates (with optional years), weekdays and explicit relative day claims."""
    for match in _DATES.finditer(text):
        if match["iso"]:
            year, month, day = map(int, re.split(r"[-/]", match["iso"]))
        elif match["numeric"]:
            numbers = list(map(int, re.split(r"[-/]", match["numeric"])))
            month, day = numbers[:2]
            year = numbers[2] if len(numbers) == 3 else 0
            if 0 < year < 100:
                year += 2000
            if month > 12 >= day:
                month, day = day, month  # unambiguously day first
            elif month != day and max(month, day) <= 12:
                yield ("numeric", month, day, year)  # no locale supplied; only the literal order is supported
                continue
        else:
            month = _MONTHS[(match["month"] or match["last"]).rstrip(".").lower()]
            day = int(re.match(r"\d+", match["day"] or match["first"])[0])
            year = int(match["year"] or 0)
        yield (year, month, day)
    for match in _OTHER_DAY.finditer(text):
        word = match[0].casefold()
        yield _WEEKDAYS.get(word, word)


def _supported(claim, observed):
    if claim in observed:
        return True
    for item in observed:
        if isinstance(item, tuple) and len(item) == 3:
            year, month, day = item
            if isinstance(claim, tuple) and claim[1:] == (month, day) and (not claim[0] or claim[0] == year):
                return True
            if isinstance(claim, int) and year:
                try:
                    if datetime.date(year, month, day).weekday() == claim:
                        return True
                except ValueError:
                    pass
    return False


def _words(text):
    return {s.casefold() for s in _WORD.findall(text)}


def _escape(text):
    # Inline Markdown is presentation only; a filename or extracted field can contain link/format syntax.
    return re.sub(r"([\\`*_{}\[\]()<>#!|])", r"\\\1", text)


@dataclass(frozen=True)
class MailFieldAnswer:
    name: str
    label: str
    quote: str
    other_fields: tuple

    def checked_answer(self, draft):
        dates = set(_dates(self.quote))
        for clause in re.split(r"[\n;]+|(?<=[.!?])\s+|\b(?:but|however|so)\b", draft, flags=re.I):
            unsupported = [date for date in _dates(clause) if not _supported(date, dates)]
            if not unsupported:
                continue
            # A model may also accurately report another field as such, e.g. a separate deadline.
            # Exempt it only when the date belongs to that field and this clause doesn't assign it
            # to the requested event too.
            marker = min(m.start() for pat in (_DATES, _OTHER_DAY) for m in pat.finditer(clause))
            prefix = clause[:marker].lower()
            if len(unsupported) == 1 and _UNCERTAIN.search(prefix):
                continue
            if not _words(clause).intersection(_words(self.label) - _GENERIC) and any(
                    (_words(label) - _GENERIC) <= _words(prefix)
                    and not re.search(r"\bon\s+(?:(?:the|your|our|its)\s+)?" + re.escape(label) + r"\b", prefix, re.I)
                    and all(_supported(d, set(_dates(value))) for d in unsupported)
                    for label, value in self.other_fields):
                continue
            return f"In **{_escape(self.name)}**:\n\n" + "\n".join("> " + _escape(line) for line in self.quote.splitlines())
        return draft


def _match(excerpt, topic):
    header, _, body = excerpt.partition("\n")
    part = re.fullmatch(r"Attachment ([1-9]\d*): (.+)", header)
    if not part:
        return []
    fields = []
    context = []
    prose_after_field = False
    indent = 0
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        depth = len(line) - len(line.lstrip())
        if fields and depth > indent:
            fields[-1][1] += "\n" + line  # dates/locations continued under the same label
        elif found := _FIELD.fullmatch(stripped):
            fields.append([found[1], line])
            indent = depth
        elif fields:
            prose_after_field = True
        else:
            context.append(line)
    heading = "\n".join(context)
    candidates = []
    for label, value in fields:
        label_words = _words(label)
        if not topic.intersection(label_words) or not topic <= _words(heading + " " + value):
            continue
        others = tuple((key, row) for key, row in fields if row != value)
        if (prose_after_field or list(_dates(heading)) or not value.partition(":")[2].strip()
                or re.search(_RELATIVE, value, re.I) or any(
                _words(key) <= _GENERIC or ((_words(key) - _GENERIC) & (label_words - _GENERIC))
                for key, _ in others)):
            return None  # Another event date or section may qualify this candidate. Keep ordinary routing.
        candidates.append(MailFieldAnswer(part[2], label, value, others))
    return candidates


# Only locating a single email is fulfilled by its envelope. Predicates about the
# contents and combined requests stay with the model.
def _transpositions(word):
    # Accept a swapped pair in the verb or "email", never rewrite a search term.
    spellings = [word]
    for i in range(len(word) - 1):
        spellings.append(word[:i] + word[i:i + 2][::-1] + word[i + 2:])
    return "(?:" + "|".join(spellings) + ")"


_FIND = re.compile(r"^(?:please )?(?:(?:can|could|would) you (?:please )?)?"
                   rf"(?:{_transpositions('find')}|{_transpositions('locate')}|look (?:for|up)|{_transpositions('search')}(?: for)?) "
                   rf"(?:(?:the|my|our|that|a|an) )?(?P<before>[\w ’'-]*?)\b(?P<medium>{_transpositions('email')}|e-mail|mail|message|inbox)\b"
                   r"(?: (?:about|for|from|regarding|titled|with the subject|sent by|sent on) "
                   r"(?P<after>[\w ,@.’'-]+))?[?.!]?$", re.I)
_MORE = re.compile(r"\b(?:and|or|also|then|plus|what|when|where|why|how|which|whether|tell|give|read|list|"
                   r"add|create|send|forward|reply|delete|draft|move|save|download|print|summari[sz]e|extract)\b", re.I)
_ADDRESS = re.compile(r"[\w.+-]+@[\w.-]+\w")


def _find_request(question):
    text = question.strip().rstrip(".?!")
    if not text or len(text) > 300:
        return None
    # Preserve punctuation in a single sender address. Other clauses belong to ordinary routing.
    criteria = _ADDRESS.sub("sender", text)
    match = _FIND.fullmatch(text)
    if (match and not re.search(r"[,.;:?!\n]", criteria) and not _MORE.search(criteria)
            and not re.search(r"\b(?:in|inside|from|of|to|within|all|every|any)\b", match["before"], re.I)):
        return match
    return None


@dataclass
class MailboxLookup:
    query: str
    result: str = ""

    @classmethod
    def for_request(cls, question):
        match = _find_request(question)
        if not match or match["medium"].lower() == "message":
            return None  # A message could belong to a chat application.
        if match["medium"].lower() in {"mail", "inbox"} and (match["before"] or not match["after"]):
            return None  # "Locate the alumni mail" may refer to a physical letter.
        query = " ".join(match[key].strip() for key in ("before", "after") if match[key])
        if not query or len(query) > 200 or re.search(
                r"\b(?:all|every|any|messages|emails|example|sample|hypothetical|template|would|could|might|if|normally)\b",
                _ADDRESS.sub("sender", query), re.I):
            return None
        return cls(query)

    def record(self, ok, receipt):
        """Use the actual redacted tool result. Exclude internal lookup references from the chat."""
        if not ok:
            self.result = "I couldn’t search your mailbox. " + _escape(receipt)
            return
        rows = []
        for block in receipt.split("\n\n"):
            fields = [line for line in block.splitlines() if line.startswith(("Subject: ", "From: ", "Email sent: "))]
            if fields:
                rows.append(" · ".join(_escape(line) for line in fields))
        if rows:
            self.result = "Your mailbox search returned:\n\n" + "\n\n".join(rows)
            self.result += "\n\nIn your mail app, find the message by its subject and sender."
        elif receipt.startswith("No matches for these terms together"):
            self.result = "No messages matched all of those search terms."
        else:
            self.result = "I couldn’t verify any matching messages from the mailbox response."

    def checked_answer(self, draft):
        # An answer before any real lookup supplies no evidence. After recovery,
        # the actual mailbox response supplies the result of this search-only request.
        return self.result


@dataclass(frozen=True)
class FoundMail:
    uid: str
    subject: str
    sender: str
    sent: str
    names: tuple[str, ...]

    def checked_answer(self, draft):
        # Inspecting a candidate doesn't mean the model identified it as the requested
        # message. Require the actual title and language identifying it. Preserve uncertainty.
        plain = draft.casefold().replace("**", "").replace("`", "")
        named = self.subject != "(no subject)" and self.subject.casefold() in plain
        by_id = re.search(r"\bid\s*[:=]?\s*" + re.escape(self.uid) + r"(?![\w:])", plain)
        words = plain.replace(self.subject.casefold(), "").replace(self.sender.casefold(), "")
        if (not (named or by_id) or "?" in words
                or not re.search(r"\b(?:found|subject|located|search for|message (?:is|titled)|email (?:is|titled))\b", plain)
                or re.search(r"\b(?:unsure|uncertain|unclear|maybe|perhaps|closest|similar|not sure|not confident|"
                             r"might be|could be|may be|possible match|no (?:matching|such) (?:message|email)|"
                             r"(?:not|isn['’]t) (?:the |a )?(?:requested|right|matching|intended|correct|one|match)|"
                             r"(?:cannot|not|\w+n['’]t) (?:find|locate|confirm|identify|determine|verify|tell))\b", words)):
            return draft
        # Preserve ordinary, already useful navigation when every substantive word in
        # it belongs to a verified header or filename. Keep the sender/subject intact.
        if re.search(r"\bfrom\s*[:\-]?\s*" + re.escape(self.sender.casefold()), plain):
            for field in sorted((self.subject, self.sender, self.sent, *self.names), key=len, reverse=True):
                if field:
                    plain = plain.replace(field.casefold(), " ")
            navigation = set("i found the a an your email message titled subject from sender sent date on by "
                             "in mail app client search for open it this with attached attachments attachment "
                             "files file choose select to you can is was and".split())
            if _words(plain) <= navigation and len(plain) < 300 and not re.search(r"https?:|file:|[/<>]", plain):
                return draft
        heading = f"I found **{_escape(self.subject)}**." if self.subject != "(no subject)" else "I found the message."
        lines = [heading, f"From {_escape(self.sender)}"]
        if self.sent != "(date header missing)":
            lines[-1] += f" · Sent {_escape(self.sent)}"
        if self.names:
            lines.append("Attachments: " + ", ".join(_escape(name) for name in self.names))
        lines.append("In your mail app, find the message by its sender and sent date." if self.subject == "(no subject)"
                     else "In your mail app, find the message by its subject and sender.")
        return "\n\n".join(lines)

    @classmethod
    def from_envelope(cls, uid, envelope):
        inventory, _, headers = envelope.partition("\n\n")
        header_lines = headers.splitlines()
        if len(header_lines) < 3:
            return None
        values = []
        for line, label in zip(header_lines, ("Subject: ", "From: ", "Email sent: ")):
            if not line.startswith(label):
                return None
            values.append(line[len(label):])
        names = []
        for line in inventory.splitlines()[1:]:
            if line.startswith("Inline files: "):
                continue
            label, sep, status = line.rpartition(" (")
            name = re.fullmatch(r"Attachment [1-9]\d*: (.+)", label)
            if not sep or not name:
                return None
            if not status.startswith("inline, "):
                names.append(name[1])
        return cls(uid, *values, tuple(names))


_DOC_QUESTION = re.compile(
    r"what(?: (?P<detail>[\w ’'-]{1,65}?))? (?:does|did) (?:the|that|this|my|our) "
    r"(?P<document>[\w .’'-]{1,65}?) (?:say|state|confirm|show|list|specify|give|contain|require|report|indicate)"
    r"(?: about (?P<about>[\w ’'-]{1,65}))?", re.I)


def _attachment_question(question):
    """Separate one question about a document from an optional mail lookup and read-only constraint."""
    found = None
    lookup = ""
    for sentence in re.split(r"(?<=[?!.])\s+", question.strip()):
        sentence = sentence.strip().rstrip(".!?")
        if (m := _DOC_QUESTION.fullmatch(sentence)) and not found and not _ACTION.search(sentence):
            found = (m["document"], m["detail"] or m["about"] or "")
        elif re.fullmatch(r"(?:please )?(?:just look|only look|only read|leave (?:my|the) (?:mail|email|calendar)"
                          r"(?: and (?:my )?(?:mail|email|calendar))? alone)", sentence, re.I):
            continue
        elif (not found and not lookup and (m := re.fullmatch(r"(?:please )?(?:read|check|find|look up) ([\w ’'-]{1,160})",
                                                              sentence, re.I)) and not _ACTION.search(m[1])):
            lookup = m[1]  # Bind the lookup to the actual mailbox source below, even with imperfect spelling.
        else:
            return None
    return (*found, lookup) if found else None


@dataclass(frozen=True)
class MissingMailAttachment:
    document: str
    subject: str
    body_quotes: tuple[str, ...]

    def checked_answer(self, draft):
        message = (f"The {_escape(self.document)} was not attached to **{_escape(self.subject)}**. "
                   "I can’t verify its contents from this email.")
        if self.body_quotes:
            message += "\n\nThe email text says:\n\n" + "\n\n".join("> " + _escape(line) for line in self.body_quotes)
        return message

    @classmethod
    def from_source(cls, request, uid, envelope, body):
        source = FoundMail.from_envelope(uid, envelope)
        if not source or source.names or body is None or re.search(r"https?://", body, re.I):
            return None
        # An inline scan might itself be the document. Ignore only named decorative images.
        inventory = envelope.partition("\n\n")[0]
        if any(not re.fullmatch(r"Attachment \d+: (?:[\w.-]+[-_.])?(?:logo|icon|spacer)(?:[-_.]\w+)*"
                                r" \(inline, image/.+\)", line, re.I)
               for line in inventory.splitlines() if line.startswith("Attachment ")):
            return None
        document, detail, lookup = request
        search_terms = _words(lookup) - {"a", "an", "the", "for", "in", "my", "our", "at", "about",
                                         "email", "mail", "mailbox", "inbox", "message"}
        if search_terms and not search_terms.intersection(_words(source.subject + " " + source.sender)):
            return None
        name = re.sub(r"^(?:attached|enclosed) ", "", document.strip(), flags=re.I).strip()
        if not name:
            return None
        head = name.casefold().split()[-1]
        if head in {"mail", "email", "message", "body", "sender", "website", "link"}:
            return None
        if head not in _words(source.subject + " " + body) and head not in {"attachment", "pdf", "file", "document"}:
            return None
        promised = (r"\b" + re.escape(head) + r"\s+(?:(?:should|will|must) be|is|was|has been) (?:attached|enclosed)\b|"
                    r"\b(?:attached|enclosed) (?:the |my |a |our |your )?" + re.escape(name) + r"\b")
        if not (re.search(r"\b(?:attached|attachment|enclosed|pdf|file)\b", document, re.I)
                or re.search(promised, body, re.I)):
            return None
        # Quote only relevant sentences from the verified body. A sender's directions
        # to open a missing file do not supply a value from it.
        terms = _words(detail) - {"the", "a", "an", "is", "our", "my", "time", "date", "location", "place"}
        quotes = tuple(line.strip() for line in re.split(r"(?<=[.!?])\s+|[;\n]+|,\s+and\s+", body)
                       if 0 < len(line) <= 300 and (not terms or terms.intersection(_words(line)))
                       and not re.search(r"\b(?:attach\w*|enclos\w*|supersed\w*|obsolete|previous|old)\b", line, re.I))
        return cls(name, source.subject, quotes[:2])


def followup(history, question, *, account=None):
    """Return a checker for the currently identified message or a field in a recently read attachment."""
    finding = _find_request(question)
    requested_document = _attachment_question(question)
    match = _ASK.fullmatch(question.strip())
    if not account or not (finding or requested_document) and (not match or _ACTION.search(match[1]) or re.search(r"[^\w\s'’-]", match[1])):
        return None
    topic = _words(match[1]) - _STOP if match else set()
    if not (finding or requested_document or topic):
        return None
    user_turns = [i for i, msg in enumerate(history) if msg.role == "user"]
    if not user_turns:
        return None
    newest = user_turns[-1]
    # A request to find a message needs a fresh read. A follow-up question may
    # instead refer to the attachment read on the immediately preceding turn.
    turn = history[newest + 1:]
    if requested_document and any(c.name not in {"list_mail", "read_mail"} for m in turn for c in m.tool_calls):
        return None
    if not finding and not any(c.name in {"list_mail", "read_mail"} for msg in turn for c in msg.tool_calls):
        if len(user_turns) < 2 or (requested_document and requested_document[2]):
            return None
        turn = history[user_turns[-2] + 1:newest]
    key = account_key(account)
    docs = {}
    envelopes = {}
    message_bodies = {}
    read_ids = set()
    pending = {}
    for message in turn:
        if message.role == "assistant":
            if requested_document and any(c.name not in {"list_mail", "read_mail"} for c in message.tool_calls):
                return None  # Another source or action needs its own answer.
            if (finding or requested_document) and read_ids and any(c.name == "list_mail" for c in message.tool_calls):
                return None  # The model is still looking after reading its candidate.
            pending = {call.id: call for call in message.tool_calls if call.name == "read_mail"}
        elif message.role == "tool" and (call := pending.pop(message.tool_call_id, None)):
            uid = str(call.arguments.get("id"))
            read_ids.add(uid)
            if not message.mail_parts:
                return None
            has_excerpt = False
            for start, size, digest in message.mail_parts:
                excerpt = message.text[start:start + size]
                if start < 0 or size <= 0 or _digest(key, excerpt) != digest:
                    return None
                if start == 0 and excerpt.startswith("Attachments:"):
                    envelopes[(uid, digest)] = excerpt
                elif excerpt.startswith("Message body:\n"):
                    message_bodies[uid] = excerpt.removeprefix("Message body:\n")
                else:
                    has_excerpt = True
                    docs[(uid, digest)] = excerpt
            if not (finding or requested_document) and not has_excerpt:
                return None
    if finding or requested_document:
        if len(read_ids) != 1 or len(envelopes) != 1:
            return None
        uid, envelope = next(iter(read_ids)), next(iter(envelopes.values()))
        if requested_document:
            return MissingMailAttachment.from_source(requested_document, uid, envelope, message_bodies.get(uid))
        return FoundMail.from_envelope(uid, envelope)
    matches = []
    for excerpt in docs.values():
        candidates = _match(excerpt, topic)
        if candidates is None:
            return None
        matches.extend(candidates)
    return matches[0] if len(matches) == 1 else None
