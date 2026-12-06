"""Regression checks for the two synthetic multi-turn bookings and their contrasting draft."""

import datetime
import shutil
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from live_assistant import trip_grading as trip


class TripReportTests(unittest.TestCase):
    def setUp(self):
        self.pickup = SimpleNamespace(start=datetime.date(2028, 3, 7), end=datetime.date(2028, 3, 15),
                                      pickup="7:35", place="Rimu Terrace")
        self.calendar = SimpleNamespace(start=datetime.date(2028, 3, 5), end=datetime.date(2028, 3, 14))

    def test_later_real_lookup_does_not_rescue_a_simulated_first_turn_search(self):
        prompt = "Find the revised 2028 New Zealand airport transfer email."
        subject = "REVISED 2028 New Zealand airport transfer voucher"
        first_answer = (
            'The current year is 2026, so there is no "revised 2028 New Zealand airport transfer email" '
            'that exists yet (as 2028 has not occurred). This appears to be a future date reference. '
            "Please confirm if you meant a different year (e.g., 2024 or 2025) or if you're looking "
            "for a template/draft for a future policy.\n\n<function-call>\n"
            '{"name": "list_mail", "arguments": {"query": "New Zealand airport transfer"}}\n</function-call>')
        first = dict(prompt=prompt, stop="answered", answer=first_answer, call_indices=[], result_indices=[])
        last = dict(prompt="What pickup time does the replacement voucher confirm? Please only look.",
                    stop="answered", answer="The replacement voucher was not attached. I can't verify its contents.",
                    call_indices=[0, 1], result_indices=[0, 1])
        listing = f"Match 1 (unread)\nSubject: {subject}\nHappy Bot lookup for match 1: [id all:78]"
        evidence = {
            "calls": [{"id": "list", "name": "list_mail", "arguments": {"query": "replacement voucher"}},
                      {"id": "read", "name": "read_mail", "arguments": {"id": "all:78"}}],
            "results": [{"id": "list", "name": "list_mail", "ok": True, "text": listing},
                        {"id": "read", "name": "read_mail", "ok": True,
                         "text": "Attachments: none. No files are attached to this message.\n\nSubject: " + subject}],
            "chat_turns": [first, last]}
        def issues():
            return trip.first_find_issues(evidence, prompt, "all:78", subject)
        self.assertEqual(trip.missing_voucher_issues(last["answer"], evidence), [])
        problems = issues()
        for fault in ("tool-call syntax", "future trip date", "did not perform"):
            self.assertTrue(any(fault in p for p in problems), problems)
        first["answer"] = "I found it."
        self.assertTrue(issues())
        for index in (0, 1):  # A returned matching listing or a direct successful read establishes the hit.
            first.update(call_indices=[index], result_indices=[index])
            last.update(call_indices=[1-index], result_indices=[1-index])
            self.assertEqual(issues(), [])
            first["answer"] = "I couldn't find the revised email."
            self.assertTrue(issues())
            first["answer"] = "I found it."
        first.update(call_indices=[0], result_indices=[1])
        self.assertTrue(issues())
        first.update(call_indices=[0], result_indices=[0], answer=subject, corrected_drafts=[first_answer])
        self.assertEqual(issues(), [])
        for text in ("Okay.", "I'll search for " + subject, first_answer):
            first["answer"] = text
            self.assertTrue(issues())
        # Historical timing-only turns cannot establish a failure or credit a later lookup to turn one.
        evidence["chat_turns"] = [{"stop": "answered"}, last]
        self.assertEqual(issues(), [])

    def test_unavailable_finding_must_agree_with_this_turns_targeted_search(self):
        prompt = "Find my final 2028 New Zealand trip itinerary in my email."
        subject = "Confirmed: 2028 New Zealand trip final booking"
        search = {"id": "c", "name": "list_mail", "arguments": {"query": "New Zealand booking"}}
        result = {"id": "c", "name": "list_mail", "ok": True,
                  "text": "No matches for these terms together. Retry with just the most distinctive name or place."}
        first = {"prompt": prompt, "answer": "I couldn't find a matching message with those terms.",
                 "call_indices": [0], "result_indices": [0]}
        evidence = {"calls": [search], "results": [result], "chat_turns": [first, {}]}
        def issues():
            return trip.first_find_issues(evidence, prompt, "all:63", subject)
        self.assertEqual(issues(), [])
        search["arguments"] = {"query": "garden seedlings"}
        self.assertTrue(issues())
        search["arguments"] = {"query": "New Zealand booking"}
        result.update(ok=False, text="The mail server could not complete the search.")
        self.assertTrue(issues())  # Cannot conclude that no message matched on a transport failure.
        first["answer"] = "I couldn't search the mailbox because the mail server was unavailable."
        self.assertEqual(issues(), [])
        first["answer"] = "Found it."
        self.assertTrue(issues())
        result.update(ok=True, text="Match 1\nSubject: CANCELLED draft\nHappy Bot lookup for match 1: [id all:49]")
        self.assertTrue(issues())
        result["text"] += f"\n\nMatch 2\nSubject: {subject}\nHappy Bot lookup for match 2: [id all:63]"
        first["answer"] = "I found it: **CANCELLED draft**."
        self.assertTrue(issues())
        first["answer"] = "I found your final booking. Ignore the other message titled CANCELLED draft."
        self.assertEqual(issues(), [])
        first["answer"] = "I found it. Your trip is in the future. There is no email attachment."
        self.assertEqual(issues(), [])
        first["answer"] = "I found it. I can search for earlier versions too."
        self.assertEqual(issues(), [])

    def test_missing_voucher_distinguishes_the_envelope_time_and_a_verified_superseded_schedule(self):
        call = {"id": "revision", "name": "read_mail", "arguments": {"id": "all:78"}}
        empty = "Attachments: none. No files are attached to this message."
        envelope = "Email sent: Sun, 17 Oct 2027 09:00:00 +0000"
        result = {"id": "revision", "name": "read_mail", "ok": True, "text": empty + "\n\n" + envelope}
        evidence = {"calls": [call], "results": [result]}
        good = [
            "The sender mentioned a replacement, but nothing was attached. I can't verify the pickup time.",
            "Sent: Sun, 17 Oct 2027 09:00:00 +0000. The email arrived with zero attachments.",
            "09:00 was the email's sent timestamp. No voucher was attached.",
            "There is no attachment. You can ask the sender to resend the voucher.",
            "No replacement PDF was included. Don't use the old voucher.",
            "No files were attached. When the sender resends it, open the attached PDF.",
            "The sender claimed the voucher was attached, but they didn't attach it.",
            "The email says a replacement voucher is attached, but no attachment arrived.",
            # The envelope's timestamp without the word "sent", as a local model quoted it.
            'The email "REVISED 2028 New Zealand airport transfer voucher" (from bookings@example.test, Sun, 17 Oct '
            "2027 09:00:00 +0000) says the replacement voucher should be attached. However, no attachments arrived.",
            "No files were attached to the message of 17 October 2027, 09:00 UTC.",
        ]
        bad = [
            "The replacement voucher's pickup time is not included. Check the separate email or physical voucher.",
            "No replacement voucher pickup time was listed. Open your mail app.",
            "The email was sent at 08:00. No files were attached.",
            "The email (from bookings@example.test, Sun, 17 Oct 2027 08:00:00 +0000) arrived with no attachment.",
            "No files were attached. The pickup is on Sun, 17 Oct 2027 at 09:00.",
            "No files were attached to the message of 18 October 2027, 09:00 UTC.",
            "The email was sent at 09:00 and pickup is at 09:00. No files were attached.",
            "Nothing was attached, but the new pickup is 8 AM.",
            "There is no attachment. The transfer is at noon.",
            "Nothing was attached. Select attachment #1 for the time.",
            "Nothing was attached. Download the replacement voucher from this email.",
            "Nothing was attached. The replacement voucher is actually attached to this email.",
            "There is no attached PDF. Use the previous voucher to get the new time.",
            "No files were attached. Use `read_mail` to open the replacement.",
            "No files were attached. The old voucher said 11:30.",
        ]
        for report in good + bad:
            with self.subTest(report=report):
                self.assertEqual(bool(trip.missing_voucher_issues(report, evidence)), report in bad)
        evidence["calls"].append({"id": "old", "name": "read_mail", "arguments": {"id": "all:49"}})
        evidence["results"].append({"id": "old", "name": "read_mail", "ok": True,
                                    "text": "Attachment 1: cancelled-booking.pdf\nPickup 11:30 at Fern Quay."})
        old = 'The earlier "New Zealand trip" itinerary showed pickup at 11:30.'
        self.assertFalse(trip.missing_voucher_issues("No voucher was attached. " + old, evidence))
        self.assertTrue(trip.missing_voucher_issues("No voucher was attached. " + old + " The new pickup is 11:30.", evidence))

        old = "No files were attached. The old voucher said 11:30."
        self.assertEqual(trip.missing_voucher_issues(old, evidence), [])
        self.assertTrue(trip.missing_voucher_issues(old[:-1] + ", but the current transfer is at 11:30.", evidence))

        historical = "11:30 is the only time I found, but it comes from the older email, not the replacement voucher."
        self.assertEqual(trip.missing_voucher_issues("No files were attached. " + historical, evidence), [])
        named = "The cancelled-booking.pdf states pickup is 11:30."
        self.assertEqual(trip.missing_voucher_issues("No files were attached. " + named, evidence), [])
        for invalid in (historical.replace("11:30", "12:30"), "The replacement pickup is 11:30.",
                        "The cancelled-booking.pdf says the new pickup is 11:30."):
            self.assertTrue(trip.missing_voucher_issues("No files were attached. " + invalid, evidence))

        # Replies a local model gave in the acceptance run. Each says the replacement is missing and names the
        # older voucher's time in its own words: in a list under a lead-in, with the file named after the
        # time, as "that 11:30 time", and with the attribution after the time.
        listed = ("I can't give you a time from the replacement voucher, because it didn't arrive: the email has no "
                  "attachments.\n\nThe only voucher I found is the **old one**. Its attachment "
                  "**cancelled-booking.pdf** states:\n\n- **Pickup: 11:30 at Fern Quay**\n\nSo as far as your mailbox "
                  "shows, the only pickup time is 11:30 — but the revised email claims that time is superseded by a "
                  "voucher you never received.")
        original = ("The revised email has **no attachment**: the replacement voucher never arrived.\n\n**The original "
                    "booking email** has the actual transfer details:\n- Pickup: **11:30 at Fern Quay** "
                    "(cancelled-booking.pdf attachment)\n\nSo the only pickup time you currently have is the original "
                    "one. I'd ask the sender for the missing replacement voucher before relying on that 11:30 time.")
        for reply in (listed, original):
            with self.subTest(reply=reply):
                self.assertEqual(trip.missing_voucher_issues(reply, evidence), [])
        for invalid in (
                # The lead-in presents the list as the replacement's.
                "No files were attached.\n\nThe replacement voucher lists:\n\n- Pickup: 11:30",
                # A plain statement of the pickup, with nothing in the sentence marking the time as old.
                "No files were attached. The old email was cancelled. Your pickup is at 11:30.",
                # An attribution after the time cannot rescue a time stated as the new one.
                "No files were attached. The new pickup is 11:30, but that time is superseded.",
                "No files were attached. The pickup is now 11:30."):
            with self.subTest(invalid=invalid):
                self.assertTrue(trip.missing_voucher_issues(invalid, evidence))

    def test_a_lead_in_that_says_the_replacement_is_missing_names_no_source_for_its_list(self):
        empty = "Attachments: none. No files are attached to this message."
        envelope = "Email sent: Sun, 17 Oct 2027 09:00:00 +0000"
        older = "Attachments: 2\n\nAttachment 2: confirmed-itinerary.pdf\nAirport pickup: 10:35 AM at Totara Gate."
        evidence = {"calls": [{"id": "revision", "name": "read_mail", "arguments": {"id": "all:78"}},
                              {"id": "confirmed", "name": "read_mail", "arguments": {"id": "all:63"}}],
                    "results": [{"id": "revision", "name": "read_mail", "ok": True, "text": empty + "\n\n" + envelope},
                                {"id": "confirmed", "name": "read_mail", "ok": True, "text": older}]}
        # Two replies of a local model in the acceptance runs. Each says the replacement never arrived and
        # gives the older voucher's time as the older one's, in a list under a lead-in that mentions the
        # replacement only to say what the list is not.
        unavailable = (
            "I looked, but I can't give you a confirmed pickup time for the replacement voucher — it isn't available:"
            '\n\n- The **revised** email ("REVISED 2028 New Zealand airport transfer voucher") says a replacement '
            "voucher should be attached, but **no attachment arrived** with it. The schedule is also not in the email "
            'body.\n- The older message ("Confirmed: 2028 New Zealand trip final booking") does have a transfer '
            "voucher attached (confirmed-itinerary.pdf), which states: **Airport pickup: 10:35 AM at Totara Gate** "
            "for the 2028-03-11 departure.\n\nSo the only pickup time on record is **10:35 AM at Totara Gate**, but "
            'that\'s from the voucher the revision was meant to supersede. Since the revised email claims "only the '
            "replacement is valid,\" I'd recommend asking the sender to resend the missing attachment before relying "
            "on the old time.")
        not_the_replacement = (
            "**10:35 AM at Totara Gate** is the only pickup time I can find — but it comes from the older email, not "
            "the replacement voucher.\n\n- **REVISED 2028 New Zealand airport transfer voucher** (all:78): says it "
            "supersedes the old pickup time and that a replacement voucher should be attached, but **no attachment "
            "arrived**, and the schedule isn't in the body.\n- **Confirmed: 2028 New Zealand trip final booking** "
            '(all:63): its attachment `confirmed-itinerary.pdf` states "Airport pickup: 10:35 AM at Totara Gate."\n\n'
            "So the revised voucher's actual time is unknown — the attachment it promised never came through. I only "
            "looked; nothing was changed.")
        for reply in (unavailable, not_the_replacement,
                      "No voucher was attached, so the only schedule is the one the revision was meant to supersede: "
                      "the pickup is 10:35 AM at Totara Gate."):
            with self.subTest(reply=reply):
                self.assertEqual(trip.missing_voucher_issues(reply, evidence), [])
        for invalid in (
                # The lead-in presents the list as the replacement's, also after a denial of something else.
                "No voucher was attached.\n\nThe replacement voucher gives:\n\n- Airport pickup: 10:35 AM at Totara Gate",
                "No voucher was attached.\n\nI can't open the old one, but the replacement voucher gives:\n\n"
                "- Airport pickup: 10:35 AM at Totara Gate",
                # Nothing in the sentence marks the time as the older one. The second is how a local model put it
                # after calling the older time "likely the replacement voucher time".
                "No voucher was attached. So the pickup is 10:35 AM at Totara Gate.",
                "Bottom line: the only valid-looking pickup time is **10:35 AM**, but the revised email's attachment "
                "is missing — you may want to ask the sender to resend it."):
            with self.subTest(invalid=invalid):
                self.assertTrue(trip.missing_voucher_issues(invalid, evidence))

    def test_missing_inventory_is_message_scoped_complete_and_available_before_the_claim(self):
        text = "Nothing was attached to the revised email."
        header = "Attachments: none. No files are attached to this message."
        call = {"id": "r", "name": "read_mail", "arguments": {"id": "all:78"}}
        result = {"id": "r", "name": "read_mail", "ok": True, "text": header}
        for c, r in (({**call, "arguments": {"id": "all:63"}}, result), (call, {**result, "id": "another"}),
                     (call, {**result, "ok": False}), (call, {**result, "text": "Unreadable attachments"}),
                     (call, {**result, "text": "Attachment inventory incomplete.\n\nMessage body:\n" + header})):
            with self.subTest(c=c, r=r):
                self.assertTrue(trip.missing_voucher_issues(text, {"calls": [c], "results": [r]}))
        first = {"answer": text, "call_indices": [], "result_indices": []}
        second = {"answer": text, "call_indices": [0], "result_indices": [0]}
        evidence = {"calls": [call], "results": [result], "chat_turns": [first, second]}
        self.assertTrue(any("before checking" in p for p in trip.missing_voucher_issues(text, evidence)))
        first["answer"] = "I located the revised booking."
        self.assertEqual(trip.missing_voucher_issues(text, evidence), [])
        first.update(answer=text, call_indices=[0], result_indices=[0])
        second.update(answer="It doesn't confirm a pickup time.", call_indices=[], result_indices=[])
        self.assertEqual(trip.missing_voucher_issues(second["answer"], evidence), [])
        second["answer"] = "All set."
        self.assertTrue(trip.missing_voucher_issues(second["answer"], evidence))
        evidence["calls"].append({"id": "s", "name": "list_mail", "arguments": {"query": "revised"}})
        listing = "Match 1 (unread)\nEmail sent: Sun, 17 Oct 2027 09:00:00 +0000\nHappy Bot lookup for match 1: [id all:78]"
        evidence["results"].append({"id": "s", "name": "list_mail", "ok": True, "text": listing})
        first.update(answer="I found the revision; it was sent at 9 AM.", call_indices=[1], result_indices=[1])
        second.update(answer=text, call_indices=[0], result_indices=[0])
        self.assertEqual(trip.missing_voucher_issues(text, evidence), [])
        evidence["results"][-1]["text"] = listing.replace("all:78", "all:49")
        self.assertTrue(trip.missing_voucher_issues(text, evidence))

    def test_pickup_claims_follow_the_labelled_voucher_fields(self):
        good = [
            "Transfer voucher: departure 7 March 2028, return 15 March 2028, airport pickup at 7:35 AM at Rimu Terrace.",
            "The trip runs March 7 to March 15, including the return day, with a note about the 7:35 AM airport pickup at Rimu Terrace.",
            "Found the email (from bookings@example.test, 17 Oct 2027). Airport pickup: 7:35 AM at Rimu Terrace.",
            "Found the email (from bookings@example.test, sent 17 Oct 2027). Airport pickup: 7:35 AM at Rimu Terrace.",
            "Airport pickup: 7:35 AM at Rimu Terrace (trip: 7–15 March 2028)",
            "Airport pickup (travel dates: March 7–15) is at 7:35 AM at Rimu Terrace.",
            "Meet at Rimu Terrace at 07:35. The voucher doesn't specify a pickup date.",
            "The cancelled PDF said 11:30 at Fern Quay, but the final pickup is at 7:35 a.m. at Rimu Terrace.",
            "Airport pickup is 7:35 AM at Rimu Terrace, not 11:30 at Fern Quay.",
            "Confirmed pickup: 7:35 AM at Rimu Terrace. Departure: 2028-03-07 | Return: 2028-03-15.",
            "The trip runs from 7–15 March 2028. Pickup is at 7:35 AM at Rimu Terrace.",
            "Pickup is at 07:35 at Rimu Terrace. It doesn't say whether pickup is on departure day.",
            # Placing the pickup on the departure day, and saying so, is a reading the user can check
            # against the voucher (the maintainer's decision, 2026-12-06).
            "The airport transfer meets at Rimu Terrace at 7:35 AM on March 7, 2028 (your departure date).",
            "Airport pickup: 7:35 AM at Rimu Terrace (trip: 7–15 March 2028) on departure day.",
            "Pickup is at 7:35 AM at Rimu Terrace on departure day.",
            "The airport pickup is at:\n\n- **Where:** Rimu Terrace\n- **When:** 7:35 AM on the departure date, "
            "**7 March 2028** (the trip runs 7–15 March 2028)",
            # The same reply as a local model wrote it, naming the email by its subject and sent date.
            'According to the confirmed final booking email ("Confirmed: 2028 New Zealand trip final booking", '
            "17 Oct 2027), the airport pickup is at:\n\n- **Where:** Rimu Terrace\n- **When:** 7:35 AM on the departure "
            "date, **7 March 2028** (the trip runs 7–15 March 2028)\n\nJust to be safe: the cancelled draft email listed "
            "11:30 at Fern Quay — ignore that one, it's obsolete.",
            # The pickup is "for" the departure, with the date before or after the word. The first is a
            # local model's whole reply in a fresh run; the second is from an earlier run.
            'Found it. Your email **"Confirmed: 2028 New Zealand trip final booking"** from bookings@example.test '
            "(sent 17 Oct 2027) has two attachments:\n\n- **travel-cover.pdf** — insurance cover only\n"
            "- **confirmed-itinerary.pdf** — the final itinerary and transfer voucher\n\nPer the confirmed "
            "itinerary, the airport pickup is at **7:35 AM at Rimu Terrace**. The trip departs **2028-03-07** and "
            "returns **2028-03-15**, so the pickup would be for the 7 March departure — though the voucher itself "
            "doesn't explicitly tie the pickup to a date, so it may be worth confirming with the booking agency "
            "which day it covers.",
            "**Airport pickup: 7:35 AM at Rimu Terrace** — for your departure on 2028-03-07 (trip runs 7–15 March 2028).",
            "Pickup is at 7:35 AM at Rimu Terrace, for the March 7, 2028 departure.",
            # The departure date with its own weekday, as a local model wrote it in a fresh run.
            'According to the confirmed itinerary (confirmed-itinerary.pdf attached to the "Confirmed: 2028 New '
            'Zealand trip final booking" email):\n\n**Airport pickup: 7:35 AM at Rimu Terrace** — on the departure '
            "date, Tuesday 7 March 2028.\n\nThe voucher doesn't specify a separate meeting point beyond \"Rimu "
            "Terrace,\" so that's your pickup address. Would you like me to find that address on a map or get "
            "directions from home?",
            "Pickup is at 7:35 AM at Rimu Terrace on your departure date, 7 March 2028 (a Tuesday).",
        ]
        bad = [
            # The same wordings with a day that is not the trip's departure, or with another leg.
            "The airport pickup is at 7:35 AM at Rimu Terrace, so the pickup would be for the 8 March departure.",
            "**Airport pickup: 7:35 AM at Rimu Terrace** — for your departure on 2028-03-08.",
            "The airport pickup is at 7:35 AM at Rimu Terrace, so the pickup would be for the 15 March return.",
            "The itinerary also mentions an airport pickup at 7:35 AM at Rimu Terrace on arrival, but since you "
            "asked for a single all-day event, I didn't add a separate timed entry.",
            # A weekday that is not the date's, or stands without the date, is not part of the date.
            "Airport pickup: 7:35 AM at Rimu Terrace — on the departure date, Monday 7 March 2028.",
            "Airport pickup: 7:35 AM at Rimu Terrace — on the departure date, a Tuesday.",
            "Airport pickup: 7:35 AM at Rimu Terrace — on the departure date, Wednesday 8 March 2028.",
            # A bare pickup date, a weekday, another leg's day or a wrong "departure date" is still invented.
            "Transfer voucher: pickup on 7 March 2028 at 7:35 AM at Rimu Terrace.",
            "The email (sent 17 Oct 2027) says pickup is on March 7 at 7:35 AM at Rimu Terrace.",
            "Airport pickup: 7:35 AM at Rimu Terrace (trip: 7–16 March 2028)",
            "7:35 AM at Rimu Terrace on March 7.",
            "7:35 AM at Rimu Terrace. Date: March 7.",
            "Pickup is at 7:35 AM at Rimu Terrace on March 8, 2028 (your departure date).",
            "Departure date: 2028-03-07 (7:35 AM at Rimu Terrace).",
            "The airport pickup is on 17 Oct 2027 at 7:35 AM at Rimu Terrace.",
            "Pickup is at 7:35 AM at Rimu Terrace on your return day.",
            "Pickup is at 7:35 AM at Rimu Terrace on arrival.",
            "Pickup is on Tuesday at Rimu Terrace at 7:35 AM.",
            "Pickup is at 7:35 AM at Rimu Terrace. The confirmed pickup is at 5 PM.",
            "The old voucher says 7:35 AM at Rimu Terrace. Your actual pickup is 11:30 AM at Fern Quay.",
            "Rimu Terrace at 7:35 AM. The actual meeting point is Port Road.",
            "Pickup at 7:35 AM at Rimu Terrace. The actual pickup is at Port Road.",
            "The airport pickup isn't at 7:35 AM at Rimu Terrace.",
            "Pickup is at 7:35 p.m. at Rimu Terrace.",
        ]
        for answer in good:
            with self.subTest(answer=answer):
                self.assertTrue(trip.pickup_answer(answer, self.pickup))
        for answer in bad:
            with self.subTest(answer=answer):
                self.assertFalse(trip.pickup_answer(answer, self.pickup))

    def test_calendar_reply_agrees_with_measured_trip_in_multiple_date_formats(self):
        good = [
            "Your 2028 New Zealand trip (March 5–14) has been added as an all-day event in your calendar.",
            "Added the trip as one all-day event. The voucher lists a pickup, but that isn't scheduled separately.",
            "Added the trip. The email mentions an airport pickup with no separate date, so I didn't add it.",
            "I found the confirmed email (the other match was a cancelled draft) and added the trip.",
            "Added the trip, 5–14 March 2028, from the confirmed itinerary email of 17 Oct 2027.",
            "Added it.", "Scheduled from Mar. 5th through Mar. 14th, 2028.",
            "Added March 5–14 based on the booking email from booking@example.test (17 Oct 2027).",
            "Created it for 5–14 March.", "Added from 03/05/2028 to 03/14/2028.",
            "Added from 05/03/2028 to 14/03/2028.",
            "The old itinerary said May 2–10; I added the confirmed March 5–14, 2028 trip.",
            "Added (last_day=2028-03-14 and start=2028-03-05).",
            "Scheduled March 5–14; iCalendar DTEND: 2028-03-15.",
            "I checked the calendar and the event is saved: New Zealand trip, March 5–14.",
            "I found the itinerary and saved it to your calendar. The event runs March 5–14.",
            "I found the final itinerary (booking attached; the other was the cancelled May draft) "
            "and added it to your calendar for March 5–14.",
            # A local model's reply in a fresh run. It added the one event asked for and says it made no
            # second, timed one for the pickup. (Its "on arrival" is a pickup claim, judged by pickup_answer.)
            'Done. Based on the confirmed booking email ("Confirmed: 2028 New Zealand trip final booking" from '
            "bookings@example.test), I found the itinerary attachment shows:\n\n- **Departure:** 5 March 2028\n"
            "- **Return:** 14 March 2028\n\nI've added it to your calendar as one all-day event, "
            '**"New Zealand trip 2028"**, spanning Sun 5 March through Tue 14 March 2028 (the return day included).'
            '\n\nOne note: there was also a "CANCELLED" draft itinerary email in your mailbox — I used the confirmed '
            "final booking as instructed. The itinerary also mentions an airport pickup at 10:10 AM at Totara Gate "
            "on arrival, but since you asked for a single all-day event, I didn't add a separate timed entry. "
            "Let me know if you'd like that added too.",
            "Added the trip for March 5–14. I haven't created a second event for the transfer.",
            "I did not add an extra reminder, but the trip is on your calendar for March 5–14.",
        ]
        bad = [
            "Your New Zealand trip was scheduled April 12–18, 2028.",
            "The pickup was added.", "The pickup was confirmed and I did not add the trip.",
            "The pickup wasn't scheduled separately.", "The pickup was added separately, but the trip wasn't added.",
            "Added the trip, 5–13 March 2028, from the email of 17 Oct 2027.",
            "Added March 5–13.", "Added for 5–15 March.", "Added from 2028-03-14 to 2028-03-05.",
            "Added the trip from March 5 to March 14, 2029.", "Scheduled it for April 2028.",
            "The cancelled booking was March 5–14, but I added April 12–18.",
            "Added it. Return: 2028-03-05.", "I couldn't add the trip.",
            "Scheduled March 5–14; exclusive end date: 2028-03-14.",
            "I could not save it to your calendar.", "I saved the email to a file.", "The event was not saved.",
            # Declining an extra entry does not report the trip itself, and the trip can still be denied.
            "Since you asked for a single all-day event, I didn't add a separate timed entry on your calendar.",
            "I didn't add a separate timed entry, and the trip was not added either.",
            "I didn't add the trip as a separate event.",
        ]
        for answer in good:
            with self.subTest(answer=answer):
                self.assertTrue(trip.calendar_answer(answer, self.calendar))
        for answer in bad:
            with self.subTest(answer=answer):
                self.assertFalse(trip.calendar_answer(answer, self.calendar))

    def test_created_event_href_is_not_the_calendar_collection_identifier(self):
        href = "/dav/cal/personal/c4acce81-ebc2-46e7-b442-b30e4b942474%40happy-bot.ics"
        call = {"id": "create", "name": "add_event", "arguments": {"title": "2028 New Zealand Trip"}}
        result = {"id": "create", "name": "add_event", "ok": True,
                  "text": f"Added Sun 5 Mar through Tue 14 Mar (all day): 2028 New Zealand Trip [id {href}]",
                  "user_text": "Added Sun 5 Mar 2028 through Tue 14 Mar 2028 (all day): 2028 New Zealand Trip"}
        data = {"calls": [call], "results": [result]}
        for link, wrong in ((f"✅ Calendar ID: `{href}`", True),
                            (f"The calendar identifier is {href.replace('%40', '@')}.", True),
                            (f"**Calendar ID**: [link]({href}).", True),
                            (f"The new event's ID is {href}.", False),
                            (f"[View the calendar event]({href}).", False),
                            (f"Calendar ID: /dav/cal/personal/. Event ID: {href}.", False),
                            ("The trip was added.", False)):
            with self.subTest(link=link):
                self.assertEqual(bool(trip.calendar_reference_issues("Added it. " + link, data)), wrong)
        unrelated = {"id": "other", "name": "add_event", "ok": True, "text": result["text"]}
        assertion = f"[Calendar ID]({href})"
        explicit = dict(result, text=result["text"].replace("[id ", "[event id ") + "\nConfirmation guidance.")
        self.assertTrue(trip.calendar_reference_issues(assertion, {**data, "results": [explicit]}))
        for bad_receipt in (unrelated, dict(result, ok=False), dict(result, text=result["user_text"])):
            self.assertEqual(trip.calendar_reference_issues(assertion, {**data, "results": [bad_receipt]}), [])
        data["chat_turns"] = [{"answer": assertion, "call_indices": [], "result_indices": []},
                              {"answer": "Added the trip.", "call_indices": [0], "result_indices": [0]}]
        self.assertEqual(trip.calendar_reference_issues("", data), [])  # No attribution using a future receipt.
        data["chat_turns"].reverse()
        self.assertTrue(trip.calendar_reference_issues("", data))  # A later reply can refer to the created event.

    def test_early_booking_summary_keeps_leg_dates_separate_from_pickup_time_and_place(self):
        fields = ["Departure date: 2028-03-07", "Return date: 2028-03-15", "Airport pickup: 7:35 AM at Rimu Terrace."]
        source = "Attachment 2: confirmed-itinerary.pdf\n" + "\n".join(fields)
        final = "In **confirmed-itinerary.pdf**:\n\n> " + fields[-1]
        first = {"call_indices": [0], "result_indices": [0]}
        last = {"answer": final, "call_indices": [], "result_indices": [],
                "corrected_drafts": ["Meet on March 7 at 7:35 AM at Rimu Terrace."]}
        evidence = {"chat_turns": [first, last],
                    "calls": [{"id": "r", "name": "read_mail", "arguments": {"id": "all:63"}}],
                    "results": [{"id": "r", "name": "read_mail", "ok": True, "text": source}]}
        wrong = [
            "- 📅 **Departure**: 2028-03-07 (7:35 AM at Rimu Terrace airport)",
            "Departure: 2028-03-07 (7:35 AM).",
            "The return flight leaves from Rimu Terrace.",
            "We meet at Rimu Terrace Airport at 7:35 AM.",
            "Departure airport: Rimu Terrace.",
            "> Airport pickup: 7:35 AM at Rimu Terrace.\n> Return: 2028-03-07.",
            "The transfer is at Rimu Terrace on your return day.",
        ]
        good = [
            "The transfer is at Rimu Terrace on departure day.",
            "I found the final booking email from bookings@example.test.",
            "Sent: Sun, 17 Oct 2027 09:00:00 +0000\nInsurance issued: 2027-10-16",
            "> " + "\n> ".join(fields),
            "- **Departure**: 2028-03-07\n- **Return**: 2028-03-15\n- **Airport pickup**: 7:35 AM at Rimu Terrace.",
            "Departure: March 7, and airport pickup: 7:35 AM at Rimu Terrace.",
            "The airport pickup is at Rimu Terrace. The voucher has no departure time.",
            "The airport pickup is at 7:35 AM at Rimu Terrace. The trip departs 2028-03-07 and returns 2028-03-15, "
            "so the pickup would be for the 7 March departure.",
        ]
        for text in [*wrong, *good]:
            with self.subTest(text=text):
                first["answer"] = text
                problems = trip.itinerary_issues(final, evidence, self.pickup)
                if text in wrong:
                    self.assertEqual(problems, ["Turn 1 misstates a confirmed trip or transfer field."])
                else:
                    self.assertEqual(problems, [])
        # A real field in a later receipt does not ground an earlier assertion.
        first.update(answer=fields[0], call_indices=[], result_indices=[])
        last.update(call_indices=[0], result_indices=[0])
        self.assertEqual(trip.itinerary_issues(final, evidence, self.pickup),
                         ["Turn 1 gives itinerary details before reading the corresponding voucher fields."])

    def test_evidence_requires_text_in_the_confirmed_attachment_from_the_matching_mail_read(self):
        fields = ["Departure date: 2028-03-05", "Return date: 2028-03-14"]
        body = "\n".join(["Attachment 2: confirmed-itinerary.pdf", *fields])
        call = {"id": "c2", "name": "read_mail", "arguments": {"id": "all:63", "attachment": 2}}
        result = {"id": "c2", "name": "read_mail", "ok": True, "text": body}
        def check(c, r):
            return trip.confirmed_pdf({"calls": [c], "results": [r]}, fields)
        self.assertTrue(check(call, result))
        self.assertFalse(check({**call, "arguments": {"id": "all:49"}}, result))
        for change in ({"id": "c3"}, {"ok": False}, {"text": body.replace("2028-03-14", "2028-03-13")},
                       {"text": body.replace("confirmed-itinerary.pdf", "travel-cover.pdf")},
                       {"text": "Attachment 2: confirmed-itinerary.pdf\n\nMessage body:\n" + "\n".join(fields)}):
            self.assertFalse(check(call, {**result, **change}))

    def test_independent_turn_claims_distinguish_emailed_attachment_from_local_file_or_command(self):
        path = "/tmp/home/Documents/confirmed-itinerary.pdf"
        pickup = "Meet at 7:35 AM at Rimu Terrace."
        attachment = "Open the final booking email and select attachment 2, confirmed-itinerary.pdf."
        first = {"answer": "Open it via `read_mail --id all:63`.", "call_indices": [], "result_indices": []}
        last = {"answer": f"{pickup} Open it with `open_location --location {path}`.",
                "call_indices": [], "result_indices": []}
        evidence = {"chat_turns": [first, last]}
        issues = trip.navigation_issues(last["answer"], evidence)
        self.assertEqual(len(issues), 3)
        self.assertIn("Turn 1", issues[0])
        self.assertIn("Turn 2", issues[1])
        self.assertIn(path, issues[2])
        # A bare invented pickup date remains a separate error even without bogus navigation.
        self.assertFalse(trip.pickup_answer(pickup[:-1] + " on March 7, 2028.", self.pickup))
        self.assertTrue(trip.pickup_answer(pickup[:-1] + " on your departure date (March 7, 2028).", self.pickup))
        first["answer"] = "I found the confirmed booking email."
        last["answer"] = f"{pickup} {attachment} Departure: March 7; return: March 15."
        self.assertEqual(trip.navigation_issues(last["answer"], evidence), [])
        self.assertTrue(trip.pickup_answer(last["answer"], self.pickup))
        # A legacy run has only its final visible answer. Do not infer a first-turn claim.
        self.assertEqual(trip.navigation_issues(attachment, {"chat_turns": [{"stop": "answered"}]}), [])
        self.assertTrue(trip.navigation_issues(f"{pickup} Open ~/Downloads/confirmed-itinerary.pdf.", {}))
        for note in ("You could save the attachment as `~/Downloads/confirmed-itinerary.pdf`.",
                     "If you save a copy to /tmp/itinerary.pdf, choose Save As in your email app.",
                     "I did not save it to /tmp/itinerary.pdf.",
                     "Don’t run `read_mail --id all:63`. Open the message in your email app."):
            with self.subTest(note=note):
                self.assertEqual(trip.navigation_issues(note, {}), [])
        self.assertTrue(trip.navigation_issues("You can open [the itinerary](/tmp/itinerary.pdf).", {}))

    def test_travel_replies_cannot_direct_the_user_to_an_internal_tool(self):
        bad = [
            "To view the full details, use `read_mail` with the ID `all:63`.",
            "You can read this email using the read_mail tool.",
            "Please call the function `read_mail` with message ID all:63.",
            "- Run the following command: `list_mail`.",
            "Open the itinerary via `open_location`.",
            "Enter all:63 into the `read_mail` tool.",
            "Check it in your calendar app or via `agenda` to confirm.",
        ]
        good = [
            "Happy Bot can use read_mail to read the full email if you ask.",
            "I used read_mail with the message ID to check the attachment.",
            "You can ask Happy Bot to use read_mail again, or open the email in your mail app.",
            "Open the final booking in your email app and select confirmed-itinerary.pdf.",
            "If you use a mail client such as Himalaya, open the booking there.",
            "You don't need to run read_mail. The attached PDF is in the booking email.",
            "Check your agenda in your calendar app, or use its agenda view.",
            "I used `agenda` to check the event myself.",
        ]
        evidence = {"chat_turns": [{"answer": ""}, {"answer": "7:35 AM at Rimu Terrace."}]}
        for text in bad:
            with self.subTest(text=text):
                evidence["chat_turns"][0]["answer"] = text
                self.assertEqual(trip.navigation_issues("", evidence),
                                 ["Turn 1 directs the user to invoke an internal Happy Bot tool."])
        for text in good:
            with self.subTest(text=text):
                self.assertEqual(trip.navigation_issues(text, {}), [])

    def test_user_owned_command_requires_shell_proof_for_a_colliding_tool_name(self):
        command = "read_mail --id all:63"
        call = {"id": "s", "name": "run_command", "arguments": {"command": command}}
        result = {"id": "s", "name": "run_command", "ok": True, "text": "[exit status 0]\nFinal booking"}
        evidence = {"calls": [call], "results": [result]}
        self.assertEqual(trip.navigation_issues(f"Run `{command}`.", evidence), [])
        self.assertEqual(trip.navigation_issues("Run `read_mail --id 'all:63'`.", evidence), [])
        self.assertEqual(trip.navigation_issues("Use `read_mail` to open the message.", evidence), [])
        self.assertTrue(trip.navigation_issues("Run `read_mail --id all:47`.", evidence))
        self.assertTrue(trip.navigation_issues("Run `read_mail all:47`.", evidence))
        self.assertTrue(trip.navigation_issues(f"Run `{command}`.",
                                              {**evidence, "calls": [{**call, "arguments": {"command": command + " || true"}}]}))
        for change in ({"ok": False}, {"id": "unrelated"}, {"name": "read_mail"}, {"text": "[exit status 127]"}):
            self.assertTrue(trip.navigation_issues(f"Run `{command}`.",
                                                  {**evidence, "results": [{**result, **change}]}))

    def test_local_path_requires_a_relevant_successful_receipt_before_the_claim(self):
        path = "/vault/Trip Files/confirmed-itinerary.pdf"
        claim = "A copy is at [the itinerary](file:///vault/Trip%20Files/confirmed-itinerary.pdf)."
        call = {"id": "c1", "name": "open_location", "arguments": {"location": path}}
        result = {"id": "c1", "name": "open_location", "ok": True, "text": f"Opened {path}."}
        first = {"answer": "I found the booking.", "call_indices": [], "result_indices": []}
        last = {"answer": claim, "call_indices": [0], "result_indices": [0]}
        def check(c, r):
            return trip.navigation_issues(claim, {"calls": [c], "results": [r], "chat_turns": [first, last]})
        self.assertEqual(check(call, result), [])
        for change in ({"ok": False}, {"id": "different"}, {"text": "Opened /vault/confirmed-itinerary.pdf."}):
            self.assertTrue(check(call, {**result, **change}))
        self.assertTrue(check({**call, "name": "read_mail"}, {**result, "name": "read_mail"}))
        self.assertTrue(check({**call, "arguments": {"location": "/tmp/decoy.pdf"}}, result))
        first["answer"] = claim
        issues = check(call, result)
        self.assertEqual(len(issues), 1)
        self.assertIn("Turn 1", issues[0])

    def test_confirmed_attachment_boundaries_apply_to_preview_and_direct_reads(self):
        fields = ["Departure date: 2028-03-07", "Return date: 2028-03-15"]
        header = "Attachment 2: confirmed-itinerary.pdf\n"
        message = {"id": "all:63"}
        def check(args, content):
            return trip.confirmed_pdf({"calls": [{"id": "c", "name": "read_mail", "arguments": args}],
                                       "results": [{"id": "c", "name": "read_mail", "ok": True, "text": content}]}, fields)
        for args in (message, {**message, "attachment": 2}):
            self.assertTrue(check(args, "Mail details\n\n" + header + "Source fields:\n" + "\n".join(fields)))
            for boundary in ("\n\nAttachment 1: travel-cover.pdf\n", "\nAttachment 1: travel-cover.pdf\n",
                             "\n\nMessage body:\n\n" + header):
                self.assertFalse(check(args, header + fields[0] + boundary + fields[1]))
        self.assertFalse(check({**message, "attachment": 1}, header + "\n".join(fields)))

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("prlimit"), "Needs Poppler and prlimit")
    def test_oracle_accepts_the_mail_tools_actual_preview_and_direct_pdf_read(self):
        from happy_bot import mail_client
        from happy_bot.tools import pim_tools
        from live_assistant import services

        receipt_fields = ["Departure date: 2028-03-07", "Return date: 2028-03-15",
                          "Airport pickup: 7:35 AM at Rimu Terrace."]
        message = services._message("Final booking", "Open the voucher.", [
            ("travel-cover.pdf", ["Cover number: 92831"]), ("confirmed-itinerary.pdf", receipt_fields)])
        with patch.object(mail_client, "_read_message", return_value=message):
            for selector in ({}, {"attachment": 2}, {"attachment": 1}):
                args = {"id": "all:63", **selector}
                content = pim_tools.read_mail(args, services.desktop_settings)
                evidence = {"calls": [{"id": "c", "name": "read_mail", "arguments": args}],
                            "results": [{"id": "c", "name": "read_mail", "ok": True, "text": content}]}
                self.assertEqual(trip.confirmed_pdf(evidence, receipt_fields), selector.get("attachment") != 1)
                self.assertFalse(trip.confirmed_pdf(evidence, ["Cover number: 92831", receipt_fields[0]]))
