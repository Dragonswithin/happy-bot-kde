"""Reading, drafting and sending mail on the user's own mail server, with Python's imaplib and smtplib.

The account is ``settings["pim"]["mail"]`` (pim_accounts.py). Everything goes over TLS: implicit TLS
("ssl", ports 993/465) or STARTTLS, with certificates checked by the system's default context; a
server that cannot do either is refused.

- ``guess_settings(address)``: the server settings for an address, from the domain's published mail
  settings (Thunderbird's autoconfig format, at ``autoconfig.<domain>`` or the domain's
  ``/.well-known/autoconfig``), else the usual ``imap.``/``smtp.``/``mail.`` names; the user confirms them.
- ``check(account)``: log in to both servers and log out, to test settings before they are saved.
- ``messages(account, words, unread, limit)``: newest first, as ``{"uid", "from", "to", "subject", "date",
  "unread"}`` from the headers only. Fetched with ``BODY.PEEK``, so listing never marks mail as read.
- ``read(account, uid)``: sender, recipients, subject, date, MIME file inventory and body text (at most
  ``MAX_TEXT`` characters). It can also preview up to three files, without marking the message read.
- ``draft(...)``: saves a message to the Drafts folder (the one the server marks ``\\Drafts``, or the
  configured ``drafts_folder``); a reply gets ``In-Reply-To``/``References`` from the original, so it
  stays in its thread.
- ``send(...)``: sends through SMTP and keeps a copy in the Sent folder when there is one. Only
  tools/pim_tools.py calls it, after the user approved that exact message.
- ``compose(...)`` builds the message, with files attached (``attachment_files`` checks them: existing
  files, at most ``MAX_ATTACHMENT_BYTES`` together).

Failures raise ``MailError`` saying what went wrong; a refused login says so plainly.
"""

from __future__ import annotations

import email
import email.errors
import email.policy
import email.utils
import html
import imaplib
import mimetypes
import re
import smtplib
import ssl
import time
import urllib.request
import xml.etree.ElementTree as ElementTree
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from . import document_text
from .network import urlopen

TIMEOUT = 30
MAX_TEXT = 20_000
MAX_LIST = 50


class MailError(RuntimeError):
    pass


def guess_settings(address: str) -> dict[str, Any]:
    """Server settings for ``address``: published ones when the domain has them, else the usual names."""
    domain = address.rpartition("@")[2].strip().lower()
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain):
        raise MailError("That is not an email address.")
    if domain in ("gmail.com", "googlemail.com"):
        return {"imap_host": "imap.gmail.com", "imap_port": 993, "imap_security": "ssl",
                "smtp_host": "smtp.gmail.com", "smtp_port": 465, "smtp_security": "ssl",
                "user": address, "found": "gmail"}
    for url in (f"https://autoconfig.{domain}/mail/config-v1.1.xml?emailaddress={address}",
                f"https://{domain}/.well-known/autoconfig/mail/config-v1.1.xml?emailaddress={address}"):
        try:
            with urlopen(urllib.request.Request(url, headers={"User-Agent": "Happy Bot"}), timeout=10) as response:
                found = _autoconfig(response.read(200_000), address)
        except (OSError, ValueError):
            continue
        if found:
            return {**found, "found": "published"}
    return {"imap_host": f"imap.{domain}", "imap_port": 993, "imap_security": "ssl", "smtp_host": f"smtp.{domain}",
            "smtp_port": 465, "smtp_security": "ssl", "user": address, "found": "guessed"}


def _autoconfig(content: bytes, address: str) -> dict[str, Any] | None:
    root = ElementTree.fromstring(content)
    imap = next((item for item in root.iter("incomingServer") if item.get("type") == "imap"), None)
    smtp = next((item for item in root.iter("outgoingServer") if item.get("type") == "smtp"), None)
    if imap is None or smtp is None:
        return None
    local, _, domain = address.partition("@")

    def security(server) -> str:
        return "ssl" if (server.findtext("socketType") or "").upper() == "SSL" else "starttls"

    user = (imap.findtext("username") or "%EMAILADDRESS%").replace("%EMAILADDRESS%", address) \
        .replace("%EMAILLOCALPART%", local).replace("%EMAILDOMAIN%", domain)
    return {"imap_host": imap.findtext("hostname") or "", "imap_port": int(imap.findtext("port") or 993),
            "imap_security": security(imap), "smtp_host": smtp.findtext("hostname") or "",
            "smtp_port": int(smtp.findtext("port") or 465), "smtp_security": security(smtp), "user": user}


