"""Shutline's web server for Home Assistant Ingress. Pages are in pages.py and rules in automation.py."""

import json
import os
import pwd
import secrets
import threading
from collections import Counter
from datetime import date
from email.errors import HeaderParseError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import automation
import charts
import directory
import mail
import pages
import store

OPTIONS = Path("/data/options.json")
INGRESS_PROXY = "172.30.32.2"
MAX_BODY = 128 * 1024
ASSETS = {"app.css": "text/css; charset=utf-8", "app.js": "text/javascript; charset=utf-8", "icon.png": "image/png",
          "funnel-display.woff2": "font/woff2", "funnel-sans.woff2": "font/woff2"}
POLICY = ("default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; "
          "form-action 'self'; base-uri 'none'; frame-ancestors 'self'")
# The last password that failed a test, kept only in memory so that "Try again" can reuse it.
RETRY = {}


def setup_step(db):
    return store.get_state(db, "setup", "details")


def allowed_step(db, wanted=None):
    """The step to show: the one reached, or an earlier one the user asked for."""
    reached = setup_step(db)
    if reached == "replies":  # A step that older versions had.
        reached = "review"
    if reached not in pages.SETUP:
        reached = "details"
    if reached != "details" and not store.read_profile(db):
        reached = "details"
    if reached == "review" and not (store.can_send(store.smtp_options(db)) and store.mailbox_settings(db)):
        reached = "email"
    if wanted in pages.SETUP and pages.SETUP.index(wanted) < pages.SETUP.index(reached):
        return wanted
    return reached


