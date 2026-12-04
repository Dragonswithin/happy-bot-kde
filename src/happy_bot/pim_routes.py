"""The daemon's calendar, contacts and mail routes, for the setup wizard's Calendar & mail step (PimSetup.qml).

Passwords never travel back to the page: the views say only whether one is saved (``has_password``), and a
request that leaves ``password`` out (or ``null``) uses the saved one when the server and user are unchanged.

- ``GET /pim``: both accounts as set up, and whether each is ready.
- ``POST /pim/dav/discover`` ``{"url", "user", "password"}``: log in to the user's CalDAV/CardDAV server and
  list its calendars and address books (dav_client.py ``discover``), to choose from; nothing is saved.
- ``POST /pim/dav`` ``{..., "calendars", "address_books", "default_calendar"}``: check the login again and
  save the account (``settings["pim"]["dav"]``); ``POST /pim/dav/remove`` forgets it.
- ``POST /pim/mail/guess`` ``{"address"}``: the server settings for an address (mail_client.py
  ``guess_settings``: published by the domain, else the usual names), for the page to fill in.
- ``POST /pim/mail/check`` and ``POST /pim/mail``: log in to both mail servers, then (for the second) save
  the account; ``POST /pim/mail/remove`` forgets it.

Happy Bot's own server (radicale_setup.py), for a user with none:

- ``POST /pim/radicale/setup``: install and start Radicale in the background (``RadicaleJob``; the
  view's ``radicale.job`` reports it) and, once it answers, save it as the ``dav`` account. Refused while
  another calendar server is connected.
- ``POST /pim/radicale/share`` ``{"share": true, "password"}``: let the user's other devices sync with the
  password they typed (HTTPS with a certificate made here); ``{"share": false}`` keeps it to this
  computer again. The saved account follows (``certificate``, the address).
- ``POST /pim/radicale/remove``: stop it and delete its service, and forget the account when it was the
  one in use. The calendars and contacts stay on disk.

A server reached over plain ``http`` across the internet is refused (network.py
``plain_internet_address``): the password and the user's data would travel unencrypted.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Callable

from . import mail_client, pim_accounts, radicale_setup
from .dav_client import DavClient, DavError
from .feature_runtime import SetupError
from .network import plain_internet_address
from .settings import SettingsError

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
MAIL_FIELDS = ("address", "imap_host", "imap_port", "imap_security", "smtp_host", "smtp_port", "smtp_security", "user",
               "drafts_folder", "read_only")


def _stored(server: "AssistantServer", name: str) -> dict[str, Any]:
    return dict(((server.settings.get("pim") or {}).get(name)) or pim_accounts.DEFAULTS[name])


class RadicaleJob:
    """One Radicale setup at a time, in the background; ``status`` is what the page shows."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"state": "idle", "step": "", "error": ""}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _set(self, **changes: Any) -> None:
        with self._lock:
            self._state = {**self._state, **changes}

    def start(self, server: "AssistantServer",
              set_up: Callable[..., dict[str, Any]] = radicale_setup.set_up) -> dict[str, Any]:
        with self._lock:
            if self._state["state"] == "working":
                raise ValueError("Your calendar server is already being set up.")
            self._state = {"state": "working", "step": "", "error": ""}
        threading.Thread(target=self._work, args=(server, set_up), daemon=True).start()
        return self.status()

    def _work(self, server: "AssistantServer", set_up: Callable[..., dict[str, Any]]) -> None:
        try:
            account = set_up(server.unit_dir, lambda step: self._set(step=step))
            _save(server, "dav", pim_accounts.validate_pim({"dav": account})["dav"])
            self._set(state="done", step="", error="")
        except Exception as error:  # noqa: BLE001 - the page shows any failure
            self._set(state="failed", step="", error=str(error))


def _radicale_view(server: "AssistantServer") -> dict[str, Any]:
    current = radicale_setup.state()
    set_up = bool(current.get("port"))
    in_use = set_up and _stored(server, "dav")["url"] == radicale_setup.own_url(current)
    return {"set_up": set_up, "in_use": in_use, "shared": bool(current.get("shared")), "user": current.get("user", ""),
            "addresses": radicale_setup.device_addresses(current) if set_up else [],
            "job": server.radicale_job.status()}


def _view(server: "AssistantServer") -> dict[str, Any]:
    dav, mail = _stored(server, "dav"), _stored(server, "mail")
    return {"ok": True, "radicale": _radicale_view(server),
            "dav": {**{key: value for key, value in dav.items() if key != "password"}, "has_password": bool(dav["password"]),
                    "ready": pim_accounts.dav_ready(server.settings)},
            "mail": {**{key: value for key, value in mail.items() if key != "password"},
                     "has_password": bool(mail["password"]), "ready": pim_accounts.mail_ready(server.settings)}}


def _password(body: dict[str, Any], saved: dict[str, Any], server_key: str) -> str:
    given = body.get("password")
    if isinstance(given, str) and given:
        return given
    same = body.get(server_key) == saved.get(server_key) and body.get("user") == saved.get("user")
    return saved.get("password", "") if same else ""


def _bad(message: str) -> Reply:
    return 400, {"ok": False, "error": message}


