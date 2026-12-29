"""Run with: python3 -m unittest discover -s tests"""

import json
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1] / "shutline"))
import automation
import charts
import directory
import mail
import pages
import server
import store
import triage

CASES = json.loads(Path(__file__).with_name("triage_cases.json").read_text(encoding="utf-8"))
COMPLETED = {"deleted", "suppressed", "no_data"}
HEADERS = "Message-ID: <reply-{n}@broker.example>\r\nIn-Reply-To: <{ref}>\r\nSubject: Re: Personal data removal request\r\n\r\n"
PLAIN = '("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "{encoding}" {size} 3 NIL NIL NIL)'


class FakeMailbox:
    """Answers like imaplib and records every command."""

    messages = {}
    commands = []
    uid_last = False
    break_on_text = False
    validity = b"1"
    no_subject_search = False

    def __init__(self, *_args, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def login(self, *_args):
        pass

    def select(self, _folder, readonly=False):
        assert readonly
        return "OK", [b"1"]

    def response(self, code):
        return code, [self.validity]

    def uid(self, command, *args):
        self.commands.append((command, *args))
        if command == "search" and args[1] == "SUBJECT" and self.no_subject_search:
            return "OK", [b""]
        if command == "search":
            return "OK", [" ".join(self.messages).encode()]
        uids, what = args
        rows = []
        for uid in uids.split(","):
            message = self.messages[uid]
            if "HEADER" in what:
                name, body = "BODY[HEADER.FIELDS (SUBJECT)]", message["headers"].encode()
            elif "BODYSTRUCTURE" in what:
                return "OK", [f"1 (UID {uid} BODYSTRUCTURE {message['structure']})".encode()]
            else:
                if self.break_on_text:
                    raise mail.imaplib.IMAP4.abort("connection lost")
                name = what.strip("()").replace(".PEEK", "")
                body = message["parts"][name[5:-1]]
            if self.uid_last:
                rows += [(f"1 ({name} {{{len(body)}}}".encode(), body), f" UID {uid})".encode()]
            else:
                rows += [(f"1 (UID {uid} {name} {{{len(body)}}}".encode(), body), b")"]
        return "OK", rows


def message(n, body, ref="case-1@example.org"):
    raw = body.encode()
    return {
        "headers": HEADERS.format(n=n, ref=ref), "parts": {"1": raw},
        "structure": PLAIN.format(encoding="8BIT", size=len(raw)),
    }


class TriageRules(unittest.TestCase):
    def test_synthetic_replies(self):
        """Abstaining is allowed. A wrong outcome is not."""
        correct = 0
        for case in CASES:
            with self.subTest(case["id"]):
                answer = triage.suggest(case["body"], "Acme")
                outcome = answer["outcome"] if answer else "none"
                if case["expected"] == "not_completed":
                    self.assertNotIn(outcome, COMPLETED)
                    correct += 1
                else:
                    self.assertIn(outcome, (case["expected"], "none"))
                    correct += outcome == case["expected"]
        self.assertGreaterEqual(correct, 342)

    def test_quotes_come_from_the_reply(self):
        for case in CASES:
            answer = triage.suggest(case["body"])
            if answer:
                self.assertIn(answer["quote"], " ".join(case["body"].replace("’", "'").split()))

    def test_boilerplate_request_for_details_is_flagged(self):
        case = next(case for case in CASES if case["id"] == "ack-six-days-boilerplate")
        self.assertEqual(triage.suggest(case["body"])["asks_details"], True)

    def test_a_promise_to_delete_is_not_the_quote(self):
        answer = triage.suggest("Thanks for contacting us. We’ve received your email.\n\n- Submit the Removal form. We’ll delete your profile and keep your details on a suppression list.")
        self.assertEqual((answer["outcome"], answer["quote"]), ("acknowledged", "We've received your email."))

    FOOTER = ("\n\nBest regards,\nThe Team\n\nNeed help? We’re here if you need it. Just contact us now.\n\n"
              "To make sure you receive our emails, please add removals@broker.example to your contacts.\nTerms of use | Privacy Policy")

    def test_common_ways_to_give_a_final_answer(self):
        for outcome, body in (
            ('no_data', 'Based on the specific identifiers provided, we do not process or hold any matching personal data or profiles in our systems.'),
            ('no_data', 'Based on the information you provided, we do not hold any personal data about you.'),
            ('no_data', "We don't have any matching records in our database."),
            ('no_data', 'After searching our systems, we could not find any data associated with your email address.'),
            ('no_data', 'We have no records matching the details you provided.'),
            ('no_data', 'We have checked our database and found no profile associated with this email address.'),
            ('no_data', 'Your email address is not in our database.'),
            ('no_data', 'We were unable to locate any personal data relating to you in our systems.'),
            ('no_data', 'There is no data associated with your email address in our systems.'),
            ('no_data', 'We can confirm that we do not hold or process any personal data relating to you.'),
            ('deleted', 'Your profile has been removed from our database.'),
            ('deleted', 'We have removed your profile from our database and it will no longer appear in search results.'),
            ('deleted', "We've processed your request and deleted your personal data."),
            ('deleted', 'Your data has been permanently deleted from our systems.'),
            ('deleted', 'We have completed your deletion request.'),
            ('deleted', 'Your request has been completed and your data has been removed.'),
            ('deleted', 'We have now removed all information associated with your email address from our database.'),
        ):
            with self.subTest(body):
                answer = triage.suggest("Hi,\n\n" + body + self.FOOTER)
                self.assertEqual((answer or {}).get("outcome"), outcome)

    FIFTY = ("Hello,\n\nThis is a confirmation that we have received your request.\n\n"
             "Under the GDPR, you have the right to have your data erased by the controller. That information is described in our privacy policy.\n\n"
             "We have now processed your request and if any data was found associated to the personal information you provided, it has been removed. "
             "Your email address(es) provided have also been added to our opt-out list.\n\n"
             "If you would like to learn more, please visit our opt out page.")
    ERASURE = ("We are writing to confirm that your request to exercise your Right to Erasure has been completed in accordance with our legal "
               "requirements and the practices outlined in our Privacy Policy: (https://broker.example/privacy).")
    RESTRICTION = "We are writing to confirm that your request to exercise your Right to Restriction of Processing has been completed."
    NO_PROFILES = "We did not find any profiles in our system that match the data points provided."
    PRIVACY_CENTER = ("Thank you for contacting the Privacy team. We have received your message.\n\n"
                      "To ensure a timely response, please submit your individual rights request through our Privacy Center.\n\n"
                      "If your request cannot be completed through the Privacy Center, a member of our Privacy team will review it and respond as appropriate.\n\n"
                      "Please do not send identity documents by email unless we specifically ask you to.")

    def test_wording_from_real_replies(self):
        for outcome, body in (
            ("deleted", self.FIFTY), ("acknowledged", self.RESTRICTION), ("no_data", self.NO_PROFILES), ("action_needed", self.PRIVACY_CENTER),
            ("deleted", self.ERASURE + "\n\nAdditionally, we have also taken steps within our system to ensure that your personal data will not be "
                        "collected, stored, shared, or processed in the future by Broker."),
        ):
            with self.subTest(body):
                self.assertEqual((triage.suggest("Hi Alex,\n\n" + body + self.FOOTER) or {}).get("outcome"), outcome)

    def test_wording_that_only_looks_like_those(self):
        for body in (
            "Under the GDPR, you have the right to have your data erased by the controller.",
            "If any data was found associated to the personal information you provided, it will be removed.",
            "We have now processed your request and if any data was found associated to the personal information you provided, it has been removed from one system.",
            "Your request to exercise your Right to Erasure has not been completed.",
            "Your request to exercise your Right to Access has been completed.",
            "Your request to exercise your Right to Erasure has been completed in accordance with our legal requirements, except for your invoices.",
            self.ERASURE + " However, we still hold your profile.",
            "We did not find any profiles in our marketing system that match the data points provided, but we hold others.",
        ):
            with self.subTest(body):
                self.assertNotIn((triage.suggest("Hi,\n\n" + body + self.FOOTER) or {}).get("outcome"), COMPLETED)

    def test_answers_that_are_not_final(self):
        for body in (
            'We do not hold any matching records under that address, but we hold other data about you.',
            'Based on the information provided, we could not verify your identity.',
            'We do not hold any matching data in our marketing systems only.',
            'We do not process any data in our systems without consent.',
            'If we do not hold any matching personal data in our systems, we will let you know.',
            'Based on the identifiers provided, we do not hold any matching personal data in our systems. However, we still hold your invoice.',
            'We do not hold personal data in our systems for longer than two years.',
            'Your profile will be removed from our database.',
            'We have not deleted your personal data.',
            'We do not process or hold any payment data in our systems.',
            'We do not hold any personal data in our systems for marketing.',
            'We do not have any records in our database older than 2020.',
            'Has your data been deleted?',
            'Your email address is not in our marketing database.',
        ):
            with self.subTest(body):
                self.assertNotIn((triage.suggest("Hi,\n\n" + body + self.FOOTER) or {}).get("outcome"), COMPLETED)

    def test_no_data_with_an_offer_to_search_again(self):
        found = "We've conducted an investigation to the best of our ability and found no data linked to the following: alex@example.test."
        rest = (" Regardless, we have added this information to our suppression list to prevent it from being added to our database in the future.\n\n"
                "If you have an alternative business email address or LinkedIn URL for the profile you'd like removed, "
                "please submit a new ticket with that information so we can continue the search.")
        self.assertEqual(triage.suggest("Hello,\n\nThank you for reaching out to us regarding your deletion request.\n\n" + found + rest),
                         {"outcome": "no_data", "quote": found, "asks_details": True})
        # The offer alone is not an answer, and a real exception still stops the suggestion.
        self.assertIsNone(triage.suggest(rest.split("\n\n")[1]))
        self.assertIsNone(triage.suggest(found + " However, we still hold your profile."))
        self.assertIsNone(triage.suggest(found[:-1] + " but we are still checking."))

    NOT_FOUND = "We were unable to locate a profile matching the provided information."
    LOOK_AGAIN = ("Please respond with additional information such as your profile URL (recommended), LinkedIn URL, "
                  "or alternate information so we may locate your profile.")

    def test_nothing_found_with_a_request_for_other_details(self):
        self.assertEqual(triage.suggest(f"Hello,\n\nThank you for your request. {self.NOT_FOUND}\n\n{self.LOOK_AGAIN}\n\nThanks,\nThe Team"),
                         {"outcome": "no_data", "quote": self.NOT_FOUND, "asks_details": True})
        self.assertEqual(triage.suggest(self.LOOK_AGAIN)["outcome"], "action_needed")
        for more in ("Please send a copy of your passport and other details so we can locate your profile.",
                     "Please provide your date of birth so we can verify your identity.", "We are still checking other systems."):
            with self.subTest(more):
                self.assertNotIn((triage.suggest(f"{self.NOT_FOUND} {more}") or {}).get("outcome"), COMPLETED)

    ADDRESS_CHECKED = (
        "Finder is a B2B email finder service: we do not collect, store or index personal email addresses from consumer email providers "
        "such as Gmail, and we have checked that alex@example.org is not stored in our database.")

    def test_the_address_was_checked_and_is_not_stored(self):
        rest = ("We have nevertheless added it to our suppression list, so it will not be collected or shown in future. "
                "As Finder does not store this address, it has never been sold or shared.")
        self.assertEqual(triage.suggest(f"Dear Alex,\nThank you for your request.\n\n{self.ADDRESS_CHECKED} {rest}\n\nKind regards,\nThe Privacy Team"),
                         {"outcome": "no_data", "quote": self.ADDRESS_CHECKED, "asks_details": False})
        for text in ("We have checked that your email address is not in our database.",
                     "We have checked that alex@example.org <mailto:alex@example.org> is not stored in our database."):
            with self.subTest(text):
                self.assertEqual(triage.suggest(text)["outcome"], "no_data")
        for text in (
            "We do not collect, store or index personal email addresses from consumer email providers such as Gmail.",  # Only a policy.
            self.ADDRESS_CHECKED.replace("we have checked", "we will check"),
            self.ADDRESS_CHECKED[:-1] + ", but your name is.",
            self.ADDRESS_CHECKED + " However, we hold a profile under your name.",
            self.ADDRESS_CHECKED + " We also hold your work email address.",
        ):
            with self.subTest(text):
                self.assertNotIn((triage.suggest(text) or {}).get("outcome"), COMPLETED)

    def test_automatic_reply_that_points_to_a_form(self):
        redirect = ("If your query relates to the services we perform for our clients as set out in our Services Privacy Policy: "
                    "please exercise your rights under GDPR, including your right to access your personal information or opt-out of marketing, "
                    "via our Your Rights page accessible via our Privacy Policy https://broker.example/privacy")
        rest = ("\n\nIf your query relates to something else including our website we will respond directly via this email address. "
                "Please ignore this auto-response in future. Apologies for any inconvenience caused.")
        answer = triage.suggest(redirect + rest)
        self.assertEqual((answer["outcome"], answer["asks_details"]), ("action_needed", True))
        other = "If you want to exercise other rights, please submit your request through our portal."
        self.assertEqual(triage.suggest("We have received your request. " + other)["outcome"], "acknowledged")
        self.assertEqual(triage.suggest("We have deleted your data. " + other)["outcome"], "deleted")

    def test_original_request_is_ignored(self):
        self.assertIsNone(triage.suggest("Noted.\n\nOn Tue, 23 Dec 2026 at 10:02, A <a@example.org>\nwrote:\n\n> We have deleted your data."))
        self.assertIsNone(triage.suggest("Noted.\n\n-----Original Message-----\nWe have deleted your data."))

    def test_reply_below_the_quote_is_read(self):
        answer = triage.suggest("On Tue, 23 Dec 2026, A <a@example.org> wrote:\n> Please delete my data.\n\nWe have deleted your data.")
        self.assertEqual(answer["outcome"], "deleted")

    def test_html_skips_hidden_and_quoted_text(self):
        text = triage.html_to_text(
            "<style>x{}</style><p>Thank you.<br>See attached.</p><div style='display: none'>We have deleted <b>your</b> data.</div>"
            "<blockquote>We have deleted your data.</blockquote><img src=x><p>Bye &amp; thanks</p>"
        )
        self.assertNotIn("deleted", text)
        self.assertIn("Bye & thanks", text)

    def test_hostile_input_is_bounded(self):
        for body in ("your " * 2400, "we have " * 1500, "\n" * 12000, "On " * 4000, "- " * 6000, "a" * 12000, "cannot " * 1700):
            start = time.perf_counter()
            triage.suggest(body)
            self.assertLess(time.perf_counter() - start, 2)
        self.assertIsNone(triage.suggest("We have deleted your data. " * 1000))

    def test_structure_selects_inline_text_only(self):
        plain = PLAIN.format(encoding="BASE64", size=40)
        page = plain.replace("PLAIN", "HTML")
        attached = '("TEXT" "PLAIN" ("NAME" "a \\"b\\".txt") NIL NIL "7BIT" 9 1 NIL ("ATTACHMENT" ("FILENAME" "a.txt")) NIL NIL)'
        pdf = '("APPLICATION" "PDF" NIL NIL NIL "BASE64" 9999 NIL ("ATTACHMENT" NIL) NIL NIL)'
        raw = f'((({plain}{page} "ALTERNATIVE" NIL NIL NIL){pdf} "RELATED" NIL NIL NIL){attached} "MIXED" NIL NIL NIL)'
        parts = list(triage.text_parts(triage.parse_structure(raw.encode())))
        self.assertEqual([part[:2] for part in parts], [("1.1.1", "plain"), ("1.1.2", "html")])
        with self.assertRaises(ValueError):
            triage.parse_structure(b"(" * 5000)


class AppTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (
            mock.patch.object(store, "DATA", Path(folder.name)),
            mock.patch.object(server, "INGRESS_PROXY", "127.0.0.1"),
            mock.patch.object(mail.imaplib, "IMAP4_SSL", FakeMailbox),
            mock.patch.object(mail, "send_email", side_effect=AssertionError("Tests must not send mail.")),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        FakeMailbox.messages, FakeMailbox.commands = {}, []
        FakeMailbox.uid_last = FakeMailbox.break_on_text = False
        # The v0.7.0 schema with a sent case, so every test also covers the upgrade.
        self.sql("""CREATE TABLE cases (id INTEGER PRIMARY KEY, company TEXT NOT NULL, email TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Draft', request_url TEXT, is_test INTEGER NOT NULL DEFAULT 0, broker_id TEXT)""")
        self.sql("CREATE TABLE send_queue (case_id INTEGER PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL, body TEXT NOT NULL)")
        self.sql("CREATE TABLE deliveries (case_id INTEGER PRIMARY KEY, state TEXT NOT NULL, message_id TEXT)")
        self.sql("CREATE TABLE mailbox (id INTEGER PRIMARY KEY CHECK (id = 1), settings TEXT NOT NULL)")
        self.sql("CREATE TABLE replies (case_id INTEGER NOT NULL, message_key TEXT NOT NULL, subject TEXT NOT NULL, PRIMARY KEY (case_id, message_key))")
        self.sql("CREATE TABLE mail_settings (id INTEGER PRIMARY KEY CHECK (id = 1), settings TEXT NOT NULL)")
        self.sql("CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), details TEXT NOT NULL)")
        self.sql("INSERT INTO cases VALUES (1, 'Cognism', 'privacy@cognism.com', 'Sent', NULL, 0, 'cognism-uk')")
        self.sql("INSERT INTO cases VALUES (2, 'Databroker', 'compliance@data-broker.co.uk', 'Queued', NULL, 0, 'databroker-uk')")
        self.sql("INSERT INTO send_queue VALUES (2, 'alex@example.org', 'compliance@data-broker.co.uk', 'Approved text')")
        self.sql("INSERT INTO deliveries VALUES (1, 'accepted', '<case-1@example.org>')")
        self.sql("INSERT INTO mailbox VALUES (1, ?)", json.dumps(
            {"host": "imap.example.org", "port": 993, "username": "alex", "password": "secret", "folder": "INBOX"}))
        self.sql("INSERT INTO profile VALUES (1, ?)", json.dumps(
            {"first_name": "Alex", "last_name": "Example", "email": "alex@example.org", "region": "GB"}))
        self.sql("INSERT INTO mail_settings VALUES (1, ?)", json.dumps({
            "smtp_enabled": True, "smtp_host": "smtp.example.org", "smtp_port": 465, "smtp_security": "tls",
            "smtp_sender": "alex@example.org", "smtp_username": "", "smtp_password": ""}))
        self.before = {table: self.sql(f"SELECT * FROM {table}") for table in ("cases", "send_queue", "deliveries", "mailbox", "mail_settings", "profile")}
        store.initialise()

    def sql(self, query, *values):
        with closing(sqlite3.connect(store.DATA / "cases.sqlite3")) as db, db:
            return db.execute(query, values).fetchall()

    def status(self):
        return self.sql("SELECT status FROM cases WHERE id = 1")[0][0]

    def request(self, path="", **fields):
        web = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=web.serve_forever, args=(0.01,), daemon=True).start()
        try:
            data = urllib.parse.urlencode({"token": automation.TOKEN, **fields}, doseq=True).encode() if fields else None
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{web.server_port}/{path}", data, timeout=10) as response:
                return response.read().decode()
        finally:
            web.shutdown()
            web.server_close()

    def receive(self, *bodies):
        mail.set_triage(True)
        for body in bodies:
            uid = str(10 + len(FakeMailbox.messages))
            FakeMailbox.messages[uid] = message(uid, body)
        return mail.sync_replies()

    def test_upgrade_preserves_data_and_is_repeatable(self):
        store.initialise()
        for table, rows in self.before.items():
            added = 1 if table == "cases" else 0  # New columns start empty.
            self.assertEqual(self.sql(f"SELECT * FROM {table}"), [(*row, *[None] * added) for row in rows])

    def test_bodies_are_not_read_until_enabled(self):
        FakeMailbox.messages["10"] = message("10", "We have deleted your data.")
        self.assertEqual(mail.sync_replies(), 1)
        self.assertFalse([c for c in FakeMailbox.commands if "STRUCTURE" in c[-1] or "BODY.PEEK[1" in c[-1]])
        self.assertIn("Read it in your inbox", self.request())
        # Replies matched before the feature was turned on are picked up afterwards.
        mail.set_triage(True)
        self.assertEqual(mail.sync_replies(), 0)
        self.assertEqual(self.sql("SELECT triage_state FROM replies"), [("pending",)])

    def test_only_matched_text_is_fetched_and_never_stored(self):
        FakeMailbox.messages["9"] = message("9", "Private and unrelated", ref="someone-else@example.org")
        self.receive("We have deleted your data. My direct line is 555-0100.")
        self.assertEqual([c for c in FakeMailbox.commands if c[0] == "fetch"][1:], [
            ("fetch", "11", "(BODYSTRUCTURE)"),
            ("fetch", "11", "(BODY.PEEK[1])"),
        ])
        stored = (store.DATA / "cases.sqlite3").read_bytes()
        self.assertNotIn(b"555-0100", stored)
        self.assertNotIn(b"unrelated", stored)
        count = len(FakeMailbox.commands)
        mail.sync_replies()
        self.assertEqual(len(FakeMailbox.commands), count + 3)  # Two searches and headers only.

    def test_uid_after_the_literal(self):
        FakeMailbox.uid_last = True
        self.receive("We have deleted your data.")
        self.assertEqual(self.sql("SELECT triage_state FROM replies"), [("pending",)])

    def test_review_is_required(self):
        self.receive("We have deleted your data.")
        self.assertEqual(self.status(), "Sent")
        self.assertIn("Check the reply", self.request())
        self.assertIn("Yes, mark as deleted", self.request("broker?id=cognism-uk"))
        reply = self.sql("SELECT rowid FROM replies")[0][0]
        self.request(triage_accept=reply)
        self.assertEqual(self.status(), "Deleted")
        self.assertEqual(self.sql("SELECT suggestion, triage_state FROM replies"), [(None, "reviewed")])
        self.request(status="Refused", id=1)
        self.request(triage_accept=reply)  # A repeated click does nothing.
        self.assertEqual(self.status(), "Refused")

    def test_acknowledgement_keeps_waiting(self):
        self.receive(next(case["body"] for case in CASES if case["id"] == "ack-six-days-boilerplate"))
        page = self.request("broker?id=cognism-uk")
        self.assertIn("Yes, keep waiting", page)
        self.assertIn("Shutline hasn’t sent any", page)
        self.request(triage_accept=self.sql("SELECT rowid FROM replies")[0][0])
        self.assertEqual(self.status(), "Sent")
        self.assertIn("Next: their reply", self.request("broker?id=cognism-uk"))

    def test_action_needed_links_to_the_official_route(self):
        self.receive('Before we can proceed, please confirm at <a href="https://evil.example">this link</a>.')
        page = self.request("broker?id=cognism-uk")
        self.assertNotIn('href="https://evil.example', page)
        self.request(triage_accept=self.sql("SELECT rowid FROM replies")[0][0])
        self.assertEqual(self.status(), "Action needed")
        self.assertIn(directory.BROKERS["cognism-uk"]["route"], self.request("broker?id=cognism-uk").split("They need something from you</h2>")[1].split("</section>")[0])

    def test_dismiss_and_manual_status_clear_the_quote(self):
        self.receive("We have received your request.", "We have deleted your data.")
        first, second = (row[0] for row in self.sql("SELECT rowid FROM replies ORDER BY rowid"))
        self.request(triage_dismiss=second)
        self.assertEqual(self.status(), "Sent")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM replies WHERE suggestion IS NOT NULL"), [(1,)])
        self.request(id=1, status="Refused")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM replies WHERE suggestion IS NOT NULL"), [(0,)])
        self.assertNotEqual(first, second)

    def test_turning_off_forgets_pending_quotes(self):
        self.receive("We have deleted your data.")
        self.request("settings", do="suggestions", suggest="no")
        self.assertEqual(self.sql("SELECT suggestion, triage_state FROM replies"), [(None, None)])
        self.assertNotIn("Suggested outcome", self.request("broker?id=cognism-uk"))

    def test_lost_connection_keeps_the_match_and_retries(self):
        FakeMailbox.break_on_text = True
        self.assertEqual(self.receive("We have deleted your data."), 1)
        self.assertEqual(self.sql("SELECT triage_state FROM replies"), [(None,)])
        FakeMailbox.break_on_text = False
        mail.sync_replies()
        self.assertEqual(self.sql("SELECT triage_state FROM replies"), [("pending",)])

    def test_unreadable_reply_is_unclear(self):
        self.receive("We have deleted your data.")
        FakeMailbox.messages = {"20": {**message("20", "x"), "structure": "((("}}
        mail.sync_replies()
        self.assertEqual(self.sql("SELECT triage_state FROM replies ORDER BY rowid DESC LIMIT 1"), [("unclear",)])
        self.assertIn("What did they say?", self.request("broker?id=cognism-uk"))

    def test_token_is_required(self):
        self.receive("We have deleted your data.")
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.request(token="wrong", triage_accept=1)
        self.assertEqual(error.exception.code, 403)
        self.assertEqual(self.status(), "Sent")

    def test_queue_sends_the_approved_text_once(self):
        with mock.patch.object(mail, "send_email") as send:
            automation.drain_one()
            automation.drain_one()
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[1:4], ("compliance@data-broker.co.uk", directory.SUBJECT, "Approved text"))
        self.assertEqual(self.sql("SELECT status FROM cases WHERE id = 2"), [("Sent",)])

    def test_uncertain_delivery_is_not_resent(self):
        with mock.patch.object(mail, "send_email", side_effect=OSError) as send:
            automation.drain_one()
            automation.drain_one()
        self.assertEqual(send.call_count, 1)
        self.assertEqual(self.sql("SELECT status FROM cases WHERE id = 2"), [("Delivery needs review",)])

    def test_queued_email_can_be_cancelled(self):
        self.request(cancel_queued=2)
        self.assertEqual(self.sql("SELECT status FROM cases WHERE id = 2"), [("Draft",)])
        self.assertEqual(self.sql("SELECT * FROM send_queue"), [])


