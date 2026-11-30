"""Happy Bot's own calendar and contacts server (Radicale), for a user who has no CalDAV/CardDAV server.

The Calendar & mail step's "Set up my own calendar & contacts" (pim_routes.py ``RadicaleJob``) calls
``set_up``; the account it returns is saved as the user's ``pim.dav`` account, so the calendar and contact
tools reach it like any other server (dav_client.py). Nothing here runs until the user chooses it.

- **Program:** Radicale (``PACKAGE``, pure Python, from PyPI), installed with uv into Happy Bot's private
  feature environment (feature_runtime.py ``install_python_package``, a reviewed, pinned package), run as
  the user service ``UNIT`` (marked ``X-HappyBot=yes``; ``PartOf`` and wanted by the daemon, so it runs
  while the user's session does, like Happy Bot's other services).
- **Files** (``folder()``, 0700, under ``$XDG_DATA_HOME/happy-bot/radicale``): ``config``, ``users``
  (htpasswd, one user, a SHA-512 crypt hash made with the passlib Radicale ships), ``collections`` (the
  user's calendars and contacts, kept when the server is removed), ``state.json`` (port, user, whether
  shared) and, when shared, ``certificate.pem``/``key.pem``.
- **Account:** the user's login name, and a random password Happy Bot keeps in its settings. Radicale
  creates the first calendar ("Personal") and address book ("Contacts") at the first login
  (``predefined_collections``); ``set_up`` logs in once to have them made and lists them.
- **This computer only** by default: it listens on 127.0.0.1, over plain HTTP, which never leaves the
  computer. ``share(True, password)`` (the user's choice in the step) lets the user's phone and other
  computers sync: it listens on every address of this computer, over HTTPS with a self-signed
  certificate made here with ``openssl`` (the password would otherwise cross the network readable),
  and with the password the user typed, for those devices. Happy Bot itself keeps using
  ``https://127.0.0.1``, trusting exactly that certificate (``pim.dav.certificate``). ``share(False)``
  goes back to this computer only. A firewall on this computer may still need the port opened; Happy
  Bot does not change firewall rules.

``remove`` stops the server and deletes its service; the calendars and contacts stay in ``collections``.

Threading: ``set_up``, ``share`` and ``remove`` are serialised by ``LOCK`` and block (an install, a
start); callers run them off request threads where they take long (pim_routes.py ``RadicaleJob``).
"""

from __future__ import annotations

import getpass
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import feature_runtime, user_timers
from .dav_client import DavClient, DavError
from .feature_runtime import SetupError
from .runtime_paths import DAEMON_UNIT, write_private_file

PACKAGE = "radicale==3.9.2"
UNIT = "happy-bot-radicale.service"
START_SECONDS = 60
MIN_PASSWORD = 8
CALENDAR, ADDRESS_BOOK = "personal", "contacts"
# Made by Radicale for a user at their first login (storage.predefined_collections).
COLLECTIONS = {
    CALENDAR: {"tag": "VCALENDAR", "D:displayname": "Personal", "C:supported-calendar-component-set": "VEVENT,VTODO"},
    ADDRESS_BOOK: {"tag": "VADDRESSBOOK", "D:displayname": "Contacts"},
}
LOCK = threading.Lock()


def folder() -> Path:
    return feature_runtime.folder().parent / "radicale"


