"""Calendar, contact and mail tools for the AI, on the user's own CalDAV/CardDAV and mail servers.

Built each turn from the settings (``read_settings``), and only for an account that is set up
(pim_accounts.py ``dav_ready`` / ``mail_ready``; the setup wizard's Calendar & mail step, pim_routes.py).
Every AI the user chooses may use them (the maintainer's choice, 2026-11-30). The servers are the user's
own (Phase 19 is self-hosted only), so like the user's own model server they stay reachable under Local only.

Calendar and contacts (dav_client.py), over the chosen calendars and address books (all of them when none
were chosen):

- ``agenda`` (``read``): events from a day for some days, each with its ``id`` (the event's path on the
  server, which ``change_event`` and ``delete_event`` take back);
- ``add_event`` (``change``): a new event in the default calendar or a named one;
- ``change_event`` and ``delete_event`` (``danger``: they change what the user has): only a single event,
  never a repeating series (that is left to the user's calendar app), and only when it is unchanged on the
  server since it was read;
- ``find_contact`` (``read``): people whose name, email, phone or organisation contains the words.

Mail (mail_client.py):

- ``list_mail`` and ``read_mail`` (``read``): the newest (or unread, or matching) messages and one
  message's text; neither marks mail as read;
- ``draft_mail`` (``change``): a new message or a reply saved in Drafts for the user to see; ``danger``
  when it attaches files, since they leave the computer for the mail server;
- ``send_mail`` (``danger``, always): the approval card shows the exact message (recipients, subject,
  each attached file with its full path and size, and text); nothing is sent before the user approves it.

Times given by the AI are ISO 8601 ("2026-12-03T12:00", or a date for a whole day) in the user's time zone
unless they carry one; answers show local times.
"""

from __future__ import annotations

import datetime
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from .. import mail_client, mail_fields, pim_accounts, pim_formats
from ..dav_client import DavClient, DavError
from .registry import AssessedArguments, RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, ToolResult, object_schema

MAX_DAYS = 62
Settings = Callable[[], dict[str, Any]]


def _dav(read_settings: Settings) -> tuple[DavClient, dict[str, Any]]:
    account = (read_settings().get("pim") or {}).get("dav") or {}
    return DavClient(account["url"], account["user"], account["password"], account.get("certificate", "")), account


def _calendars(client: DavClient, account: dict[str, Any]) -> list[str]:
    return account.get("calendars") or [item["url"] for item in client.discover()["calendars"] if item["events"]]


def _when(value: Any, name: str) -> datetime.date | datetime.datetime:
    text = str(value or "").strip()
    try:
        if len(text) == 10:
            return datetime.date.fromisoformat(text)
        moment = datetime.datetime.fromisoformat(text)
    except ValueError as error:
        raise ToolFailure(f"{name} must be a date (2026-12-03) or a date and time (2026-12-03T12:00)") from error
    return moment if moment.tzinfo else moment.astimezone()


def _shown(moment: datetime.date | datetime.datetime, *, year: bool = False) -> str:
    date_format = "%a %-d %b %Y" if year else "%a %-d %b"
    if isinstance(moment, datetime.datetime):
        return moment.astimezone().strftime(date_format + " %H:%M")
    return moment.strftime(date_format)


def _line(event: dict[str, Any], *, for_user: bool = False) -> str:
    span = _shown(event["start"], year=for_user)
    if event["all_day"]:
        end = event["end"]
        if not isinstance(end, datetime.datetime) and (end - event["start"]).days > 1:
            span += " through " + _shown(end - datetime.timedelta(days=1), year=for_user)
        span += " (all day)"
    elif isinstance(event["end"], datetime.datetime):
        end = event["end"].astimezone()
        span += f"–{end:%H:%M}" if end.date() == event["start"].astimezone().date() else " – " + _shown(end, year=for_user)
    where = f" at {event['location']}" if event["location"] else ""
    suffix = "" if for_user else f" [event id {event_id(event)}]"
    return f"- {span}: {event['summary'] or '(no title)'}{where}{suffix}"