def _gmail_server(account, protocol):
    host = account[f"{protocol}_host"].lower().rstrip(".")
    return host in (f"{protocol}.gmail.com", f"{protocol}.googlemail.com")


def _login_password(account, protocol):
    password = account["password"]
    if _gmail_server(account, protocol) and re.fullmatch(r"[a-zA-Z]{4}(?: [a-zA-Z]{4}){3}", password):
        return password.replace(" ", "")
    return password


def _login_error(account, protocol):
    if _gmail_server(account, protocol):
        return MailError("Google declined the Gmail sign-in. Use your full email address and a Google app password "
                         "created for Happy Bot with 2-Step Verification enabled. If you changed your Google "
                         "password, create a new app password. Work or school policies may restrict this option.")
    server = "outgoing mail server" if protocol == "smtp" else "mail server"
    return MailError(f"The {server} did not accept the user name or password.")


def _imap(account: dict[str, Any]) -> imaplib.IMAP4:
    context = ssl.create_default_context()
    try:
        if account["imap_security"] == "ssl":
            box = imaplib.IMAP4_SSL(account["imap_host"], account["imap_port"], ssl_context=context, timeout=TIMEOUT)
        else:
            box = imaplib.IMAP4(account["imap_host"], account["imap_port"], timeout=TIMEOUT)
            box.starttls(ssl_context=context)
        try:
            box.login(account["user"], _login_password(account, "imap"))
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as error:
            raise _login_error(account, "imap") from error
        return box
    except imaplib.IMAP4.error as error:
        raise MailError("The incoming mail server could not complete the IMAP connection.") from error
    except (OSError, ssl.SSLError) as error:
        raise MailError(f"The mail server {account['imap_host']} did not answer securely: {error}") from error


def _folder(box: imaplib.IMAP4, flag: str, configured: str = "") -> str:
    if configured:
        return configured
    _status, listing = box.list()
    for line in listing or []:
        text = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
        if flag.lower() in text.lower():
            match = re.search(r'"([^"]+)"\s*$|(\S+)\s*$', text)
            if match:
                return match.group(1) or match.group(2)
    return ""


def check(account: dict[str, Any]) -> str:
    box = _imap(account)
    try:
        status, _ = box.select("INBOX", readonly=True)
        if status != "OK":
            raise MailError("The incoming mail server would not open the inbox.")
    finally:
        box.logout()
    if account.get("read_only"):
        return "Happy Bot opened the inbox in read-only mode."
    with _smtp(account):
        pass
    return "Both mail servers accepted the login."


def _header(message: email.message.EmailMessage, name: str) -> str:
    return " ".join(str(message.get(name, "") or "").split())


def _select_mail(box: imaplib.IMAP4, all_mail: bool) -> None:
    folder = "INBOX"
    if all_mail:
        name = _folder(box, r"\All")
        if not name:
            raise MailError("Gmail's All Mail folder is unavailable through IMAP.")
        folder = '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
    status, _ = box.select(folder, readonly=True)
    if status != "OK":
        raise MailError("The mail server could not open the requested mailbox.")


def _quoted_term(term: str) -> bytes:
    return ('"' + term.replace("\\", "\\\\").replace('"', '\\"') + '"').encode("utf-8")


def messages(account: dict[str, Any], words: str = "", unread: bool = False, limit: int = 10) -> list[dict[str, Any]]:
    box = _imap(account)
    try:
        query = " ".join(words[:200].split())
        all_mail = bool(query and _gmail_server(account, "imap"))
        _select_mail(box, all_mail)
        criteria = ["UNSEEN"] if unread else ["ALL"]
        if all_mail:
            criteria.extend(["X-GM-RAW", _quoted_term(query)])
        elif query:
            for term in query.split():
                criteria.extend(["TEXT", _quoted_term(term)])
        charset = ["CHARSET", "UTF-8"] if not query.isascii() else []
        status, found = box.uid("SEARCH", *charset, *criteria)
        if status != "OK" or not found or not isinstance(found[0], bytes):
            raise MailError("The mail server could not complete the search.")
        uids = (found[0] or b"").split()[-max(1, min(limit, MAX_LIST)):][::-1]
        listed = []
        for uid in uids:
            _status, data = box.uid("FETCH", uid, "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)])")
            header = next((part[1] for part in data if isinstance(part, tuple)), b"")
            flags = b" ".join(part[0] if isinstance(part, tuple) else part for part in data if part)
            message = email.message_from_bytes(header, policy=email.policy.default)
            listed.append({"uid": ("all:" if all_mail else "") + uid.decode(), "from": _header(message, "From"), "to": _header(message, "To"),
                           "subject": _header(message, "Subject"), "date": _header(message, "Date"),
                           "unread": b"\\Seen" not in flags})
        return listed
    finally:
        box.logout()


