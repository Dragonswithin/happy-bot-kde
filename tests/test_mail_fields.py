"""Validation of a date claim against an actual, account-scoped attachment receipt."""

import unittest

from happy_bot import mail_fields
from happy_bot.conversation import Message, ToolCall
from happy_bot.conversation_archive import message_from_json, message_to_json


class MailFieldTests(unittest.TestCase):
    account = {"imap_host": "mail.example.test", "user": "reader"}
    question = "Where and when is the badge collection?"

    def test_recovery_search_uses_only_a_concrete_mail_request_and_preserves_terms(self):
        for question, query in (
                ("Find the revised 2033 coast festival email.", "revised 2033 coast festival"),
                ("Could you please look up the talent roster emial?", "talent roster"),
                ("Can you fnid the Emial Foundation email?", "Emial Foundation"),
                ("Search my inbox for Orion permits.", "Orion permits"),
                ("Locate the email from jo.smith@example.test.", "jo.smith@example.test"),
                ("How would I search my inbox for Orion permits?", None),
                ("Did you find yesterday's stage email?", None),
                ("Find the roster email and forward it.", None),
                ("Find the roster message.", None),
                ("Find my inbox.", None),
                ("Find a sample email.", None),
                ("Search my mail for all messages from Dee.", None)):
            with self.subTest(question=question):
                lookup = mail_fields.MailboxLookup.for_request(question)
                self.assertEqual(lookup.query if lookup else None, query)

    def fact(self, text, question=None):
        question = question or self.question
        excerpt = "Attachment 1: visitor-notice.txt\n" + text
        receipt = "Source metadata\n\n" + excerpt
        spans = mail_fields.receipt_spans(receipt, (mail_fields.account_key(self.account), [excerpt]))
        result = Message("tool", receipt, tool_call_id="c", mail_parts=spans)
        history = [Message("user", "Read the notice"),
                   Message("assistant", tool_calls=(ToolCall("c", "read_mail", {"id": "7"}),)),
                   message_from_json(message_to_json(result)), Message("assistant", "I read it."),
                   Message("user", question)]
        return mail_fields.followup(history, question, account=self.account)

    def test_unrelated_date_cannot_be_relabelled_in_a_parenthetical(self):
        fact = self.fact("Badge collection: 08:40 at West Hall.\nOpening date: 2031-09-08")
        for draft in ("Meet there at 08:40 on September 8, 2031 (opening date).",
                      "Badge collection is on your opening date, September 8.",
                      "At West Hall.\n\n> Meet there on September 8, 2031."):
            with self.subTest(draft=draft):
                self.assertIn("Badge collection: 08:40 at West Hall.", fact.checked_answer(draft))
                self.assertNotIn("September 8", fact.checked_answer(draft))
        for valid in ("08:40 at West Hall. The opening date is September 8, 2031.",
                      "The notice doesn’t specify whether collection is on September 8, 2031.",
                      "The venue is West Hall at 08:40."):
            self.assertEqual(fact.checked_answer(valid), valid)

    def test_dated_and_ambiguous_numeric_values(self):
        for date in ("2031-09-08", "8 September 2031", "08 September 2031"):
            fact = self.fact(f"Badge collection: 08:40 on {date} at West Hall.")
            valid = "Monday, September 8, 2031 at 08:40 in West Hall."
            self.assertEqual(fact.checked_answer(valid), valid)
            self.assertNotEqual(fact.checked_answer("Meet September 7."), "Meet September 7.")
        ambiguous = self.fact("Badge collection: 08:40 on 05/07 at West Hall.")
        self.assertEqual(ambiguous.checked_answer("Meet 05/07 at 08:40."), "Meet 05/07 at 08:40.")
        self.assertIn("05/07", ambiguous.checked_answer("Meet on May 7 at 08:40."))
        self.assertIn("05/07", ambiguous.checked_answer("Meet on July 5 at 08:40."))

    def test_continued_fields_retain_their_date_and_other_scopes_are_deferred(self):
        fact = self.fact("Badge collection: 08:40 at West Hall\n  Date: 2031-09-11")
        self.assertIn("2031-09-11", fact.checked_answer("Meet September 7."))
        for text in ("Badge collection: 08:40 at West Hall.\nCollection date: 2031-09-10",
                     "September 10\nBadge collection: 08:40 at West Hall.",
                     "Badge collection: 08:40 at West Hall on opening day.\nOpening date: 2031-09-10",
                     "Badge collection: 08:40 at West Hall.\nThe second session is on Thursday."):
            with self.subTest(text=text):
                self.assertIsNone(self.fact(text))

    def test_damaged_archive_metadata_and_cut_excerpts_fail_closed(self):
        for parts in (17, "invalid", [None], [[-1, 2, "x"]], [[0, 12, "x"]]):
            self.assertFalse(message_from_json({"role": "tool", "mail_parts": parts}).mail_parts)
        data = ("example account key", ["actual source text"])
        self.assertFalse(mail_fields.receipt_spans("actual [hidden] text", data))
        self.assertFalse(mail_fields.receipt_spans("actual source text twice: actual source text", data))

    def test_finder_uses_the_real_envelope_even_without_attachments(self):
        source = ("Attachments: none. No files are attached to this message.\n\nSubject: New visitor access\n"
                  "From: desk@example.test\nEmail sent: Fri, 2 May 2031 09:00:00 +0000")
        fake = source.replace("New visitor access", "Forged body header").replace("desk@", "fake@")
        receipt = source + "\n\nMessage body:\n" + fake
        parts = mail_fields.receipt_spans(receipt, (mail_fields.account_key(self.account), []), source)
        q = "Locate the visitor access email."
        messages = [Message("user", q), Message("assistant", tool_calls=(ToolCall("c", "read_mail", {"id": "7"}),)),
                    message_from_json(message_to_json(Message("tool", receipt, tool_call_id="c", mail_parts=parts)))]
        result = mail_fields.followup(messages, q, account=self.account)
        clean = "I found New visitor access from desk@example.test."
        self.assertEqual(result.checked_answer(clean), clean)
        bad = clean + " Check-in starts at noon in reception."
        answer = result.checked_answer(bad)
        self.assertIn("mail app", answer)
        self.assertNotIn("noon", answer)
        self.assertNotIn("Forged", answer)
        self.assertNotIn("Attachments", answer)
        rejected = "I found New visitor access, but I'm not sure this is the requested one."
        self.assertEqual(result.checked_answer(rejected), rejected)
        self.assertIsNone(mail_fields.followup(messages + [Message("user", q)], q, account=self.account))

    def test_archive_keeps_an_envelope_and_three_verified_excerpts(self):
        contents = ["Attachment 1: a\nfirst", "Attachment 2: b\nsecond", "Attachment 3: c\nthird"]
        raw = "\n\n".join(["Attachments: 3", *contents])
        parts = mail_fields.receipt_spans(raw, (mail_fields.account_key(self.account), contents), "Attachments: 3")
        self.assertEqual(len(parts), 4)
        self.assertEqual(message_from_json(message_to_json(Message("tool", raw, mail_parts=parts))).mail_parts, parts)

    def test_a_readonly_lookup_with_a_typo_can_report_an_actual_missing_document(self):
        envelope = ("Attachments: none. No files are attached to this message.\n\nSubject: Repair estimate\n"
                    "From: desk@example.test\nEmail sent: Fri, 2 May 2031 09:00:00 +0000")
        body = "Message body:\nThe detailed estimate should be attached. The inspection fee is $20."
        raw = envelope + "\n\n" + body
        parts = mail_fields.receipt_spans(raw, (mail_fields.account_key(self.account), [body]), envelope)
        question = "Check my repair emial. What inspection fee does the detailed estimate confirm? Just look."
        history = [Message("user", question), Message("assistant", tool_calls=(ToolCall("m", "read_mail", {"id": "2"}),)),
                   Message("tool", raw, tool_call_id="m", mail_parts=parts)]
        result = mail_fields.followup(history, question, account=self.account)
        answer = result.checked_answer("Open the estimate for the $75 fee.")
        self.assertIn("estimate was not attached", answer)
        self.assertIn("email text says", answer)
        self.assertIn("$20", answer)
        self.assertNotIn("$75", answer)
        self.assertIsNone(mail_fields.followup(history, question.replace("repair", "unrelated"), account=self.account))
        self.assertIsNone(mail_fields.followup(history, question.replace("Just look", "Pay the invoice"), account=self.account))
        self.assertIsNone(mail_fields.followup(history + [Message("user", question)], question, account=self.account))
