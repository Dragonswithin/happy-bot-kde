"""Destination checks shared by model services, speech, MCP and the public page reader.

"On this computer" means a loopback address (``is_local_address``). A model the user added as their
own server (the model setting ``own_server``, from "Use my own server" in setup), and the user's
Immich for photo search (photo_library.py) and their own image generator (pictures.py), count the same,
wherever it is: ``is_private_model`` says so for one model, and while Local only is on,
``check_destination`` lets connections to those servers' origins through (``own_servers``, set for
each request by the daemon like ``local_only``). ``plain_internet_address`` tells setup when such a
server would be reached unencrypted over the internet, so it can warn before saving.
"""

import functools
import http.client
import ipaddress
import re
import socket
from contextvars import ContextVar
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener,
)


# A request may span several model/tool calls while Settings changes on another
# thread. Consult the serving daemon immediately before each new connection.
local_only = ContextVar("happy_bot_local_only", default=lambda: False)
# The origins of the user's own model servers (``own_server_origins``); Local only lets them through.
own_servers = ContextVar("happy_bot_own_servers", default=lambda: frozenset())


def check_destination(url, public=False):
    if local_only.get()() and (public or not (is_local_address(url) or origin(url) in own_servers.get()())):
        raise URLError("Local only is enabled. This connection was declined.")


def origin(url):
    """Return a comparable HTTP origin, or None for an ambiguous or unsupported URL."""
    if not isinstance(url, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or
                not re.fullmatch(r"(?:\[[0-9A-Fa-f:.]+\]|[^\s:@%\\\[\]]+)(?::[0-9]+)?", parts.netloc) or
                parts.netloc.endswith(":") or parts.port == 0):
            return None
        return (parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except ValueError:
        return None


def same_origin(left, right):
    first = origin(left)
    return first is not None and first == origin(right)


def is_loopback_host(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_local_address(url):
    destination = origin(url)
    return destination is not None and is_loopback_host(destination[1])


def is_private_model(model):
    """Whether chats with ``model`` stay with the user: it runs on this computer, or the user added it as
    their own server (``own_server``). Everything else is an online service."""
    return model.get("own_server") is True or is_local_address(str(model.get("base_url") or ""))


def own_server_origins(settings):
    """The origins of every model the user added as their own server, of their Immich (photo search) and of
    their own image generator (pictures.py ``own_server``)."""
    found = {origin(model.get("base_url")) for model in (settings.get("models") or {}).values()
             if model.get("own_server") is True and origin(model.get("base_url"))}
    photos = settings.get("photos") or {}
    if photos.get("enabled") and photos.get("source", "immich") == "immich" and origin(photos.get("url")):
        found.add(origin(photos["url"]))
    drawing = settings.get("pictures") or {}
    if drawing.get("enabled") and drawing.get("own_server") and origin(drawing.get("url")):
        found.add(origin(drawing["url"]))
    return frozenset(found)


_PRIVATE_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".ts.net")
_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")  # carrier-grade NAT; Tailscale's addresses


def _private_ip(ip):
    return ip.is_private or ip.is_loopback or ip.is_link_local or (ip.version == 4 and ip in _SHARED_ADDRESS_SPACE)


def plain_internet_address(url, resolve=socket.getaddrinfo):
    """Whether ``url`` is plain ``http`` to a host on the internet, where anyone on the way could read it.
    A home-network or VPN address (private ranges, Tailscale's 100.64.0.0/10, ``.local``-style names or a
    name that resolves only to such addresses) is not; a name that cannot be resolved counts as internet."""
    destination = origin(url)
    if destination is None or destination[0] != "http":
        return False
    host = destination[1]
    try:
        return not _private_ip(ipaddress.ip_address(host))
    except ValueError:
        pass
    if "." not in host or host.lower().endswith(_PRIVATE_SUFFIXES):
        return False
    try:
        addresses = {ipaddress.ip_address(entry[4][0].split("%")[0]) for entry in resolve(host, None)}
    except (OSError, ValueError, UnicodeError):
        return True
    return not addresses or not all(_private_ip(address) for address in addresses)


def server_permitted(settings, name):
    if not settings.get("agent", {}).get("local_only"):
        return True
    entry = settings.get("tool_servers", {}).get(name, {})
    if entry.get("url") and not is_local_address(entry["url"]):
        return False
    roles = settings.get("roles", {})
    return (name != roles.get("web_search", {}).get("server")
            or name == roles.get("file_search", {}).get("server"))


def _connect_checked(address, timeout, source_address, *, public):
    """Connect using the checked sockaddr directly, leaving the TLS hostname untouched."""
    host, port = address
    candidates = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for _, _, _, _, sockaddr in candidates:
        ip = ipaddress.ip_address(sockaddr[0])
        if public:
            allowed = ip.is_global and not ip.is_multicast and not ip.is_reserved
            if ip.version == 6:
                # Transition mechanisms can encapsulate a non-public IPv4 destination.
                allowed = allowed and not (ip.ipv4_mapped or ip.sixtofour or ip.teredo or
                                           ip in ipaddress.ip_network("64:ff9b::/96"))
        else:
            allowed = ip.is_loopback
        if not allowed:
            raise OSError("The resolved address is outside the allowed network.")
    last_error = None
    for family, kind, protocol, _, sockaddr in candidates:
        connection = socket.socket(family, kind, protocol)
        try:
            connection.settimeout(timeout)
            if source_address:
                connection.bind(source_address)
            connection.connect(sockaddr)
            return connection
        except OSError as error:
            connection.close()
            last_error = error
    raise last_error or OSError("No usable address for this service.")


class _CheckedConnections(HTTPHandler, HTTPSHandler):
    def __init__(self, public):
        HTTPSHandler.__init__(self)
        self.public = public

    def do_open(self, connection_type, request, **options):
        def connection(host, **kwargs):
            client = connection_type(host, **kwargs)
            client._create_connection = functools.partial(_connect_checked, public=self.public)
            return client
        return super().do_open(connection, request, **options)


class _Redirects(HTTPRedirectHandler):
    def __init__(self, public):
        self.public = public

    def redirect_request(self, request, response, code, message, headers, new_url):
        if not origin(new_url) or (not self.public and not same_origin(request.full_url, new_url)):
            response.close()
            raise URLError("Redirect to a different service was refused.")
        try:
            check_destination(new_url, self.public)
        except URLError:
            response.close()
            raise
        redirected = super().redirect_request(request, response, code, message, headers, new_url)
        if redirected is not None:
            # urllib normally drains the entire redirect body. Each hop has a
            # fresh connection, so the body can be discarded without reading it.
            response.close()
        return redirected


def urlopen(request, *, timeout, public=False):
    """Open a service request within its origin, or a public page with checked redirect hops."""
    url = request.full_url if isinstance(request, Request) else request
    if not origin(url):
        raise URLError("A valid HTTP or HTTPS service address is required.")
    check_destination(url, public)
    handlers = [_Redirects(public)]
    if public or is_local_address(url):
        # A forwarding proxy chooses its own destination, beyond the socket check.
        handlers.extend([ProxyHandler({}), _CheckedConnections(public)])
    return build_opener(*handlers).open(request, timeout=timeout)