def _event_result(action: str, event: dict[str, Any], arguments: dict[str, Any]) -> ToolResult:
    model_text = action + " " + _line(event).removeprefix("- ")
    user_text = action + " " + _line(event, for_user=True).removeprefix("- ")
    if isinstance(arguments, AssessedArguments):
        arguments.changed_event_id = event_id(event)
        if getattr(arguments, "show_event_url", False):
            parts = urllib.parse.urlsplit(event["href"])
            if parts.scheme in ("http", "https") and parts.netloc and parts.username is None:
                link = "\nCalDAV event URL: " + parts._replace(query="", fragment="").geturl()
                user_text += link
                model_text += link
    return ToolResult(model_text, user_text)


def event_id(event: dict[str, Any]) -> str:
    """An event's id for the AI and the calendar page: its path on the server."""
    return urllib.parse.urlsplit(event["href"]).path


def _event_url(arguments: dict[str, Any], account: dict[str, Any]) -> str:
    """An event id from agenda (its path on the server) as its full address on the user's server."""
    path = str(arguments.get("id") or "").strip()
    if not path.startswith("/"):
        raise ToolFailure("give the event's id from agenda")
    return urllib.parse.urljoin(account["url"], path)


def events_between(read_settings: Settings, start: datetime.datetime, end: datetime.datetime) -> list[dict[str, Any]]:
    """The events of the user's chosen calendars between ``start`` and ``end``, in time order (repeating ones
    expanded); raises ``DavError`` when the server cannot be read. Used by ``agenda`` and the calendar page
    (calendar_routes.py)."""
    client, account = _dav(read_settings)
    found = [event for calendar in _calendars(client, account) for event in client.events(calendar, start, end)]
    found.sort(key=lambda event: event["start"] if isinstance(event["start"], datetime.datetime)
               else datetime.datetime.combine(event["start"], datetime.time()).astimezone())
    return found


def agenda(arguments: dict[str, Any], read_settings: Settings) -> str:
    first = _when(arguments.get("start") or datetime.date.today().isoformat(), "start")
    days = arguments.get("days", 1)
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise ToolFailure(f"days must be a whole number from 1 to {MAX_DAYS}")
    start = first if isinstance(first, datetime.datetime) else datetime.datetime.combine(first, datetime.time()).astimezone()
    end = start + datetime.timedelta(days=days)
    try:
        found = events_between(read_settings, start, end)
    except DavError as error:
        raise ToolFailure(str(error)) from error
    span = f"{start:%a %-d %b}" + (f" to {end - datetime.timedelta(days=1):%a %-d %b}" if days > 1 else "")
    return f"{span}: " + ("nothing in the calendar." if not found else "\n" + "\n".join(_line(event) for event in found))


def _event_end(arguments: dict[str, Any], start: datetime.date, duration: datetime.timedelta | None = None):
    """Translate a user's included calendar dates into iCalendar's exclusive DTEND.

    Old callers may pass `end` as the raw boundary, including for an all-day event. New chat
    schemas distinguish `last_day` from `end_time` so the model can copy the user's dates.
    """
    supplied = [key for key in ("last_day", "end_time", "end") if arguments.get(key)]
    if len(supplied) > 1:
        raise ToolFailure("Give one ending for the event.")
    try:
        if "last_day" in supplied:
            last = _when(arguments["last_day"], "last_day")
            if isinstance(start, datetime.datetime) or isinstance(last, datetime.datetime):
                raise ToolFailure("For last_day, give dates without times for both start and last_day.")
            if last < start:
                raise ToolFailure("The last included day must be on or after the start date.")
            end = last + datetime.timedelta(days=1)
        elif supplied:
            key = supplied[0]
            end = _when(arguments[key], key)
            if key == "end_time" and not isinstance(end, datetime.datetime):
                raise ToolFailure("For an all-day event, use last_day for the final included date.")
        elif duration is not None:
            end = start + duration
        elif isinstance(start, datetime.datetime):
            end = start + datetime.timedelta(minutes=int(arguments.get("minutes") or 60))
        else:
            end = start + datetime.timedelta(days=1)
    except OverflowError as error:
        raise ToolFailure("The event's end is outside the supported calendar range.") from error
    if type(start) is not type(end) or end <= start:
        raise ToolFailure("The end must come after the start, and both must be dates or both times.")
    return end