def _text(message: email.message.EmailMessage) -> str:
    part = message.get_body(preferencelist=("plain",))
    if part is not None:
        return part.get_content()
    part = message.get_body(preferencelist=("html",))
    if part is None:
        return ""
    raw = re.sub(r"(?is)<(script|style).*?</\1>", "", part.get_content())
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", raw)
    return html.unescape(re.sub(r"<[^>]+>", "", raw))


def _fetch(box: imaplib.IMAP4, uid: str) -> email.message.EmailMessage:
    _status, data = box.uid("FETCH", uid, "(BODY.PEEK[])")
    raw = next((part[1] for part in data if isinstance(part, tuple)), None)
    if not raw:
        raise MailError("This message is no longer in the selected mailbox.")
    return email.message_from_bytes(raw, policy=email.policy.default)


def _read_message(account: dict[str, Any], uid: str) -> EmailMessage:
    box = _imap(account)
    try:
        all_mail = uid.startswith("all:")
        number = uid.removeprefix("all:")
        if not re.fullmatch(r"[1-9][0-9]*", number):
            raise MailError("The message reference is invalid. Search for the email again.")
        _select_mail(box, all_mail)
        return _fetch(box, number)
    finally:
        box.logout()


def _attachments(message: EmailMessage) -> list[tuple[EmailMessage, bool]]:
    """File parts in MIME order and whether they are inline resources. Keep files inside forwarded mail."""
    files = []
    mixed_files = set()
    related_resources = set()
    for part in message.walk():
        if part.get_content_type() == "multipart/mixed":
            mixed_files.update(part.iter_attachments())
        elif part.get_content_type() == "multipart/related":
            related_resources.update(part.iter_attachments())
        main_type = part.get_content_maintype()
        if (part.is_attachment() or part.get_filename() or part in related_resources
                or (part in mixed_files and main_type != "multipart")
                or (part is message and main_type not in {"text", "multipart"})):
            inline = not part.is_attachment() and (part in related_resources or part.get_content_disposition() == "inline")
            files.append((part, inline))
    return files


def _inventory_complete(message: EmailMessage) -> bool:
    # A broken multipart boundary can hide file parts from the parser.
    errors = (email.errors.NoBoundaryInMultipartDefect, email.errors.StartBoundaryNotFoundDefect,
              email.errors.CloseBoundaryNotFoundDefect, email.errors.MultipartInvariantViolationDefect)
    return not any(isinstance(defect, errors) for part in message.walk() for defect in part.defects)


def _filename(part: EmailMessage) -> str:
    return " ".join((part.get_filename() or "unnamed file").split())[:200]


def _attachment_label(part: EmailMessage, index: int) -> str:
    return f"Attachment {index}: {_filename(part)}"


def mailbox_reference(uid: str, subject: str, sender: str, sent: str, *, has_files: bool) -> str:
    lines = [f"Subject: {subject or '(no subject)'}", f"From: {sender or '(sender missing)'}",
             f"Email sent: {sent or '(date header missing)'}",
             "In your mail app, find this email by its subject, sender and sent date.",
             f"Mailbox message ID: {uid} (internal lookup for Happy Bot)"]
    if has_files:
        lines += ["Storage: mailbox attachment; no local copy was saved.",
                  "To view the original, open this email and choose its attachment by name."]
    return "\n".join(lines)


# A run of explicit label/value lines is common on forms and invoices. Keep the
# actual text, order and surrounding headings intact, including when an excerpt is partial.
_LABELED_LINES = re.compile(r"(?m)^(?:[ \t]*[^\W\d_][\w '/().’–-]{0,60}:[ \t]+\S[^\n]*(?:\n|\Z)){2,}")