def _dav_account(server: "AssistantServer", body: dict[str, Any]) -> dict[str, Any]:
    saved = _stored(server, "dav")
    account = {"url": str(body.get("url") or "").strip(), "user": str(body.get("user") or "").strip(),
               "password": _password(body, saved, "url"), "calendars": body.get("calendars", []),
               "address_books": body.get("address_books", []), "default_calendar": str(body.get("default_calendar") or ""),
               # The page never edits the certificate: it stays with the server it belongs to.
               "certificate": saved.get("certificate", "") if str(body.get("url") or "").strip() == saved.get("url") else ""}
    account = pim_accounts.validate_pim({"dav": account})["dav"]
    if not account["url"] or not account["user"] or not account["password"]:
        raise pim_accounts.PimError("Give the server's address, your user name and an app password.")
    if plain_internet_address(account["url"]):
        raise pim_accounts.PimError("That address is plain http over the internet; use https so the password stays private.")
    return account


def status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, _view(server)


def dav_discover(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        account = _dav_account(server, body)
        found = DavClient(account["url"], account["user"], account["password"], account["certificate"]).discover()
    except (pim_accounts.PimError, DavError) as error:
        return _bad(str(error))
    return 200, {"ok": True, **found}


def _save(server: "AssistantServer", name: str, account: dict[str, Any]) -> None:
    def apply(settings: dict[str, Any]) -> None:
        settings["pim"] = {**pim_accounts.defaults(), **(settings.get("pim") or {}), name: account}
    server.mutate_settings(apply)


def dav_save(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        account = _dav_account(server, body)
        found = DavClient(account["url"], account["user"], account["password"], account["certificate"]).discover()
        known = {item["url"] for item in found["calendars"]} | {item["url"] for item in found["address_books"]}
        if not set(account["calendars"]) | set(account["address_books"]) <= known:
            raise pim_accounts.PimError("A chosen calendar or address book is not on the server any more.")
        _save(server, "dav", account)
    except (pim_accounts.PimError, DavError, SettingsError) as error:
        return _bad(str(error))
    return 200, _view(server)


def _mail_account(server: "AssistantServer", body: dict[str, Any]) -> dict[str, Any]:
    saved = _stored(server, "mail")
    given = {key: body[key] for key in MAIL_FIELDS if key in body}
    account = pim_accounts.validate_pim({"mail": {**saved, **given, "password": _password(body, saved, "imap_host")}})["mail"]
    if not account["smtp_host"] and not account["read_only"]:
        raise pim_accounts.PimError("Give the outgoing mail server to enable sending.")
    if not account["imap_host"] or not account["user"] or not account["password"]:
        raise pim_accounts.PimError("Give the incoming mail server, your user name and password.")
    return account


def mail_guess(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, **mail_client.guess_settings(str(body.get("address") or ""))}
    except mail_client.MailError as error:
        return _bad(str(error))


def mail_check(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, "message": mail_client.check(_mail_account(server, body))}
    except (pim_accounts.PimError, mail_client.MailError) as error:
        return _bad(str(error))


def mail_save(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        account = _mail_account(server, body)
        mail_client.check(account)
        _save(server, "mail", account)
    except (pim_accounts.PimError, mail_client.MailError, SettingsError) as error:
        return _bad(str(error))
    return 200, _view(server)


def _remover(name: str) -> Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]:
    def remove(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
        try:
            _save(server, name, dict(pim_accounts.DEFAULTS[name]))
        except SettingsError as error:
            return _bad(str(error))
        return 200, _view(server)
    return remove


def radicale_start(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    dav = _stored(server, "dav")
    if dav["url"] and not (radicale_setup.is_set_up() and dav["url"] == radicale_setup.own_url()):
        return _bad("Disconnect your current calendar server first.")
    try:
        server.radicale_job.start(server)
    except ValueError as error:
        return _bad(str(error))
    return 200, _view(server)


def radicale_share(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    dav = _stored(server, "dav")
    if not (radicale_setup.is_set_up() and dav["url"] == radicale_setup.own_url()):
        return _bad("Happy Bot's calendar server is not the one in use.")
    on = body.get("share") is True
    password = str(body.get("password") or "") if on else dav["password"]
    try:
        account = radicale_setup.share(server.unit_dir, on, password)
        _save(server, "dav", pim_accounts.validate_pim({"dav": {**account, "calendars": dav["calendars"] or
                                                                 account["calendars"], "address_books":
                                                                 dav["address_books"] or account["address_books"],
                                                                 "default_calendar": dav["default_calendar"] or
                                                                 account["default_calendar"]}})["dav"])
    except (SetupError, pim_accounts.PimError, SettingsError) as error:
        return _bad(str(error))
    return 200, _view(server)


def radicale_remove(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    in_use = radicale_setup.is_set_up() and _stored(server, "dav")["url"] == radicale_setup.own_url()
    try:
        radicale_setup.remove(server.unit_dir)
        if in_use:
            _save(server, "dav", dict(pim_accounts.DEFAULTS["dav"]))
    except (SetupError, SettingsError) as error:
        return _bad(str(error))
    return 200, _view(server)


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/pim"): status,
    ("POST", "/pim/dav/discover"): dav_discover,
    ("POST", "/pim/dav"): dav_save,
    ("POST", "/pim/dav/remove"): _remover("dav"),
    ("POST", "/pim/mail/guess"): mail_guess,
    ("POST", "/pim/mail/check"): mail_check,
    ("POST", "/pim/mail"): mail_save,
    ("POST", "/pim/mail/remove"): _remover("mail"),
    ("POST", "/pim/radicale/setup"): radicale_start,
    ("POST", "/pim/radicale/share"): radicale_share,
    ("POST", "/pim/radicale/remove"): radicale_remove,
}
