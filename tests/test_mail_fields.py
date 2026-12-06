"""Archive integrity for account-scoped attachment receipts."""

import unittest

from happy_bot import mail_fields
from happy_bot.conversation import Message
from happy_bot.conversation_archive import message_from_json, message_to_json


class MailFieldTests(unittest.TestCase):
    account = {"imap_host": "mail.example.test", "user": "reader"}
    def test_damaged_archive_metadata_and_cut_excerpts_fail_closed(self):
        for parts in (17, "invalid", [None], [[-1, 2, "x"]], [[0, 12, "x"]]):
            self.assertFalse(message_from_json({"role": "tool", "mail_parts": parts}).mail_parts)
        data = ("example account key", ["actual source text"])
        self.assertFalse(mail_fields.receipt_spans("actual [hidden] text", data))
        self.assertFalse(mail_fields.receipt_spans("actual source text twice: actual source text", data))


    def test_archive_keeps_an_envelope_and_three_verified_excerpts(self):
        contents = ["Attachment 1: a\nfirst", "Attachment 2: b\nsecond", "Attachment 3: c\nthird"]
        raw = "\n\n".join(["Attachments: 3", *contents])
        parts = mail_fields.receipt_spans(raw, (mail_fields.account_key(self.account), contents), "Attachments: 3")
        self.assertEqual(len(parts), 4)
        self.assertEqual(message_from_json(message_to_json(Message("tool", raw, mail_parts=parts))).mail_parts, parts)
