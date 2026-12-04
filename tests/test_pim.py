"""Calendar, contacts and mail (Phase 19): src/happy_bot/pim_formats.py, pim_accounts.py, dav_client.py, mail_client.py,
pim_routes.py and tools/pim_tools.py.

A fake CalDAV/CardDAV server runs on this computer over HTTP (it redirects ``/.well-known`` like Nextcloud, keeps
events in memory and honours If-Match/If-None-Match); IMAP and SMTP are fake classes in place of imaplib's and
smtplib's. Covered: reading and writing iCalendar and vCard; the settings and their secrets; discovery, events
(added, changed, deleted only when unchanged), contacts; listing and reading mail without marking it read, drafts
and replies in their thread, sending, attachments (listed with path and size in the approval, a draft with files
asking first, too large or not a file refused); the tools (only for a set-up account, repeating events refused,
send_mail's approval showing the exact message); and the routes (a saved password kept, plain http over the internet refused)."""

from __future__ import annotations

import datetime
import email
import email.policy
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import mail_client, pim_accounts, pim_formats, pim_routes, settings as settings_store  # noqa: E402
from happy_bot.dav_client import DavClient, DavError  # noqa: E402
from happy_bot.tools import pim_tools  # noqa: E402
from happy_bot.tools.registry import RISK_CHANGE, RISK_DANGER, ToolFailure  # noqa: E402

EVENT = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:a\r\nSUMMARY:Lunch\\, with Sam\r\nDTSTART;TZID=America/Los_Angeles:20261203T120000\r\n"
         "DURATION:PT1H30M\r\nLOCATION:Cafe\r\n  on Main\r\nBEGIN:VALARM\r\nSUMMARY:not the title\r\nEND:VALARM\r\n"
         "END:VEVENT\r\nEND:VCALENDAR\r\n")
CARD = "BEGIN:VCARD\r\nVERSION:3.0\r\nN:Smith;Sam;;;\r\nEMAIL:sam@example.org\r\nTEL;TYPE=cell:+1 555 0100\r\nEND:VCARD\r\n"


class FormatTest(unittest.TestCase):
    def test_events_are_read_with_their_zone_duration_and_folded_lines(self):
        event = pim_formats.events(EVENT)[0]
        self.assertEqual((event["summary"], event["location"], event["all_day"]), ("Lunch, with Sam", "Cafe on Main", False))
        self.assertEqual(event["start"].isoformat(), "2026-12-03T12:00:00-08:00")
        self.assertEqual(event["end"] - event["start"], datetime.timedelta(minutes=90))
        holiday = pim_formats.events("BEGIN:VEVENT\nSUMMARY:Holiday\nDTSTART;VALUE=DATE:20261225\nEND:VEVENT\n")[0]
        self.assertEqual((holiday["all_day"], holiday["end"]), (True, datetime.date(2026, 12, 26)))

    def test_a_written_event_reads_back(self):
        start = datetime.datetime(2026, 12, 3, 12, tzinfo=datetime.timezone.utc)
        uid, text = pim_formats.event_text("A; b, c\nd", start, start + datetime.timedelta(hours=1), "Here")
        back = pim_formats.events(text)[0]
        self.assertEqual((back["uid"], back["summary"], back["start"], back["location"]), (uid, "A; b, c\nd", start, "Here"))

    def test_contacts(self):
        self.assertEqual(pim_formats.contacts(CARD), [{"name": "Sam Smith", "emails": ["sam@example.org"],
                                                       "phones": ["+1 555 0100 (cell)"], "addresses": [], "birthday": "",
                                                       "organisation": ""}])


class SettingsTest(unittest.TestCase):
    def test_accounts_are_checked_and_passwords_never_shown(self):
        stored = settings_store.validate_settings({"pim": {"dav": {"url": "https://cloud.example.org", "user": "ken",
                                                                   "password": "app-pass"}}})
        self.assertTrue(pim_accounts.dav_ready(stored))
        self.assertFalse(pim_accounts.mail_ready(stored))
        view = settings_store.redacted(stored)
        self.assertIsNone(view["pim"]["dav"]["password"])
        self.assertEqual(settings_store.merge_redacted(view, stored)["pim"]["dav"]["password"], "app-pass")
        view["pim"]["dav"]["url"] = "https://elsewhere.example.org"  # another server never gets the saved password
        self.assertEqual(settings_store.merge_redacted(view, stored)["pim"]["dav"]["password"], "")
        for wrong in ({"dav": {"url": "ftp://x"}}, {"mail": {"imap_security": "none"}}, {"mail": {"address": "nobody"}},
                      {"dav": {"calendars": ["https://a/"], "default_calendar": "https://b/"}}, {"other": {}}):
            with self.subTest(wrong=wrong), self.assertRaises(pim_accounts.PimError):
                pim_accounts.validate_pim(wrong)