def add_event(arguments: dict[str, Any], read_settings: Settings) -> str:
    title = " ".join(str(arguments.get("title") or "").split())
    if not title:
        raise ToolFailure("give the event a title")
    start = _when(arguments.get("start"), "start")
    end = _event_end(arguments, start)
    client, account = _dav(read_settings)
    calendar = account.get("default_calendar") or ""
    try:
        calendar = calendar or _calendars(client, account)[0]
        uid, text = pim_formats.event_text(title, start, end, str(arguments.get("location") or ""),
                                           str(arguments.get("notes") or ""))
        href = client.add_event(calendar, uid, text)
    except (DavError, IndexError) as error:
        raise ToolFailure(str(error) if isinstance(error, DavError) else "there is no calendar to add it to") from error
    event = {"summary": title, "location": str(arguments.get("location") or ""), "start": start, "end": end,
             "all_day": not isinstance(start, datetime.datetime), "href": href}
    return _event_result("Added", event, arguments)


def _source(client: DavClient, href: str) -> tuple[str, str]:
    try:
        text, etag = client.event_source(href)
    except DavError as error:
        raise ToolFailure(str(error)) from error
    if "RRULE" in text or "RECURRENCE-ID" in text:
        raise ToolFailure("that is a repeating event; change or delete it in the calendar app")
    return text, etag


def change_event(arguments: dict[str, Any], read_settings: Settings) -> str:
    client, account = _dav(read_settings)
    href = _event_url(arguments, account)
    text, etag = _source(client, href)
    current = next(iter(pim_formats.events(text)), None)
    if current is None:
        raise ToolFailure("that event could not be read")
    start = _when(arguments["start"], "start") if arguments.get("start") else current["start"]
    end = _event_end(arguments, start, current["end"] - current["start"])
    title = " ".join(str(arguments.get("title") or current["summary"]).split())
    location = str(arguments["location"]) if arguments.get("location") is not None else current["location"]
    _uid, updated = pim_formats.event_text(title, start, end, location, current["description"], current["uid"])
    try:
        client.replace_event(href, updated, etag)
    except DavError as error:
        raise ToolFailure(str(error)) from error
    return _event_result("Changed it to", {"summary": title, "location": location, "start": start, "end": end,
                                          "all_day": not isinstance(start, datetime.datetime), "href": href}, arguments)


def delete_event(arguments: dict[str, Any], read_settings: Settings) -> str:
    client, account = _dav(read_settings)
    href = _event_url(arguments, account)
    text, etag = _source(client, href)
    event = next(iter(pim_formats.events(text)), None)
    receipt = ToolResult("Deleted the event.", "Deleted the event.") if event is None else ToolResult(
        f"Deleted {event['summary']}.", "Deleted " + _line(event, for_user=True).removeprefix("- "))
    try:
        client.delete_event(href, etag)
    except DavError as error:
        raise ToolFailure(str(error)) from error
    if isinstance(arguments, AssessedArguments):
        arguments.changed_event_id = event_id({"href": href})
    return receipt


