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

from .. import mail_client, pim_accounts, pim_formats
from ..dav_client import DavClient, DavError
from .registry import RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, object_schema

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


def _shown(moment: datetime.date | datetime.datetime) -> str:
    if isinstance(moment, datetime.datetime):
        return moment.astimezone().strftime("%a %-d %b %H:%M")
    return moment.strftime("%a %-d %b")


def _line(event: dict[str, Any]) -> str:
    if event["all_day"]:
        span = _shown(event["start"]) + " (all day)"
    else:
        end = event["end"].astimezone()
        span = f"{_shown(event['start'])}–{end:%H:%M}" if end.date() == event["start"].astimezone().date() \
            else f"{_shown(event['start'])} – {_shown(end)}"
    where = f" at {event['location']}" if event["location"] else ""
    return f"- {span}: {event['summary'] or '(no title)'}{where} [id {event_id(event)}]"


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


def add_event(arguments: dict[str, Any], read_settings: Settings) -> str:
    title = " ".join(str(arguments.get("title") or "").split())
    if not title:
        raise ToolFailure("give the event a title")
    start = _when(arguments.get("start"), "start")
    if arguments.get("end"):
        end = _when(arguments["end"], "end")
    elif isinstance(start, datetime.datetime):
        end = start + datetime.timedelta(minutes=int(arguments.get("minutes") or 60))
    else:
        end = start + datetime.timedelta(days=1)
    if type(start) is not type(end) or end <= start:
        raise ToolFailure("the end must come after the start, and both be dates or both times")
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
    return "Added " + _line(event).removeprefix("- ")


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
    end = _when(arguments["end"], "end") if arguments.get("end") else start + (current["end"] - current["start"])
    if type(start) is not type(end) or end <= start:
        raise ToolFailure("the end must come after the start, and both be dates or both times")
    title = " ".join(str(arguments.get("title") or current["summary"]).split())
    location = str(arguments["location"]) if arguments.get("location") is not None else current["location"]
    _uid, updated = pim_formats.event_text(title, start, end, location, current["description"], current["uid"])
    try:
        client.replace_event(href, updated, etag)
    except DavError as error:
        raise ToolFailure(str(error)) from error
    return "Changed it to " + _line({"summary": title, "location": location, "start": start, "end": end,
                                     "all_day": not isinstance(start, datetime.datetime), "href": href}).removeprefix("- ")


def delete_event(arguments: dict[str, Any], read_settings: Settings) -> str:
    client, account = _dav(read_settings)
    href = _event_url(arguments, account)
    text, etag = _source(client, href)
    try:
        client.delete_event(href, etag)
    except DavError as error:
        raise ToolFailure(str(error)) from error
    title = next(iter(pim_formats.events(text)), {}).get("summary", "the event")
    return f"Deleted {title}."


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


def list_mail(arguments: dict[str, Any], read_settings: Settings) -> str:
    limit = arguments.get("limit", 10)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= mail_client.MAX_LIST:
        raise ToolFailure(f"limit must be from 1 to {mail_client.MAX_LIST}")
    try:
        found = mail_client.messages(_mail(read_settings), str(arguments.get("words") or ""),
                                     arguments.get("unread") is True, limit)
    except mail_client.MailError as error:
        raise ToolFailure(str(error)) from error
    if not found:
        return "No messages match." if arguments.get("words") or arguments.get("unread") else "The inbox is empty."
    return "\n".join(f"- {'(unread) ' if item['unread'] else ''}{item['date']} from {item['from']}: "
                     f"{item['subject'] or '(no subject)'} [id {item['uid']}]" for item in found)


def read_mail(arguments: dict[str, Any], read_settings: Settings) -> str:
    try:
        message = mail_client.read(_mail(read_settings), str(arguments.get("id") or ""))
    except mail_client.MailError as error:
        raise ToolFailure(str(error)) from error
    attached = f"\nAttachments: {', '.join(message['attachments'])}" if message["attachments"] else ""
    return (f"From: {message['from']}\nTo: {message['to']}" + (f"\nCc: {message['cc']}" if message["cc"] else "")
            + f"\nDate: {message['date']}\nSubject: {message['subject']}{attached}\n\n{message['text']}")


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
    event_id = {"type": "string", "description": "The event's id from agenda"}
    if pim_accounts.dav_ready(settings):
        tools += [
            Tool("agenda", "The user's calendar: events from a day (default today) for some days, each with its id.",
                 object_schema({"start": when, "days": {"type": "integer", "description": f"Default 1, at most {MAX_DAYS}"}}, []),
                 RISK_READ, lambda a: agenda(a, read_settings), summarize=lambda a: "Look at the calendar"),
            Tool("add_event", "Add an event to the user's calendar. Give an end or minutes (default 60) for a timed "
                 "event; a date alone makes an all-day event.",
                 object_schema({"title": {"type": "string"}, "start": when, "end": when, "minutes": {"type": "integer"},
                                "location": {"type": "string"}, "notes": {"type": "string"}}, ["title", "start"]),
                 RISK_CHANGE, lambda a: add_event(a, read_settings), summarize=lambda a: f"Add {a.get('title', '')} to the calendar"),
            Tool("change_event", "Change a single event's title, time or place (not a repeating one).",
                 object_schema({"id": event_id, "title": {"type": "string"}, "start": when, "end": when,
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
            Tool("list_mail", "The user's newest mail, or only unread, or messages containing words; each with its id. "
                 "Does not mark anything read.",
                 object_schema({"unread": {"type": "boolean"}, "words": {"type": "string"},
                                "limit": {"type": "integer", "description": "Default 10"}}, []),
                 RISK_READ, lambda a: list_mail(a, read_settings), summarize=lambda a: "Look at the mail"),
            Tool("read_mail", "Read one message by its id from list_mail. Does not mark it read.",
                 object_schema({"id": {"type": "string"}}, ["id"]), RISK_READ, lambda a: read_mail(a, read_settings),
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
