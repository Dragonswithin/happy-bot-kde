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
- ``read(account, uid)``: one message's sender, recipients, subject, date and text (the plain-text part,
  else the HTML part reduced to text), at most ``MAX_TEXT`` characters; also without marking it read.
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
    return str(message.get(name, "") or "").strip()


def messages(account: dict[str, Any], words: str = "", unread: bool = False, limit: int = 10) -> list[dict[str, Any]]:
    box = _imap(account)
    try:
        box.select("INBOX", readonly=True)
        criteria = ["UNSEEN"] if unread else ["ALL"]
        if words.strip():
            # One quoted search string, as UTF-8 bytes (imaplib passes bytes through unchanged).
            quoted = '"' + words.strip()[:200].replace("\\", "\\\\").replace('"', '\\"') + '"'
            _status, found = box.uid("SEARCH", "CHARSET", "UTF-8", *criteria, "TEXT", quoted.encode("utf-8"))
        else:
            _status, found = box.uid("SEARCH", *criteria)
        uids = (found[0] or b"").split()[-max(1, min(limit, MAX_LIST)):][::-1]
        listed = []
        for uid in uids:
            _status, data = box.uid("FETCH", uid, "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)])")
            header = next((part[1] for part in data if isinstance(part, tuple)), b"")
            flags = b" ".join(part[0] if isinstance(part, tuple) else part for part in data if part)
            message = email.message_from_bytes(header, policy=email.policy.default)
            listed.append({"uid": uid.decode(), "from": _header(message, "From"), "to": _header(message, "To"),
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
        raise MailError(f"There is no message {uid} in the inbox.")
    return email.message_from_bytes(raw, policy=email.policy.default)


def read(account: dict[str, Any], uid: str) -> dict[str, Any]:
    box = _imap(account)
    try:
        box.select("INBOX", readonly=True)
        message = _fetch(box, uid)
    finally:
        box.logout()
    text = re.sub(r"\n{3,}", "\n\n", _text(message)).strip()
    return {"uid": uid, "from": _header(message, "From"), "to": _header(message, "To"), "cc": _header(message, "Cc"),
            "subject": _header(message, "Subject"), "date": _header(message, "Date"),
            "message_id": _header(message, "Message-ID"), "text": text[:MAX_TEXT],
            "attachments": [part.get_filename() for part in message.iter_attachments() if part.get_filename()]}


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