def find_contact(arguments: dict[str, Any], read_settings: Settings) -> str:
    words = " ".join(str(arguments.get("words") or "").split())
    if not words:
        raise ToolFailure("say whom to look for")
    client, account = _dav(read_settings)
    try:
        books = account.get("address_books") or [item["url"] for item in client.discover()["address_books"]]
        found = [card for book in books for card in client.contacts(book, words)]
    except DavError as error:
        raise ToolFailure(str(error)) from error
    if not found:
        return f"No contact matches {words!r}."
    lines = []
    for card in found[:20]:
        details = [*card["emails"], *card["phones"], *card["addresses"]]
        extra = [f"birthday {card['birthday']}"] if card["birthday"] else []
        extra += [card["organisation"]] if card["organisation"] else []
        lines.append(f"- {card['name'] or '(no name)'}: " + "; ".join(details + extra))
    return "\n".join(lines)


def _mail(read_settings: Settings) -> dict[str, Any]:
    return (read_settings().get("pim") or {}).get("mail") or {}


def list_mail(arguments: dict[str, Any], read_settings: Settings) -> ToolResult:
    if arguments.keys() - {"query", "words", "unread", "limit"}:
        raise ToolFailure("To search mail, pass the search text as query. Omit it to list the inbox.")
    # Older callers use words. Never silently turn a supplied search into an inbox listing.
    terms = [arguments[key] for key in ("query", "words") if key in arguments]
    if any(not isinstance(term, str) for term in terms):
        raise ToolFailure("The mail search query must be text.")
    queries = {term.strip() for term in terms if term.strip()}
    if len(queries) > 1:
        raise ToolFailure("Give one mail search query.")
    query = next(iter(queries), "")
    unread_only = arguments.get("unread", False)
    if not isinstance(unread_only, bool):
        raise ToolFailure("Use true or false for the unread filter.")
    limit = arguments.get("limit", 10)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= mail_client.MAX_LIST:
        raise ToolFailure(f"limit must be from 1 to {mail_client.MAX_LIST}")
    try:
        found = mail_client.messages(_mail(read_settings), query, unread_only, limit)
    except mail_client.MailError as error:
        raise ToolFailure(str(error)) from error
    scope_hint = ("Only unread messages were searched. For a general lookup, omit unread to include "
                  "messages the user has already opened.")
    if not found and unread_only:
        summary = "No unread messages matched the search." if query else "There are no unread messages in the inbox."
        return ToolResult(f"{summary} {scope_hint}", summary)
    if not found and query:
        return ToolResult("No matches for these terms together. Retry with just the most distinctive name or place.",
                          "No messages matched the search.")
    if not found:
        status = "The inbox is empty."
        return ToolResult(status, status)
    rows = ["In your mail app, search for the subject and match the sender and sent date. "
            "Happy Bot uses the lookup references below for further reads."]
    if unread_only:
        rows.append(scope_hint)
    matches = []
    for number, item in enumerate(found, 1):
        subject = item["subject"] or "(no subject)"
        sender = item["from"] or "(sender missing)"
        sent = item["date"] or "(date header missing)"
        rows.append(f"Match {number}{' (unread)' if item['unread'] else ''}\n"
                    f"Subject: {subject}\nFrom: {sender}\nEmail sent: {sent}\n"
                    f"Happy Bot lookup for match {number}: [id {item['uid']}]")
        if number <= 3:
            matches.append(f"{subject[:160]} — {sender[:120]}, {sent[:64]}")
    scope = " unread" if unread_only else ""
    summary = f"Found {len(found)}{scope} message{'s' if len(found) != 1 else ''}."
    return ToolResult("\n\n".join(rows), "\n".join([summary, *matches]))


def _read_mail_summary(message: dict[str, Any]) -> str:
    """Describe the actual MIME inventory without quoting mail content or assistant lookup instructions."""
    lines = [f"Read “{message['subject'][:160] or '(no subject)'}”."]
    if message["from"]:
        lines.append(f"From: {message['from'][:120]}")
    if message["date"]:
        lines.append(f"Email sent: {message['date'][:64]}")
    files = message["file_statuses"]
    inline = message["inline_file_count"]
    if not message["inventory_complete"]:
        lines.append("Attachment inventory incomplete. The message is damaged.")
    elif not files:
        lines.append("No files are attached to this message.")
    if files:
        count = len(files) - inline
        heading = "Attachments" if message["inventory_complete"] else "Attachments identified"
        lines.append(f"{heading}: {count}." + (f" Inline files: {inline}." if inline else ""))
        for file in sorted(files, key=lambda f: f["inline"])[:3]:
            prefix = "Inline file " if file["inline"] else ""
            lines.append(f"{prefix}{file['name']} — {file['status']}.")
        if len(files) > 3:
            lines.append(f"{len(files) - 3} more in the email.")
        lines.append("No local copy was saved.")
    return "\n".join(lines)


