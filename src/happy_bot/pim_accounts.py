"""The user's calendar, contacts and mail accounts: the ``pim`` settings, checked.

Phase 19 (docs/ROADMAP.md) connects Happy Bot to self-hosted, open-standard services only (the maintainer's
choice, 2026-11-30): one CalDAV/CardDAV account (``dav``: Nextcloud, Radicale, Baïkal, SOGo, ...) for the
calendar and contacts, and one mail account (``mail``: IMAP to read, SMTP to send). Shape and defaults
(``DEFAULTS``):

- ``dav``: ``url`` (the server, such as ``https://cloud.example.org``; dav_client.py finds the rest),
  ``user``, ``password`` (an app password: a secret, never sent back to clients), the chosen
  ``calendars`` and ``address_books`` (their URLs, as dav_client.py ``discover`` lists them), the
  ``default_calendar`` new events go to, and ``certificate`` ("" for the usual trusted authorities, or
  the absolute path of the one certificate the server must present: Happy Bot's own Radicale while
  shared, radicale_setup.py);
- ``mail``: ``address`` (the user's), ``imap_host``/``imap_port``/``imap_security`` and
  ``smtp_host``/``smtp_port``/``smtp_security`` (``security`` "ssl" or "starttls"), ``user``,
  ``password`` (a secret) and ``drafts_folder`` ("" = the folder the server marks as Drafts).

An account is in use when its server and user are set (``dav_ready``, ``mail_ready``). ``validate_pim``
raises ``PimError`` saying what is wrong; settings.py stores the result and hides the passwords from
clients (``redacted``/``merge_redacted``), and tool_storage.py ``credentials`` keeps them out of tool
output.
"""

from __future__ import annotations

import copy
from typing import Any
from urllib.parse import urlsplit

SECURITY = ("ssl", "starttls")
DEFAULTS: dict[str, Any] = {
    "dav": {"url": "", "user": "", "password": "", "calendars": [], "address_books": [], "default_calendar": "",
            "certificate": ""},
    "mail": {"read_only": False, "address": "", "imap_host": "", "imap_port": 993, "imap_security": "ssl", "smtp_host": "",
             "smtp_port": 465, "smtp_security": "ssl", "user": "", "password": "", "drafts_folder": ""},
}


class PimError(ValueError):
    pass


def _text(value: Any, where: str, limit: int = 300) -> str:
    if not isinstance(value, str) or len(value) > limit or "\n" in value:
        raise PimError(f"{where} must be one line of text")
    return value.strip()


def _urls(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or len(value) > 50 or not all(isinstance(item, str) and _web(item) for item in value):
        raise PimError(f"{where} must be a list of web addresses")
    return list(dict.fromkeys(value))


def _web(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _port(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise PimError(f"{where} must be a port number")
    return value


def validate_pim(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PimError("'pim' must be an object")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise PimError(f"'pim': unknown setting {sorted(unknown)[0]!r}")
    dav_raw = {**DEFAULTS["dav"], **(raw.get("dav") or {})}
    mail_raw = {**DEFAULTS["mail"], **(raw.get("mail") or {})}
    for name, given, defaults in (("dav", dav_raw, DEFAULTS["dav"]), ("mail", mail_raw, DEFAULTS["mail"])):
        extra = set(given) - set(defaults)
        if extra:
            raise PimError(f"'pim.{name}': unknown setting {sorted(extra)[0]!r}")
    dav = {"url": _text(dav_raw["url"], "pim.dav.url"), "user": _text(dav_raw["user"], "pim.dav.user"),
           "password": _text(dav_raw["password"], "pim.dav.password", 500),
           "calendars": _urls(dav_raw["calendars"], "pim.dav.calendars"),
           "address_books": _urls(dav_raw["address_books"], "pim.dav.address_books"),
           "default_calendar": _text(dav_raw["default_calendar"], "pim.dav.default_calendar"),
           "certificate": _text(dav_raw["certificate"], "pim.dav.certificate", 1000)}
    if dav["certificate"] and not dav["certificate"].startswith("/"):
        raise PimError("pim.dav.certificate must be the full path of a certificate file")
    if dav["url"] and not _web(dav["url"]):
        raise PimError("pim.dav.url must start with https:// (or http:// on this computer or network)")
    if dav["default_calendar"] and dav["default_calendar"] not in dav["calendars"]:
        raise PimError("pim.dav.default_calendar must be one of the chosen calendars")
    mail = {key: _text(mail_raw[key], f"pim.mail.{key}", 500 if key == "password" else 300)
            for key in ("address", "imap_host", "smtp_host", "user", "password", "drafts_folder")}
    if not isinstance(mail_raw["read_only"], bool):
        raise PimError("pim.mail.read_only must be true or false")
    mail["read_only"] = mail_raw["read_only"]
    for key in ("imap", "smtp"):
        mail[f"{key}_port"] = _port(mail_raw[f"{key}_port"], f"pim.mail.{key}_port")
        if mail_raw[f"{key}_security"] not in SECURITY:
            raise PimError(f"pim.mail.{key}_security must be ssl or starttls")
        mail[f"{key}_security"] = mail_raw[f"{key}_security"]
    if mail["address"] and "@" not in mail["address"]:
        raise PimError("pim.mail.address must be an email address")
    return {"dav": dav, "mail": mail}


def defaults() -> dict[str, Any]:
    return copy.deepcopy(DEFAULTS)


def dav_ready(settings: dict[str, Any]) -> bool:
    dav = (settings.get("pim") or {}).get("dav") or {}
    return bool(dav.get("url") and dav.get("user"))


def mail_ready(settings: dict[str, Any]) -> bool:
    mail = (settings.get("pim") or {}).get("mail") or {}
    return bool(mail.get("imap_host") and mail.get("user"))


def secrets(settings: dict[str, Any]) -> list[str]:
    pim = settings.get("pim") or {}
    return [value for value in ((pim.get("dav") or {}).get("password"), (pim.get("mail") or {}).get("password")) if value]