class FakeDav(BaseHTTPRequestHandler):
    events: dict[str, tuple[str, str]] = {}
    calls: list[tuple[str, str]] = []

    def log_message(self, *arguments):
        pass

    def _reply(self, code, body="", headers=None):
        data = body.encode()
        self.send_response(code)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _multi(self, responses):
        return self._reply(207, '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
                                'xmlns:card="urn:ietf:params:xml:ns:carddav">' + "".join(responses) + "</d:multistatus>")

    def _body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()

    def do_PROPFIND(self):  # noqa: N802
        self._body()
        FakeDav.calls.append(("PROPFIND", self.path))
        if self.headers.get("Authorization") != "Basic a2VuOmFwcA==":  # ken:app
            return self._reply(401)
        if self.path.startswith("/.well-known/"):
            return self._reply(301, headers={"Location": "/dav/"})
        if self.path == "/dav/":
            return self._multi(['<d:response><d:href>/dav/</d:href><d:propstat><d:prop><d:current-user-principal>'
                                '<d:href>/dav/principals/ken/</d:href></d:current-user-principal></d:prop></d:propstat></d:response>'])
        if self.path == "/dav/principals/ken/":
            return self._multi(['<d:response><d:href>/dav/principals/ken/</d:href><d:propstat><d:prop>'
                                '<c:calendar-home-set><d:href>/dav/cal/</d:href></c:calendar-home-set>'
                                '<card:addressbook-home-set><d:href>/dav/book/</d:href></card:addressbook-home-set>'
                                '</d:prop></d:propstat></d:response>'])
        if self.path == "/dav/cal/":
            return self._multi(['<d:response><d:href>/dav/cal/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/>'
                                '</d:resourcetype></d:prop></d:propstat></d:response>',
                                '<d:response><d:href>/dav/cal/personal/</d:href><d:propstat><d:prop><d:displayname>Personal'
                                '</d:displayname><d:resourcetype><d:collection/><c:calendar/></d:resourcetype>'
                                '<c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>'
                                '</d:prop></d:propstat></d:response>'])
        if self.path == "/dav/book/":
            return self._multi(['<d:response><d:href>/dav/book/contacts/</d:href><d:propstat><d:prop><d:displayname>Contacts'
                                '</d:displayname><d:resourcetype><d:collection/><card:addressbook/></d:resourcetype>'
                                '</d:prop></d:propstat></d:response>'])
        return self._reply(404)

    def do_REPORT(self):  # noqa: N802
        query = self._body()
        FakeDav.calls.append(("REPORT", query))
        if self.path.startswith("/dav/book/"):
            return self._multi([f'<d:response><d:href>/dav/book/contacts/sam.vcf</d:href><d:propstat><d:prop>'
                                f'<card:address-data>{CARD}</card:address-data></d:prop></d:propstat></d:response>'])
        return self._multi([f'<d:response><d:href>{href}</d:href><d:propstat><d:prop><d:getetag>{etag}</d:getetag>'
                            f'<c:calendar-data>{text}</c:calendar-data></d:prop></d:propstat></d:response>'
                            for href, (text, etag) in FakeDav.events.items()])

    def do_PUT(self):  # noqa: N802
        text = self._body()
        current = FakeDav.events.get(self.path)
        if self.headers.get("If-None-Match") == "*" and current:
            return self._reply(412)
        if self.headers.get("If-Match") and (not current or current[1] != self.headers["If-Match"]):
            return self._reply(412)
        FakeDav.events[self.path] = (text, f'"{len(FakeDav.calls)}"')
        FakeDav.calls.append(("PUT", self.path))
        self._reply(201)

    def do_GET(self):  # noqa: N802
        text, etag = FakeDav.events[self.path]
        self._reply(200, text, {"ETag": etag})

    def do_DELETE(self):  # noqa: N802
        current = FakeDav.events.get(self.path)
        if not current or (self.headers.get("If-Match") and current[1] != self.headers["If-Match"]):
            return self._reply(412)
        del FakeDav.events[self.path]
        self._reply(204)


