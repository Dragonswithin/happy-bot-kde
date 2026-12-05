import datetime
import unittest

from happy_bot.calendar_receipts import CalendarWrites
from happy_bot.conversation import Message
from happy_bot.tools.pim_tools import _event_result
from happy_bot.tools.registry import AssessedArguments


class CalendarReceiptTests(unittest.TestCase):
    def setUp(self):
        self.path = "/dav/choir/rehearsal%40host.ics"
        self.url = "https://dav.example" + self.path
        self.public = "Added the rehearsal for Friday."
        written = "Added the rehearsal. [event id " + self.path + "]"
        self.history = [Message("tool", written, tool_call_id="write")]
        self.writes = CalendarWrites()
        self.writes.record("write", self.path, written, self.public)

    def check(self, question, draft):
        return self.writes.checker(self.history, question)(draft)

    def test_removes_reference_field_only_and_preserves_other_actions(self):
        for field in (f"Your calendar ID is `{self.path}`.", f"**Calendar ID:** [link]({self.url})",
                      f"ID of the calendar: {self.path.replace('%40', '@')}"):
            with self.subTest(field=field):
                draft = self.public + "\n" + field + "\nI kept parts.ics and moved lunch."
                want = self.public + "\nI kept parts.ics and moved lunch."
                self.assertEqual(self.check("Schedule the rehearsal, then move lunch.", draft), want)
                self.assertEqual(self.check("Add it. Don't include its event ID.", field), self.public)

    def test_explicit_event_link_stays_a_link_and_does_not_become_a_calendar_id(self):
        draft = f"Calendar link: [open]({self.url})"
        self.assertEqual(self.check("Add it and include a link to the event.", draft),
                         f"Event link: [open]({self.url})")
        self.assertEqual(self.check("Add it and give me its event ID.", "ID of the calendar: " + self.path),
                         "ID of the event: " + self.path)
        self.assertEqual(self.check("Add it and send a link to the score.", draft), self.public)

    def test_unrelated_links_and_model_withheld_receipts_are_untouched(self):
        draft = "Use the published score https://scores.example/score.ics"
        self.assertEqual(self.check("Schedule rehearsal.", draft), draft)
        self.assertIsNone(self.writes.checker([Message("tool", "Withheld", tool_call_id="write")], "Schedule it."))

    def test_explicit_link_uses_the_written_resource_and_omits_private_url_components(self):
        args = AssessedArguments()
        args.show_event_url = True
        event = {"summary": "Choir", "location": "", "all_day": True, "start": datetime.date(2028, 1, 2),
                 "end": datetime.date(2028, 1, 3), "href": self.url + "?token=private#fragment"}
        result = _event_result("Changed", event, args)
        for text in (result.model_text, result.user_text):
            self.assertIn("CalDAV event URL: " + self.url, text)
            self.assertNotIn("private", text)
        event["href"] = self.url.replace("://", "://name:password@")
        self.assertNotIn("://", _event_result("Changed", event, args).user_text)