def read_mail(arguments: dict[str, Any], read_settings: Settings) -> ToolResult:
    try:
        account = _mail(read_settings)
        uid = str(arguments.get("id") or "")
        evidence = None
        if isinstance(arguments, AssessedArguments):
            evidence = []
            arguments.mail_evidence = (mail_fields.account_key(account), evidence)
        if "attachment" in arguments or "offset" in arguments:
            index, offset = arguments.get("attachment"), arguments.get("offset", 0)
            if type(index) is not int or index < 1 or type(offset) is not int or not 0 <= offset <= 5_000_000:
                raise ToolFailure("Give a positive attachment number and a character offset from 0 to 5000000.")
            return ToolResult(*mail_client.attachment_read(account, uid, index, offset, evidence=evidence))
        message = mail_client.read(account, uid, preview_attachments=True, evidence=evidence)
    except mail_client.MailError as error:
        raise ToolFailure(str(error)) from error
    files = message["attachment_inventory"]
    if not message["inventory_complete"]:
        inventory = "\n".join(["Attachment inventory incomplete. The message's MIME structure is damaged.",
                               f"Files identified: {len(files)}", *files])
    elif files:
        inline = message["inline_file_count"]
        count = f"Attachments: {len(files) - inline}" + (f"\nInline files: {inline}" if inline else "")
        inventory = "\n".join([count, *files])
    else:
        inventory = "Attachments: none. No files are attached to this message."
    source = mail_client.mailbox_reference(uid, message["subject"], message["from"], message["date"], has_files=bool(files))
    envelope = inventory + "\n\n" + source
    body = f"Message body:\n{message['text']}"
    if evidence is not None and message["inventory_complete"]:
        arguments.mail_envelope = envelope  # Generated only from the MIME inventory and envelope headers.
        if len(files) == message["inline_file_count"]:
            evidence.append(body)
    headers = f"To: {message['to']}" + (f"\nCc: {message['cc']}" if message["cc"] else "")
    return ToolResult("\n\n".join([envelope, headers, *message["attachment_previews"], body]),
                      _read_mail_summary(message))


def _addresses(value: Any, name: str) -> list[str]:
    items = value if isinstance(value, list) else [value] if value else []
    if not all(isinstance(item, str) and "@" in item and "\n" not in item for item in items):
        raise ToolFailure(f"{name} must be email addresses")
    return [item.strip() for item in items]


def _message(arguments: dict[str, Any], read_settings: Settings):
    account = _mail(read_settings)
    if account.get("read_only"):
        raise ToolFailure("This mail account is set to read-only.")
    reply = None
    if arguments.get("reply_to"):
        try:
            reply = mail_client.read(account, str(arguments["reply_to"]))
        except mail_client.MailError as error:
            raise ToolFailure(str(error)) from error
    to = _addresses(arguments.get("to"), "to") or ([reply["from"]] if reply else [])
    if not to:
        raise ToolFailure("say whom the message is to")
    subject = str(arguments.get("subject") or (("Re: " + reply["subject"].removeprefix("Re: ")) if reply else ""))
    body = str(arguments.get("text") or "")
    if not body.strip():
        raise ToolFailure("the message needs some text")
    try:
        files = mail_client.attachment_files(_paths(arguments))
    except mail_client.MailError as error:
        raise ToolFailure(str(error)) from error
    return account, mail_client.compose(account, to, subject, body, _addresses(arguments.get("cc"), "cc"), reply, files)


