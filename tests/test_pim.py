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
    authorization = "Basic a2VuOmFwcA=="  # ken:app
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
        self.calls.append(("PROPFIND", self.path))
        if self.headers.get("Authorization") != self.authorization:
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
        self.calls.append(("REPORT", query))
        if self.path.startswith("/dav/book/"):
            return self._multi([f'<d:response><d:href>/dav/book/contacts/sam.vcf</d:href><d:propstat><d:prop>'
                                f'<card:address-data>{CARD}</card:address-data></d:prop></d:propstat></d:response>'])
        return self._multi([f'<d:response><d:href>{href}</d:href><d:propstat><d:prop><d:getetag>{etag}</d:getetag>'
                            f'<c:calendar-data>{text}</c:calendar-data></d:prop></d:propstat></d:response>'
                            for href, (text, etag) in self.events.items()])

    def do_PUT(self):  # noqa: N802
        text = self._body()
        current = self.events.get(self.path)
        if self.headers.get("If-None-Match") == "*" and current:
            return self._reply(412)
        if self.headers.get("If-Match") and (not current or current[1] != self.headers["If-Match"]):
            return self._reply(412)
        self.events[self.path] = (text, f'"{len(self.calls)}"')
        self.calls.append(("PUT", self.path))
        self._reply(201)

    def do_GET(self):  # noqa: N802
        text, etag = self.events[self.path]
        self._reply(200, text, {"ETag": etag})

    def do_DELETE(self):  # noqa: N802
        current = self.events.get(self.path)
        if not current or (self.headers.get("If-Match") and current[1] != self.headers["If-Match"]):
            return self._reply(412)
        del self.events[self.path]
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

    def test_inclusive_all_day_dates_round_trip_through_the_calendar(self):
        tools = self.tools()
        for first, last, exclusive in (
            ("2028-03-05", "2028-03-14", "2028-03-15"),
            ("2028-02-29", "2028-02-29", "2028-03-01"),
            ("2028-12-31", "2029-01-01", "2029-01-02"),
        ):
            with self.subTest(first=first, last=last):
                FakeDav.events.clear()
                result = tools["add_event"].handler({"title": "Trip", "start": first, "last_day": last})
                source, _ = next(iter(FakeDav.events.values()))
                self.assertIn("DTEND;VALUE=DATE:" + exclusive.replace("-", ""), source)
                event, = pim_formats.events(source)
                self.assertEqual((event["start"].isoformat(), event["end"].isoformat(), event["all_day"]),
                                 (first, exclusive, True))
                expected = pim_tools._shown(datetime.date.fromisoformat(first))
                if last != first:
                    expected += " through " + pim_tools._shown(datetime.date.fromisoformat(last))
                self.assertIn(expected + " (all day)", result)
                self.assertIn(expected + " (all day)", tools["agenda"].handler({"start": last}))
                for date in (first, last):
                    self.assertIn(datetime.date.fromisoformat(date).strftime("%-d %b %Y"), result.user_text)
                self.assertIn("Trip", result.user_text)
                self.assertNotIn("[id ", result.user_text)

    def test_single_day_and_legacy_boundaries_remain_compatible_when_editing(self):
        tools = self.tools()
        result = tools["add_event"].handler({"title": "First", "start": "2028-03-14"})
        href = re.search(r"\[event id (/[^\]]+)\]", result.model_text).group(1)

        def bounds():
            event, = pim_formats.events(FakeDav.events[href][0])
            return event["start"].isoformat(), event["end"].isoformat()
        self.assertEqual(bounds(), ("2028-03-14", "2028-03-15"))
        tools["change_event"].handler({"id": href, "last_day": "2028-03-15"})
        self.assertEqual(bounds(), ("2028-03-14", "2028-03-16"))
        tools["change_event"].handler({"id": href, "start": "2028-03-31"})
        self.assertEqual(bounds(), ("2028-03-31", "2028-04-02"))
        tools["change_event"].handler({"id": href, "end": "2028-04-01"})
        self.assertEqual(bounds(), ("2028-03-31", "2028-04-01"))
        tools["add_event"].handler({"title": "Adjacent", "start": "2028-04-01", "end": "2028-04-03"})
        second = next(source for key, (source, _) in FakeDav.events.items() if key != href)
        self.assertIn("DTEND;VALUE=DATE:20280403", second)

    def test_unambiguous_model_schema_timed_and_invalid_ends(self):
        tools = self.tools()
        for name in ("add_event", "change_event"):
            fields = tools[name].spec().parameters["properties"]
            self.assertNotIn("end", fields)
            self.assertIn("included", fields["last_day"]["description"])
            self.assertIn("Timed", fields["end_time"]["description"])
        for key in ("end_time", "end"):
            result = tools["add_event"].handler({"title": "Lunch", "start": "2028-03-14T12:00", key: "2028-03-14T14:00"})
            self.assertIn("12:00–14:00", result)
        before = dict(FakeDav.events)
        for args in (
            {"start": "2028-04-01", "last_day": "2028-03-31"},
            {"start": "2028-04-01T13:00", "last_day": "2028-04-02"},
            {"start": "2028-04-01", "last_day": "2028-04-02T13:00"},
            {"start": "2028-04-01", "end_time": "2028-04-02"},
            {"start": "2028-04-01", "last_day": "2028-04-02", "end": "2028-04-03"},
        ):
            with self.subTest(args=args), self.assertRaises(ToolFailure):
                tools["add_event"].handler({"title": "Invalid", **args})
        self.assertEqual(FakeDav.events, before)

    def test_the_calendar_from_the_bar(self):
        tools = self.tools()
        added = tools["add_event"].handler({"title": "Lunch with Sam", "start": "2026-12-03T12:00", "location": "Cafe"})
        self.assertIn("Lunch with Sam at Cafe", added)
        listed = tools["agenda"].handler({"start": "2026-12-03"})
        event_id = re.search(r"\[event id (/[^\]]+)\]", listed).group(1)
        self.assertIn(f"[event id {event_id}]", added.model_text)
        self.assertIn("12:00–13:00: Lunch with Sam at Cafe", listed)
        changed = tools["change_event"].handler({"id": event_id, "start": "2026-12-03T13:00"})
        self.assertIn("13:00–14:00", changed)
        self.assertIn(f"[event id {event_id}]", changed.model_text)
        deleted = tools["delete_event"].handler({"id": event_id})
        self.assertEqual(deleted, "Deleted Lunch with Sam.")
        for result, when in ((added, "12:00–13:00"), (changed, "13:00–14:00"), (deleted, "13:00–14:00")):
            self.assertIn(f"3 Dec 2026 {when}", result.user_text)
            self.assertIn("Lunch with Sam at Cafe", result.user_text)
            self.assertNotIn(event_id, result.user_text)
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
        self.assertIn("Match 1 (unread)\nSubject: Heater\nFrom: Sam <sam@example.org>\n"
                      "Email sent: Mon, 30 Nov 2026 09:00:00 -0800\nHappy Bot lookup for match 1: [id 1]", listed)
        text = self.tools["read_mail"].handler({"id": "1"})
        self.assertIn("The heater\nis broken.", text)
        self.assertEqual(text.partition("Message body:\n")[2], "The heater\nis broken.")  # the script is dropped
        for receipt in (listed.user_text, text.user_text):
            self.assertIn("Heater", receipt)
            self.assertIn("sam@example.org", receipt)
            self.assertNotRegex(receipt, r"(?i)mailbox message id|internal lookup|\[id |read_mail|Message body:")
        self.assertIn("No files are attached", text.user_text)
        self.assertTrue(all(FakeImap.readonly))

    def test_mail_matches_keep_same_subject_senders_and_internal_ids_together(self):
        FakeImap.stored.append(ORIGINAL.replace(b"Sam <sam@example.org>", b"Lee <lee@example.org>")
                               .replace(b"Mon, 30 Nov", b"Sun, 29 Nov").replace(b"is broken", b"is ready"))
        result = self.tools["list_mail"].handler({})
        directions, first, second = result.split("\n\n")
        self.assertIn("mail app", directions)
        for number, match, name, date, uid, body in [(1, first, "Lee", "29 Nov", "2", "is ready"),
                                                    (2, second, "Sam", "30 Nov", "1", "is broken")]:
            with self.subTest(name=name):
                self.assertIn(f"Match {number} (unread)\nSubject: Heater\nFrom: {name}", match)
                self.assertIn(date, match)
                receipt_id = re.search(rf"Happy Bot lookup for match {number}: \[id (\d+)\]", match)[1]
                self.assertEqual(receipt_id, uid)
                self.assertIn(body, self.tools["read_mail"].handler({"id": receipt_id}))

    def test_an_unparseable_multipart_message_does_not_claim_no_attachment(self):
        FakeImap.stored = [b'Content-Type: multipart/mixed; boundary="end"\r\n\r\nPart boundaries missing.']
        read = self.tools["read_mail"].handler
        result = read({"id": "1"})
        self.assertIn("Attachment inventory incomplete", result)
        self.assertIn("Attachment inventory incomplete", result.user_text)
        self.assertNotIn("No files are attached", result.user_text)
        self.assertNotIn("Attachments: none", result)
        with self.assertRaisesRegex(ToolFailure, "Cannot verify"):
            read({"id": "1", "attachment": 1})

    def test_missing_attachment_is_reported_even_when_the_sender_claims_one(self):
        message = email.message.EmailMessage()
        message.set_content("The updated voucher is attached.")
        message.add_alternative("<p>The updated voucher is attached.</p>", subtype="html")
        FakeImap.stored = [message.as_bytes()]
        read = self.tools["read_mail"].handler
        with mock.patch.object(mail_client.document_text, "extract") as extract:
            result = read({"id": "1"})
            self.assertTrue(result.startswith("Attachments: none. No files are attached to this message."))
            self.assertIn("Message body:\nThe updated voucher is attached.", result)
            with self.assertRaisesRegex(ToolFailure, "no attachments"):
                read({"id": "1", "attachment": 1})
            extract.assert_not_called()
        self.assertTrue(all(FakeImap.readonly))

    def test_inventory_distinguishes_unreadable_deferred_and_extracted_files(self):
        message = email.message.EmailMessage()
        message.set_content("See the attached files.")
        message.add_attachment(b"archive", maintype="application", subtype="zip", filename="docs.zip")
        message.add_attachment(b"", maintype="text", subtype="plain", filename="empty.txt")
        message.add_attachment(b"confirmed", maintype="text", subtype="plain", filename="notes.txt")
        message.add_attachment(b"pickup", maintype="text", subtype="plain", filename="transfer.txt")
        FakeImap.stored = [message.as_bytes()]
        read = self.tools["read_mail"].handler
        result = read({"id": "1"})
        self.assertTrue(result.startswith("Attachments: 4\n"))
        self.assertIn("docs.zip (application/zip, unsupported file type)", result)
        self.assertIn("empty.txt (text/plain, no readable file data)", result)
        self.assertIn("notes.txt (text/plain, text extracted)", result)
        self.assertIn("transfer.txt (text/plain, not previewed, Happy Bot can read attachment 4)", result)
        for detail in ("docs.zip — unsupported file type", "empty.txt — no readable file data",
                       "notes.txt — text extracted", "No local copy was saved"):
            self.assertIn(detail, result.user_text)
        self.assertNotIn("Happy Bot can read attachment", result.user_text)
        self.assertIn("Attachment 3: notes.txt\nconfirmed", result)
        self.assertNotIn("pickup", result)
        self.assertIn("unsupported file type", read({"id": "1", "attachment": 1}))
        self.assertIn("Attachment 4: transfer.txt\npickup", read({"id": "1", "attachment": 4}))
        self.assertTrue(all(FakeImap.readonly))

    def test_inventory_detects_unnamed_mixed_files_and_labels_inline_resources(self):
        message = email.message.EmailMessage()
        message.set_content('<img src="cid:logo">', subtype="html")
        message.add_related(b"logo", maintype="image", subtype="png", cid="<logo>")
        message.add_attachment(b"pdf", maintype="application", subtype="pdf")
        del message.get_payload()[-1]["Content-Disposition"]
        FakeImap.stored = [message.as_bytes()]
        read = self.tools["read_mail"].handler
        with mock.patch.object(mail_client.document_text, "extract", return_value="") as extract:
            result = read({"id": "1"})
            self.assertIn("Attachments: 1\nInline files: 1\n", result)
            self.assertIn("Attachment 1: unnamed file (inline, image/png, no text extracted", result)
            self.assertIn("Attachment 2: unnamed file (application/pdf, no text extracted", result)
            self.assertIn("Attachments: 1. Inline files: 1.", result.user_text)
            self.assertIn("Inline file unnamed file — no text extracted", result.user_text)
            self.assertNotIn("OCR on attachment", result.user_text)
            self.assertIn("Happy Bot can try OCR on attachment 2", result)
            self.assertIn("no readable text", read({"id": "1", "attachment": 2}))
            self.assertEqual(extract.call_args.args[:2], (b"pdf", ".pdf"))
            self.assertIs(extract.call_args.kwargs["ocr"], True)

    def test_signature_images_do_not_displace_the_attached_document_preview(self):
        message = email.message.EmailMessage()
        message.set_content("Signature images.", subtype="html")
        for i in range(3):
            message.add_related(b"logo", maintype="image", subtype="png", cid=f"<logo{i}>")
        message.add_attachment("Pickup is at Gate 5.", filename="transfer.txt")
        FakeImap.stored = [message.as_bytes()]
        result = self.tools["read_mail"].handler({"id": "1"})
        self.assertIn("Attachments: 1\nInline files: 3", result)
        self.assertIn("Attachment 4: transfer.txt\nPickup is at Gate 5.", result)

    def test_read_mail_previews_attachment_and_can_continue_reading_it(self):
        message = email.message.EmailMessage()
        message.set_content("See booking confirmation.")
        message.add_attachment(b"Departure April 29. " + b"x" * 2400 + b" Return May 22.",
                               maintype="text", subtype="plain", filename="booking.txt")
        FakeImap.stored = [message.as_bytes()]
        read = self.tools["read_mail"].handler
        preview = read({"id": "1"})
        self.assertIn("Attachment 1: booking.txt\nDeparture April 29.", preview)
        self.assertIn("offset 2400", preview)
        continued = read({"id": "1", "attachment": 1, "offset": 2400})
        self.assertIn("Return May 22.", continued)
        self.assertIn("booking.txt", continued.user_text)
        self.assertIn("No local copy was saved", continued.user_text)
        for internal in ("Return May", "Mailbox message ID", "offset"):
            self.assertNotIn(internal, continued.user_text)
        with self.assertRaisesRegex(ToolFailure, "attachment number"):
            read({"id": "1", "attachment": 2})
        self.assertTrue(all(FakeImap.readonly))

    def test_mail_search_never_drops_query_on_retry(self):
        search = self.tools["list_mail"].handler
        with mock.patch.object(mail_client, "messages", return_value=[]) as messages:
            for key in ("words", "query"):
                self.assertIn("No matches", search({key: "New Zealand"}))
                self.assertEqual(messages.call_args.args[1], "New Zealand")
            messages.reset_mock()
            with self.assertRaises(ToolFailure):
                search({"search": "New Zealand"})
            messages.assert_not_called()

    def test_unread_filter_reports_the_scope_of_matches_and_misses(self):
        search = self.tools["list_mail"].handler
        with mock.patch.object(mail_client, "messages", return_value=[]) as messages:
            ordinary = search({"query": "booking"})
            self.assertEqual(messages.call_args.args[1:], ("booking", False, 10))
            self.assertNotIn("unread", ordinary.user_text)
            restricted = search({"query": "booking", "unread": True})
            self.assertEqual(messages.call_args.args[1:], ("booking", True, 10))
            self.assertIn("Only unread messages were searched.", restricted.model_text)
            self.assertEqual(restricted.user_text, "No unread messages matched the search.")
            messages.return_value = [{"uid": "7", "subject": "Booking draft", "from": "Travel",
                                      "date": "2028-03-01", "unread": True}]
            found = search({"query": "booking", "unread": True})
            self.assertIn("Only unread messages were searched.", found.model_text)
            self.assertIn("Found 1 unread message.", found.user_text)
            messages.reset_mock()
            with self.assertRaisesRegex(ToolFailure, "true or false"):
                search({"unread": "false"})
            messages.assert_not_called()

    def test_gmail_search_and_read_use_the_same_all_mail_folder(self):
        account = dict(self.settings["pim"]["mail"], imap_host="imap.gmail.com")
        box = FakeImap()
        with mock.patch.object(mail_client, "_imap", return_value=box), \
                mock.patch.object(box, "list", return_value=("OK", [br'(\All) "/" "[Gmail]/All Mail"'])), \
                mock.patch.object(box, "select", wraps=box.select) as select, \
                mock.patch.object(box, "uid", wraps=box.uid) as uid:
            rows = mail_client.messages(account, "2028 trip New Zealand")
            uid.assert_any_call("SEARCH", "ALL", "X-GM-RAW", b'"2028 trip New Zealand"')
            self.assertEqual(rows[0]["uid"], "all:1")
            self.assertEqual(mail_client.read(account, rows[0]["uid"])["subject"], rows[0]["subject"])
            self.assertEqual(select.call_args_list, [mock.call('"[Gmail]/All Mail"', readonly=True)] * 2)

    def test_imap_search_matches_separate_terms_and_reports_server_refusals(self):
        account = self.settings["pim"]["mail"]
        box = FakeImap()
        with mock.patch.object(mail_client, "_imap", return_value=box), \
                mock.patch.object(box, "uid", return_value=("OK", [b""])) as uid:
            self.assertEqual(mail_client.messages(account, "New Zealand", unread=True), [])
            uid.assert_called_once_with("SEARCH", "UNSEEN", "TEXT", b'"New"', "TEXT", b'"Zealand"')
            uid.return_value = ("NO", [b"unavailable"])
            with self.assertRaisesRegex(mail_client.MailError, "complete the search"):
                mail_client.messages(account, "New Zealand")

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