class DavCase(unittest.TestCase):
    def setUp(self):
        FakeDav.events, FakeDav.calls = {}, []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeDav)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.settings = settings_store.validate_settings({"pim": {"dav": {"url": self.url, "user": "ken", "password": "app"}}})


class DavTest(DavCase):
    def test_discovery_follows_the_well_known_redirect(self):
        found = DavClient(self.url, "ken", "app").discover()
        self.assertEqual(found["calendars"], [{"url": f"{self.url}/dav/cal/personal/", "name": "Personal", "events": True}])
        self.assertEqual(found["address_books"], [{"url": f"{self.url}/dav/book/contacts/", "name": "Contacts"}])
        with self.assertRaisesRegex(DavError, "did not accept"):
            DavClient(self.url, "ken", "wrong").discover()

    def test_events_are_added_listed_and_only_changed_when_unchanged(self):
        client = DavClient(self.url, "ken", "app")
        calendar = f"{self.url}/dav/cal/personal/"
        start = datetime.datetime(2026, 12, 3, 20, tzinfo=datetime.timezone.utc)
        uid, text = pim_formats.event_text("Lunch", start, start + datetime.timedelta(hours=1))
        href = client.add_event(calendar, uid, text)
        with self.assertRaises(DavError):  # never replaces an existing event
            client.add_event(calendar, uid, text)
        listed = client.events(calendar, start, start + datetime.timedelta(days=1))
        self.assertEqual([event["summary"] for event in listed], ["Lunch"])
        self.assertIn('<c:expand start="20261203T200000Z" end="20261204T200000Z"/>', FakeDav.calls[-1][1])
        with self.assertRaisesRegex(DavError, "changed on the server"):
            client.delete_event(href, '"stale"')
        client.delete_event(href, listed[0]["etag"])
        self.assertEqual(FakeDav.events, {})


class ToolTest(DavCase):
    def tools(self, settings=None):
        return {tool.name: tool for tool in pim_tools.pim_tools(lambda: settings or self.settings)}

    def test_tools_exist_only_for_accounts_that_are_set_up(self):
        self.assertEqual(sorted(self.tools()), ["add_event", "agenda", "change_event", "delete_event", "find_contact"])
        self.assertEqual(pim_tools.pim_tools(lambda: settings_store.default_settings()), [])

    def test_the_calendar_from_the_bar(self):
        tools = self.tools()
        added = tools["add_event"].handler({"title": "Lunch with Sam", "start": "2026-12-03T12:00", "location": "Cafe"})
        self.assertIn("Lunch with Sam at Cafe", added)
        listed = tools["agenda"].handler({"start": "2026-12-03"})
        event_id = re.search(r"\[id (/[^\]]+)\]", listed).group(1)
        self.assertIn("12:00–13:00: Lunch with Sam at Cafe", listed)
        self.assertIn("13:00–14:00", tools["change_event"].handler({"id": event_id, "start": "2026-12-03T13:00"}))
        self.assertEqual(tools["delete_event"].handler({"id": event_id}), "Deleted Lunch with Sam.")
        self.assertEqual(tools["change_event"].risk, RISK_DANGER)
        FakeDav.events["/dav/cal/personal/r.ics"] = (EVENT.replace("DURATION", "RRULE:FREQ=WEEKLY\r\nDURATION"), '"1"')
        with self.assertRaisesRegex(ToolFailure, "repeating event"):
            tools["delete_event"].handler({"id": "/dav/cal/personal/r.ics"})
        self.assertIn("Sam Smith: sam@example.org; +1 555 0100 (cell)", tools["find_contact"].handler({"words": "sam"}))


class FakeImap:
    stored: list[bytes] = []
    appended: list[tuple[str, bytes]] = []
    readonly: list[bool] = []

    def __init__(self, *arguments, **options):
        pass

    def login(self, user, password):
        if password != "pw":
            import imaplib
            raise imaplib.IMAP4.error("no")

    def select(self, folder, readonly=False):
        FakeImap.readonly.append(readonly)
        return "OK", [b"1"]

    def uid(self, command, *arguments):
        if command == "SEARCH":
            return "OK", [b" ".join(str(n).encode() for n in range(1, len(FakeImap.stored) + 1))]
        message = FakeImap.stored[int(arguments[0]) - 1]
        assert "PEEK" in arguments[1], "reading must never mark mail read"
        return "OK", [(b"1 (FLAGS () BODY[] {1}", message), b")"]

    def list(self):
        return "OK", [b'(\\HasNoChildren \\Drafts) "/" "Drafts"', b'(\\HasNoChildren \\Sent) "/" "Sent"']

    def append(self, folder, flags, when, message):
        FakeImap.appended.append((folder, message))
        return "OK", [b""]

    def logout(self):
        pass