class V080(unittest.TestCase):
    """Starts from a database that v0.8.0 itself created."""

    SQL = Path(__file__).with_name("v0.8.0.sql").read_text(encoding="utf-8")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.send = mock.Mock()
        for patch in (
            mock.patch.object(store, "DATA", Path(folder.name)), mock.patch.object(server, "INGRESS_PROXY", "127.0.0.1"),
            mock.patch.object(mail, "send_email", self.send), mock.patch.object(mail.imaplib, "IMAP4_SSL", FakeMailbox),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        FakeMailbox.messages, FakeMailbox.commands = {}, []
        FakeMailbox.uid_last = FakeMailbox.break_on_text = False
        # A fixed directory, so that adding a real broker does not change these tests.
        listed = {key: {**directory.BROKERS[key], "regions": ["GB"]} for key in ("192-uk", "experian-marketing-uk", "cognism-uk", "databroker-uk")}
        patch = mock.patch.dict(directory.BROKERS, listed, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        server.RETRY.clear()
        self.prepare()

    def prepare(self):
        with closing(sqlite3.connect(store.DATA / "cases.sqlite3")) as db:
            db.executescript(self.SQL)
        self.before = {table: self.sql(f"SELECT * FROM {table}") for (table,) in self.sql("SELECT name FROM sqlite_master WHERE type = 'table'")}
        store.initialise()

    sql, request = AppTest.sql, AppTest.request

    def state(self, key):
        with store.connect() as db:
            return store.get_state(db, key)

    def status(self, broker_id):
        rows = self.sql("SELECT status FROM cases WHERE broker_id = ? ORDER BY id DESC", broker_id)
        return rows[0][0] if rows else None

    def signatures(self, page=None):
        return dict(re.findall(r'name="approve" value="([^":]+):([0-9a-f]{64})"', page or self.request("approve")))

    def approve(self, *broker_ids, path="approve", **extra):
        page = self.request(path)
        signed = self.signatures(page)
        return self.request(path, do="approve", approve=[f"{b}:{signed[b]}" for b in broker_ids],
                            shown=re.findall(r'name="shown" value="([^"]+)"', page), **extra)


class Upgrade(V080):
    def test_nothing_is_changed_or_lost(self):
        store.initialise()
        self.assertGreater(len(self.before), 7)
        for table, rows in self.before.items():
            after = self.sql(f"SELECT * FROM {table}")
            self.assertEqual([new[:len(old)] for new, old in zip(after, rows, strict=True)], rows, table)
            for new, old in zip(after, rows):  # Columns added later start empty.
                self.assertEqual(set(new[len(old):]) - {None}, set(), table)

    def test_history_has_no_invented_dates(self):
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE at IS NOT NULL"), [(0,)])
        self.assertIn("Date not recorded", self.request("broker?id=cognism-uk"))
        home = self.request()
        self.assertIn("dates weren’t recorded", home)
        self.assertNotIn("<svg class=\"chart", home)
        count = self.sql("SELECT COUNT(*) FROM events")
        store.initialise()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events"), count)

    def test_goes_straight_to_home_with_real_numbers(self):
        self.assertEqual(self.state("setup"), "done")
        with store.connect() as db:
            view = automation.overview(db)
        # Cognism replied, Experian is waiting, Databroker is uncertain, 192.com needs a click, one is done. The draft and test do not count.
        self.assertEqual((view["total"], view["sent"], view["completed"], view["progress"], len(view["needs"])), (5, 1, 1, 1, 4))
        self.assertEqual(view["needs"][0]["kind"], "automatic")
        self.assertIn("4 things need you", self.request())

    def test_old_form_case_is_recognised_and_not_offered_again(self):
        self.assertIn("I’ve clicked the link", self.request("broker?id=192-uk"))
        with store.connect() as db:
            self.assertEqual(automation.to_approve(db), [])

    def test_request_to_a_broker_no_longer_listed(self):
        case_id = self.sql("INSERT INTO cases (company, email, status, request_url) VALUES ('Gone', '', 'Action needed', 'https://gone.example') RETURNING id")[0][0]
        for status in ("Action needed", "Awaiting email confirmation", "Confirmation link failed", "Sent", "Refused", "Suppressed"):
            self.sql("UPDATE cases SET status = ? WHERE id = ?", status, case_id)
            self.assertIn("Gone", self.request(f"broker?case={case_id}"), status)
            self.assertIn("Gone", self.request("brokers"))
            self.request()

    def test_pending_suggestion_still_works(self):
        reply = self.sql("SELECT rowid FROM replies")[0][0]
        self.assertIn("We have deleted your data.", self.request("broker?id=cognism-uk"))
        self.request(triage_accept=reply)
        self.assertEqual(self.status("cognism-uk"), "Deleted")

    def test_queued_email_is_sent_as_approved(self):
        case_id, sender, recipient, body = self.sql("SELECT * FROM send_queue")[0]
        automation.drain_one()
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.send.call_args.args[1:4], (recipient, directory.SUBJECT, body))
        self.assertEqual(self.sql("SELECT status FROM cases WHERE id = ?", case_id), [("Sent",)])

    def test_every_page_opens(self):
        for path in ("", "brokers", "brokers?q=cog", "approve", "settings", "email", "email?provider=gmail", "email?provider=custom", "advanced"):
            self.assertIn("</html>", self.request(path), path)
        for broker in directory.BROKERS:
            self.assertIn("</html>", self.request(f"broker?id={broker}"))
        for (case_id,) in self.sql("SELECT id FROM cases WHERE is_test = 0"):
            self.assertIn("</html>", self.request(f"broker?case={case_id}"))


class FirstRun(V080):
    DETAILS = {"first_name": "Sam", "last_name": "Test", "email": "sam@example.org", "region": "GB"}

    def prepare(self):
        store.initialise()

    def finish_setup(self, *broker_ids, forms=()):
        self.request("setup", do="save_details", **self.DETAILS)
        self.request("setup", do="connect", provider="gmail", provider_email="sam@example.org", provider_password="abcd efgh ijkl mnop")
        self.request("setup", do="suggestions", suggest="yes")
        page = self.approve(*broker_ids, path="setup", form=list(forms))
        self.send.reset_mock()
        return page

    def test_setup_survives_a_refresh_at_every_step(self):
        for path in ("", "brokers", "settings", "setup"):
            self.assertIn("Let’s start with you", self.request(path))
        self.request("setup", do="save_details", **self.DETAILS)
        self.assertIn("Connect your email", self.request())
        self.assertIn('value="Sam"', self.request("setup?step=details"))
        page = self.request("setup", do="connect", provider="gmail", provider_email="sam@example.org", provider_password="abcd efgh ijkl mnop")
        self.assertIn("Your email is connected", page)
        self.assertEqual(self.send.call_args.args[1], "sam@example.org")  # The only email is a test to the user.
        self.assertEqual(self.send.call_args.args[0]["smtp_password"], "abcdefghijklmnop")
        self.assertIn("Start removing my data", self.request())
        self.assertEqual(self.sql("SELECT * FROM cases"), [])
        self.assertEqual(self.send.call_count, 1)

    def test_steps_cannot_be_skipped(self):
        self.request("setup", do="approve", form="192-uk")
        self.assertIsNone(self.state("setup"))
        self.assertIn("Let’s start with you", self.request("setup?step=review"))

    def test_failed_connection_explains_the_fix_and_saves_nothing(self):
        self.request("setup", do="save_details", **self.DETAILS)
        account = {"provider": "gmail", "provider_email": "sam@example.org"}
        self.send.side_effect = mail.NotSent("auth")
        page = self.request("setup", do="connect", provider_password="wrong", **account)
        self.assertIn("That password didn’t work", page)
        self.assertIn("16-letter app password", page)
        self.assertNotRegex(page, "SMTP|IMAP")
        self.assertNotIn("wrong", page)
        self.assertEqual(self.sql("SELECT * FROM mail_settings"), [])
        self.assertNotIn(b"wrong", (store.DATA / "cases.sqlite3").read_bytes())
        self.assertIn("That password didn’t work", self.request())  # Still there after a refresh.
        self.send.side_effect = None
        with mock.patch.object(mail, "open_mailbox", side_effect=mail.imaplib.IMAP4.error("no")):
            self.assertIn("Reply checking didn’t work", self.request("setup", do="connect", **account))
        self.assertEqual(self.sql("SELECT * FROM mailbox"), [])
        self.assertIn("Your email is connected", self.request("setup", do="connect", **account))

    def test_no_mail_jargon_outside_advanced(self):
        self.request("setup", do="save_details", **self.DETAILS)
        for provider in ("", *mail.MAIL_PROVIDERS):
            self.assertNotRegex(self.request(f"setup?provider={provider}"), "SMTP|IMAP")
        self.finish_setup("cognism-uk")
        for path in ("", "settings", "email", "brokers", "broker?id=cognism-uk"):
            self.assertNotRegex(self.request(path), "SMTP|IMAP")

    def test_approval_queues_only_ticked_brokers_and_saves_the_exact_text(self):
        page = self.finish_setup("cognism-uk", forms=["192-uk"])
        self.assertIn("Your requests are being sent", page)
        sender, recipient, subject, body = self.sql("SELECT sender, recipient, subject, body FROM approvals")[0]
        self.assertEqual((sender, recipient), ("sam@example.org", "privacy@cognism.com"))
        self.assertIn("Name: Sam Test\nEmail: sam@example.org", body)
        self.assertEqual(self.sql("SELECT broker_id FROM skipped_brokers ORDER BY 1"), [("databroker-uk",), ("experian-marketing-uk",)])
        self.assertEqual(self.status("192-uk"), "Action needed")
        automation.drain_one()
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.send.call_args.args[1:4], (recipient, subject, body))
        self.assertEqual([row[0] for row in self.sql(
            "SELECT kind FROM events WHERE case_id = (SELECT case_id FROM approvals) AND at IS NOT NULL ORDER BY id")], ["approved", "sent"])
        self.assertNotIn("./approve", self.request())  # The brokers left out do not nag.

    def test_nothing_ticked(self):
        self.request("setup", do="save_details", **self.DETAILS)
        self.request("setup", do="connect", provider="gmail", provider_email="sam@example.org", provider_password="x")
        self.request("setup", do="suggestions", suggest="no")
        self.assertIn("Tick at least one", self.request("setup", do="approve", shown=["cognism-uk"]))

    def test_country_without_brokers_can_finish(self):
        with mock.patch.dict(directory.BROKERS, {key: {**b, "regions": ["GB"]} for key, b in directory.BROKERS.items()}, clear=True):
            self.DETAILS = {**self.DETAILS, "region": "NZ"}
            self.request("setup", do="save_details", **self.DETAILS)
            self.request("setup", do="connect", provider="gmail", provider_email="sam@example.org", provider_password="x")
            self.assertIn("any checked brokers yet for New Zealand", self.request("setup", do="suggestions", suggest="no"))
            self.assertIn("Nothing to send yet", self.request("setup", do="approve"))

    def test_changed_message_cannot_be_approved_from_an_old_page(self):
        self.finish_setup("cognism-uk")
        self.request(restore="databroker-uk")
        signature = self.signatures()["databroker-uk"]
        self.request("settings", do="save_details", **{**self.DETAILS, "last_name": "Changed"})
        self.assertIn("The messages changed", self.request("approve", do="approve", approve=f"databroker-uk:{signature}"))
        self.assertIsNone(self.status("databroker-uk"))

    def test_changed_details_need_a_new_approval(self):
        self.finish_setup("cognism-uk", "databroker-uk")
        automation.drain_one()
        self.assertEqual(self.status("cognism-uk"), "Sent")
        self.request("settings", do="save_details", **{**self.DETAILS, "last_name": "Changed"})
        self.assertEqual(self.sql("SELECT * FROM send_queue"), [])
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        home = self.request()
        self.assertEqual(home.count("Approve 1 message"), 1)
        self.assertIn("Something changed", home)
        self.approve("databroker-uk")
        automation.drain_one()
        self.assertIn("Name: Sam Changed", self.send.call_args.args[3])
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.status("cognism-uk"), "Sent")  # A sent request is never sent again.

    def test_saving_the_same_details_changes_nothing(self):
        self.finish_setup("cognism-uk")
        self.request("settings", do="save_details", **self.DETAILS)
        self.assertEqual(self.status("cognism-uk"), "Queued")

    def test_changed_wording_recipient_or_sender_stops_the_email(self):
        broker = directory.BROKERS["cognism-uk"]
        for change in ({"email_template": broker["email_template"] + " More."}, {"email": "new@cognism.example"}, None):
            with self.subTest(change):
                self.finish_setup("cognism-uk") if self.state("setup") != "done" else self.approve("cognism-uk")
                self.send.reset_mock()
                if change:
                    with mock.patch.dict(directory.BROKERS, {"cognism-uk": {**broker, **change}}):
                        automation.drain_one()
                else:
                    options = json.loads(self.sql("SELECT settings FROM mail_settings")[0][0])
                    self.sql("UPDATE mail_settings SET settings = ?", json.dumps({**options, "smtp_sender": "other@example.org"}))
                    automation.drain_one()
                self.send.assert_not_called()
                self.assertEqual(self.status("cognism-uk"), "Draft")
                self.assertIn("Approve 1 message", self.request())

    def test_new_broker_asks_once_and_sends_nothing(self):
        self.finish_setup("cognism-uk")
        automation.drain_one()
        self.send.reset_mock()
        new = {**directory.BROKERS["cognism-uk"], "id": "new-example", "name": "New Example", "email": "privacy@new.example"}
        with mock.patch.dict(directory.BROKERS, {"new-example": new}):
            automation.drain_one()
            self.send.assert_not_called()
            self.assertIn("Approve 1 message", self.request())
            self.assertEqual(set(self.signatures()), {"new-example"})
            self.approve()  # Unticked, so it is left out.
            self.assertNotIn("Approve 1 message", self.request())
            self.assertIn("You left this broker out", self.request("broker?id=new-example"))

    def test_pause_stops_unsent_requests(self):
        self.finish_setup("cognism-uk", "databroker-uk")
        self.assertIn("Sending is paused", self.request(do="pause"))
        automation.drain_one()
        self.send.assert_not_called()
        self.assertEqual(self.status("cognism-uk"), "Queued")
        store.initialise()  # A restart does not resume sending.
        automation.drain_one()
        self.send.assert_not_called()
        self.request(do="resume")
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)

    def test_double_approval_sends_once(self):
        self.finish_setup("cognism-uk")
        self.request("approve", do="approve", approve="cognism-uk:" + "0" * 64)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM send_queue"), [(1,)])

    def test_rejected_password_keeps_the_queue_and_asks_to_reconnect(self):
        self.finish_setup("cognism-uk", "databroker-uk")
        self.send.side_effect = mail.NotSent("auth")
        automation.drain_one()
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual((self.status("cognism-uk"), self.status("databroker-uk")), ("Queued", "Queued"))
        self.assertIn("Reconnect your email", self.request())
        self.send.side_effect = None
        self.request("email", do="connect", provider="gmail", provider_email="sam@example.org", provider_password="new")
        automation.drain_one()
        self.assertEqual(self.status("cognism-uk"), "Sent")

    def test_no_connection_is_retried_later(self):
        self.finish_setup("cognism-uk")
        self.send.side_effect = mail.NotSent("later")
        automation.drain_one()
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.status("cognism-uk"), "Queued")
        with store.connect(write=True) as db:
            store.set_state(db, "mail_problem", {"kind": "later", "retry_at": "2000-01-01T00:00:00+00:00"})
        self.send.side_effect = None
        automation.drain_one()
        self.assertEqual(self.status("cognism-uk"), "Sent")

    def test_uncertain_delivery_is_never_sent_again(self):
        self.finish_setup("cognism-uk")
        self.send.side_effect = TimeoutError
        automation.drain_one()
        self.assertEqual(self.status("cognism-uk"), "Delivery needs review")
        self.assertIn("Did this email go?", self.request("broker?id=cognism-uk"))
        case_id = self.sql("SELECT id FROM cases WHERE broker_id = 'cognism-uk'")[0][0]
        self.request(case=case_id, step="not_sent")
        self.request("settings", do="save_details", **{**self.DETAILS, "last_name": "Changed"})
        self.assertNotIn("cognism-uk", self.signatures())
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        self.assertIn("Open the official page", self.request("broker?id=cognism-uk"))

    def test_crash_while_sending_is_treated_as_uncertain(self):
        self.finish_setup("cognism-uk")
        self.send.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            automation.drain_one()
        store.initialise()
        self.send.side_effect = None
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.status("cognism-uk"), "Delivery needs review")

    def test_form_task(self):
        self.finish_setup("cognism-uk", forms=["192-uk"])
        case_id = self.sql("SELECT id FROM cases WHERE broker_id = '192-uk'")[0][0]
        self.assertIn(directory.BROKERS["192-uk"]["route"], self.request("broker?id=192-uk"))
        self.assertIn("I’ve clicked the link", self.request(case=case_id, step="form_sent"))
        self.request(case=case_id, step="link_failed")
        self.assertEqual(self.status("192-uk"), "Confirmation link failed")
        self.request(case=case_id, step="confirmed")
        self.assertIn("Have they answered?", self.request("broker?id=192-uk"))
        self.request(case=case_id, outcome="deleted")
        self.assertEqual(self.status("192-uk"), "Deleted")

    def test_reply_without_suggestions_asks_what_it_said(self):
        self.finish_setup("cognism-uk")
        mail.set_triage(False)
        automation.drain_one()
        message_id = self.sql("SELECT message_id FROM deliveries")[0][0].strip("<>")
        FakeMailbox.messages["5"] = message(5, "We have deleted your data.", ref=message_id)
        self.assertIn("1 new reply found", self.request(do="check_replies"))
        self.assertIn("What did they say?", self.request("broker?id=cognism-uk"))
        case_id = self.sql("SELECT id FROM cases")[0][0]
        self.request(case=case_id, outcome="acknowledged")
        self.assertEqual(self.status("cognism-uk"), "Sent")
        self.assertIn("Nothing needed from you", self.request())

    def test_names_are_escaped(self):
        self.DETAILS = {**self.DETAILS, "first_name": "<img src=x>"}
        self.finish_setup("cognism-uk")
        for path in ("settings", "broker?id=cognism-uk", "setup"):
            self.assertNotIn("<img src=x>", self.request(path))

    def test_responses_block_outside_requests(self):
        web = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=web.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = f"http://127.0.0.1:{web.server_port}/api/hassio_ingress/abc/"
        styles = (Path(server.__file__).with_name("app.css")).read_text(encoding="utf-8")
        copied = (Path(server.__file__).with_name("Dockerfile")).read_text(encoding="utf-8")
        for font in re.findall(r"url\(\./([^)]+)\)", styles):
            self.assertIn(font, copied)
            with opener.open(base + font) as response:
                self.assertEqual(response.headers["Content-Type"], "font/woff2")
        with opener.open(base + "app.css") as response:
            self.assertNotIn(b"http", response.read())
        with opener.open(base) as response:  # Redirects stay inside the Ingress path.
            self.assertTrue(response.url.startswith(base + "setup"))
            self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
            self.assertNotRegex(response.read().decode(), r'(?:href|src|action)="/')
        with mock.patch.object(server, "INGRESS_PROXY", "172.30.32.2"), self.assertRaises(urllib.error.HTTPError) as error:
            opener.open(base)
        self.assertEqual(error.exception.code, 403)


    def test_several_forms_become_one_task(self):
        form = directory.BROKERS["192-uk"]
        extra = {f"form-{n}": {**form, "id": f"form-{n}", "name": f"Form {n}", "route": f"https://example.org/{n}"} for n in range(3)}
        with mock.patch.dict(directory.BROKERS, extra):
            self.finish_setup("cognism-uk", forms=["192-uk", *extra])
            page = self.request()
            self.assertIn("1 thing needs you", page)
            self.assertIn("4 forms to fill in", page)