def state() -> dict[str, Any]:
    try:
        saved = json.loads((folder() / "state.json").read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(value: dict[str, Any]) -> None:
    folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_file(folder() / "state.json", json.dumps(value))


def is_set_up() -> bool:
    return bool(state().get("port"))


def own_url(current: dict[str, Any] | None = None) -> str:
    """The address Happy Bot itself uses (always 127.0.0.1; HTTPS while shared)."""
    current = current or state()
    return f"{'https' if current.get('shared') else 'http'}://127.0.0.1:{current['port']}/"


def certificate_path() -> Path:
    return folder() / "certificate.pem"


def config_text(current: dict[str, Any], base: Path) -> str:
    """Radicale's configuration for ``current`` (``port``, ``shared``), with its files under ``base``."""
    host = "0.0.0.0" if current.get("shared") else "127.0.0.1"
    tls = (f"ssl = True\ncertificate = {base / 'certificate.pem'}\nkey = {base / 'key.pem'}\n"
           if current.get("shared") else "ssl = False\n")
    return (f"[server]\nhosts = {host}:{int(current['port'])}\n{tls}max_connections = 8\n\n"
            f"[auth]\ntype = htpasswd\nhtpasswd_filename = {base / 'users'}\nhtpasswd_encryption = sha512\n"
            "delay = 2\n\n"
            "[rights]\ntype = owner_only\n\n"
            f"[storage]\nfilesystem_folder = {base / 'collections'}\n"
            f"predefined_collections = {json.dumps(COLLECTIONS)}\n\n"
            "[web]\ntype = internal\n\n"
            "[logging]\nlevel = warning\nmask_passwords = True\n")


def unit_text(python: Path, config: Path) -> str:
    q = user_timers.quote_exec
    return ("[Unit]\nDescription=Happy Bot calendar & contacts (Radicale)\nX-HappyBot=yes\n"
            f"PartOf={DAEMON_UNIT}\n"
            f"[Service]\nExecStart={q(str(python))} -m radicale --config {q(str(config))}\nUMask=0077\n"
            "Restart=on-failure\nRestartSec=5\n"
            f"[Install]\nWantedBy={DAEMON_UNIT}\n")


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _hash(python: Path, password: str) -> str:
    """A SHA-512 crypt hash of ``password``, made by the passlib in Radicale's own environment."""
    try:
        done = subprocess.run([str(python), "-c", "import sys; from passlib.hash import sha512_crypt; "
                               "print(sha512_crypt.hash(sys.stdin.read()))"],
                              input=password, capture_output=True, text=True, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise SetupError("The calendar server's password could not be saved.") from error
    return done.stdout.strip()


def _write_files(current: dict[str, Any], python: Path, password: str) -> None:
    base = folder()
    (base / "collections").mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_file(base / "users", f"{current['user']}:{_hash(python, password)}\n")
    write_private_file(base / "config", config_text(current, base))


def lan_addresses() -> list[str]:
    """This computer's addresses on its networks (IPv4, not loopback), for the user's other devices."""
    try:
        listed = json.loads(subprocess.run(["ip", "-j", "-4", "address", "show", "scope", "global"],
                                           capture_output=True, text=True, timeout=5).stdout or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return [item["local"] for entry in listed for item in entry.get("addr_info", []) if item.get("local")]


def _make_certificate() -> None:
    """A self-signed certificate for this computer's name, its network addresses and 127.0.0.1."""
    openssl = shutil.which("openssl")
    if not openssl:
        raise SetupError("Sharing needs the openssl command to make a certificate; install OpenSSL first.")
    host = re.sub(r"[^A-Za-z0-9.-]", "", socket.gethostname()) or "localhost"
    names = [f"DNS:{host}", f"DNS:{host}.local", "DNS:localhost", "IP:127.0.0.1",
             *(f"IP:{address}" for address in lan_addresses())]
    key, certificate = folder() / "key.pem", certificate_path()
    try:
        subprocess.run([openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-nodes", "-days", "3650", "-subj", f"/CN={host}", "-addext",
                        "subjectAltName=" + ",".join(names), "-keyout", str(key), "-out", str(certificate)],
                       capture_output=True, timeout=60, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise SetupError("The certificate for sharing could not be made.") from error
    key.chmod(0o600)
    certificate.chmod(0o600)


def _start(unit_dir: Path, python: Path) -> None:
    unit_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = unit_dir / UNIT
    if path.exists() and user_timers.read_setting(path, "X-HappyBot") != "yes":
        raise SetupError("A different service already uses Happy Bot's calendar server unit name.")
    write_private_file(path, unit_text(python, folder() / "config"))
    user_timers.systemctl("daemon-reload")
    user_timers.systemctl("enable", UNIT)
    ok, message = user_timers.systemctl("restart", UNIT)
    if not ok:
        raise SetupError(f"The calendar server could not be started: {message}")


def account(current: dict[str, Any], password: str, wait: float = START_SECONDS) -> dict[str, Any]:
    """Log in (Radicale then makes the first calendar and address book) and return the ``pim.dav`` account."""
    certificate = str(certificate_path()) if current.get("shared") else ""
    client = DavClient(own_url(current), current["user"], password, certificate)
    deadline = time.monotonic() + wait
    while True:
        try:
            found = client.discover()
            break
        except DavError as error:
            if "did not accept" in str(error) or time.monotonic() > deadline:
                raise SetupError(f"The calendar server did not answer: {error}") from error
            time.sleep(1)
    calendars = [item["url"] for item in found["calendars"]]
    books = [item["url"] for item in found["address_books"]]
    default = next((url for url in calendars if url.rstrip("/").endswith("/" + CALENDAR)), calendars[0] if calendars else "")
    return {"url": own_url(current), "user": current["user"], "password": password, "calendars": calendars,
            "address_books": books, "default_calendar": default, "certificate": certificate}


def set_up(unit_dir: Path, progress: Callable[[str], None] = lambda message: None) -> dict[str, Any]:
    """Install (or repair) and start the server for this computer only; the ``pim.dav`` account for it."""
    with LOCK:
        progress("Installing Radicale")
        python = feature_runtime.install_python_package(PACKAGE)
        current = state()
        current = {"port": current.get("port") or _free_port(), "user": current.get("user") or getpass.getuser(),
                   "shared": False}
        password = secrets.token_urlsafe(24)
        _write_files(current, python, password)
        _save_state(current)
        progress("Starting your calendar server")
        _start(unit_dir, python)
        return account(current, password)


def share(unit_dir: Path, on: bool, password: str) -> dict[str, Any]:
    """Let other devices sync (``on``, with the password they will use) or keep it to this computer.

    ``password`` is the account's password: typed by the user when sharing is switched on (at least
    ``MIN_PASSWORD`` characters), the saved one when it is switched off.
    """
    with LOCK:
        current = state()
        if not current.get("port"):
            raise SetupError("Happy Bot has not set up a calendar server.")
        if on and len(password) < MIN_PASSWORD:
            raise SetupError(f"Choose a password of at least {MIN_PASSWORD} characters for your other devices.")
        python = feature_runtime.managed_python(PACKAGE)
        if on:
            _make_certificate()
        current = {**current, "shared": bool(on)}
        _write_files(current, python, password)
        _save_state(current)
        _start(unit_dir, python)
        return account(current, password)


def device_addresses(current: dict[str, Any] | None = None) -> list[str]:
    """Where the user's other devices reach the server while it is shared (none otherwise)."""
    current = current or state()
    if not current.get("shared"):
        return []
    host = re.sub(r"[^A-Za-z0-9.-]", "", socket.gethostname())
    return [f"https://{name}:{current['port']}/" for name in (*lan_addresses(), *([f"{host}.local"] if host else []))]


def running() -> bool:
    ok, _message = user_timers.systemctl("is-active", "--quiet", UNIT)
    return ok


def remove(unit_dir: Path) -> None:
    """Stop the server and delete its service; the calendars and contacts stay in ``folder()``."""
    with LOCK:
        path = unit_dir / UNIT
        if path.exists() and user_timers.read_setting(path, "X-HappyBot") == "yes":
            user_timers.systemctl("disable", "--now", UNIT)
            path.unlink()
            user_timers.systemctl("daemon-reload")
        current = state()
        if current:
            _save_state({"user": current.get("user", ""), "removed": True})
