"""Run with: python3 -m unittest discover -s tests"""

import json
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
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1] / "shutline"))
import server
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

    def uid(self, command, *args):
        self.commands.append((command, *args))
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
                    raise server.imaplib.IMAP4.abort("connection lost")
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
                answer = triage.suggest(case["body"])
                outcome = answer["outcome"] if answer else "none"
                if case["expected"] == "not_completed":
                    self.assertNotIn(outcome, COMPLETED)
                    correct += 1
                else:
                    self.assertIn(outcome, (case["expected"], "none"))
                    correct += outcome == case["expected"]
        self.assertGreaterEqual(correct, 148)

    def test_quotes_come_from_the_reply(self):
        for case in CASES:
            answer = triage.suggest(case["body"])
            if answer:
                self.assertIn(answer["quote"], " ".join(case["body"].replace("’", "'").split()))

    def test_boilerplate_request_for_details_is_flagged(self):
        case = next(case for case in CASES if case["id"] == "ack-six-days-boilerplate")
        self.assertEqual(triage.suggest(case["body"])["asks_details"], True)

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
            mock.patch.object(server, "DATA", Path(folder.name)),
            mock.patch.object(server, "INGRESS_PROXY", "127.0.0.1"),
            mock.patch.object(server.imaplib, "IMAP4_SSL", FakeMailbox),
            mock.patch.object(server, "send_email", side_effect=AssertionError("Tests must not send mail.")),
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
        self.before = {table: self.sql(f"SELECT * FROM {table}") for table in ("cases", "send_queue", "deliveries", "mailbox", "profile")}
        server.initialise_database()

    def sql(self, query, *values):
        with closing(sqlite3.connect(server.DATA / "cases.sqlite3")) as db, db:
            return db.execute(query, values).fetchall()

    def status(self):
        return self.sql("SELECT status FROM cases WHERE id = 1")[0][0]

    def request(self, **fields):
        web = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=web.serve_forever, args=(0.01,), daemon=True).start()
        try:
            data = urllib.parse.urlencode({"token": server.TOKEN, **fields}).encode() if fields else None
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{web.server_port}/", data, timeout=10) as response:
                return response.read().decode()
        finally:
            web.shutdown()
            web.server_close()

    def receive(self, *bodies):
        server.set_triage(True)
        for body in bodies:
            uid = str(10 + len(FakeMailbox.messages))
            FakeMailbox.messages[uid] = message(uid, body)
        return server.sync_replies()

    def test_upgrade_preserves_data_and_is_repeatable(self):
        server.initialise_database()
        for table, rows in self.before.items():
            self.assertEqual(self.sql(f"SELECT * FROM {table}"), rows)

    def test_bodies_are_not_read_until_enabled(self):
        FakeMailbox.messages["10"] = message("10", "We have deleted your data.")
        self.assertEqual(server.sync_replies(), 1)
        self.assertFalse([c for c in FakeMailbox.commands if "STRUCTURE" in c[-1] or "BODY.PEEK[1" in c[-1]])
        self.assertIn("Turn on suggested outcomes", self.request())
        # Replies matched before the feature was turned on are picked up afterwards.
        server.set_triage(True)
        self.assertEqual(server.sync_replies(), 0)
        self.assertEqual(self.sql("SELECT triage_state FROM replies"), [("pending",)])

    def test_only_matched_text_is_fetched_and_never_stored(self):
        FakeMailbox.messages["9"] = message("9", "Private and unrelated", ref="someone-else@example.org")
        self.receive("We have deleted your data. My direct line is 555-0100.")
        self.assertEqual([c for c in FakeMailbox.commands if c[0] == "fetch"][1:], [
            ("fetch", "11", "(BODYSTRUCTURE)"),
            ("fetch", "11", "(BODY.PEEK[1])"),
        ])
        stored = (server.DATA / "cases.sqlite3").read_bytes()
        self.assertNotIn(b"555-0100", stored)
        self.assertNotIn(b"unrelated", stored)
        count = len(FakeMailbox.commands)
        server.sync_replies()
        self.assertEqual(len(FakeMailbox.commands), count + 2)  # Search and headers only.

    def test_uid_after_the_literal(self):
        FakeMailbox.uid_last = True
        self.receive("We have deleted your data.")
        self.assertEqual(self.sql("SELECT triage_state FROM replies"), [("pending",)])

    def test_review_is_required(self):
        self.receive("We have deleted your data.")
        self.assertEqual(self.status(), "Sent")
        page = self.request()
        self.assertIn("Change status to Deleted", page)
        self.assertIn("Suggestion to review", page)
        reply = self.sql("SELECT rowid FROM replies")[0][0]
        self.request(triage_accept=reply)
        self.assertEqual(self.status(), "Deleted")
        self.assertEqual(self.sql("SELECT suggestion, triage_state FROM replies"), [(None, "reviewed")])
        self.request(status="Refused", id=1)
        self.request(triage_accept=reply)  # A repeated click does nothing.
        self.assertEqual(self.status(), "Refused")

    def test_acknowledgement_keeps_waiting(self):
        self.receive(next(case["body"] for case in CASES if case["id"] == "ack-six-days-boilerplate"))
        page = self.request()
        self.assertIn("Keep status as Sent", page)
        self.assertIn("Shutline has not sent any", page)
        self.request(triage_accept=self.sql("SELECT rowid FROM replies")[0][0])
        self.assertEqual(self.status(), "Sent")
        self.assertIn("Awaiting broker reply</span><strong>1", page)

    def test_action_needed_links_to_the_official_route(self):
        self.receive('Before we can proceed, please confirm at <a href="https://evil.example">this link</a>.')
        page = self.request()
        self.assertNotIn('href="https://evil.example', page)
        self.request(triage_accept=self.sql("SELECT rowid FROM replies")[0][0])
        self.assertEqual(self.status(), "Action needed")
        self.assertIn(server.BROKERS["cognism-uk"]["route"], self.request().split('id="case-1"')[1].split("</article>")[0])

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
        self.request(triage_enabled="no")
        self.assertEqual(self.sql("SELECT suggestion, triage_state FROM replies"), [(None, None)])
        self.assertNotIn("Suggested outcome:", self.request())

    def test_lost_connection_keeps_the_match_and_retries(self):
        FakeMailbox.break_on_text = True
        self.assertEqual(self.receive("We have deleted your data."), 1)
        self.assertEqual(self.sql("SELECT triage_state FROM replies"), [(None,)])
        FakeMailbox.break_on_text = False
        server.sync_replies()
        self.assertEqual(self.sql("SELECT triage_state FROM replies"), [("pending",)])

    def test_unreadable_reply_is_unclear(self):
        self.receive("We have deleted your data.")
        FakeMailbox.messages = {"20": {**message("20", "x"), "structure": "((("}}
        server.sync_replies()
        self.assertEqual(self.sql("SELECT triage_state FROM replies ORDER BY rowid DESC LIMIT 1"), [("unclear",)])
        self.assertIn("no clear outcome", self.request())

    def test_token_is_required(self):
        self.receive("We have deleted your data.")
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.request(token="wrong", triage_accept=1)
        self.assertEqual(error.exception.code, 403)
        self.assertEqual(self.status(), "Sent")

    def test_queue_sends_the_approved_text_once(self):
        self.sql("INSERT INTO mail_settings VALUES (1, ?)", json.dumps(
            {"smtp_enabled": True, "smtp_host": "smtp.example.org", "smtp_sender": "alex@example.org"}))
        with mock.patch.object(server, "send_email") as send:
            server.drain_one()
            server.drain_one()
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[1:4], ("compliance@data-broker.co.uk", server.SUBJECT, "Approved text"))
        self.assertEqual(self.sql("SELECT status FROM cases WHERE id = 2"), [("Sent",)])

    def test_uncertain_delivery_is_not_resent(self):
        self.sql("INSERT INTO mail_settings VALUES (1, ?)", json.dumps(
            {"smtp_enabled": True, "smtp_host": "smtp.example.org", "smtp_sender": "alex@example.org"}))
        with mock.patch.object(server, "send_email", side_effect=OSError) as send:
            server.drain_one()
            server.drain_one()
        self.assertEqual(send.call_count, 1)
        self.assertEqual(self.sql("SELECT status FROM cases WHERE id = 2"), [("Delivery needs review",)])

    def test_queued_email_can_be_cancelled(self):
        self.request(cancel_queued=2)
        self.assertEqual(self.sql("SELECT status FROM cases WHERE id = 2"), [("Draft",)])
        self.assertEqual(self.sql("SELECT * FROM send_queue"), [])


if __name__ == "__main__":
    unittest.main()
