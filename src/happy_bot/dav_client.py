"""A small CalDAV (calendar) and CardDAV (contacts) client over the standard library, for the user's own server.

``DavClient(url, user, password)`` speaks to Nextcloud, Radicale, Baïkal, SOGo and other servers that follow
the standards, with HTTP basic authentication over HTTPS (an app password; plain HTTP is allowed only to this
computer or the local network, network.py rules):

- ``discover()`` finds the user's calendars and address books from the server address alone: the
  ``/.well-known/caldav`` and ``/.well-known/carddav`` addresses (RFC 6764), the user's principal
  (``current-user-principal``) and its ``calendar-home-set`` / ``addressbook-home-set`` (RFC 4791, 6352),
  then each collection's name and kind. Redirects are followed by hand (``_request``), because Python's
  library follows them only for GET.
- ``events(calendar, start, end)``: a ``calendar-query`` for the time range with ``expand``, so the
  server turns repeating events into their occurrences (pim_formats.py does not interpret recurrence);
  each event carries its ``href`` and ``etag``.
- ``add_event(calendar, text)``: a PUT of a new resource (``If-None-Match: *``, never replacing one);
  ``replace_event(href, text, etag)`` and ``delete_event(href, etag)`` only when the event is unchanged
  since it was read (``If-Match``), so an edit made elsewhere is never overwritten.
- ``contacts(book, words)``: an ``addressbook-query`` matching the words in the name, email or phone.

``certificate`` (optional) is a certificate file the server's must match instead of the usual trusted
authorities: Happy Bot's own Radicale, while shared with other devices, uses a self-signed one
(radicale_setup.py).

Every request has a ``TIMEOUT``; failures raise ``DavError`` with the server's status, and a 401 says the
user name or app password was not accepted. Nothing is cached.
"""

from __future__ import annotations

import base64
import datetime
import ssl
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from typing import Any

from . import pim_formats

TIMEOUT = 20
MAX_REDIRECTS = 5
NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "card": "urn:ietf:params:xml:ns:carddav",
      "apple": "http://apple.com/ns/ical/"}
_HEADER = '<?xml version="1.0" encoding="utf-8"?>'


class DavError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *arguments, **options):  # noqa: D102 - handled in _request
        return None