class FakeSmtp:
    sent: list = []

    def __init__(self, *arguments, **options):
        pass

    def login(self, user, password):
        pass

    def send_message(self, message):
        FakeSmtp.sent.append(message)

    def __enter__(self):
        return self

    def __exit__(self, *arguments):
        return False


ORIGINAL = (b"From: Sam <sam@example.org>\r\nTo: ken@example.org\r\nSubject: Heater\r\nDate: Mon, 30 Nov 2026 09:00:00 -0800\r\n"
            b"Message-ID: <abc@example.org>\r\nContent-Type: text/html\r\n\r\n<p>The heater<br>is broken.</p><script>x</script>")


class MailTest(unittest.TestCase):
    def setUp(self):
        FakeImap.stored, FakeImap.appended, FakeImap.readonly, FakeSmtp.sent = [ORIGINAL], [], [], []
        for patcher in (mock.patch.object(mail_client.imaplib, "IMAP4_SSL", FakeImap),
                        mock.patch.object(mail_client.smtplib, "SMTP_SSL", FakeSmtp)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.settings = settings_store.validate_settings({"pim": {"mail": {
            "address": "ken@example.org", "imap_host": "imap.example.org", "smtp_host": "smtp.example.org",
            "user": "ken@example.org", "password": "pw"}}})
        self.tools = {tool.name: tool for tool in pim_tools.pim_tools(lambda: self.settings)}

    def test_mail_is_listed_and_read_without_marking_it_read(self):
        listed = self.tools["list_mail"].handler({})
        self.assertIn("(unread) Mon, 30 Nov 2026 09:00:00 -0800 from Sam <sam@example.org>: Heater [id 1]", listed)
        text = self.tools["read_mail"].handler({"id": "1"})
        self.assertIn("The heater\nis broken.", text)
        self.assertNotIn("x", text.split("\n\n", 1)[1].replace("broken", ""))  # the script is dropped
        self.assertTrue(all(FakeImap.readonly))

    def test_read_only_setup_uses_only_imap_and_revokes_write_tools(self):
        server = SimpleNamespace(settings=self.settings, mutate_settings=lambda change: change(self.settings),
                                 radicale_job=pim_routes.RadicaleJob())
        body = {"imap_host": "imap.example.org", "user": "ken@example.org", "read_only": True, "smtp_host": ""}
        with mock.patch.object(mail_client, "_smtp", side_effect=AssertionError("unexpected SMTP connection")):
            self.assertEqual(pim_routes.mail_check(server, {}, body)[0], 200)
            status, view = pim_routes.mail_save(server, {}, body)
            self.assertEqual(status, 200)
            self.assertTrue(view["mail"]["read_only"])
            self.assertTrue(view["mail"]["ready"])
            available = {tool.name for tool in pim_tools.pim_tools(lambda: self.settings)}
            self.assertEqual(available, {"list_mail", "read_mail"})
            for name in ("draft_mail", "send_mail"):
                with self.assertRaisesRegex(ToolFailure, "read-only"):
                    self.tools[name].handler({"to": ["sam@example.org"], "text": "Hi"})
            self.assertIn("Heater", self.tools["list_mail"].handler({}))
            self.assertTrue(all(FakeImap.readonly))
        self.assertEqual(pim_routes.mail_save(server, {}, {**body, "read_only": False})[0], 400)

    def test_a_reply_draft_stays_in_its_thread_and_sending_shows_the_exact_message(self):
        drafted = self.tools["draft_mail"].handler({"reply_to": "1", "text": "I'll call a plumber."})
        self.assertIn("Saved a draft to Sam <sam@example.org> in Drafts: Re: Heater", drafted)
        folder, raw = FakeImap.appended[0]
        message = email.message_from_bytes(raw, policy=email.policy.default)
        self.assertEqual((folder, message["In-Reply-To"]), ("Drafts", "<abc@example.org>"))
        risk, detail = self.tools["send_mail"].classify({"to": ["sam@example.org"], "subject": "Hi", "text": "Exact words"})
        self.assertEqual(risk, RISK_DANGER)
        self.assertIn("To: sam@example.org\nSubject: Hi\n\nExact words", detail)
        self.assertIn("Sent.", self.tools["send_mail"].handler({"to": ["sam@example.org"], "subject": "Hi", "text": "Exact words"}))
        self.assertEqual((FakeSmtp.sent[0]["To"], FakeImap.appended[-1][0]), ("sam@example.org", "Sent"))

    def test_files_are_attached_after_approval_listing_each(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "quote.pdf").write_bytes(b"%PDF-1.4 quote")
        arguments = {"to": ["sam@example.org"], "subject": "Quote", "text": "Here it is.",
                     "attachments": [str(folder / "quote.pdf")]}
        risk, detail = self.tools["send_mail"].classify(arguments)
        self.assertEqual(risk, RISK_DANGER)
        self.assertIn(f"Attachment: {folder / 'quote.pdf'} (0 KB)", detail)
        self.assertEqual(self.tools["draft_mail"].classify(arguments)[0], RISK_DANGER)  # a file leaves the computer
        self.assertEqual(self.tools["draft_mail"].classify({"to": ["sam@example.org"], "text": "x"})[0], RISK_CHANGE)
        self.tools["send_mail"].handler(arguments)
        sent = FakeSmtp.sent[0]
        attached = [(part.get_filename(), part.get_content_type(), part.get_content()) for part in sent.iter_attachments()]
        self.assertEqual(attached, [("quote.pdf", "application/pdf", b"%PDF-1.4 quote")])
        self.assertIn("Here it is.", sent.get_body(("plain",)).get_content())
        drafted = self.tools["draft_mail"].handler(arguments)
        self.assertIn("Attached: quote.pdf", drafted)
        with self.assertRaisesRegex(ToolFailure, "not a file that can be attached"):
            self.tools["send_mail"].handler({**arguments, "attachments": [str(folder)]})
        with mock.patch.object(mail_client, "MAX_ATTACHMENT_BYTES", 4):
            with self.assertRaisesRegex(ToolFailure, "larger than"):
                self.tools["send_mail"].handler(arguments)

    def test_gmail_setup_and_refused_login(self):
        with mock.patch.object(mail_client, "urlopen", side_effect=AssertionError("unexpected lookup")):
            account = mail_client.guess_settings("test@GoogleMail.com")
        self.assertEqual(account["imap_host"], "imap.gmail.com")
        account.update(user="test@organization.example", password="abcd efgh ijkl mnop")
        self.assertEqual(mail_client._login_password(account, "imap"), "abcdefghijklmnop")
        with self.assertRaisesRegex(mail_client.MailError, "Google app password"):
            mail_client.check(account)
        with mock.patch.object(FakeSmtp, "login", side_effect=mail_client.smtplib.SMTPAuthenticationError(535, b"rejected")):
            with self.assertRaisesRegex(mail_client.MailError, "Google app password"):
                mail_client._smtp(account)
        account["imap_host"] = "imap.gmail.com.example.org"
        self.assertEqual(mail_client._login_password(account, "imap"), account["password"])

    def test_a_refused_login_is_said_plainly(self):
        self.settings["pim"]["mail"]["password"] = "wrong"
        with self.assertRaisesRegex(ToolFailure, "did not accept the user name or password"):
            self.tools["list_mail"].handler({})


class RouteTest(DavCase):
    def server_with(self, stored):
        return SimpleNamespace(settings=stored, mutate_settings=lambda change: change(stored),
                               radicale_job=pim_routes.RadicaleJob())

    def test_a_saved_password_is_kept_and_plain_http_over_the_internet_refused(self):
        stored = dict(self.settings)
        server = self.server_with(stored)
        status, reply = pim_routes.dav_save(server, {}, {"url": self.url, "user": "ken", "password": None,
                                                         "calendars": [f"{self.url}/dav/cal/personal/"],
                                                         "default_calendar": f"{self.url}/dav/cal/personal/"})
        self.assertEqual((status, reply["dav"]["has_password"]), (200, True))
        self.assertNotIn("password", reply["dav"])
        self.assertEqual(stored["pim"]["dav"]["password"], "app")
        with mock.patch.object(pim_routes, "plain_internet_address", return_value=True):
            status, reply = pim_routes.dav_discover(server, {}, {"url": "http://cloud.example.org", "user": "ken",
                                                                 "password": "x"})
        self.assertEqual(status, 400)
        self.assertIn("plain http over the internet", reply["error"])


if __name__ == "__main__":
    unittest.main()
