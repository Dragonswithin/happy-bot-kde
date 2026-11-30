"""The user's Home Assistant: its settings (``home``), a small REST client, and finding devices by name.

Happy Bot talks to the user's own Home Assistant (self-hosted; Phase 23, docs/ROADMAP.md) through its REST
API with a long-lived access token the user makes in Home Assistant (Profile → Security), over the
standard library:

- ``check()``: ``GET /api/`` and ``/api/config`` (its name and version), used when connecting.
- ``entities()``: every entity (``GET /api/states``) with its area, read in one request through the
  template API (``area_name``), as ``Entity`` values.
- ``call(domain, service, data)``: ``POST /api/services/<domain>/<service>``.
- ``WebSocketSession`` and ``long_lived_token(url, access_token)``: Home Assistant's websocket API (the
  only way it issues a long-lived access token or confirms its web server settings), for a Home
  Assistant Happy Bot set up itself (homeassistant_setup.py). The exchange is a few frames, done with the
  standard library.

Settings (``home``, validated by ``validate_home``; settings.py stores them and hides the token from
clients): ``url`` (such as ``http://homeassistant.local:8123``; plain http is allowed only to this
computer or the local network, network.py rules) and ``token`` (a secret, never sent back).

``find(entities, words)`` turns what the user says ("living room lights", "upstairs temperature") into
entities: the words are matched against each entity's area, name and id, and a word naming a kind of
device ("lights", "fan", "thermostat") keeps only that kind (``KIND_WORDS``). ``is_security`` marks what
always asks first: locks, alarm panels, garage doors and gates, and anything else in a security domain
(``SECURITY_DOMAINS``).

Every request has a ``TIMEOUT``; failures raise ``HomeError`` with a plain reason (a 401 says the token
was not accepted).
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import struct
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

TIMEOUT = 15
DEFAULTS = {"url": "", "token": ""}
SECURITY_DOMAINS = ("lock", "alarm_control_panel")
SECURITY_CLASSES = ("garage", "gate", "door")  # cover device classes that open the house
KIND_WORDS = {
    "light": ("light", "lights", "lamp", "lamps"), "switch": ("switches", "plug", "plugs", "outlet", "outlets"),
    "fan": ("fan", "fans"), "climate": ("thermostat", "heating", "heater", "ac", "air conditioning", "climate"),
    "cover": ("blind", "blinds", "shade", "shades", "curtain", "curtains", "garage", "cover"),
    "lock": ("lock", "locks", "door lock"), "scene": ("scene", "scenes"), "media_player": ("tv", "speaker", "player"),
    "sensor": ("temperature", "humidity", "sensor", "sensors"),
}
# Words about what to do, never part of a device's name.
_FILLER = {"the", "a", "an", "my", "in", "on", "of", "all", "turn", "off", "switch", "set", "to", "is", "what", "whats",
           "what's", "how", "warm", "hot", "cold"}


class HomeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Entity:
    entity_id: str
    name: str
    area: str
    state: str
    attributes: dict[str, Any]

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]


def validate_home(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise HomeError("'home' must be an object")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise HomeError(f"'home': unknown setting {sorted(unknown)[0]!r}")
    merged = {**DEFAULTS, **raw}
    for key in DEFAULTS:
        if not isinstance(merged[key], str) or len(merged[key]) > 2000 or "\n" in merged[key]:
            raise HomeError(f"home.{key} must be one line of text")
    url = merged["url"].strip().rstrip("/")
    if url and (urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname):
        raise HomeError("home.url must be Home Assistant's address, such as http://homeassistant.local:8123")
    return {"url": url, "token": merged["token"].strip()}


def ready(settings: dict[str, Any]) -> bool:
    home = settings.get("home") or {}
    return bool(home.get("url") and home.get("token"))


class HomeAssistant:
    def __init__(self, url: str, token: str) -> None:
        self.url = url.rstrip("/")
        self._token = token

    def _request(self, method: str, path: str, body: Any = None) -> Any:
        request = urllib.request.Request(
            self.url + path, method=method, data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json",
                     "User-Agent": "Happy Bot"})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                content = response.read()
        except urllib.error.HTTPError as error:
            with error:
                if error.code == 401:
                    raise HomeError("Home Assistant did not accept the access token.") from error
                detail = error.read().decode("utf-8", "replace")[:200]
                raise HomeError(f"Home Assistant answered {error.code} for {path}: {detail}") from error
        except (urllib.error.URLError, OSError) as error:
            raise HomeError(f"Home Assistant at {self.url} did not answer: {getattr(error, 'reason', error)}") from error
        if path == "/api/template":
            return content.decode("utf-8", "replace")
        try:
            return json.loads(content or b"null")
        except ValueError as error:
            raise HomeError("Home Assistant's answer could not be read.") from error

    def check(self) -> dict[str, str]:
        """``{"name", "version"}`` of the Home Assistant, after proving the address and token work."""
        self._request("GET", "/api/")
        config = self._request("GET", "/api/config") or {}
        return {"name": str(config.get("location_name") or "Home"), "version": str(config.get("version") or "")}

    def entities(self) -> list[Entity]:
        states = self._request("GET", "/api/states") or []
        areas: dict[str, str] = {}
        template = "{% for s in states %}{{ s.entity_id }}\t{{ area_name(s.entity_id) or '' }}\n{% endfor %}"
        try:
            for line in self._request("POST", "/api/template", {"template": template}).splitlines():
                entity_id, _, area = line.partition("\t")
                areas[entity_id.strip()] = area.strip()
        except HomeError:
            pass  # an older Home Assistant without area_name: names alone still match
        return [Entity(item["entity_id"], str((item.get("attributes") or {}).get("friendly_name") or item["entity_id"]),
                       areas.get(item["entity_id"], ""), str(item.get("state", "")), dict(item.get("attributes") or {}))
                for item in states if isinstance(item, dict) and item.get("entity_id")]

    def call(self, domain: str, service: str, data: dict[str, Any]) -> Any:
        return self._request("POST", f"/api/services/{domain}/{service}", data)


def _frame(text: str) -> bytes:
    """One masked text frame, as a websocket client must send."""
    payload = text.encode("utf-8")
    mask = os.urandom(4)
    size = len(payload)
    head = bytes([0x81]) + (bytes([0x80 | size]) if size < 126 else bytes([0x80 | 126]) + struct.pack(">H", size))
    return head + mask + bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))


def _read_exact(connection: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = connection.recv(count - len(data))
        if not chunk:
            raise HomeError("Home Assistant closed the connection.")
        data += chunk
    return data


def _receive(connection: socket.socket) -> dict[str, Any]:
    """The next text message (server frames are not masked); control frames are skipped."""
    while True:
        first, second = _read_exact(connection, 2)
        size = second & 0x7F
        if size == 126:
            size = struct.unpack(">H", _read_exact(connection, 2))[0]
        elif size == 127:
            size = struct.unpack(">Q", _read_exact(connection, 8))[0]
        payload = _read_exact(connection, size)
        if first & 0x0F == 0x1:
            return json.loads(payload)
        if first & 0x0F == 0x8:
            raise HomeError("Home Assistant closed the connection.")


class WebSocketSession:
    """Home Assistant's websocket API on this computer, signed in with an access token.

    ``call(type, **fields)`` sends one command and returns its result, raising ``HomeError`` when Home
    Assistant reports a failure. Used as a context manager; for a Home Assistant Happy Bot set up itself
    (homeassistant_setup.py), on plain http to this computer only.
    """

    def __init__(self, url: str, access_token: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != "http" or not parts.hostname:
            raise HomeError("Only a Home Assistant on this computer is set up this way.")
        self._address = (parts.hostname, parts.port or 80)
        self._host = parts.netloc
        self._token = access_token
        self._next = 1
        self._connection: socket.socket | None = None

    def __enter__(self) -> "WebSocketSession":
        connection = socket.create_connection(self._address, timeout=TIMEOUT)
        self._connection = connection
        key = base64.b64encode(os.urandom(16)).decode()
        connection.sendall((f"GET /api/websocket HTTP/1.1\r\nHost: {self._host}\r\nUpgrade: websocket\r\n"
                            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
                           .encode())
        response = b""
        while b"\r\n\r\n" not in response:
            response += _read_exact(connection, 1)
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            raise HomeError("Home Assistant did not open its websocket.")
        if _receive(connection).get("type") != "auth_required":
            raise HomeError("Home Assistant's websocket answered unexpectedly.")
        connection.sendall(_frame(json.dumps({"type": "auth", "access_token": self._token})))
        if _receive(connection).get("type") != "auth_ok":
            raise HomeError("Home Assistant did not accept the sign-in.")
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def call(self, kind: str, **fields: Any) -> Any:
        assert self._connection is not None, "use WebSocketSession as a context manager"
        ident, self._next = self._next, self._next + 1
        self._connection.sendall(_frame(json.dumps({"id": ident, "type": kind, **fields})))
        while True:
            reply = _receive(self._connection)
            if reply.get("id") == ident and reply.get("type") == "result":
                break
        if not reply.get("success"):
            raise HomeError(f"Home Assistant refused {kind}: {(reply.get('error') or {}).get('message', '')}")
        return reply.get("result")


def long_lived_token(url: str, access_token: str, name: str = "Happy Bot", days: int = 3650) -> str:
    """A long-lived access token from a Home Assistant on plain http at ``url`` (this computer).

    Home Assistant refuses a second long-lived token with the same name, so a token Happy Bot made
    before (a home set up again) is deleted first: Happy Bot keeps one.
    """
    with WebSocketSession(url, access_token) as session:
        for old in session.call("auth/refresh_tokens") or []:
            if old.get("type") == "long_lived_access_token" and old.get("client_name") == name:
                session.call("auth/delete_refresh_token", refresh_token_id=old["id"])
        token = session.call("auth/long_lived_access_token", client_name=name, lifespan=days)
    if not isinstance(token, str):
        raise HomeError("Home Assistant made no access token.")
    return token


def client(settings: dict[str, Any]) -> HomeAssistant:
    home = settings.get("home") or {}
    return HomeAssistant(home.get("url", ""), home.get("token", ""))


def _words(text: str) -> list[str]:
    return [word for word in re.findall(r"[a-z0-9_]+", text.lower().replace("'", "")) if word not in _FILLER]


def find(entities: list[Entity], words: str) -> list[Entity]:
    """The entities that ``words`` names (see the module docstring); exact ids win."""
    text = words.strip().lower()
    exact = [entity for entity in entities if entity.entity_id == text]
    if exact:
        return exact
    wanted = _words(text)
    kinds = {domain for domain, names in KIND_WORDS.items() for name in names
             if re.search(rf"\b{re.escape(name)}\b", text)}
    named = [word for word in wanted if not any(word in names for names in KIND_WORDS.values())]
    found = []
    for entity in entities:
        haystack = f"{entity.area} {entity.name} {entity.entity_id.replace('_', ' ')}".lower()
        if kinds and entity.domain not in kinds:
            if not ("sensor" in kinds and entity.domain in ("sensor", "climate")):
                continue
        if all(word in haystack for word in named) and (named or kinds):
            found.append(entity)
    if "temperature" in text:
        temperature = [entity for entity in found if entity.attributes.get("device_class") == "temperature"
                       or entity.domain == "climate"]
        found = temperature or found
    return found


def is_security(entity: Entity) -> bool:
    return entity.domain in SECURITY_DOMAINS or (
        entity.domain == "cover" and entity.attributes.get("device_class") in SECURITY_CLASSES)


def describe(entity: Entity) -> str:
    """One line: name, area, state with its unit, and the useful attributes."""
    unit = entity.attributes.get("unit_of_measurement", "")
    parts = [f"{entity.name} ({entity.entity_id}{', ' + entity.area if entity.area else ''}): {entity.state}{unit and ' ' + unit}"]
    attributes = entity.attributes
    if entity.domain == "light" and attributes.get("brightness") is not None:
        parts.append(f"brightness {round(int(attributes['brightness']) * 100 / 255)}%")
    if entity.domain == "climate":
        for key, label in (("current_temperature", "now"), ("temperature", "set to"), ("hvac_action", "")):
            if attributes.get(key) is not None:
                parts.append(f"{label} {attributes[key]}".strip())
    return ", ".join(parts)