def _paths(arguments: dict[str, Any]) -> list[str]:
    given = arguments.get("attachments") or []
    if not isinstance(given, list) or not all(isinstance(item, str) for item in given) or len(given) > 20:
        raise ToolFailure("'attachments' must be a list of up to 20 file paths")
    return given


def _attachment_lines(arguments: dict[str, Any]) -> str:
    """Each file to attach, with its size, for the approval card (or why it cannot be attached)."""
    lines = []
    for given in _paths(arguments):
        path = Path(given).expanduser()
        size = f"{path.stat().st_size / 1024:.0f} KB" if path.is_file() else "not a file"
        lines.append(f"Attachment: {path} ({size})")
    return "\n".join(lines)


def draft_mail(arguments: dict[str, Any], read_settings: Settings) -> str:
    account, message = _message(arguments, read_settings)
    try:
        folder = mail_client.draft(account, message)
    except mail_client.MailError as error:
        raise ToolFailure(str(error)) from error
    attached = [part.get_filename() for part in message.iter_attachments()]
    return (f"Saved a draft to {message['To']} in {folder}: {message['Subject']}\n\n{arguments.get('text', '')}"
            + (f"\n\nAttached: {', '.join(attached)}" if attached else ""))


def send_mail(arguments: dict[str, Any], read_settings: Settings) -> str:
    account, message = _message(arguments, read_settings)
    try:
        result = mail_client.send(account, message)
    except mail_client.MailError as error:
        raise ToolFailure(str(error)) from error
    return f"{result} To {message['To']}: {message['Subject']}"


def _exact_message(arguments: dict[str, Any]) -> tuple[str, str]:
    """send_mail always waits for approval, and the card shows exactly what would be sent."""
    to = ", ".join(_addresses(arguments.get("to"), "to")) or "the sender of the message replied to"
    cc = ", ".join(_addresses(arguments.get("cc"), "cc"))
    files = _attachment_lines(arguments)
    shown = f"To: {to}" + (f"\nCc: {cc}" if cc else "") + f"\nSubject: {arguments.get('subject') or '(reply)'}\n" \
        + (f"{files}\n" if files else "") + "\n" + str(arguments.get("text") or "")[:4000]
    return RISK_DANGER, "sends this exact message:\n" + shown


def _draft_risk(arguments: dict[str, Any]) -> tuple[str, str]:
    """A draft stays in the user's Drafts, but its attachments leave this computer for the mail server."""
    files = _attachment_lines(arguments)
    if files:
        return RISK_DANGER, "uploads these files to your mail server's Drafts:\n" + files
    return RISK_CHANGE, ""