def _utc(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class DavClient:
    def __init__(self, url: str, user: str, password: str, certificate: str = "") -> None:
        self.url = url.rstrip("/") + "/"
        self._auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
        if certificate:
            try:
                handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=certificate)))
            except (OSError, ssl.SSLError) as error:
                raise DavError(f"The server's certificate file could not be read: {error}") from error
        self._opener = urllib.request.build_opener(*handlers)

    def _request(self, method: str, url: str, body: str = "", depth: str | None = None,
                 headers: dict[str, str] | None = None) -> tuple[int, str, bytes, dict[str, str]]:
        """``(status, final url, body, headers)``; redirects followed; DavError for errors."""
        for _ in range(MAX_REDIRECTS + 1):
            request = urllib.request.Request(url, data=body.encode() if body else None, method=method,
                                             headers={"Authorization": self._auth, "User-Agent": "Happy Bot",
                                                      **({"Depth": depth} if depth is not None else {}),
                                                      **({"Content-Type": "application/xml; charset=utf-8"}
                                                         if body and body.startswith("<") else {}),
                                                      **(headers or {})})
            try:
                with self._opener.open(request, timeout=TIMEOUT) as response:
                    return response.status, url, response.read(), dict(response.headers)
            except urllib.error.HTTPError as error:
                with error:
                    location = error.headers.get("Location")
                    if error.code in (301, 302, 303, 307, 308) and location:
                        url = urllib.parse.urljoin(url, location)
                        continue
                    if error.code == 401:
                        raise DavError("The server did not accept the user name or app password.") from error
                    if error.code == 412:
                        raise DavError("The event changed on the server since it was read; read it again.") from error
                    raise DavError(f"The server answered {error.code} {error.reason} for {method} {url}.") from error
            except (urllib.error.URLError, OSError) as error:
                raise DavError(f"The server at {url} did not answer: {getattr(error, 'reason', error)}") from error
        raise DavError("The server redirected too many times.")

    def _propfind(self, url: str, props: str, depth: str = "0") -> tuple[str, list[ElementTree.Element]]:
        body = (f'{_HEADER}<d:propfind xmlns:d="DAV:" xmlns:c="{NS["c"]}" xmlns:card="{NS["card"]}" '
                f'xmlns:apple="{NS["apple"]}"><d:prop>{props}</d:prop></d:propfind>')
        _status, final, content, _headers = self._request("PROPFIND", url, body, depth)
        return final, self._responses(content)

    @staticmethod
    def _responses(content: bytes) -> list[ElementTree.Element]:
        try:
            return ElementTree.fromstring(content).findall("d:response", NS)
        except ElementTree.ParseError as error:
            raise DavError("The server's answer could not be read.") from error

    @staticmethod
    def _href(element: ElementTree.Element | None, base: str) -> str:
        found = element.find("d:href", NS) if element is not None else None
        return urllib.parse.urljoin(base, found.text.strip()) if found is not None and found.text else ""

    def _home(self, kind: str) -> str:
        """The user's calendar or address book home, from the server address."""
        start = urllib.parse.urljoin(self.url, f"/.well-known/{'caldav' if kind == 'c' else 'carddav'}")
        for candidate in (start, self.url):
            try:
                base, found = self._propfind(candidate, "<d:current-user-principal/>")
            except DavError as error:
                if "did not accept" in str(error):
                    raise
                continue
            principal = self._href(found[0].find(".//d:current-user-principal", NS), base) if found else ""
            if principal:
                break
        else:
            raise DavError(f"No calendar server was found at {self.url}.")
        prop = "c:calendar-home-set" if kind == "c" else "card:addressbook-home-set"
        base, found = self._propfind(principal, f"<{prop}/>")
        home = self._href(found[0].find(f".//{prop}", NS), base) if found else ""
        if not home:
            raise DavError("The server did not say where the user's collections are.")
        return home

    def discover(self) -> dict[str, list[dict[str, Any]]]:
        """``{"calendars": [{"url", "name", "events"}], "address_books": [{"url", "name"}]}``."""
        found: dict[str, list[dict[str, Any]]] = {"calendars": [], "address_books": []}
        for kind, key in (("c", "calendars"), ("card", "address_books")):
            try:
                home = self._home(kind)
            except DavError as error:
                if "did not accept" in str(error) or kind == "c":
                    raise
                continue  # a server with calendars but no contacts
            base, responses = self._propfind(home, "<d:displayname/><d:resourcetype/><c:supported-calendar-component-set/>", "1")
            for response in responses:
                url = self._href(response, base)
                types = response.find(".//d:resourcetype", NS)
                if url.rstrip("/") == home.rstrip("/") or types is None:
                    continue
                if kind == "c" and types.find("c:calendar", NS) is not None:
                    components = [item.get("name") for item in response.iterfind(".//c:comp", NS)]
                    found[key].append({"url": url, "name": (response.findtext(".//d:displayname", "", NS) or url).strip(),
                                       "events": not components or "VEVENT" in components})
                elif kind == "card" and types.find("card:addressbook", NS) is not None:
                    found[key].append({"url": url, "name": (response.findtext(".//d:displayname", "", NS) or url).strip()})
        return found

    def events(self, calendar: str, start: datetime.datetime, end: datetime.datetime) -> list[dict[str, Any]]:
        span = f'start="{_utc(start)}" end="{_utc(end)}"'
        body = (f'{_HEADER}<c:calendar-query xmlns:d="DAV:" xmlns:c="{NS["c"]}"><d:prop><d:getetag/>'
                f'<c:calendar-data><c:expand {span}/></c:calendar-data></d:prop><c:filter>'
                f'<c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"><c:time-range {span}/>'
                '</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')
        _status, base, content, _headers = self._request("REPORT", calendar, body, "1")
        found = []
        for response in self._responses(content):
            text = response.findtext(".//c:calendar-data", "", NS)
            for event in pim_formats.events(text):
                found.append({**event, "href": self._href(response, base),
                              "etag": (response.findtext(".//d:getetag", "", NS) or "").strip(), "calendar": calendar})
        return sorted(found, key=lambda item: _sort_key(item["start"]))

    def add_event(self, calendar: str, uid: str, text: str) -> str:
        href = urllib.parse.urljoin(calendar.rstrip("/") + "/", urllib.parse.quote(f"{uid}.ics"))
        self._request("PUT", href, text, headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"})
        return href

    def replace_event(self, href: str, text: str, etag: str) -> None:
        self._request("PUT", href, text, headers={"Content-Type": "text/calendar; charset=utf-8",
                                                 **({"If-Match": etag} if etag else {})})

    def delete_event(self, href: str, etag: str) -> None:
        self._request("DELETE", href, headers={"If-Match": etag} if etag else {})

    def event_source(self, href: str) -> tuple[str, str]:
        """An event's stored iCalendar text and its etag, as the server has it now."""
        _status, _url, content, headers = self._request("GET", href)
        return content.decode("utf-8", "replace"), headers.get("ETag", headers.get("Etag", ""))

    def contacts(self, book: str, words: str) -> list[dict[str, Any]]:
        word = pim_formats.escape(words.strip())[:100].replace("&", "&amp;").replace("<", "&lt;")
        filters = "".join(f'<card:prop-filter name="{name}"><card:text-match collation="i;unicode-casemap" '
                          f'match-type="contains">{word}</card:text-match></card:prop-filter>'
                          for name in ("FN", "EMAIL", "TEL", "NICKNAME", "ORG"))
        body = (f'{_HEADER}<card:addressbook-query xmlns:d="DAV:" xmlns:card="{NS["card"]}"><d:prop><d:getetag/>'
                f'<card:address-data/></d:prop><card:filter test="anyof">{filters}</card:filter></card:addressbook-query>')
        _status, _base, content, _headers = self._request("REPORT", book, body, "1")
        return [card for response in self._responses(content)
                for card in pim_formats.contacts(response.findtext(".//card:address-data", "", NS))]


def _sort_key(moment: datetime.date | datetime.datetime) -> datetime.datetime:
    if isinstance(moment, datetime.datetime):
        return moment.astimezone(datetime.timezone.utc)
    return datetime.datetime.combine(moment, datetime.time()).astimezone(datetime.timezone.utc)