class LateReplies(FirstRun):
    """Inherits the first-run setup, with requests that were sent some time ago."""

    def start(self, days, *broker_ids, forms=()):
        self.finish_setup(*broker_ids, forms=forms)
        for _ in broker_ids:
            automation.drain_one()
        self.age(days)
        self.looked()
        self.send.reset_mock()
        return {broker: case for broker, case in self.sql("SELECT broker_id, id FROM cases")}

    def looked(self, ago=0):
        with store.connect(write=True) as db:
            store.set_state(db, "reply_checked", self.past(ago))

    @staticmethod
    def past(days):
        return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")

    def age(self, days):
        """Pretend that everything so far happened earlier."""
        for table, column, key in (("events", "at", "id"), ("reminders", "approved_at", "case_id")):
            for row_id, at in self.sql(f"SELECT {key}, {column} FROM {table}"):
                moved = (datetime.fromisoformat(at) - timedelta(days=days)).isoformat(timespec="seconds")
                self.sql(f"UPDATE {table} SET {column} = ? WHERE {key} = ?", moved, row_id)

    def late(self):
        with store.connect() as db:
            return {case["broker"]["id"]: case["late"] for case in automation.load_cases(db) if case["late"]}

    def approve_reminders(self, *case_ids):
        page = self.request("reminders")
        keys = dict(re.findall(r'name="remind" value="((\d+):[0-9a-f]{64})"', page))
        chosen = [key for key, case_id in keys.items() if int(case_id) in case_ids]
        return self.request("reminders", do="remind", remind=chosen, shown=re.findall(r'name="shown" value="(\d+)"', page))

    def test_nothing_is_late_before_30_days(self):
        self.start(29, "cognism-uk")
        self.assertEqual(self.late(), {})
        self.assertIn("Nothing needed from you", self.request())

    def test_reminder_needs_approval_and_stays_in_the_thread(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.assertIn("No answer from Cognism yet", self.request())
        automation.drain_one()
        self.send.assert_not_called()
        page = self.request("reminders")
        self.assertIn("have not seen a final answer", page)
        self.assertIn("reminders will be sent", self.approve_reminders(case_id))
        original = self.sql("SELECT sender, recipient, subject, body FROM approvals")[0]
        automation.drain_one()
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        _, recipient, subject, body, _ = self.send.call_args.args
        self.assertEqual((recipient, subject), (original[1], "Re: " + original[2]))
        self.assertTrue(body.endswith(original[3]))
        self.assertEqual(self.send.call_args.kwargs["reply_to"], self.sql("SELECT message_id FROM deliveries")[0][0])
        self.assertEqual(self.status("cognism-uk"), "Sent")
        self.assertEqual(self.late(), {})
        self.assertIn("Reminder sent", self.request("broker?id=cognism-uk"))

    def test_only_one_reminder_then_the_user_decides(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.approve_reminders(case_id)
        automation.drain_one()
        self.age(13)
        self.looked()
        self.assertEqual(self.late(), {})
        self.age(1)
        self.looked()
        self.assertEqual(self.late(), {"cognism-uk": "check"})
        page = self.request("broker?id=cognism-uk")
        self.assertNotIn("Send this reminder", page)
        self.assertIn("Stop waiting", page)
        self.request(case=case_id, step="wait")
        self.assertEqual(self.late(), {})
        self.age(14)
        self.looked()
        self.assertEqual(self.late(), {"cognism-uk": "check"})
        self.request(case=case_id, step="stop_waiting")
        self.assertEqual((self.status("cognism-uk"), self.late()), ("No reply", {}))
        self.assertIn("Stopped waiting", self.request())
        # An answer that arrives after that is still shown.
        FakeMailbox.messages["5"] = message(5, "We have deleted your data.", ref=self.sql("SELECT message_id FROM reminders")[0][0].strip("<>"))
        self.request(do="check_replies")
        self.assertIn("Yes, mark as deleted", self.request("broker?id=cognism-uk"))
        self.request(triage_accept=self.sql("SELECT rowid FROM replies")[0][0])
        self.assertEqual(self.status("cognism-uk"), "Deleted")

    def test_unticked_brokers_get_two_more_weeks(self):
        cases = self.start(31, "cognism-uk", "databroker-uk")
        self.assertIn("No answer from 2 brokers yet", self.request())
        self.approve_reminders(cases["cognism-uk"])
        self.assertEqual(self.sql("SELECT case_id FROM reminders"), [(cases["cognism-uk"],)])
        self.assertEqual(self.late(), {})

    def test_pause_reply_and_changed_details_stop_a_reminder(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.approve_reminders(case_id)
        self.request(do="pause")
        automation.drain_one()
        self.send.assert_not_called()
        self.request("settings", do="save_details", **{**self.DETAILS, "last_name": "Changed"})
        self.request(do="resume")
        automation.drain_one()
        self.send.assert_not_called()
        self.assertEqual(self.late(), {"cognism-uk": "remind"})
        self.approve_reminders(case_id)
        self.sql("INSERT INTO replies (case_id, message_key, subject) VALUES (?, 'x', 'Re')", case_id)
        automation.drain_one()
        self.send.assert_not_called()
        self.assertEqual(self.sql("SELECT * FROM reminders"), [])

    def test_cancelled_and_changed_reminders_ask_again(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.approve_reminders(case_id)
        self.request(case=case_id, step="cancel_reminder")
        automation.drain_one()
        self.send.assert_not_called()
        self.assertIn("The messages changed", self.request("reminders", do="remind", remind=f"{case_id}:{'0' * 64}"))
        self.approve_reminders(case_id)
        with mock.patch.dict(directory.BROKERS, {"cognism-uk": {**directory.BROKERS["cognism-uk"], "email": "new@cognism.example"}}):
            automation.drain_one()
        self.send.assert_not_called()

    def test_uncertain_reminder_is_never_sent_again(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.approve_reminders(case_id)
        self.send.side_effect = TimeoutError
        automation.drain_one()
        self.send.side_effect = None
        automation.drain_one()
        self.age(40)
        self.looked()
        self.assertEqual(self.late(), {"cognism-uk": "check"})
        self.approve_reminders(case_id)
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)

    def test_rejected_password_keeps_the_reminder(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.approve_reminders(case_id)
        self.send.side_effect = mail.NotSent("auth")
        automation.drain_one()
        self.assertEqual(self.sql("SELECT state FROM reminders"), [("queued",)])
        self.assertIn("Reconnect your email", self.request())

    def test_late_form_offers_no_email(self):
        case_id = self.start(0, "cognism-uk", forms=["192-uk"])["192-uk"]
        self.request(case=case_id, step="form_sent")
        self.request(case=case_id, step="confirmed")
        self.age(30)
        self.assertEqual(self.late()["192-uk"], "check")
        self.assertIn("can’t see replies to a form", self.request("broker?id=192-uk"))
        self.assertIn("No answer from 192.com yet", self.request())

    def test_not_called_late_without_a_recent_check_or_a_date(self):
        self.start(30, "cognism-uk")
        self.looked(3)
        self.assertEqual(self.late(), {})
        self.looked()
        self.sql("UPDATE events SET at = NULL")
        self.assertEqual(self.late(), {})
        self.assertIn("doesn’t know when this was sent", self.request("broker?id=cognism-uk"))

    def test_upgrade_from_0_9_keeps_requests_and_finds_late_ones(self):
        self.start(30, "cognism-uk")
        before = self.sql("SELECT * FROM cases")
        self.sql("DROP TABLE reminders")
        store.initialise()
        self.assertEqual(self.sql("SELECT * FROM cases"), before)
        self.assertEqual(self.late(), {"cognism-uk": "remind"})

    def test_own_words_in_a_reply_are_ignored(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.approve_reminders(case_id)
        automation.drain_one()
        ref = self.sql("SELECT message_id FROM reminders")[0][0].strip("<>")
        copied = self.sql("SELECT body FROM reminders")[0][0]
        FakeMailbox.messages["5"] = message(5, "Hi there.\n\n" + copied, ref=ref)
        FakeMailbox.messages["6"] = message(6, "We have deleted your data.\n\n" + copied.replace(" the ", "\n the "), ref=ref)
        self.request(do="check_replies")
        found = [json.loads(row[0])["outcome"] if row[0] else None for row in self.sql("SELECT suggestion FROM replies ORDER BY rowid")]
        self.assertEqual(found, [None, "deleted"])

    EXTRA = {"other_emails": "old@example.test\n\n OLD@example.test \nwork@example.test", "phones": "+44 20 7946 0000"}

    def add_extra(self, **extra):
        return self.request("settings", do="save_details", **{**self.DETAILS, **(extra or self.EXTRA)})

    def approve_more(self, *case_ids):
        page = self.request("more")
        keys = dict((case_id, key) for key, case_id in re.findall(r'name="more" value="((\d+):[0-9a-f]{64})"', page))
        return self.request("more", do="more", more=[keys[str(case_id)] for case_id in case_ids], shown=re.findall(r'name="shown" value="(\d+)"', page))

    def test_new_details_go_out_once_after_approval(self):
        case_id = self.start(5, "cognism-uk")["cognism-uk"]
        self.add_extra()
        with store.connect() as db:
            self.assertEqual(store.read_profile(db)["other_emails"], ["old@example.test", "work@example.test"])
        automation.drain_one()
        self.send.assert_not_called()
        self.assertIn("about your new details?", self.request())
        self.assertIn("2 other email addresses and 1 phone number", self.request("more"))
        self.approve_more(case_id)
        automation.drain_one()
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        body = self.send.call_args.args[3]
        for line in ("Other email: old@example.test", "Other email: work@example.test", "Phone: +44 20 7946 0000"):
            self.assertIn(line, body)
        self.assertEqual(self.send.call_args.kwargs["reply_to"], self.sql("SELECT message_id FROM deliveries")[0][0])
        self.assertIn("Nothing new to share", self.request("more"))
        # Only the detail they have not had is offered next.
        self.add_extra(**{**self.EXTRA, "other_names": "Former Name"})
        with store.connect() as db:
            body = automation.load_cases(db)[0]["addition"][3]
        self.assertIn("Other name: Former Name", body)
        self.assertNotIn("old@example.test", body)

    def test_unticked_or_uncertain_details_are_not_offered_again(self):
        cases = self.start(5, "cognism-uk", "databroker-uk")
        self.add_extra()
        self.approve_more(cases["cognism-uk"])
        self.send.side_effect = TimeoutError
        automation.drain_one()
        self.send.side_effect = None
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        self.assertIn("Nothing new to share", self.request("more"))

    def test_pause_changes_and_stale_pages_stop_new_details(self):
        case_id = self.start(5, "cognism-uk")["cognism-uk"]
        self.add_extra()
        self.assertIn("The messages changed", self.request("more", do="more", more=f"{case_id}:{'0' * 64}"))
        self.approve_more(case_id)
        self.request(do="pause")
        automation.drain_one()
        self.add_extra(phones="+44 20 7946 0001")
        self.request(do="resume")
        automation.drain_one()
        self.send.assert_not_called()
        self.assertEqual(self.sql("SELECT * FROM additions"), [])

    def test_new_details_restart_the_wait_and_reopen_a_finished_request(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.request(case=case_id, outcome="deleted")
        self.add_extra()
        page = self.request("more")
        self.assertIn("open it again", page)
        self.assertNotRegex(page, r'name="more"[^>]* checked')
        self.approve_more(case_id)
        automation.drain_one()
        self.assertEqual((self.status("cognism-uk"), self.late()), ("Sent", {}))
        ref = self.sql("SELECT message_id FROM additions")[0][0].strip("<>")
        FakeMailbox.messages["5"] = message(5, "We have deleted your data.", ref=ref)
        self.request(do="check_replies")
        self.assertIn("Yes, mark as deleted", self.request("broker?id=cognism-uk"))

    def test_extra_details_are_in_first_messages_and_checked(self):
        self.request("setup", do="save_details", **{**self.DETAILS, **self.EXTRA})
        with store.connect() as db:
            profile = store.read_profile(db)
        body = directory.message(directory.BROKERS["cognism-uk"], profile)[2]
        self.assertIn("\nOther email: old@example.test\nOther email: work@example.test\nPhone: +44 20 7946 0000\n", body)
        self.start(0, "cognism-uk")
        self.add_extra()
        for bad in ({"other_emails": "not an email"}, {"phones": "call me"}, {"other_names": "\n".join(map(str, range(11)))}):
            self.assertIn("Check your details", self.add_extra(**bad))
            with store.connect() as db:
                self.assertEqual(store.read_profile(db), profile)

    def reply_from(self, sender, n="5"):
        ref = self.sql("SELECT message_id FROM deliveries")[0][0].strip("<>")
        FakeMailbox.messages[n] = message(int(n), "Noted.", ref=ref)
        kept = [line for line in FakeMailbox.messages[n]["headers"].splitlines() if line and not line.startswith(("From:", "Date:"))]
        FakeMailbox.messages[n]["headers"] = "\r\n".join([*kept, *sender]) + "\r\n\r\n"
        self.request(do="check_replies")
        return self.request("broker?id=cognism-uk")

    def test_the_matched_email_is_described(self):
        self.start(3, "cognism-uk")
        page = self.reply_from(['From: "Privacy <b>Desk</b>" <help@tickets.example>', "Date: Thu, 24 Dec 2026 10:00:00 +0000"])
        self.assertIn("help@tickets.example", page)
        self.assertNotIn("<b>Desk</b>", page)
        self.assertNotIn("delivery failure", page)
        self.assertEqual(self.sql("SELECT received FROM replies"), [("2026-12-24T10:00:00+00:00",)])
        # A reply found by an older version gets its sender at the next check, without a second event.
        self.sql("UPDATE replies SET sender = NULL, received = NULL")
        self.assertIn("hasn’t recorded who sent this", self.request("broker?id=cognism-uk"))
        self.request(do="check_replies")
        self.assertIn("help@tickets.example", self.request("broker?id=cognism-uk"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind = 'reply'"), [(1,)])

    def test_a_broker_that_now_needs_a_form_gets_no_more_email(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.approve_reminders(case_id)
        form = {key: value for key, value in directory.BROKERS["cognism-uk"].items() if key not in ("email", "email_template")}
        with mock.patch.dict(directory.BROKERS, {"cognism-uk": {**form, "guidance": "Pick the objection form.", "form_fields": "Your name."}}):
            automation.drain_one()
            self.assertEqual(self.late(), {"cognism-uk": "check"})
            self.request(case=case_id, outcome="action_needed")
            self.assertIn("Pick the objection form.", self.request("broker?id=cognism-uk"))
            self.request(case=case_id, step="replied")
            self.assertEqual((self.status("cognism-uk"), self.late()), ("Sent", {}))
            self.add_extra()
            self.assertIn("Nothing new to share", self.request("more"))
        self.send.assert_not_called()

    def test_delivery_failures_and_broken_headers(self):
        self.start(3, "cognism-uk")
        self.assertIn("This may be a delivery failure", self.reply_from(["From: Mail Delivery Subsystem <mailer-daemon@mail.example>", "Date: nonsense"]))
        self.assertIn("Record", self.request())
        self.reply_from(["From: \"<@[", "Date: Mon, 99 Foo 0000 99:99:99 +9999"], "6")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM replies"), [(2,)])

    def test_an_acknowledgement_does_not_restart_the_wait(self):
        case_id = self.start(30, "cognism-uk")["cognism-uk"]
        self.request(case=case_id, outcome="acknowledged")
        self.assertEqual(self.late(), {"cognism-uk": "remind"})


class Automatic(LateReplies):
    """After setup, Shutline does everything it can without another click."""

    def begin(self, days=0, *broker_ids, forms=()):
        self.request("setup", do="save_details", **self.DETAILS)
        self.request("setup", do="connect", provider="gmail", provider_email="sam@example.org", provider_password="abcd efgh ijkl mnop")
        self.assertIn('name="automatic" value="yes" checked', self.request("setup"))
        self.approve(*(broker_ids or ["cognism-uk"]), path="setup", form=list(forms), automatic="yes")
        self.send.reset_mock()
        automation.drain_one()
        self.age(days)
        self.looked()
        return self.sql("SELECT id FROM cases WHERE broker_id = 'cognism-uk'")[0][0]

    def reply(self, n, text, sender="help@cognism.example", subject="Re: request"):
        ref = self.sql("SELECT message_id FROM deliveries")[0][0].strip("<>")
        FakeMailbox.messages[str(n)] = {**message(n, text, ref=ref), "headers":
            f"Message-ID: <m{n}@x>\r\nIn-Reply-To: <{ref}>\r\nSubject: {subject}\r\nFrom: {sender}\r\n\r\n"}

    def check(self):
        mail.check_replies()
        automation.drain_one()

    def fill_inbox(self, first, last):
        for n in range(first, last + 1):
            FakeMailbox.messages[str(n)] = {**message(n, "News"), "headers": f"Message-ID: <n{n}@x>\r\nSubject: News\r\nFrom: news@shop.example\r\n\r\n"}

    def test_a_reply_is_found_however_much_mail_arrived_since_the_last_check(self):
        self.begin()
        self.fill_inbox(1, 5)
        with mock.patch.object(FakeMailbox, "no_subject_search", True):  # The broker changed the subject.
            self.check()
            self.reply(6, "We have deleted your data.")
            self.fill_inbox(7, 500)
            with mock.patch.object(mail, "_find_replies", side_effect=OSError):
                self.check()  # A failed check must not count as having looked.
            self.check()
            self.assertEqual(self.status("cognism-uk"), "Deleted")
            fetched = [len(c[1].split(",")) for c in FakeMailbox.commands if c[0] == "fetch" and "HEADER" in c[2]]
            self.assertEqual(fetched[-3:], [200, 200, 95])
            FakeMailbox.commands.clear()
            self.check()  # Nothing new, so only the latest 100 again.
            self.assertEqual([len(c[1].split(",")) for c in FakeMailbox.commands if c[0] == "fetch"], [100])

    def test_message_numbers_from_another_folder_are_not_compared(self):
        self.begin()
        self.fill_inbox(1, 300)
        self.check()
        with mock.patch.object(FakeMailbox, "validity", b"2"):  # The server renumbered the folder.
            FakeMailbox.messages = {}
            self.reply(5, "We have deleted your data.")
            self.check()
            self.assertEqual(self.status("cognism-uk"), "Deleted")
            self.assertEqual(self.state("reply_seen")["uid"], 5)
        with mock.patch.object(FakeMailbox, "validity", None):  # A server that doesn't say still works.
            self.assertEqual(mail.check_replies()[1], None)

    def test_from_setup_to_outcome_without_a_click(self):
        self.begin()
        self.assertEqual(self.send.call_count, 1)
        self.assertIn("Nothing needed from you", self.request())
        self.reply(5, "We have received your request.")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Sent")
        self.assertIn("Nothing needed from you", self.request())
        self.reply(6, "We have deleted your data.")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Deleted")
        page = self.request("broker?id=cognism-uk")
        self.assertIn("What Shutline understood", page)
        self.assertIn("We have deleted your data.", page)
        self.assertEqual(self.send.call_count, 1)

    def test_undo_restores_the_request_and_asks(self):
        self.begin()
        self.reply(5, "We have deleted your data.")
        self.check()
        reply_id = self.sql("SELECT rowid FROM replies")[0][0]
        self.assertIn("Tell us what they said", self.request(undo=reply_id))
        self.check()  # It is not applied again.
        self.assertEqual(self.status("cognism-uk"), "Sent")
        self.assertIn("Record the reply", self.request())
        self.request(undo=reply_id)
        self.assertEqual(self.status("cognism-uk"), "Sent")

    def test_a_polite_opening_and_a_footer_do_not_hide_the_answer(self):
        self.begin()
        body = ("Hi,\n\nThank you for contacting us.\n\nPer my check, we do not have any data associated with this email in our database.\n\n"
                "Please, let me know if you have any other questions or concerns.\n\nBest regards,\nSam\n\n"
                "If you have received this message in error, please delete it.")
        with mock.patch.object(triage, "suggest", return_value=None), mock.patch.object(triage, "RULES", 5):  # As 0.16.0 read it.
            mail.read_unclear_again()
            self.reply(5, body)
            self.check()
        self.assertEqual(self.status("cognism-uk"), "Sent")
        mail.read_unclear_again()  # Runs when the app starts.
        self.check()
        self.assertEqual(self.status("cognism-uk"), "No data held")

    def test_a_broker_may_use_its_own_name(self):
        self.begin()
        self.reply(5, "Cognism does not hold any personal data about you.")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "No data held")

    def test_better_rules_read_unclear_replies_again(self):
        self.begin()
        self.reply(5, "Based on the specific identifiers provided, we do not process or hold any matching personal data or profiles in our systems.")
        with mock.patch.object(triage, "suggest", return_value=None):
            self.check()
        self.assertIn("Record the reply", self.request())
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Sent")
        mail.read_unclear_again()  # Runs when the app starts.
        self.check()
        self.assertEqual(self.status("cognism-uk"), "No data held")
        # An outcome the user undid is not applied again by the next rules.
        self.request(undo=self.sql("SELECT rowid FROM replies")[0][0])
        with mock.patch.object(triage, "RULES", triage.RULES + 1):
            mail.read_unclear_again()
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Sent")

    def test_an_offer_to_search_again_is_shown_with_the_outcome(self):
        self.begin()
        self.reply(5, f"{TriageRules.NOT_FOUND}\n\n{TriageRules.LOOK_AGAIN}")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "No data held")
        self.assertIn("They offered to search again", self.request("broker?id=cognism-uk"))
        self.assertIn("Nothing needed from you", self.request())

    def unthreaded(self, n, text, sender="removals@cognism.com", subject="Re: Personal data removal request", date=None, extra=""):
        date = date or format_datetime(datetime.now(timezone.utc) + timedelta(minutes=5))
        FakeMailbox.messages[str(n)] = {**message(n, text), "headers":
            f"Message-ID: <m{n}@x>\r\nSubject: {subject}\r\nFrom: Help <{sender}>\r\nDate: {date}\r\n{extra}\r\n"}

    def test_a_help_desk_reply_without_a_reference(self):
        self.begin()
        self.unthreaded(5, "Based on the specific identifiers provided, we do not process or hold any matching personal data or profiles in our systems.")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "No data held")
        self.assertIn(("search", None, "SUBJECT", '"Personal data removal request"'), FakeMailbox.commands)

    GENUINE = "Authentication-Results: mx.example; " + "x" * 300 + "; dmarc=pass header.from=haveibeenpwned.com\r\n"

    def alert(self, n, subject="You're one of 5,000 people pwned in the Example <b>Shop</b> data breach", extra=GENUINE, **options):
        self.unthreaded(n, "Secret text", options.pop("sender", "noreply@haveibeenpwned.com"), subject, extra=extra, **options)

    def test_breach_alerts_are_off_until_chosen(self):
        self.begin()
        self.alert(5)
        self.check()
        self.assertNotIn("Example", self.request())
        self.assertFalse(any("FROM" in command for command in FakeMailbox.commands))
        self.assertIn("https://haveibeenpwned.com/NotifyMe", self.request("settings"))

    def test_a_breach_alert_reaches_home_once(self):
        self.begin()
        self.assertIn("will look for breach alerts", self.request("settings", do="breach_alerts", alerts="yes"))
        self.alert(5)
        self.check()
        self.assertIn("Your details were in the Example &lt;b&gt;Shop&lt;/b&gt; breach", self.request())
        self.assertFalse(any("BODYSTRUCTURE" in command[2] or "BODY.PEEK[1" in command[2] for command in FakeMailbox.commands if command[0] == "fetch"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM replies"), [(0,)])
        self.assertNotIn("Example", self.request(do="breach_done", breach=self.state("breaches")[0]["key"]))
        self.check()
        self.assertNotIn("Example", self.request())
        self.alert(6, "Something new")  # Wording that we don't know is still an email from them.
        self.check()
        self.assertIn("Have I Been Pwned sent you an alert", self.request())
        self.assertIn("won’t look for breach alerts", self.request("settings", do="breach_alerts"))
        self.assertEqual((self.state("breaches"), self.state("breach_alerts")), (None, None))
        self.assertNotIn("Have I Been Pwned sent", self.request())

    def test_mail_that_is_not_a_genuine_new_alert(self):
        self.begin()
        self.request("settings", do="breach_alerts", alerts="yes")
        for n, options in enumerate((
            {"extra": ""}, {"extra": self.GENUINE.replace("pass", "fail")}, {"extra": self.GENUINE.replace("pass", "fail") + self.GENUINE},
            {"sender": "noreply@haveibeenpwned.com.evil.example"}, {"sender": "noreply@have-i-been-pwned.com"},
            {"subject": "Verify your email address"}, {"date": "Thu, 01 Jan 2015 10:00:00 +0000"}, {"date": "unknown"},
        ), 5):
            with self.subTest(options):
                self.alert(n, **options)
                self.check()
                self.assertFalse(self.state("breaches"))

    def test_a_problem_with_alerts_does_not_stop_replies(self):
        self.begin()
        self.request("settings", do="breach_alerts", alerts="yes")
        self.reply(5, "We have deleted your data.")
        with mock.patch.object(mail, "_find_breaches", side_effect=mail.imaplib.IMAP4.error):
            self.check()
        self.assertEqual(self.status("cognism-uk"), "Deleted")

    def test_a_forged_reply_is_ignored_however_long_the_header_is(self):
        self.begin()
        self.unthreaded(5, "We have deleted your data.", extra="Authentication-Results: mx.example; " + "x" * 300 + "; dmarc=fail\r\n")
        self.check()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM replies"), [(0,)])

    def test_a_help_desk_reply_with_its_own_subject(self):
        for subject in ("Confirmation: Your request to exercise your Right to Erasure has been completed", "Data Subject Opt Out",
                        "Your request has been received", "Your privacy request"):
            with self.subTest(subject):
                self.assertTrue(mail.ABOUT_REQUEST.search(subject))
        for subject in ("Your weekly news", "We’ve updated our privacy policy", "Your quote request", "Data for your sales team"):
            with self.subTest(subject):
                self.assertFalse(mail.ABOUT_REQUEST.search(subject))
        self.begin()
        self.unthreaded(5, TriageRules.NO_PROFILES, subject="Data Subject Opt Out")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "No data held")

    def test_a_reply_from_an_address_listed_for_the_broker(self):
        self.begin()
        with mock.patch.dict(directory.BROKERS["cognism-uk"], {"reply_from": ["noreply@notices.example"]}):
            self.unthreaded(5, TriageRules.PRIVACY_CENTER, "other@notices.example", "Your request has been received")
            self.check()
            self.assertEqual(self.status("cognism-uk"), "Sent")
            self.unthreaded(6, TriageRules.PRIVACY_CENTER, "noreply@notices.example", "Your request has been received")
            self.check()
            self.assertEqual(self.status("cognism-uk"), "Action needed")

    def test_a_reply_through_a_service_that_other_companies_use(self):
        self.begin()
        subject = "Confirmation: Your request to exercise your Right to Erasure has been completed"
        with mock.patch.dict(directory.BROKERS["cognism-uk"], {"reply_via": ["noreply@service.example"]}):
            for n, extra in enumerate(("", "Reply-To: privacy@another.example\r\n", "Reply-To: privacy@notcognism.com\r\n"), 5):
                with self.subTest(extra):
                    self.unthreaded(n, TriageRules.ERASURE, "noreply@service.example", subject, extra=extra)
                    self.check()
                    self.assertEqual((self.status("cognism-uk"), self.sql("SELECT COUNT(*) FROM replies")), ("Sent", [(0,)]))
            self.unthreaded(9, TriageRules.ERASURE, "noreply@service.example", subject, extra="Reply-To: privacy@cognism.com\r\n")
            self.check()
            self.assertEqual(self.status("cognism-uk"), "Deleted")
        self.assertIn("REPLY-TO", mail.REPLY_HEADERS)

    def test_an_update_finds_replies_that_were_passed_over(self):
        self.begin()
        with mock.patch.object(mail, "ABOUT_REQUEST", re.compile("(?!)")), mock.patch.object(FakeMailbox, "no_subject_search", True):
            self.unthreaded(1, TriageRules.NO_PROFILES, subject="Data Subject Opt Out")
            self.fill_inbox(2, 300)
            self.check()
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Sent")
        with mock.patch.object(triage, "RULES", triage.RULES + 1):
            mail.read_unclear_again()
        self.check()
        self.assertEqual(self.status("cognism-uk"), "No data held")
        self.assertRegex(next(c[3] for c in FakeMailbox.commands if c[2] == "SINCE"), r"^\d{1,2}-[A-Z][a-z]{2}-\d{4}$")

    def test_an_update_reads_a_receipt_again(self):
        self.begin()
        self.unthreaded(5, TriageRules.FIFTY, date=format_datetime(datetime.now(timezone.utc)))
        receipt = {"outcome": "acknowledged", "quote": "We have received your request.", "asks_details": False}
        with mock.patch.object(triage, "suggest", return_value=receipt):
            self.check()
            for step in (1, 2):  # Reading it again without a better answer adds nothing to the history.
                with mock.patch.object(triage, "RULES", triage.RULES + step):
                    mail.read_unclear_again()
                self.check()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind = 'acknowledged'"), [(1,)])
        self.assertEqual(self.status("cognism-uk"), "Sent")
        mail.read_unclear_again()
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Deleted")

    def test_unthreaded_mail_that_does_not_clearly_match(self):
        self.begin()
        done = "We have deleted your data."
        for n, options in enumerate((
            {"sender": "help@cognism.com.evil.example"}, {"sender": "help@notcognism.com"}, {"subject": "Your weekly news"},
            {"date": "Thu, 01 Jan 2015 10:00:00 +0000"}, {"date": "unknown"},
            {"extra": "Authentication-Results: mx.example; dmarc=fail header.from=cognism.com\r\n"},
        ), 5):
            with self.subTest(options):
                self.unthreaded(n, done, **options)
                self.check()
                self.assertEqual((self.status("cognism-uk"), self.sql("SELECT COUNT(*) FROM replies")), ("Sent", [(0,)]))
        # Two open requests at the same domain: do not guess.
        self.sql("INSERT INTO cases (id, company, email, status, broker_id) VALUES (99, 'Twin', 'x@cognism.com', 'Sent', 'cognism-uk')")
        self.sql("INSERT INTO deliveries VALUES (99, 'accepted', '<twin@x>')")
        self.unthreaded(20, done)
        self.check()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM replies"), [(0,)])

    def test_replies_found_together_are_taken_in_order(self):
        self.begin()
        self.reply(5, "We have received your request.")
        self.reply(6, "We do not hold any data about you.")
        self.reply(7, "We have received your request.")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "No data held")
        self.assertIn("Nothing needed from you", self.request())

    def test_only_what_it_cannot_do_reaches_the_user(self):
        self.begin()
        self.reply(5, "Please complete our form so that we can process your request.")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Action needed")
        self.assertIn("Cognism needs something from you", self.request())
        case_id = self.sql("SELECT case_id FROM replies")[0][0]
        self.request(case=case_id, step="replied")
        self.reply(6, "Hello there.")
        self.check()
        self.assertIn("Record the reply", self.request())

    def test_delivery_failure_becomes_a_form_task_and_a_delay_does_not(self):
        self.begin()
        daemon = "Mail Delivery Subsystem <mailer-daemon@mail.example>"
        self.reply(5, "We will keep trying.", daemon, "Delivery Status Notification (Delay)")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Sent")
        self.reply(6, "Your request has been rejected.", daemon, "Undelivered Mail Returned to Sender")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Action needed")
        self.assertIn("didn’t reach Cognism", self.request())
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)

    def test_reminder_goes_out_once(self):
        case_id = self.begin(30)
        automation.drain_one()
        automation.drain_one()
        self.assertEqual(self.send.call_count, 2)
        self.assertTrue(self.send.call_args.args[2].startswith("Re: "))
        self.age(14)
        self.looked()
        automation.drain_one()
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.late(), {"cognism-uk": "check"})
        self.assertIn("No answer from Cognism yet", self.request())
        self.assertTrue(case_id)

    def test_pause_and_stopping_a_reminder(self):
        case_id = self.begin(30)
        self.request(do="pause")
        automation.drain_one()
        self.assertEqual(self.sql("SELECT state FROM reminders"), [("queued",)])
        self.request(case=case_id, step="cancel_reminder")
        self.request(do="resume")
        automation.drain_one()
        self.assertEqual((self.send.call_count, self.sql("SELECT * FROM reminders")), (1, []))

    def test_uncertain_automatic_reminder_is_not_repeated(self):
        self.begin(30)
        self.send.side_effect = TimeoutError
        automation.drain_one()
        self.send.side_effect = None
        automation.drain_one()
        self.assertEqual(self.send.call_count, 2)

    def test_new_details_go_to_open_requests_only(self):
        case_id = self.begin()
        self.assertIn("details are saved", self.add_extra())
        automation.drain_one()
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("Other email: old@example.test", self.send.call_args.args[3])
        self.request(case=case_id, outcome="deleted")
        self.add_extra(**{**self.EXTRA, "other_names": "Former Name"})
        automation.drain_one()
        self.assertEqual((self.send.call_count, self.status("cognism-uk")), (2, "Deleted"))
        self.assertIn("Nothing needed from you", self.request())

    def test_new_brokers_are_contacted_but_left_out_ones_are_not(self):
        self.begin()
        new = {**directory.BROKERS["cognism-uk"], "id": "new-uk", "name": "New Broker", "email": "privacy@new.example"}
        with mock.patch.dict(directory.BROKERS, {"new-uk": new}):
            automation.drain_one()
            automation.drain_one()
            self.assertEqual([call.args[1] for call in self.send.call_args_list], ["privacy@cognism.com", "privacy@new.example"])
        self.assertEqual({row[0] for row in self.sql("SELECT broker_id FROM cases")}, {"cognism-uk", "new-uk"})
        self.assertIn("Shutline will contact them", self.request(restore="databroker-uk"))
        automation.drain_one()
        self.assertEqual(self.status("databroker-uk"), "Sent")

    MORE = {"share_shown": "1", "share_other_emails": "yes", "other_emails": "old@example.test", "phones": "+44 20 7946 0000", "handles": "Instagram: @sam"}

    def answer(self, *lines, **extra):
        page = self.request("broker?id=cognism-uk")
        case_id = self.sql("SELECT id FROM cases WHERE broker_id = 'cognism-uk'")[0][0]
        return self.request(do="answer", case=case_id, detail=list(lines), signature=re.search(r'name="signature" value="(\w+)"', page)[1], **extra)

    def test_kept_back_details_wait_until_the_user_picks_them(self):
        self.DETAILS = {**self.DETAILS, **self.MORE}
        self.begin()
        body = self.send.call_args.args[3]
        self.assertIn("Other email: old@example.test", body)
        self.assertNotRegex(body, "7946|@sam")
        self.reply(5, "Please provide your phone number so that we can find you.")
        self.check()
        self.assertEqual((self.status("cognism-uk"), self.send.call_count), ("Action needed", 1))
        page = self.request("broker?id=cognism-uk")
        self.assertIn("Send them more details", page)
        self.assertNotIn('name="detail" value="Other email', page)  # They already have it.
        self.assertNotRegex(page, r'name="detail"[^>]* checked')
        self.assertIn("Tick at least one detail", self.answer())
        self.assertIn("The messages changed", self.answer("Phone: 999"))
        self.answer("Phone: +44 20 7946 0000")
        self.assertIn("More details waiting to send", self.request("broker?id=cognism-uk"))
        self.assertIn("Nothing needed from you", self.request())
        automation.drain_one()
        automation.drain_one()
        self.assertEqual((self.status("cognism-uk"), self.send.call_count), ("Sent", 2))
        self.assertIn("\nPhone: +44 20 7946 0000\n", self.send.call_args.args[3])
        self.assertNotIn("@sam", self.send.call_args.args[3])
        self.assertEqual(self.send.call_args.kwargs["reply_to"], self.sql("SELECT message_id FROM deliveries")[0][0])

    def test_a_stopped_or_outdated_answer_is_not_sent_and_can_be_made_again(self):
        self.DETAILS = {**self.DETAILS, **self.MORE}
        case_id = self.begin()
        self.reply(5, "Please provide your phone number so that we can find you.")
        self.check()
        self.answer("Phone: +44 20 7946 0000")
        self.request(case=case_id, step="cancel_addition")
        self.assertIn('value="Phone: +44 20 7946 0000"', self.request("broker?id=cognism-uk"))
        self.answer("Phone: +44 20 7946 0000")
        self.request("settings", do="save_details", **{**self.DETAILS, "handles": "Instagram: @new"})  # Not part of the answer.
        self.assertEqual(self.sql("SELECT state FROM additions"), [("queued",)])
        self.request("settings", do="save_details", **{**self.DETAILS, "phones": ""})
        automation.drain_one()
        self.assertEqual((self.send.call_count, self.status("cognism-uk")), (1, "Action needed"))

    def test_a_broker_that_found_nothing_can_look_again(self):
        self.DETAILS = {**self.DETAILS, **self.MORE}
        case_id = self.begin()
        self.reply(5, "We do not hold any data about you. If you have another email address, please send it to us and we will check again.")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "No data held")
        self.assertIn("can look again", self.request())
        self.answer("Social media: Instagram: @sam")
        automation.drain_one()
        self.assertEqual((self.status("cognism-uk"), self.send.call_count), ("Sent", 2))
        self.reply(6, "We do not hold any data about you. If you have another email address, please send it to us and we will check again.")
        self.check()
        self.assertIn("can look again", self.request())
        self.request(case=case_id, step="keep_private")
        self.assertNotIn("can look again", self.request())
        self.assertEqual(self.status("cognism-uk"), "No data held")

    def test_details_from_an_older_version_still_go_to_every_broker(self):
        old = {"first_name": "Sam", "last_name": "Test", "email": "sam@example.org", "region": "GB", "phones": ["+44 20 7946 0000"]}
        broker = directory.BROKERS["cognism-uk"]
        self.assertIn("Phone: +44", directory.message(broker, old)[2])
        page = pages.detail_fields(old)
        self.assertIn('name="share_phones" value="yes" checked', page)
        self.assertIn('name="share_addresses" value="yes">', page)

    def test_brokers_that_match_on_email_get_only_email_addresses(self):
        broker = {**directory.BROKERS["cognism-uk"], "email_only": True, "email_template": "Email: {email}\nCountry: {country}"}
        with mock.patch.dict(directory.BROKERS, {"cognism-uk": broker}):
            self.begin()
            self.assertEqual(self.send.call_args.args[3], "Email: sam@example.org\nCountry: United Kingdom")
            self.add_extra(**{**self.EXTRA, "other_names": "Former Name"})
            automation.drain_one()
            body = self.send.call_args.args[3]
        self.assertIn("Other email: work@example.test", body)
        self.assertNotRegex(body, "Phone|Name")

    def adverts(self):
        """Two advertising companies, one that takes email and one with a form."""
        email = {**directory.BROKERS["cognism-uk"], "id": "ad-email", "name": "Ad Email", "email": "privacy@ad.example", "advertising": True}
        page = {**directory.BROKERS["192-uk"], "id": "ad-form", "name": "Ad Form", "advertising": True}
        patch = mock.patch.dict(directory.BROKERS, {"ad-email": email, "ad-form": page})
        patch.start()
        self.addCleanup(patch.stop)

    def test_advertising_companies_can_be_left_out_during_setup(self):
        self.adverts()
        self.request("setup", do="save_details", **self.DETAILS)
        self.request("setup", do="connect", provider="gmail", provider_email="sam@example.org", provider_password="x")
        self.assertIn("2 of these companies use data", self.request("setup"))
        self.assertIn("Tick at least one", self.approve("ad-email", path="setup", form=["ad-form"], advertising_shown="1"))
        self.approve("cognism-uk", "ad-email", path="setup", form=["ad-form"], advertising_shown="1")
        self.assertEqual(self.sql("SELECT broker_id FROM cases"), [("cognism-uk",)])  # Their own ticks don't count.
        self.assertNotIn("ad-", str(self.sql("SELECT * FROM skipped_brokers")))
        self.assertIn("You turned off advertising companies", self.request("broker?id=ad-email"))

    def test_turning_off_advertising_companies_stops_only_what_has_not_started(self):
        self.begin()
        self.adverts()
        def switch(on):
            self.request("settings", suggest="auto", advertising_shown="1", **({"advertising": "yes"} if on else {}))
        with store.connect(write=True) as db:
            automation.run_automatic(db)
        self.assertEqual((self.status("ad-email"), self.status("ad-form")), ("Queued", "Action needed"))
        switch(False)
        self.assertEqual((self.status("ad-email"), self.status("ad-form")), ("Draft", "Draft"))
        for _ in range(3):
            automation.drain_one()
        self.assertNotIn("privacy@ad.example", [call.args[1] for call in self.send.call_args_list])
        self.assertNotIn("Ad Form has a form", self.request())
        switch(True)
        for _ in range(3):
            automation.drain_one()
        self.assertEqual((self.status("ad-email"), self.status("ad-form")), ("Sent", "Action needed"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM cases WHERE broker_id LIKE 'ad-%'"), [(2,)])  # The same requests, not new ones.
        switch(False)
        self.assertEqual(self.status("ad-email"), "Sent")  # Already sent, so it carries on.

    def test_changed_details_before_sending_use_the_new_ones(self):
        self.begin()
        self.request(restore="databroker-uk")
        self.request(do="pause")
        automation.drain_one()
        self.request("settings", do="save_details", **{**self.DETAILS, "last_name": "Changed"})
        self.request(do="resume")
        automation.drain_one()
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("Name: Sam Changed", self.send.call_args.args[3])

    def test_a_form_becomes_an_email_only_if_untouched(self):
        self.begin(0, "cognism-uk", forms=["192-uk"])
        page = self.request("broker?id=192-uk")
        self.assertIn('data-copy="Sam Test"', page)
        self.assertIn('data-copy="sam@example.org"', page)
        accepts = {**directory.BROKERS["192-uk"], "email": "privacy@192.example", "email_template": directory.BROKERS["cognism-uk"]["email_template"]}
        case_id = self.sql("SELECT id FROM cases WHERE broker_id = '192-uk'")[0][0]
        self.request(case=case_id, step="form_sent")
        self.request(case=case_id, outcome="action_needed")
        with mock.patch.dict(directory.BROKERS, {"192-uk": accepts}):
            automation.drain_one()
            self.assertEqual((self.send.call_count, self.status("192-uk")), (1, "Action needed"))
            self.sql("DELETE FROM events WHERE case_id = ? AND kind != 'form_added'", case_id)
            automation.drain_one()
            automation.drain_one()
            self.assertEqual((self.send.call_count, self.send.call_args.args[1]), (2, "privacy@192.example"))
            self.assertEqual(self.sql("SELECT id, status FROM cases WHERE broker_id = '192-uk'"), [(case_id, "Sent")])

    def test_a_form_that_becomes_an_email_needs_approval_when_asking_first(self):
        self.finish_setup("cognism-uk", forms=["192-uk"])
        accepts = {**directory.BROKERS["192-uk"], "email": "privacy@192.example", "email_template": directory.BROKERS["cognism-uk"]["email_template"]}
        with mock.patch.dict(directory.BROKERS, {"192-uk": accepts}):
            automation.drain_one()
            automation.drain_one()
            self.assertEqual(self.send.call_count, 1)
            self.assertIn("Approve 1 message", self.request())

    def finished(self, days, outcome="We have deleted your data."):
        self.begin()
        self.reply(5, outcome)
        self.check()
        self.send.reset_mock()
        self.age(days)
        self.looked()

    def rows(self):
        return self.sql("SELECT id, status, replaced_by FROM cases WHERE broker_id = 'cognism-uk' ORDER BY id")

    def score(self):
        with store.connect() as db:
            return automation.overview(db)["score"]

    def test_the_removal_score_counts_recent_confirmations(self):
        total = len(directory.for_region("GB"))
        self.begin()
        self.assertEqual(self.score(), (0, total))  # Brokers left out still count in the total.
        self.reply(5, "We have deleted your data.")
        self.check()
        self.assertEqual(self.score(), (1, total))
        self.assertIn(f"1 of {total} brokers for your country has confirmed", self.request())
        self.request("settings", suggest="auto", repeat_shown="1")  # An old answer expires even when repeats are off.
        self.age(364)
        self.assertEqual(self.score(), (1, total))
        self.age(2)
        self.assertEqual(self.score(), (0, total))

    def test_a_refusal_does_not_raise_the_removal_score(self):
        self.finished(1, "We have refused your request.")
        self.assertEqual(self.score()[0], 0)

    def test_a_finished_request_is_repeated_once_after_a_year(self):
        self.finished(362)
        automation.drain_one()
        self.assertEqual(self.send.call_count, 0)
        self.assertIn("the next request is around", self.request("broker?id=cognism-uk"))
        self.age(4)
        self.looked()
        for _ in range(4):
            automation.drain_one()
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.rows(), [(1, "Deleted", 2), (2, "Sent", None)])
        self.assertEqual(self.sql("SELECT COUNT(DISTINCT message_id) FROM deliveries"), [(2,)])
        page = self.request("broker?id=cognism-uk")
        self.assertIn("A year has passed", page)
        self.assertIn("Earlier requests", page)
        # The old answer is still in the inbox and must not finish the new request.
        self.unthreaded(6, "We have deleted your data.", date=format_datetime(datetime.now(timezone.utc) - timedelta(days=100)))
        self.check()
        self.assertEqual(self.rows()[1], (2, "Sent", None))
        self.unthreaded(7, "We have deleted your data.")
        self.check()
        self.assertEqual(self.rows(), [(1, "Deleted", 2), (2, "Deleted", None)])

    def test_an_uncertain_repeat_is_not_sent_again(self):
        self.finished(400)
        self.send.side_effect = TimeoutError
        for _ in range(3):
            automation.drain_one()
        self.assertEqual((self.send.call_count, self.rows()[1]), (1, (2, "Delivery needs review", None)))
        # Once the user says it was sent, the old answer still does not count.
        self.request(case=2, step="was_sent")
        self.unthreaded(6, "We have deleted your data.", date=format_datetime(datetime.now(timezone.utc) - timedelta(days=100)))
        self.check()
        self.assertEqual(self.rows()[1], (2, "Sent", None))

    def test_open_and_refused_requests_are_not_repeated(self):
        self.finished(400, "We have refused your request.")
        self.assertEqual(self.status("cognism-uk"), "Refused")
        automation.drain_one()
        self.request(id=1, status="Sent")
        self.sql("INSERT INTO reminders VALUES (1, 'accepted', 'a', 'b', 's', 'b', '2020-01-01T00:00:00+00:00', NULL)")
        self.age(400)
        automation.drain_one()
        self.assertEqual((self.send.call_count, len(self.rows())), (0, 1))

    def test_repeats_can_be_stopped(self):
        self.finished(400)
        self.request("settings", suggest="auto", repeat_shown="1")
        automation.drain_one()
        self.assertEqual(len(self.rows()), 1)
        self.request(case=1, step="repeat_off")
        self.request("settings", suggest="auto", repeat_shown="1", repeat="yes")
        automation.drain_one()
        self.assertEqual(len(self.rows()), 1)
        self.assertIn("Shutline won’t ask them again", self.request("broker?id=cognism-uk"))
        self.request(case=1, step="repeat_on")
        self.request(do="pause")
        automation.drain_one()
        self.assertEqual((self.send.call_count, self.rows()), (0, [(1, "Deleted", 2), (2, "Queued", None)]))
        # Stopping the email brings the earlier result back.
        self.request(cancel_queued="2")
        self.request(do="resume")
        automation.drain_one()
        self.assertEqual((self.send.call_count, self.rows()), (0, [(1, "Deleted", None), (2, "Draft", None)]))
        self.assertIn("Data deleted", self.request("broker?id=cognism-uk"))

    def test_repeats_ask_first_unless_automatic(self):
        self.finished(400)
        self.request("settings", suggest="yes", repeat_shown="1", repeat="yes")
        automation.drain_one()
        self.assertEqual(self.send.call_count, 0)
        self.assertIn("time to ask again", self.request())
        self.approve("cognism-uk", path="approve")
        automation.drain_one()
        self.assertEqual((self.send.call_count, self.rows()), (1, [(1, "Deleted", 2), (2, "Sent", None)]))

    def test_an_unrecorded_date_starts_the_wait_now(self):
        self.finished(400)
        self.sql("UPDATE events SET at = NULL")
        automation.drain_one()
        self.assertEqual(self.send.call_count, 0)
        self.sql("UPDATE app_state SET value = ? WHERE key = 'repeat_from'", json.dumps("2020-01-01T00:00:00+00:00"))
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)

    def test_check_a_public_listing_yourself(self):
        self.begin(0, "cognism-uk", forms=["192-uk"])
        case_id = self.sql("SELECT id FROM cases WHERE broker_id = '192-uk'")[0][0]
        self.assertIn(directory.BROKERS["192-uk"]["search"], self.request("broker?id=192-uk"))
        self.request(case=case_id, step="not_listed")
        self.assertEqual(self.status("192-uk"), "No data held")
        for _ in range(2):  # A second click adds nothing.
            self.request(case=case_id, step="listed_again")
        self.assertEqual(self.sql("SELECT status FROM cases WHERE broker_id = '192-uk' ORDER BY id"), [("No data held",), ("Action needed",)])
        self.assertIn("Fill in their form", self.request("broker?id=192-uk"))

    def test_unticked_setup_asks_first(self):
        self.request("setup", do="save_details", **self.DETAILS)
        self.request("setup", do="connect", provider="gmail", provider_email="sam@example.org", provider_password="abcd efgh ijkl mnop")
        self.approve("cognism-uk", path="setup")
        automation.drain_one()
        self.reply(5, "We have deleted your data.")
        self.check()
        self.assertEqual(self.status("cognism-uk"), "Sent")
        self.assertIn("Check the reply", self.request())

    def test_an_update_asks_once_and_changes_nothing_by_itself(self):
        self.start(30, "cognism-uk")
        self.sql("DELETE FROM app_state WHERE key = 'automatic'")
        automation.drain_one()
        self.send.assert_not_called()
        self.assertIn("Let Shutline do the rest?", self.request())
        self.assertIn("What it does by itself", self.request("automatic"))
        self.request(suggest="yes")
        self.assertNotIn("Let Shutline do the rest?", self.request())
        automation.drain_one()
        self.send.assert_not_called()
        self.request("settings", do="suggestions", suggest="auto")
        automation.drain_one()
        self.assertEqual(self.send.call_count, 1)


for _name in [name for name in dir(LateReplies) if name.startswith("test_") and name not in vars(Automatic)]:
    setattr(Automatic, _name, None)

# Only the late-reply tests should run here, not the inherited first-run ones.
for _name in [name for name in dir(FirstRun) if name.startswith("test_") and name not in vars(LateReplies)]:
    setattr(LateReplies, _name, None)


class SendResults(unittest.TestCase):
    """Only errors after the message was handed over leave the delivery uncertain."""

    OPTIONS = {"smtp_enabled": True, "smtp_host": "h", "smtp_port": 465, "smtp_security": "tls", "smtp_sender": "a@example.org", "smtp_username": "a", "smtp_password": "b"}

    def attempt(self, connect=None, login=None, send=None):
        with mock.patch.object(mail.smtplib, "SMTP_SSL", side_effect=connect) as smtp:
            smtp.return_value.login.side_effect = login
            smtp.return_value.send_message.side_effect = send
            mail.send_email(self.OPTIONS, "b@example.org", "s", "b")

    def test_kinds(self):
        lib = mail.smtplib
        for kind, failure in (
            ("later", {"connect": TimeoutError()}), ("auth", {"login": lib.SMTPAuthenticationError(535, b"")}),
            ("later", {"login": lib.SMTPAuthenticationError(454, b"")}), ("sender", {"send": lib.SMTPSenderRefused(550, b"", "a")}),
            ("rejected", {"send": lib.SMTPRecipientsRefused({"b": (550, b"")})}), ("later", {"send": lib.SMTPRecipientsRefused({"b": (450, b"")})}),
            ("rejected", {"send": lib.SMTPDataError(554, b"")}), ("later", {"send": lib.SMTPDataError(451, b"")}),
        ):
            with self.subTest(failure), self.assertRaises(mail.NotSent) as error:
                self.attempt(**failure)
            self.assertEqual(error.exception.kind, kind)
        for failure in (TimeoutError(), lib.SMTPServerDisconnected()):
            with self.assertRaises(OSError):
                self.attempt(send=failure)


class Charts(unittest.TestCase):
    def test_running_totals_use_only_real_days(self):
        day = lambda n: date(2026, 1, n)
        self.assertEqual(charts.running_total([day(5), day(5), day(9)], day(5), day(20)), [(day(5), 2), (day(9), 3)])
        self.assertIsNone(charts.over_time([], [], day(20)))
        self.assertIsNone(charts.over_time([day(20)], [], day(20)))
        chart = charts.over_time([day(5), day(5), day(9)], [day(12)], day(20))
        self.assertIn("3 sent and 1 completed", chart)
        self.assertIn('<th scope="row">12 Jan</th><td>3</td><td>1</td>', chart)
        self.assertIn("H", re.search(r'class="line completed" d="([^"]*)"', chart)[1])  # Stepped, so nothing is implied between days.

    def test_the_score_only_reaches_100_when_every_broker_has_confirmed(self):
        self.assertIn(">99%<", charts.ring(199, 200))
        self.assertIn(">100%<", charts.ring(200, 200))
        self.assertIn(">0%<", charts.ring(0, 20))
        self.assertIn("not available", charts.ring(0, 0))


class Directory(unittest.TestCase):
    def test_every_country_has_brokers_without_duplicates(self):
        for region in directory.COUNTRIES:
            names = [broker["name"] for broker in directory.for_region(region)]
            self.assertGreaterEqual(len(names), 27, region)
            self.assertEqual(len(names), len(set(names)), region)

    def test_advertising_companies_are_marked(self):
        for broker in directory.BROKERS.values():
            self.assertEqual(broker.get("advertising", False), broker["listing_type"].startswith("Advertising"), broker["id"])

    def test_every_route_is_complete(self):
        for broker in directory.BROKERS.values():
            with self.subTest(broker["id"]):
                for key in ("name", "listing_type", "guidance", "route", "source", "checked", "relevance"):
                    self.assertTrue(broker[key])
                self.assertTrue(broker["route"].startswith("https://") and broker["source"].startswith("https://"))
                self.assertTrue(all(region == "*" or region in directory.COUNTRIES for region in broker["regions"]))
                if broker.get("email"):
                    profile = {"first_name": "Sam", "last_name": "Test", "email": "sam@example.org", "region": "NZ"}
                    self.assertNotIn("{", directory.message(broker, profile)[2])


if __name__ == "__main__":
    unittest.main()