def pim_tools(read_settings: Settings | None) -> list[Tool]:
    if read_settings is None:
        return []
    settings = read_settings() or {}
    tools: list[Tool] = []
    when = {"type": "string", "description": "ISO date or date and time, such as 2026-12-03 or 2026-12-03T12:00"}
    last_day = {"type": "string", "description": "All-day events only. Final included date (YYYY-MM-DD), such as a trip's return date."}
    end_time = {"type": "string", "description": "Timed events only. Date and time the event finishes, such as 2026-12-03T13:00."}
    event_id = {"type": "string", "description": "Individual event resource path from agenda or a successful add/change result."}
    if pim_accounts.dav_ready(settings):
        tools += [
            Tool("agenda", "The user's calendar: events from a day (default today) for some days, each with its individual event id.",
                 object_schema({"start": when, "days": {"type": "integer", "description": f"Default 1, at most {MAX_DAYS}"}}, []),
                 RISK_READ, lambda a: agenda(a, read_settings), summarize=lambda a: "Look at the calendar"),
            Tool("add_event", "Add a calendar event. For an all-day trip or date range, copy the first date into start "
                 "and the final date into last_day. Both are included. For one day, give only start. "
                 "For timed events give a start time and end_time or minutes (default 60).",
                 object_schema({"title": {"type": "string"}, "start": when, "last_day": last_day,
                                "end_time": end_time, "minutes": {"type": "integer"},
                                "location": {"type": "string"}, "notes": {"type": "string"}}, ["title", "start"]),
                 RISK_CHANGE, lambda a: add_event(a, read_settings), summarize=lambda a: f"Add {a.get('title', '')} to the calendar"),
            Tool("change_event", "Change a single non-repeating event's title, time or place. For an all-day event, "
                 "last_day is the final included date. Moving only the start preserves the duration.",
                 object_schema({"id": event_id, "title": {"type": "string"}, "start": when, "last_day": last_day, "end_time": end_time,
                                "location": {"type": "string"}}, ["id"]),
                 RISK_DANGER, lambda a: change_event(a, read_settings), summarize=lambda a: "Change a calendar event"),
            Tool("delete_event", "Delete a single event from the calendar (not a repeating one).",
                 object_schema({"id": event_id}, ["id"]), RISK_DANGER, lambda a: delete_event(a, read_settings),
                 summarize=lambda a: "Delete a calendar event"),
            Tool("find_contact", "Look up people in the user's contacts by name, email, phone or organisation.",
                 object_schema({"words": {"type": "string"}}, ["words"]), RISK_READ,
                 lambda a: find_contact(a, read_settings), summarize=lambda a: f"Look up {a.get('words', '')}"),
        ]
    if pim_accounts.mail_ready(settings):
        tools += [
            Tool("list_mail", "Search the user's mail or list recent or unread messages. Start with a distinctive name or place. "
                 "Give the subject and sender as the user's source. Use a match's internal ID yourself to read its details.",
                 object_schema({"unread": {"type": "boolean", "description": "Omit for a general search of read and unread mail. Set true only when the user asks for unread messages."},
                                "query": {"type": "string", "description": "Mail search terms, such as a place or sender"},
                                "limit": {"type": "integer", "description": "Default 10"}}, []),
                 RISK_READ, lambda a: list_mail(a, read_settings), summarize=lambda a: "Look at the mail"),
            Tool("read_mail", "Read a message without marking it read. The attachment inventory shows which files actually arrived. "
                 "If a file mentioned in the body is missing, say so. Read a numbered mailbox attachment for more text or OCR. "
                 "Attribute dates, times and places to the item the source labels. Say when a requested detail is unspecified.",
                 object_schema({"id": {"type": "string", "description": "Mailbox message ID from list_mail"},
                                "attachment": {"type": "integer", "minimum": 1, "description": "Number in this message's attachment inventory"},
                                "offset": {"type": "integer", "description": "Character offset to continue an attachment"}},
                               ["id"]), RISK_READ, lambda a: read_mail(a, read_settings),
                 summarize=lambda a: "Read a message"),
        ]
        if settings["pim"]["mail"].get("read_only"):
            return tools
        addresses = {"type": "array", "items": {"type": "string"}}
        message = {"to": addresses, "cc": addresses, "subject": {"type": "string"}, "text": {"type": "string"},
                   "reply_to": {"type": "string", "description": "A message id from list_mail, to reply to it"},
                   "attachments": {"type": "array", "items": {"type": "string"},
                                   "description": "Full paths of files to attach (20 MB in all at most)"}}
        tools += [
            Tool("draft_mail", "Save a new message, or a reply (reply_to), in the user's Drafts folder.",
                 object_schema(message, ["text"]), RISK_CHANGE, lambda a: draft_mail(a, read_settings),
                 classify=_draft_risk, summarize=lambda a: "Save a draft"),
            Tool("send_mail", "Send a message or a reply (reply_to). The user approves the exact message first.",
                 object_schema(message, ["text"]), RISK_DANGER, lambda a: send_mail(a, read_settings),
                 classify=_exact_message, summarize=lambda a: f"Send mail: {a.get('subject') or 'a reply'}"),
        ]
    return tools