def connect(fields):
    """Test an account and save it only when both checks pass. Returns True when it is connected."""
    provider, email = fields["provider"][0], fields["provider_email"][0]
    password = fields.get("provider_password", [""])[0]
    if not password.strip() and RETRY.get("for") == (provider, email.strip().lower()):
        password = RETRY["password"]
    with store.connect() as db:
        options, mailbox = store.smtp_options(db), store.mailbox_settings(db)
    servers = None
    if provider == "custom":
        email = store.address(email.strip())
        if not password.strip():
            raise ValueError
        given = {key: fields[key] for key in ("smtp_host", "smtp_port", "smtp_security", "imap_host", "imap_port")}
        outgoing = mail.read_outgoing({**given, "smtp_sender": [email], "smtp_username": [email], "smtp_password": [password]}, {})
        incoming = mail.read_incoming({**given, "imap_folder": ["INBOX"], "imap_username": [email], "imap_password": [password]}, {})
        servers = {key: value[0].strip() for key, value in given.items()}
    else:
        outgoing, incoming = mail.provider_settings(provider, email, password)
    if (mailbox.get("host"), mailbox.get("username")) == (incoming["host"], incoming["username"]):
        incoming["folder"] = mailbox["folder"]
    sending = mail.test_sending(outgoing)
    replies = mail.test_replies(incoming) if sending == "ok" else None
    connected = sending == replies == "ok"
    with store.connect(write=True) as db:
        if connected:
            RETRY.clear()
            mail.save_outgoing(db, outgoing)
            mail.save_incoming(db, incoming)
            automation.hold_changed(db)
            store.log(db, "connected")
            store.set_state(db, "connect", None)
        else:
            RETRY.update({"for": (provider, email.strip().lower()), "password": password})
            store.set_state(db, "connect", {"provider": provider, "email": email.strip(), "sending": sending, "replies": replies, "servers": servers})
    return connected


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "Shutline", ""

    def log_message(self, *_args):
        pass

    def authorised(self):
        if self.client_address[0] == INGRESS_PROXY:
            return True
        self.send_error(403)
        return False

    def reply(self, body, kind="text/html; charset=utf-8", status=200, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", cache)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def render(self, page, status=200):
        self.reply(page.encode(), status=status)

    def redirect(self, target=""):
        self.send_response(303)
        self.send_header("Location", "./" + target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # Pages

    def do_GET(self):
        if not self.authorised():
            return
        parts = urlsplit(self.path)
        name, query = parts.path.rsplit("/", 1)[-1], parse_qs(parts.query, keep_blank_values=True)
        if name in ASSETS:
            self.reply(Path(__file__).with_name(name).read_bytes(), ASSETS[name], cache="no-cache")
            return
        views = {"": self.home, "brokers": self.brokers, "broker": self.broker, "approve": self.approve, "reminders": self.reminders, "more": self.more, "automatic": self.automatic,
                 "settings": self.settings, "email": self.email, "advanced": self.advanced}
        with store.connect() as db:
            if name == "version":
                self.reply(self.version(db).encode(), "text/plain")
            elif name == "setup" or name in views and setup_step(db) != "done":
                if setup_step(db) == "done":
                    self.redirect()
                elif name != "setup":
                    self.redirect("setup")
                else:
                    self.render(self.setup_view(db, query))
            elif name in views:
                page = views[name](db, query)
                self.render(page) if page else self.missing()
            else:
                self.missing()

    def missing(self):
        self.render(pages.simple("Page not found", "That page doesn’t exist any more."), 404)

    @staticmethod
    def version(db):
        """Changes whenever Home would look different, so that an open page can refresh itself."""
        return "-".join(str(value) for value in (
            db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0],
            db.execute("SELECT COUNT(*) FROM replies WHERE triage_state IN ('pending', 'unclear', 'asked')").fetchone()[0],
            (store.get_state(db, "mail_problem") or {}).get("kind", ""), store.get_state(db, "reply_problem", ""),
            date.today().isoformat()))

    @staticmethod
    def attempt(db):
        attempt = store.get_state(db, "connect") or {}
        kept = RETRY.get("for") == (attempt.get("provider"), attempt.get("email", "").lower())
        return {**attempt, "kept": kept}

    def setup_view(self, db, query):
        step = allowed_step(db, query.get("step", [None])[0])
        if "provider" in query and step == "review":
            step = "email"
        profile, options, mailbox = store.read_profile(db), store.smtp_options(db), store.mailbox_settings(db)
        if step == "details":
            return pages.setup_details(profile, query)
        if step == "email":
            return pages.setup_email(self.attempt(db), options, mailbox, profile, query)
        return pages.setup_review(automation.to_approve(db), profile, options, len(automation.load_cases(db)), query)

    def home(self, db, query):
        view = automation.overview(db)
        first_sent = {}
        for case_id, at in db.execute("SELECT case_id, at FROM events WHERE kind IN ('sent', 'sent_checked', 'form_sent') ORDER BY id"):
            first_sent.setdefault(case_id, at)
        outcome = dict(db.execute("SELECT case_id, at FROM events WHERE kind = 'status' ORDER BY id"))
        sent = {case["id"]: first_sent.get(case["id"]) for case in view["cases"] if case["sent"]}
        completed = {case["id"]: outcome.get(case["id"]) for case in view["cases"] if case["group"] == "completed"}
        for case_id, status in db.execute("SELECT id, status FROM cases WHERE is_test = 0 AND replaced_by IS NOT NULL"):
            if case_id in first_sent:  # Requests that a newer one replaced still happened.
                sent[case_id] = first_sent[case_id]
            if status in store.DONE:
                completed[case_id] = outcome.get(case_id)
        undated = {case_id for dates in (sent, completed) for case_id, at in dates.items() if not at}
        days = ([charts.local_day(at) for at in sent.values() if at], [charts.local_day(at) for at in completed.values() if at], len(undated))
        rows = db.execute(
            """SELECT e.kind, e.at, e.detail, c.company FROM events e LEFT JOIN cases c ON c.id = e.case_id
               WHERE COALESCE(c.is_test, 0) = 0 AND e.at IS NOT NULL
               ORDER BY e.at DESC, e.id DESC LIMIT 8""").fetchall()
        existing = db.execute("SELECT COUNT(*) FROM events e JOIN cases c ON c.id = e.case_id WHERE e.kind = 'existing' AND c.is_test = 0").fetchone()[0]
        return pages.home(view, days, rows, existing, self.version(db), query)

    def pending(self, db):
        return automation.to_approve(db) if store.read_profile(db) and store.can_send(store.smtp_options(db)) else []

    def brokers(self, db, query):
        profile = store.read_profile(db)
        return pages.brokers_page(pages.broker_entries(automation.load_cases(db), profile, self.pending(db)), profile, query)

    def broker(self, db, query):
        cases = automation.load_cases(db)
        broker, case = None, None
        if "id" in query:
            broker = directory.BROKERS.get(query["id"][0])
            mine = [c for c in cases if broker and c["broker"] is broker and c["group"] != "draft"]
            case = mine[-1] if mine else None
        elif "case" in query:
            case = next((c for c in cases if str(c["id"]) == query["case"][0]), None)
            broker = case["broker"] if case else None
        if not broker and not case:
            return None
        events, earlier, approval = [], [], None
        if case:
            events = db.execute("SELECT kind, at, detail FROM events WHERE case_id = ? ORDER BY id", (case["id"],)).fetchall()
            earlier = db.execute(
                """WITH RECURSIVE old(id) AS (SELECT id FROM cases WHERE replaced_by = ? UNION SELECT c.id FROM cases c JOIN old ON c.replaced_by = old.id)
                   SELECT kind, at, detail FROM events WHERE case_id IN (SELECT id FROM old) ORDER BY id""", (case["id"],)).fetchall()
            approval = db.execute("SELECT sender, recipient, subject, body FROM approvals WHERE case_id = ?", (case["id"],)).fetchone()
        return pages.broker_page(broker, case, events, earlier, approval, broker in self.pending(db), store.read_profile(db), store.smtp_options(db),
                                 automation.is_automatic(db), automation.advertising(db), query)

    def approve(self, db, query):
        return pages.approve_page(self.pending(db), store.read_profile(db), store.smtp_options(db), len(automation.load_cases(db)), query)

    def reminders(self, db, query):
        return pages.reminders_page([case for case in automation.load_cases(db) if case["late"] == "remind"], query)

    def more(self, db, query):
        return pages.more_page([case for case in automation.load_cases(db) if case["addition"]], query)

    def automatic(self, _db, query):
        return pages.automatic_page(query)

    def settings(self, db, query):
        skipped = sum(directory.BROKERS.get(row[0]) is not None for row in db.execute("SELECT broker_id FROM skipped_brokers"))
        return pages.settings_page(
            store.read_profile(db), store.smtp_options(db), store.mailbox_settings(db), automation.overview(db),
            store.triage_enabled(db), store.get_state(db, "reply_checked"), skipped, query)

    def email(self, db, query):
        return pages.email_page(self.attempt(db), store.smtp_options(db), store.mailbox_settings(db), store.read_profile(db), query)

    def advanced(self, db, query):
        replies = Counter(row[0] for row in db.execute("SELECT case_id FROM replies"))
        manual = [
            {"id": row[0], "company": row[1], "email": row[2], "status": row[3], "is_test": row[4], "replies": replies[row[0]]}
            for row in db.execute(
                """SELECT id, company, email, status, is_test FROM cases WHERE broker_id IS NULL AND request_url IS NULL
                   AND (is_test = 1 OR status = 'Draft') AND status != 'Archived' ORDER BY id DESC LIMIT 20""")]
        cases = db.execute("SELECT id, company, status FROM cases WHERE status != 'Queued' AND is_test = 0 AND replaced_by IS NULL ORDER BY id DESC").fetchall()
        return pages.advanced_page(store.smtp_options(db), store.mailbox_settings(db), manual, cases, query)

    # Actions

    def do_POST(self):
        if not self.authorised():
            return
        source = urlsplit(self.path).path.rsplit("/", 1)[-1]
        source = source if source in ("setup", "approve", "reminders", "more", "settings", "email", "advanced") else ""
        fields = {}
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError
            fields = parse_qs(self.rfile.read(length).decode(), max_num_fields=2000)
            if not secrets.compare_digest(fields.get("token", [""])[0].encode(), automation.TOKEN.encode()):
                self.render(pages.simple("This page is out of date", "Shutline restarted after you opened it. Nothing was changed. Open it again and repeat your last step.", "./" + source, "Open it again"), 403)
                return
            self.redirect(self.act(source, fields))
        except automation.Stale:
            self.redirect(source + "?error=stale")
        except mail.NotSent:
            self.redirect(source + "?error=not_sent")
        except (HeaderParseError, KeyError, ValueError, IndexError):
            suffix = "&provider=" + quote(fields["provider"][0]) if source in ("setup", "email") and "provider" in fields else ""
            self.redirect(source + "?error=invalid" + suffix)

    def act(self, source, fields):
        """Run one action and return where to go next."""
        for key, action in (
            ("triage_accept", lambda value: automation.review_suggestion(int(value), True)),
            ("triage_dismiss", lambda value: automation.review_suggestion(int(value), False)),
        ):
            if key in fields:
                return self.case_page(action(fields[key][0]), "" if key == "triage_dismiss" else "outcome")
        if "outcome" in fields:
            automation.record_outcome(int(fields["case"][0]), fields["outcome"][0])
            return self.case_page(int(fields["case"][0]), "outcome")
        if "step" in fields:
            step = fields["step"][0]
            automation.finish_task(int(fields["case"][0]), step)
            return self.case_page(int(fields["case"][0]), {"wait": "waiting", "cancel_reminder": "reminder_cancelled", "cancel_addition": "cancel_addition", "listed_again": ""}.get(step, "outcome"))
        if "undo" in fields:
            case_id = automation.undo_reply(int(fields["undo"][0]))
            return self.case_page(case_id, "undone") if case_id else ""
        if "cancel_queued" in fields:
            automation.cancel_queued(int(fields["cancel_queued"][0]))
            return "?ok=cancelled"
        if "restore" in fields:
            automatic = automation.restore_broker(fields["restore"][0])
            return f"broker?id={quote(fields['restore'][0])}&ok=restored" if automatic else "approve"
        if "suggest" in fields:
            return self.suggestions(source, fields)
        if "status" in fields:
            automation.set_case_status(int(fields["id"][0]), fields["status"][0])
            return "advanced?ok=outcome"
        actions = {
            "save_details": self.save_details, "connect": self.connect_account, "approve": self.approve_messages, "remind": self.remind, "more": self.add_details, "answer": self.answer,
            "pause": self.pause, "resume": self.resume, "check_replies": self.check_replies, "test_connection": self.test_connection,
            "save_smtp": self.save_smtp, "save_imap": self.save_imap, "disconnect": self.disconnect, "clear_details": self.clear_details,
            "add_case": self.add_case, "reply_test": self.reply_test, "send_case": self.send_case,
            "breach_alerts": self.breach_alerts, "breach_done": self.breach_done,
        }
        return actions[fields["do"][0]](source, fields)

    @staticmethod
    def case_page(case_id, message):
        with store.connect() as db:
            row = db.execute("SELECT id, broker_id, request_url FROM cases WHERE id = ?", (case_id,)).fetchone()
        if not row:
            return ""
        broker = directory.for_case(row[1], row[2])
        page = f"broker?id={quote(broker['id'])}" if broker else f"broker?case={row[0]}"
        return page + (f"&ok={message}" if message else "")

    @staticmethod
    def reach(step):
        """Remember how far setup has got. Going back never loses a later step."""
        with store.connect(write=True) as db:
            reached = setup_step(db)
            if reached in pages.SETUP and pages.SETUP.index(step) > pages.SETUP.index(reached):
                store.set_state(db, "setup", step)

    def save_details(self, source, fields):
        try:
            automation.save_details(fields)
        except (HeaderParseError, KeyError, ValueError, IndexError):
            return source + "?error=details"
        if source == "setup":
            self.reach("email")
            return "setup"
        with store.connect() as db:
            if not automation.is_automatic(db) and any(case["addition"] for case in automation.load_cases(db)):
                return "more?ok=saved_more"
        return "settings?ok=saved"

    def connect_account(self, source, fields):
        if not connect(fields):
            return f"{'setup' if source == 'setup' else 'email'}?provider={quote(fields['provider'][0])}"
        if source == "setup":
            with store.connect(write=True) as db:
                store.set_state(db, "setup", "review")
            return "setup?ok=connected"
        return "settings?ok=connected"

    def suggestions(self, source, fields):
        mode = fields["suggest"][0]
        if mode not in ("auto", "yes", "no"):
            raise ValueError
        enabled = mode != "no"
        automation.set_automatic(mode == "auto")
        if "repeat_shown" in fields:
            automation.set_repeats(fields.get("repeat") == ["yes"])
        if "advertising_shown" in fields:
            automation.set_advertising(fields.get("advertising") == ["yes"])
        mail.set_triage(enabled)
        with store.connect(write=True) as db:
            store.set_state(db, "suggest_chosen", True)
        if source == "setup":
            self.reach("review")
            return "setup"
        if mode == "auto":
            return (source or "") + "?ok=auto_on" + ("#automation" if source else "")
        return "settings?ok=" + ("suggest_on" if enabled else "suggest_off") + "#automation"

    def approve_messages(self, source, fields):
        approvals, forms, shown = (fields.get(key, []) for key in ("approve", "form", "shown"))
        adverts = fields.get("advertising") == ["yes"] if "advertising_shown" in fields else None
        if adverts is False:  # Their own ticks are hidden on the page, so they no longer count.
            approvals, forms, shown = ([v for v in values if not directory.BROKERS[v.split(":")[0]].get("advertising")] for values in (approvals, forms, shown))
        if source == "setup":
            with store.connect() as db:
                if allowed_step(db) != "review":
                    return "setup"
            if (shown or adverts is False) and not approvals and not forms:
                return "setup?error=nothing"
        queued = automation.approve(approvals, forms, shown, adverts)
        if source == "setup":
            with store.connect(write=True) as db:
                store.set_state(db, "setup", "done")
                chosen = store.get_state(db, "suggest_chosen")
            automation.set_automatic(fields.get("automatic") == ["yes"])
            if not chosen:
                mail.set_triage(True)
        return "?ok=" + (("started" if source == "setup" else "approved") if queued else "choices")

    def add_details(self, _source, fields):
        queued = automation.add_details(fields.get("more", []), fields.get("shown", []))
        return "?ok=" + ("added_details" if queued else "choices")

    def answer(self, _source, fields):
        case_id = int(fields["case"][0])
        if not fields.get("detail"):
            return self.case_page(case_id, "").replace("broker?", "broker?error=no_details&")
        automation.send_answer(case_id, fields["detail"], fields["signature"][0])
        return self.case_page(case_id, "added_details")

    def remind(self, _source, fields):
        queued = automation.remind(fields.get("remind", []), fields.get("shown", []))
        return "?ok=" + ("reminded" if queued else "waiting")

    def pause(self, source, _fields):
        automation.set_paused(True)
        return source + "?ok=paused" + ("#automation" if source else "")

    def resume(self, source, _fields):
        automation.set_paused(False)
        return source + "?ok=resumed" + ("#automation" if source else "")

    def check_replies(self, source, _fields):
        new, problem = mail.check_replies()
        return (source or "settings") + (f"?error=check_{problem}" if problem else f"?ok=replies-{new}")

    def test_connection(self, source, _fields):
        with store.connect() as db:
            options, mailbox = store.smtp_options(db), store.mailbox_settings(db)
        if not store.can_send(options) or not mailbox:
            raise ValueError
        sending = mail.test_sending(options)
        replies = mail.test_replies(mailbox) if sending == "ok" else None
        working = sending == replies == "ok"
        with store.connect(write=True) as db:
            if working:
                store.set_state(db, "mail_problem", None)
                store.set_state(db, "reply_problem", None)
                store.set_state(db, "connect", None)
            else:
                servers = {"smtp_host": options["smtp_host"], "smtp_port": options["smtp_port"], "smtp_security": options["smtp_security"],
                           "imap_host": mailbox.get("host", ""), "imap_port": mailbox.get("port", 993)}
                store.set_state(db, "connect", {"provider": mail.provider_of(options), "email": options["smtp_sender"],
                                                "sending": sending, "replies": replies, "servers": servers})
        if source == "setup":
            if working:
                self.reach("review")
                return "setup?ok=connected"
            return "setup"
        if not working:
            return "email"
        return "settings?ok=test_ok"

    def save_smtp(self, _source, fields):
        with store.connect(write=True) as db:
            mail.save_outgoing(db, mail.read_outgoing(fields, store.smtp_options(db)))
            automation.hold_changed(db)
        return "advanced?ok=mail_saved"

    def save_imap(self, _source, fields):
        with store.connect(write=True) as db:
            mail.save_incoming(db, mail.read_incoming(fields, store.mailbox_settings(db)))
        return "advanced?ok=mail_saved"

    def disconnect(self, _source, _fields):
        with mail.REPLY_LOCK, store.connect(write=True) as db:
            mail.save_outgoing(db, {"smtp_enabled": False})
            db.execute("DELETE FROM mailbox")
            store.set_state(db, "reply_problem", None)
        return "settings?ok=disconnected"

    def breach_alerts(self, _source, fields):
        enabled = fields.get("alerts") == ["yes"]
        mail.set_breach_alerts(enabled)
        return "settings?ok=" + ("breach_on" if enabled else "breach_off") + "#breaches"

    def breach_done(self, _source, fields):
        mail.finish_breach(fields["breach"][0])
        return ""

    def clear_details(self, _source, _fields):
        automation.clear_details()
        return "advanced?ok=outcome"

    def add_case(self, _source, fields):
        automation.add_manual_case(fields["company"][0], fields["email"][0])
        return "advanced?ok=added#manual"

    def reply_test(self, _source, fields):
        try:
            automation.prepare_reply_test(fields["recipient"][0])
        except ValueError:
            return "advanced?error=same_address#test"
        return "advanced#manual"

    def send_case(self, _source, fields):
        result = automation.send_manual(int(fields["id"][0]), fields["body"][0].replace("\r\n", "\n"), directory.SUBJECT, pages.TEST_SUBJECT)
        return "advanced?" + ("ok=sent" if result == "sent" else "error=uncertain") + "#manual"


def main():
    if OPTIONS.exists():
        store.SMTP_OPTIONS.update(json.loads(OPTIONS.read_text(encoding="utf-8")))
    os.umask(0o077)
    store.DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    account = pwd.getpwnam("shutline")
    os.chown(store.DATA, account.pw_uid, account.pw_gid)
    os.chmod(store.DATA, 0o700)
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    store.initialise()
    mail.read_unclear_again()
    threading.Thread(target=automation.poll_send_queue, daemon=True).start()
    threading.Thread(target=mail.poll_replies, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()


if __name__ == "__main__":
    main()
