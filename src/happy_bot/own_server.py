"""Finding the model service on a server the user owns: "Use my own server" in model setup.

Home labs run their models on another computer: on the home network, over a VPN (Tailscale, WireGuard)
or on a rented server. The user types only what they know, such as ``192.168.1.50:11434``,
``ai.example.com`` or a full ``https://…/v1`` address, and an API key if the server wants one.
``probe`` turns that into the OpenAI-compatible base address by trying the usual shapes in order
(``candidates``: https before http when no scheme is given, and ``/v1`` before the bare address when no
path is given), asking each for its model list (``list_models``), and returns the first that answers
with its models. When none does it says why in words a user can act on (``_advice``): nothing
listening, a key needed, or no answer at all.

The probe runs while the server is not yet one of the user's own (``network.own_servers``), so its
candidates are let through Local only for the probe's duration: the user asked for this server by
address, and model setup marks the result as their own server (``own_server``), which counts as
private wherever it is (network.py). ``unencrypted`` reports plain http to an internet address, which
setup confirms with the user before saving (model_setup.py). Runs on the request's thread; each try
waits at most ``TIMEOUT`` seconds.
"""

from __future__ import annotations

import re
from typing import Any

from . import network
from .providers import ProviderError
from .providers.openai_compatible import list_models

TIMEOUT = 6.0


class ServerError(ValueError):
    """The server could not be found or used; the message says what to check."""


def candidates(address: str) -> list[str]:
    """The base addresses to try for what the user typed, most likely first."""
    text = address.strip().rstrip("/")
    if not text or any(ch.isspace() for ch in text):
        raise ServerError("Type the server's address, such as 192.168.1.50:11434 or ai.example.com.")
    match = re.match(r"^(https?)://(.+)$", text, re.I)
    schemes = [match.group(1).lower()] if match else ["https", "http"]
    rest = match.group(2) if match else text
    host, slash, path = rest.partition("/")
    paths = [f"/{path}"] if slash and path else ["/v1", ""]
    found = []
    for scheme in schemes:
        for suffix in paths:
            url = f"{scheme}://{host}{suffix}"
            if network.origin(url) is None:
                raise ServerError("That is not a server address. Use a name or IP address, with :port if it has one.")
            found.append(url)
    return found


def _advice(errors: list[str]) -> str:
    text = " ".join(errors).lower()
    if "401" in text or "403" in text or "api key" in text or "unauthor" in text:
        return "The server wants an API key, or did not accept the one given. Check the key and try again."
    if "refused" in text:
        return ("Nothing is listening at that address. Check that the model server is running and listens on "
                "the network, not only on itself (for Ollama, set OLLAMA_HOST=0.0.0.0), and that its firewall "
                "allows the port.")
    if "name or service not known" in text or "nodename" in text or "resolve" in text:
        return "That server name was not found. Check the spelling, or use its IP address."
    if "timed out" in text or "no route" in text or "unreachable" in text:
        return ("The server did not answer. Check the address, and that this computer can reach that network "
                "(is the VPN connected?).")
    return "The server answered, but not like a model service. Check the port and the address's path, such as /v1."


def probe(address: str, api_key: str = "") -> dict[str, Any]:
    """``{"base_url", "models": [ids], "unencrypted"}`` for the first candidate that lists its models."""
    tries = candidates(address)
    allowed = frozenset(network.origin(url) for url in tries)
    previous = network.own_servers.get()
    token = network.own_servers.set(lambda: previous() | allowed)
    errors = []
    try:
        for url in tries:
            try:
                models = list_models(url, api_key.strip(), timeout=TIMEOUT)
            except ProviderError as error:
                errors.append(str(error))
                continue
            names = sorted({entry["id"] for entry in models})
            if not names:
                errors.append("no models")
                raise ServerError("The server answered, but has no models yet. Add one on the server, then try again.")
            return {"base_url": url, "models": names, "unencrypted": network.plain_internet_address(url)}
    finally:
        network.own_servers.reset(token)
    raise ServerError(_advice(errors))