def _attachment_excerpt(part: EmailMessage, index: int, offset: int, length: int, ocr: bool,
                        *, open_file: bool = True, evidence: list[str] | None = None) -> tuple[str, str]:
    """The reading status for the inventory, and any text actually obtained."""
    name = part.get_filename() or ""
    suffix = Path(name).suffix.lower()
    if suffix not in document_text.SUPPORTED:
        suffix = mimetypes.guess_extension(part.get_content_type()) or suffix
    if suffix not in document_text.SUPPORTED:
        return "unsupported file type", ""
    if not open_file:
        return "not previewed", ""
    data = part.get_payload(decode=True)
    if not data:
        return "no readable file data", ""
    if len(data) > MAX_ATTACHMENT_BYTES:
        return "larger than the attachment reading limit", ""
    text = document_text.extract(data, suffix, name, ocr=ocr, max_chars=offset + length + 1)
    if not text:
        if not ocr and suffix not in document_text.TEXT_TYPES:
            return "no text extracted", ""
        return "no readable text", ""
    excerpt = text[offset:offset + length]
    layout = ("Document fields in this excerpt use the sender's labels. Each value applies to its own field.\n\n"
              if _LABELED_LINES.search(excerpt) else "")
    more = f"\nHappy Bot can continue with attachment {index}, offset {offset + length}." if len(text) > offset + length else ""
    quoted = f"{_attachment_label(part, index)}\n{excerpt or '(end of attachment)'}"
    if evidence is not None and offset == 0 and not more:
        evidence.append(quoted)
    return "text extracted", f"{layout}{quoted}{more}"


def _reading_hint(status: str, index: int) -> str:
    if status == "not previewed":
        return f"{status}, Happy Bot can read attachment {index}"
    if status == "no text extracted":
        return f"{status}, Happy Bot can try OCR on attachment {index}"
    return status


def attachment_read(account: dict[str, Any], uid: str, index: int, offset: int, *, evidence=None) -> tuple[str, str]:
    """Read once and return the full source text and a separate human-readable receipt."""
    message = _read_message(account, uid)
    parts = _attachments(message)
    if not parts:
        if not _inventory_complete(message):
            raise MailError("Cannot verify this message's attachments because its MIME structure is incomplete.")
        raise MailError("This message has no attachments.")
    if not 1 <= index <= len(parts):
        raise MailError("That attachment number does not exist in this message.")
    part, inline = parts[index - 1]
    status, excerpt = _attachment_excerpt(part, index, offset, 6000, ocr=True, evidence=evidence)
    source = mailbox_reference(uid, _header(message, "Subject"), _header(message, "From"), _header(message, "Date"), has_files=True)
    detail = source + "\n\n" + (excerpt or f"{_attachment_label(part, index)} ({_reading_hint(status, index)})")
    kind = "Inline file" if inline else "Attachment"
    return detail, f"{kind} “{_filename(part)}” — {status}. No local copy was saved."


def attachment_text(account: dict[str, Any], uid: str, index: int, offset: int, *, evidence=None) -> str:
    return attachment_read(account, uid, index, offset, evidence=evidence)[0]


def read(account: dict[str, Any], uid: str, *, preview_attachments: bool = False, evidence=None) -> dict[str, Any]:
    message = _read_message(account, uid)
    parts = _attachments(message)
    previews = []
    inventory = []
    file_statuses = []
    # Signature images still have numbers, but do not crowd a document out of the automatic previews.
    preview_indices = sorted(range(len(parts)), key=lambda i: parts[i][1])[:3] if preview_attachments else []
    for index, (part, inline) in enumerate(parts, 1):
        status, excerpt = _attachment_excerpt(part, index, 0, 2400, ocr=False,
                                             open_file=index - 1 in preview_indices, evidence=None if inline else evidence)
        kind = "inline, " if inline else ""
        inventory.append(f"{_attachment_label(part, index)} ({kind}{part.get_content_type()}, {_reading_hint(status, index)})")
        file_statuses.append({"name": _filename(part), "inline": inline, "status": status})
        if excerpt:
            previews.append(excerpt)
    text = re.sub(r"\n{3,}", "\n\n", _text(message)).strip()
    if evidence is not None and (not _inventory_complete(message) or len(evidence) != sum(not inline for _, inline in parts)):
        evidence.clear()  # A partial set of source documents cannot establish a unique field.
    return {"uid": uid, "from": _header(message, "From"), "to": _header(message, "To"), "cc": _header(message, "Cc"),
            "subject": _header(message, "Subject"), "date": _header(message, "Date"),
            "message_id": _header(message, "Message-ID"), "text": text[:MAX_TEXT],
            "attachments": [part.get_filename() for part, _inline in parts],
            "attachment_inventory": inventory, "file_statuses": file_statuses,
            "inline_file_count": sum(inline for _part, inline in parts),
            "inventory_complete": _inventory_complete(message),
            "attachment_previews": previews}


MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024  # in all: mail servers commonly refuse much more once encoded


def attachment_files(paths: list[str]) -> list[Path]:
    """The files to attach, checked: each an existing regular file, together at most ``MAX_ATTACHMENT_BYTES``."""
    files = []
    for given in paths:
        path = Path(given).expanduser()
        if not path.is_absolute() or not path.is_file():
            raise MailError(f"{given} is not a file that can be attached; give its full path.")
        files.append(path.resolve())
    if sum(path.stat().st_size for path in files) > MAX_ATTACHMENT_BYTES:
        raise MailError(f"The attachments are larger than {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB together, "
                        "more than mail servers usually accept; share a link instead.")
    return files


def compose(account: dict[str, Any], to: list[str], subject: str, body: str, cc: list[str] | None = None,
            reply_to: dict[str, Any] | None = None, attachments: list[Path] | None = None) -> EmailMessage:
    message = EmailMessage()
    message["From"] = account["address"] or account["user"]
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject
    message["Date"] = email.utils.formatdate(localtime=True)
    message["Message-ID"] = email.utils.make_msgid(domain=(account["address"] or "happy-bot.local").rpartition("@")[2])
    if reply_to and reply_to.get("message_id"):
        message["In-Reply-To"] = reply_to["message_id"]
        message["References"] = reply_to["message_id"]
    message.set_content(body)
    for path in attachments or []:
        kind, _encoding = mimetypes.guess_type(path.name)
        main, _, sub = (kind or "application/octet-stream").partition("/")
        message.add_attachment(path.read_bytes(), maintype=main, subtype=sub, filename=path.name)
    return message


def draft(account: dict[str, Any], message: EmailMessage) -> str:
    box = _imap(account)
    try:
        folder = _folder(box, "\\Drafts", account.get("drafts_folder", "")) or "Drafts"
        status, _data = box.append(folder, "(\\Draft \\Seen)", imaplib.Time2Internaldate(time.time()), message.as_bytes())
        if status != "OK":
            raise MailError(f"The mail server would not save the draft in {folder}.")
        return folder
    finally:
        box.logout()


def _smtp(account: dict[str, Any]) -> smtplib.SMTP:
    context = ssl.create_default_context()
    try:
        if account["smtp_security"] == "ssl":
            server = smtplib.SMTP_SSL(account["smtp_host"], account["smtp_port"], context=context, timeout=TIMEOUT)
        else:
            server = smtplib.SMTP(account["smtp_host"], account["smtp_port"], timeout=TIMEOUT)
            server.starttls(context=context)
        server.login(account["user"], _login_password(account, "smtp"))
        return server
    except smtplib.SMTPAuthenticationError as error:
        raise _login_error(account, "smtp") from error
    except (OSError, smtplib.SMTPException, ssl.SSLError) as error:
        raise MailError(f"The outgoing mail server {account['smtp_host']} did not answer securely: {error}") from error


def send(account: dict[str, Any], message: EmailMessage) -> str:
    try:
        with _smtp(account) as server:
            server.send_message(message)
    except smtplib.SMTPException as error:
        raise MailError(f"The message was not sent: {error}") from error
    try:
        box = _imap(account)
        try:
            sent = _folder(box, "\\Sent")
            if sent:
                box.append(sent, "(\\Seen)", imaplib.Time2Internaldate(time.time()), message.as_bytes())
        finally:
            box.logout()
    except MailError:
        return "Sent (no copy could be kept in the Sent folder)."
    return "Sent."
