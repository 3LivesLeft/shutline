"""Local Home Assistant dashboard for drafting and tracking removal requests."""

import html
import hashlib
import hmac
import imaplib
import json
import os
import pwd
import secrets
import re
import threading
import smtplib
import ssl
import sqlite3
from collections import Counter
from contextlib import closing
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from email.policy import default
from email.utils import make_msgid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import triage

DATA = Path("/data/shutline")
OPTIONS = Path("/data/options.json")
SMTP_OPTIONS = {}
SUBJECT = "Personal data removal request"
TEST_SUBJECT = "Shutline reply-matching test"
TEST_BODY = "This is a Shutline reply-matching test. Please reply to this message in the same email thread."
REQUEST_BODY = (
    "Hello,\r\n\r\nPlease confirm whether you hold personal data about me "
    "and erase it where applicable. Please let me know the outcome or what "
    "information you need to identify my records.\r\n\r\nThank you."
)
INGRESS_PROXY = "172.30.32.2"
TOKEN = secrets.token_urlsafe()
BROKERS = {
    broker["id"]: broker
    for broker in json.loads(Path(__file__).with_name("brokers.json").read_text(encoding="utf-8"))
}
STATUSES = {
    "Draft": ("draft", "Review your draft and send it when you’re ready."),
    "Action needed": ("action", "Complete the steps on the official request route or in the organisation’s reply."),
    "Awaiting email confirmation": ("action", "Check your inbox and follow the broker’s confirmation link."),
    "Confirmation link failed": ("action", "Ask the broker for a direct link or manual confirmation."),
    "Queued": ("queued", "Approved for background delivery."),
    "Delivery needs review": ("action", "Check SMTP settings and delivery before trying again."),
    "Sent": ("pending", "The request is with the organisation. Record the outcome when it replies."),
    "Deleted": ("resolved", "The organisation confirmed it deleted the data covered by this request."),
    "Suppressed": ("resolved", "The organisation confirmed suppression or an opt-out."),
    "No data held": ("resolved", "The organisation confirmed it held no matching data."),
    "Refused": ("refused", "The organisation refused the request."),
    "Archived": ("draft", "This case is archived and excluded from the overview."),
}
# Reply outcomes and the status each one suggests. An acknowledgement leaves the status alone.
OUTCOMES = {
    "acknowledged": ("Acknowledgement, still awaiting an outcome", None),
    "deleted": ("Confirmed deletion", "Deleted"),
    "suppressed": ("Confirmed suppression or opt-out", "Suppressed"),
    "no_data": ("No data held", "No data held"),
    "refused": ("Request refused", "Refused"),
    "action_needed": ("The organisation needs something from you", "Action needed"),
}
OPEN_STATUSES = ("Sent", "Action needed", "Awaiting email confirmation", "Confirmation link failed")
STATUS_GROUPS = {
    "draft": "Drafts",
    "action": "Needs your action",
    "queued": "Queued to send",
    "pending": "Awaiting broker reply",
    "resolved": "Resolved",
    "refused": "Refused",
}


MAIL_PROVIDERS = {
    "gmail": (
        "Gmail", "smtp.gmail.com", 465, "tls", "imap.gmail.com",
        "Enable 2-Step Verification, then create an app password for Shutline.",
        "https://support.google.com/mail/answer/185833?hl=en-GB",
    ),
    "icloud": (
        "iCloud Mail", "smtp.mail.me.com", 587, "starttls", "imap.mail.me.com",
        "In your Apple Account, open Sign-In and Security → App-Specific Passwords and generate one for Shutline.",
        "https://support.apple.com/en-gb/102654",
    ),
    "yahoo": (
        "Yahoo Mail", "smtp.mail.yahoo.com", 465, "tls", "imap.mail.yahoo.com",
        "In Yahoo Account Security, go to External connections and select Create app password.",
        "https://help.yahoo.com/kb/account/sln15241.html",
    ),
    "fastmail": (
        "Fastmail", "smtp.fastmail.com", 465, "tls", "imap.fastmail.com",
        "Create a Mail app password in Settings → Privacy & Security. Use your Fastmail login address.",
        "https://www.fastmail.help/hc/en-us/articles/360058752854-App-passwords",
    ),
}


PROFILE_FIELDS = ("first_name", "last_name", "email", "region")


def read_profile(db):
    row = db.execute("SELECT details FROM profile WHERE id = 1").fetchone()
    return json.loads(row[0]) if row else {}


def save_profile(db, fields):
    profile = {key: fields[key][0].strip() for key in PROFILE_FIELDS}
    if any(not value or len(value) > 254 or any(ord(c) < 32 for c in value) for value in profile.values()):
        raise ValueError
    profile["email"] = address(profile["email"])
    region = profile["region"].upper()
    if len(region) != 2 or not region.isascii() or not region.isalpha():
        raise ValueError
    profile["region"] = region
    db.execute("INSERT OR REPLACE INTO profile (id, details) VALUES (1, ?)", (json.dumps(profile),))


def smtp_options():
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db:
        row = db.execute("SELECT settings FROM mail_settings WHERE id = 1").fetchone()
    return json.loads(row[0]) if row else SMTP_OPTIONS


def save_mail_settings(fields):
    current = smtp_options()
    settings = {
        key: fields[key][0].strip()
        for key in ("smtp_host", "smtp_security", "smtp_sender", "smtp_username", "smtp_password")
        if key in fields
    }
    host = settings.get("smtp_host", "")
    port = int(fields["smtp_port"][0])
    if not host or len(host) > 253 or any(c.isspace() for c in host) or not 1 <= port <= 65535:
        raise ValueError
    if settings.get("smtp_security") not in ("tls", "starttls"):
        raise ValueError
    settings["smtp_port"] = port
    settings["smtp_sender"] = address(settings.get("smtp_sender", ""))
    settings.setdefault("smtp_username", "")
    settings["smtp_enabled"] = True
    connection_fields = ("smtp_host", "smtp_port", "smtp_security", "smtp_username")
    if not settings.get("smtp_password") and all(settings[k] == current.get(k, "") for k in connection_fields):
        settings["smtp_password"] = current.get("smtp_password", "")
    if settings["smtp_username"] and not settings.get("smtp_password"):
        raise ValueError
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        db.execute("INSERT OR REPLACE INTO mail_settings VALUES (1, ?)", (json.dumps(settings),))


def disconnect_mail():
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        db.execute("INSERT OR REPLACE INTO mail_settings VALUES (1, ?)", ('{"smtp_enabled":false}',))



def address(value):
    parsed = Address(addr_spec=value)
    if not parsed.username or not parsed.domain:
        raise ValueError("A complete email address is required.")
    return parsed.addr_spec


def send_email(options, recipient, subject, body, message_id=None):
    if not options.get("smtp_enabled") or not options.get("smtp_host"):
        raise ValueError("Enable and configure SMTP in the Shutline app configuration.")
    sender = address(options.get("smtp_sender", ""))
    recipient = address(recipient)
    security = options["smtp_security"]
    if security not in ("tls", "starttls"):
        raise ValueError("Use TLS or STARTTLS.")
    context = ssl.create_default_context()
    host, port = options["smtp_host"], options["smtp_port"]
    if security == "tls":
        connection = smtplib.SMTP_SSL(host, port, timeout=10, context=context)
    else:
        connection = smtplib.SMTP(host, port, timeout=10)
    try:
        if security == "starttls":
            connection.starttls(context=context)
        if options.get("smtp_username"):
            connection.login(options["smtp_username"], options.get("smtp_password", ""))
        message = EmailMessage()
        message["From"] = sender
        message["To"] = recipient
        message["Subject"] = subject
        if message_id:
            message["Message-ID"] = message_id
        message.set_content(body)
        connection.send_message(message)
    finally:
        connection.close()


def connect_provider(provider, email, password):
    _, smtp_host, smtp_port, security, imap_host, _, _ = MAIL_PROVIDERS[provider]
    email = address(email.strip())
    password = password.strip()
    if not password or len(password) > 512 or len(email) > 254:
        raise ValueError
    outgoing = {
        "smtp_enabled": True, "smtp_host": smtp_host, "smtp_port": smtp_port,
        "smtp_security": security, "smtp_sender": email, "smtp_username": email,
        "smtp_password": password,
    }
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        current = mailbox_settings(db)
        folder = current["folder"] if (current.get("host"), current.get("username")) == (imap_host, email) else "INBOX"
        incoming = {"host": imap_host, "port": 993, "username": email, "password": password, "folder": folder}
        db.execute("INSERT OR REPLACE INTO mail_settings VALUES (1, ?)", (json.dumps(outgoing),))
        db.execute("INSERT OR REPLACE INTO mailbox VALUES (1, ?)", (json.dumps(incoming),))


REPLY_LOCK = threading.Lock()
REPLY_HEADERS = "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO REFERENCES SUBJECT)])"


def mailbox_settings(db):
    row = db.execute("SELECT settings FROM mailbox WHERE id = 1").fetchone()
    return json.loads(row[0]) if row else {}


def save_mailbox(fields):
    host = fields["imap_host"][0].strip()
    folder = fields["imap_folder"][0].strip()
    username = fields["imap_username"][0].strip()
    port = int(fields["imap_port"][0])
    password = fields.get("imap_password", [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host) or not 1 <= port <= 65535:
        raise ValueError
    if not folder or len(folder) > 120 or not folder.isascii() or any(ord(c) < 32 for c in folder):
        raise ValueError
    if not username or len(username) > 254:
        raise ValueError
    settings = {"host": host, "folder": folder, "username": username, "port": port}
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        current = mailbox_settings(db)
        if not password and all(current.get(key) == settings[key] for key in ("host", "port", "username")):
            password = current.get("password", "")
        if not password:
            raise ValueError
        settings["password"] = password
        db.execute("INSERT OR REPLACE INTO mailbox VALUES (1, ?)", (json.dumps(settings),))


def triage_enabled(db):
    return db.execute("SELECT 1 FROM triage_settings WHERE enabled = 1").fetchone() is not None


def fetch_reply_text(mailbox, uid):
    """Read the text of one matched reply. Attachments and other parts are never requested."""
    status, rows = mailbox.uid("fetch", uid, "(BODYSTRUCTURE)")
    if status != "OK":
        raise imaplib.IMAP4.error("Could not read the reply structure.")
    raw = b""
    for row in rows:
        if isinstance(row, tuple):
            literal = row[1].replace(b"\\", b"\\\\").replace(b'"', b'\\"')
            raw += re.sub(rb"\{\d+\}$", b"", row[0]) + b'"' + literal + b'"'
        elif row:
            raw += row
    marker = re.search(rb"BODYSTRUCTURE ", raw, re.I)
    if not marker:
        return None
    parts = list(triage.text_parts(triage.parse_structure(raw[marker.end():])))
    chosen = [part for part in parts if part[1] == "plain"] or parts[:1]
    if not chosen or sum(part[4] for part in chosen) > triage.MAX_PART_BYTES:
        return None
    texts = []
    for section, subtype, charset, encoding, _ in chosen:
        status, rows = mailbox.uid("fetch", uid, f"(BODY.PEEK[{section}])")
        body = next((row[1] for row in rows if isinstance(row, tuple)), None)
        if status != "OK" or body is None:
            raise imaplib.IMAP4.error("Could not read the reply text.")
        texts.append(triage.decode_part(body, subtype, charset, encoding))
    return "\n\n".join(texts)


def suggest_outcomes(mailbox, matched):
    """Return review suggestions. The reply text is dropped as soon as it is classified."""
    results = []
    for case_id, key, uid in matched[-20:]:
        try:
            suggestion = triage.suggest(fetch_reply_text(mailbox, uid) or "")
        except (imaplib.IMAP4.abort, OSError):
            break  # The connection is gone. Unread replies are tried again on the next check.
        except (imaplib.IMAP4.error, ValueError, IndexError, TypeError, AttributeError):
            suggestion = None
        state = "pending" if suggestion else "unclear"
        results.append((json.dumps(suggestion) if suggestion else None, state, case_id, key))
    return results


def settle_suggestions(db, case_id, up_to=None):
    """Forget the quotes once a person has dealt with them."""
    db.execute(
        """UPDATE replies SET suggestion = NULL, triage_state = 'reviewed'
           WHERE case_id = ? AND triage_state IS NOT NULL AND rowid <= COALESCE(?, rowid)""",
        (case_id, up_to),
    )


def review_suggestion(reply_id, accept):
    """Apply a suggestion the user approved. Only an open case can change status."""
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT r.case_id, r.suggestion, c.status FROM replies r JOIN cases c ON c.id = r.case_id
               WHERE r.rowid = ? AND r.triage_state = 'pending'""", (reply_id,)
        ).fetchone()
        if row is None:
            return None
        case_id, suggestion, status = row
        if accept:
            target = OUTCOMES[json.loads(suggestion)["outcome"]][1]
            if target and status in OPEN_STATUSES:
                db.execute("UPDATE cases SET status = ? WHERE id = ?", (target, case_id))
            settle_suggestions(db, case_id, reply_id)
        else:
            db.execute("UPDATE replies SET suggestion = NULL, triage_state = 'reviewed' WHERE rowid = ?", (reply_id,))
        return case_id


def set_triage(enabled):
    with REPLY_LOCK, closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        db.execute("INSERT OR REPLACE INTO triage_settings VALUES (1, ?)", (int(enabled),))
        if not enabled:
            db.execute("UPDATE replies SET suggestion = NULL, triage_state = NULL WHERE triage_state != 'reviewed'")


def sync_replies(check_connection=False):
    with REPLY_LOCK, closing(sqlite3.connect(DATA / "cases.sqlite3")) as db:
        settings = mailbox_settings(db)
        if not settings:
            return 0
        known = dict(db.execute(
            "SELECT message_id, case_id FROM deliveries WHERE message_id IS NOT NULL AND state = 'accepted'"
        ))
        if not known and not check_connection:
            return 0
        found, uids, suggestions = [], {}, []
        context = ssl.create_default_context()
        with imaplib.IMAP4_SSL(settings["host"], settings["port"], ssl_context=context, timeout=10) as mailbox:
            mailbox.login(settings["username"], settings["password"])
            folder = settings["folder"].replace(chr(92), chr(92) * 2).replace('"', chr(92) + '"')
            status, _ = mailbox.select(f'"{folder}"', readonly=True)
            if status != "OK":
                raise imaplib.IMAP4.error("Could not open the configured folder.")
            if not known:
                return 0
            status, ids = mailbox.uid("search", None, "ALL")
            if status != "OK":
                raise imaplib.IMAP4.error("Could not search the configured folder.")
            recent = ids[0].split()[-100:]
            if not recent:
                return 0
            status, rows = mailbox.uid("fetch", b",".join(recent).decode("ascii"), REPLY_HEADERS)
            if status != "OK":
                raise imaplib.IMAP4.error("Could not read reply headers.")
            parser = BytesHeaderParser(policy=default)
            for index, row in enumerate(rows):
                if not isinstance(row, tuple) or not isinstance(row[1], bytes):
                    continue
                raw = row[1]
                header = parser.parsebytes(raw)
                candidates = re.findall(r"<[^<>\s]+>", str(header.get("In-Reply-To", "")))
                candidates.extend(reversed(re.findall(r"<[^<>\s]+>", str(header.get("References", "")))))
                case_id = next((known[ref] for ref in candidates if ref in known), None)
                if case_id is not None:
                    key = str(header.get("Message-ID") or hashlib.sha256(raw).hexdigest())
                    found.append((case_id, key, str(header.get("Subject", ""))[:240]))
                    # A server may send the UID before or after the header text.
                    trailer = rows[index + 1] if index + 1 < len(rows) and isinstance(rows[index + 1], bytes) else b""
                    uid = re.search(rb"\bUID (\d+)", row[0]) or re.search(rb"\bUID (\d+)", trailer)
                    if uid:
                        uids[case_id, key] = uid[1].decode("ascii")
            if uids and triage_enabled(db):
                settled = set(db.execute("SELECT case_id, message_key FROM replies WHERE triage_state IS NOT NULL"))
                still_open = {row[0] for row in db.execute(
                    f"SELECT id FROM cases WHERE status IN ({','.join('?' * len(OPEN_STATUSES))})", OPEN_STATUSES
                )}
                suggestions = suggest_outcomes(mailbox, [
                    (*reply, uid) for reply, uid in uids.items() if reply not in settled and reply[0] in still_open
                ])
        with db:
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO replies (case_id, message_key, subject) VALUES (?, ?, ?)", found)
            new = db.total_changes - before
            db.executemany(
                """UPDATE replies SET suggestion = ?, triage_state = ?
                   WHERE case_id = ? AND message_key = ? AND triage_state IS NULL""", suggestions
            )
            return new


def poll_replies():
    while True:
        threading.Event().wait(900)
        try:
            sync_replies()
        except (imaplib.IMAP4.error, OSError, UnicodeError):
            # The manual check reports connectivity errors without exposing credentials.
            continue


def batch_snapshot(broker, profile, options):
    if not options.get("smtp_enabled") or not options.get("smtp_host"):
        raise ValueError
    if not broker.get("email") or profile.get("region") not in broker["regions"]:
        raise ValueError
    body = broker["email_template"].format_map(profile)
    sender = address(options.get("smtp_sender", ""))
    recipient = address(broker["email"])
    payload = json.dumps([broker["id"], sender, recipient, SUBJECT, body], ensure_ascii=False)
    signature = hmac.digest(TOKEN.encode(), payload.encode(), "sha256").hex()
    return sender, recipient, body, signature


def queue_batch(selections):
    options = smtp_options()
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        profile = read_profile(db)
        for selection in dict.fromkeys(selections):
            broker_id, signature = selection.split(":", 1)
            broker = BROKERS[broker_id]
            sender, recipient, body, expected = batch_snapshot(broker, profile, options)
            if not secrets.compare_digest(signature, expected):
                raise ValueError
            rows = db.execute(
                """SELECT c.id, c.status, d.case_id FROM cases c
                   LEFT JOIN deliveries d ON d.case_id = c.id
                   WHERE c.broker_id = ? ORDER BY c.id""", (broker_id,)
            ).fetchall()
            if any(delivery is not None or status not in ("Draft", "Archived") for _, status, delivery in rows):
                continue
            draft = next((case_id for case_id, status, _ in rows if status == "Draft"), None)
            case_id = draft or db.execute(
                "INSERT INTO cases (company, email, broker_id) VALUES (?, ?, ?)",
                (broker["name"], recipient, broker_id),
            ).lastrowid
            db.execute("UPDATE cases SET status = 'Queued', email = ? WHERE id = ?", (recipient, case_id))
            db.execute("INSERT INTO send_queue VALUES (?, ?, ?, ?)", (case_id, sender, recipient, body))


def drain_one():
    options = smtp_options()
    if not options.get("smtp_enabled") or not options.get("smtp_host"):
        return
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT case_id, sender, recipient, body FROM send_queue ORDER BY case_id LIMIT 1").fetchone()
        if row is None:
            return
        case_id, sender, recipient, body = row
        if sender != options.get("smtp_sender"):
            db.execute("UPDATE cases SET status = 'Delivery needs review' WHERE id = ?", (case_id,))
            db.execute("DELETE FROM send_queue WHERE case_id = ?", (case_id,))
            return
        message_id = make_msgid(domain=sender.rsplit("@", 1)[1])
        db.execute("INSERT INTO deliveries (case_id, state, message_id) VALUES (?, 'review', ?)", (case_id, message_id))
        db.execute("DELETE FROM send_queue WHERE case_id = ?", (case_id,))
    status = "Delivery needs review"
    try:
        send_email(options, recipient, SUBJECT, body, message_id)
        status = "Sent"
    except (OSError, ValueError):
        pass
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        if status == "Sent":
            db.execute("UPDATE deliveries SET state = 'accepted' WHERE case_id = ?", (case_id,))
        db.execute("UPDATE cases SET status = ? WHERE id = ?", (status, case_id))


def poll_send_queue():
    while True:
        try:
            drain_one()
        except sqlite3.Error:
            # A claimed request stays on record for review if SMTP delivery is uncertain.
            pass
        threading.Event().wait(30)


def page(content):
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Shutline</title>
<link rel="stylesheet" href="./dashboard.css">
</head>
<body><main><header><img src="./icon.png" alt="" width="48" height="48">
<h1>Shutline</h1></header>{content}</main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def authorised(self):
        if self.client_address[0] == INGRESS_PROXY:
            return True
        self.send_error(403)
        return False

    def render(self, content, status=200):
        body = page(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def directory(self, profile):
        escape = html.escape
        region = parse_qs(urlsplit(self.path).query).get("region", [profile.get("region", "GB")])[0].upper()
        cards = []
        for broker in BROKERS.values():
            if region not in broker["regions"]:
                continue
            email_action = ""
            if broker.get("email"):
                if profile.get("region") in broker["regions"]:
                    email_action = '<button name="prepare_email" value="yes">Prepare email request</button>'
                else:
                    email_action = "<p>Save a profile for this country to prepare an email request.</p>"
            cards.append(f'''<article><strong>{escape(broker["name"])}</strong>
<p>{escape(broker["listing_type"])} · {escape(broker["guidance"])}</p>
<p><a href="{escape(broker["route"])}" target="_blank" rel="noopener noreferrer">Open official request route</a>
 · <a href="{escape(broker["source"])}" target="_blank" rel="noopener noreferrer">Source</a>
 · Checked {escape(broker["checked"])}</p>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<input type="hidden" name="broker" value="{escape(broker["id"])}">
<div class="actions"><button>Track form request</button>{email_action}</div></form></article>''')
        results = "".join(cards) or "<p>No verified entries for this country yet. You can add a case manually below.</p>"
        return f'''<h2>Broker directory</h2>
<p><a href="?view=batch">Preview requests for your country</a></p>
<form method="get"><label>Country code <input name="region" value="{escape(region)}"
 required pattern="[A-Za-z]{{2}}" maxlength="2" title="Two-letter country code, for example GB"></label>
<button>Show brokers</button></form>{results}'''

    def batch_preview(self, profile, smtp, cases):
        escape = html.escape
        if not profile:
            return '<section class="panel"><h2>Batch preview</h2><p><a href="./#profile-settings">Save your removal profile</a> to preview requests.</p></section>'
        existing = {}
        for case_id, _, _, status, _, broker_id, _ in reversed(cases):
            if broker_id and status != "Archived":
                existing[broker_id] = (case_id, status)
        cards = []
        selectable = False
        sender = smtp.get("smtp_sender", "") if smtp.get("smtp_enabled") else ""
        for broker in BROKERS.values():
            if profile["region"] not in broker["regions"]:
                continue
            if broker.get("email"):
                body = escape(broker["email_template"].format_map(profile))
                from_line = f'<p><strong>SMTP sender</strong> {escape(sender)}</p>' if sender else ""
                case = existing.get(broker["id"])
                if case:
                    action = f'<p><a href="./#case-{case[0]}">Open existing case</a> · {escape(case[1])}</p>'
                else:
                    action = f'''<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<input type="hidden" name="broker" value="{escape(broker["id"])}">
<button name="prepare_email" value="yes">Prepare email draft</button></form>'''
                if sender and (not case or case[1] == "Draft"):
                    _, _, _, signature = batch_snapshot(broker, profile, smtp)
                    selectable = True
                    action += f'<p><label><input type="checkbox" form="approve-batch" name="batch_broker" value="{escape(broker["id"])}:{signature}"> Include in batch</label></p>'
                route = f'''<p><strong>Email recipient</strong> {escape(broker["email"])}</p>
{from_line}<p><strong>Subject</strong> {escape(SUBJECT)}</p>
<details><summary>See exact message and personal details</summary>
<label>Draft message <textarea readonly>{body}</textarea></label></details>{action}'''
            else:
                form_fields = escape(broker.get("form_fields", "See the official request page for required fields."))
                route = f'''<p><strong>Manual form</strong> · {form_fields}</p>
<p><a href="{escape(broker["route"])}" target="_blank" rel="noopener noreferrer">Open official form</a></p>'''
            cards.append(f'''<article><h3>{escape(broker["name"])}</h3>
<p>{escape(broker.get("relevance", broker["guidance"]))}</p>{route}
<p><a href="{escape(broker["source"])}" target="_blank" rel="noopener noreferrer">Official source</a>
 · Checked {escape(broker["checked"])}</p></article>''')
        entries = "".join(cards) or "<p>No verified routes for your country yet.</p>"
        approval = ""
        if selectable:
            approval = f'''<form method="post" id="approve-batch"><input type="hidden" name="token" value="{TOKEN}">
<input type="hidden" name="batch_approve" value="yes">
<p>Choose the recipients above. Approval queues the exact messages shown for background sending.</p>
<button>Approve and queue selected emails</button></form>'''
        return f'''<section><h2>Batch preview · {escape(profile["region"])}</h2>
<p>These routes are relevant to your country. A directory entry is not evidence the organisation has your data.
Opening this preview does not create or send requests.</p>
<p><a href="./#directory">Back to broker directory</a></p>{entries}{approval}</section>'''

    def summary(self, cases):
        counts = Counter(case[3] for case in cases if case[3] != "Archived" and not case[6])
        groups = Counter()
        for status, count in counts.items():
            groups[STATUSES[status][0]] += count
        total = sum(counts.values())
        if not total:
            return '<section class="summary"><h2>Removal overview</h2><p>No requests tracked yet.</p></section>'
        rows = []
        for group, label in STATUS_GROUPS.items():
            count = groups[group]
            width = 100 * count / total
            rows.append(f'''<li class="{group}"><div class="chart-label"><span>{label}</span><strong>{count}</strong></div>
<div class="chart-track" aria-hidden="true"><span class="chart-fill" style="width: {width:.2f}%"></span></div></li>''')
        return f'''<section class="summary"><div class="summary-header"><h2>Removal overview</h2>
<p>{total} tracked {'case' if total == 1 else 'cases'}</p></div>
<ul class="status-chart" aria-label="Cases by current stage">{''.join(rows)}</ul>
<dl class="outcome-list"><div><dt>Deleted</dt><dd>{counts['Deleted']}</dd></div>
<div><dt>Suppressed</dt><dd>{counts['Suppressed']}</dd></div>
<div><dt>No data held</dt><dd>{counts['No data held']}</dd></div></dl>
<p>Based on the outcomes you record for tracked requests.</p></section>'''

    def profile_form(self, profile):
        escape = html.escape
        fields = (
            ("first_name", "First name", "text", "given-name", 254),
            ("last_name", "Last name", "text", "family-name", 254),
            ("email", "Email", "email", "email", 254),
            ("region", "Country code (e.g. GB)", "text", "country", 2),
        )
        inputs = "".join(
            f'<label>{label} <input name="{key}" type="{kind}" autocomplete="{autocomplete}" '
            f'value="{escape(profile.get(key, ""))}" maxlength="{length}" required></label>'
            for key, label, kind, autocomplete, length in fields
        )
        clear = ""
        if profile:
            clear = f'''<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<button name="profile_action" value="clear">Clear saved profile</button></form>'''
        return f'''<details class="panel" id="profile-settings"><summary>Removal profile</summary>
<p>Saved on this Home Assistant device. Review which details appear in each draft before sending.</p>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<div class="field-grid">{inputs}</div><button name="profile_action" value="save">Save profile</button></form>{clear}</details>'''

    def dashboard(self):
        escape = html.escape
        smtp = smtp_options()
        with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db:
            profile = read_profile(db)
            mailbox = mailbox_settings(db)
            replies = {
                case_id: (count, subject)
                for case_id, count, subject in db.execute(
                    """SELECT r.case_id, COUNT(*), (SELECT subject FROM replies latest
                       WHERE latest.case_id = r.case_id ORDER BY latest.rowid DESC LIMIT 1)
                       FROM replies r GROUP BY r.case_id"""
                )
            }
            suggestions = {}
            for reply_id, case_id, state, suggestion in db.execute(
                """SELECT rowid, case_id, triage_state, suggestion FROM replies
                   WHERE triage_state IN ('pending', 'unclear') ORDER BY rowid DESC"""
            ):
                suggestions.setdefault(case_id, []).append((reply_id, state, suggestion))
            use_triage = triage_enabled(db)
            attempts = dict(db.execute("SELECT case_id, state FROM deliveries"))
            cases = db.execute("SELECT id, company, email, status, request_url, broker_id, is_test FROM cases ORDER BY id DESC").fetchall()
        selected_case = parse_qs(urlsplit(self.path).query).get("review", [""])[0]
        if parse_qs(urlsplit(self.path).query).get("view") == ["batch"]:
            return self.batch_preview(profile, smtp, cases)
        items = []
        for case_id, company, email, status, request_url, broker_id, is_test in cases:
            broker = BROKERS.get(broker_id, {})
            subject = TEST_SUBJECT if is_test else SUBJECT
            request_body = TEST_BODY if is_test else REQUEST_BODY
            if profile and broker.get("email_template") and profile.get("region") in broker["regions"]:
                request_body = broker["email_template"].format_map(profile)
            link = "mailto:" + quote(email, safe="@") + "?" + urlencode(
                {"subject": subject, "body": request_body}, quote_via=quote
            )
            options = "".join(
                f'<option{" selected" if value == status else ""}>{value}</option>' for value in STATUSES if value not in ("Queued", "Delivery needs review") or value == status
            )
            if status == "Queued":
                action = ""
            elif request_url:
                action = f'<a href="{escape(request_url)}" target="_blank" rel="noopener noreferrer">Open official request route</a>'
            elif status == "Action needed" and broker:
                action = f'<a href="{escape(broker["route"])}" target="_blank" rel="noopener noreferrer">Open official request route</a>'
            else:
                action = f'<a href="{escape(link)}">Open email draft</a>'
            review = ""
            if attempts.get(case_id) == "review":
                review = "<p>SMTP delivery is unverified. Check with your provider before sending again.</p>"
            elif attempts.get(case_id) == "accepted":
                review = "<p>Your SMTP provider accepted this request.</p>"
            elif email and not request_url and status == "Draft":
                opened = " open" if selected_case == str(case_id) else ""
                send_control = f'''<p><a href="{escape(link)}">Open in your email app</a> · <a href="#settings">Set up SMTP</a></p>'''
                message = f'<label>Message <textarea readonly>{escape(request_body)}</textarea></label>'
                if smtp.get("smtp_enabled"):
                    send_control = f'''<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<input type="hidden" name="send_case" value="{case_id}">
<label>Message <textarea name="body" required maxlength="2000">{escape(request_body)}</textarea></label>
<button>Send this request</button></form>'''
                    message = ""
                review = f'''<details id="preview-{case_id}"{opened}><summary>Review email request</summary>
<p>To {escape(email)}</p><p>Subject: {subject}</p>
{message}{send_control}</details>'''
            if is_test and status == "Sent" and not replies.get(case_id):
                review += "<p>Waiting for a reply to the test email.</p>"
            if replies.get(case_id):
                count, subject = replies[case_id]
                review += f'<p>{count} matched email repl{"y" if count == 1 else "ies"}. Check your mailbox for the outcome.</p>'
                if subject:
                    review += f'<p>Latest reply: {escape(subject)}</p>'
                if status in OPEN_STATUSES:
                    review += self.suggestion_cards(suggestions.get(case_id, []), status)
            group, guidance = STATUSES[status]
            if status == "Confirmation link failed" and request_url == BROKERS["192-uk"]["route"]:
                action += ' · <a href="https://www.192.com/help/contact/" target="_blank" rel="noopener noreferrer">Contact 192.com</a>'
            status_form = f'''<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<input type="hidden" name="id" value="{case_id}">
<div class="actions"><label>Status <select name="status">{options}</select></label>
<button>Save status</button></div></form>'''
            if status == "Queued":
                status_form = f'''<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<button name="cancel_queued" value="{case_id}">Cancel queued email</button></form>'''
            items.append(f'''<article id="case-{case_id}"><div class="case-heading"><h3>{escape(company)}</h3>
<span class="badge {group}">{escape(status)}</span></div>
<p class="case-status">{escape(guidance)}</p>
<p>{escape(email)} {action}</p>
{review}{status_form}</article>''')
        query = parse_qs(urlsplit(self.path).query)
        check_result = query.get("reply_check", [""])[0]
        notice = ""
        if re.fullmatch(r"[0-9]{1,3}", check_result):
            count = int(check_result)
            notice = f'<p role="status">Found {count} new matched {"reply" if count == 1 else "replies"}.</p>'
        reply_panel = self.replies_panel(mailbox, smtp, cases, replies, notice, suggestions)
        show_replies_first = bool(notice)
        mail_setup = parse_qs(urlsplit(self.path).query).get("mail_setup", [""])[0]
        setup_notice = '<p class="panel" role="status">Mail settings saved. Send an SMTP test and check the reply mailbox below.</p>' if mail_setup == "saved" else ""

        batch_notice = '<p role="status">Selected requests added to the background queue.</p>' if query.get("batch_queued") == ["yes"] else ""
        setup_links = []
        if not profile:
            setup_links.append('<a href="#profile-settings" data-open-panel>Add your removal profile</a>')
        if not smtp.get("smtp_enabled") or not mailbox:
            setup_links.append('<a href="#provider-settings" data-open-panel>Connect your email</a>')
        setup = f'<section class="panel"><h2>Set up Shutline</h2><div class="actions">{"".join(setup_links)}</div></section>' if setup_links else ""
        return f'''<nav aria-label="Shutline sections"><a href="#requests">Requests</a>
<a href="#directory">Broker directory</a><a href="#replies">Replies</a><a href="#settings">Settings</a></nav>
{reply_panel if show_replies_first else ""}
{setup}
{self.summary(cases)}
<div class="dashboard-grid">
<section id="requests"><h2>Removal cases</h2>{batch_notice}{''.join(items) or '<p class="panel">No cases yet.</p>'}
<details class="panel"><summary>Add an organisation</summary>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<div class="field-grid"><label>Organisation <input name="company" required maxlength="120"></label>
<label>Privacy email <input name="email" type="email" required maxlength="254"></label></div>
<button>Save case</button></form></details></section>
<section id="directory">{self.directory(profile)}</section>
</div>
{"" if show_replies_first else reply_panel}
<section id="settings"><h2>Settings</h2>{setup_notice}{self.profile_form(profile)}{self.provider_form()}{self.mail_form(smtp)}{self.reply_form(mailbox, use_triage)}
<details class="panel"><summary>VPN</summary>
<p><a href="https://github.com/hassio-addons/app-tailscale" target="_blank" rel="noopener noreferrer">Set up the Tailscale exit node</a></p></details></section>'''

    def suggestion_cards(self, suggestions, status):
        """Show quotes as plain text. Links in a reply are never made clickable."""
        escape = html.escape
        cards = []
        for index, (reply_id, state, stored) in enumerate(suggestions):
            if state == "unclear":
                if index == 0:
                    cards.append("<p>The latest reply has no clear outcome. Read it in your mailbox and set the status below.</p>")
                continue
            suggestion = json.loads(stored)
            label, target = OUTCOMES[suggestion["outcome"]]
            accept = f"Change status to {target}" if target and target != status else f"Keep status as {status}"
            details = ""
            if suggestion["asks_details"]:
                details = "<p>This reply mentions providing details. Shutline has not sent any. Check what is needed before you share anything.</p>"
            cards.append(f'''<div class="suggestion"><p><strong>Suggested outcome: {escape(label)}</strong></p>
<blockquote>{escape(suggestion["quote"])}</blockquote>{details}
<p class="muted">Matched by simple rules on this device. Check the full reply in your mailbox before you decide.</p>
<form method="post" class="actions"><input type="hidden" name="token" value="{TOKEN}">
<button name="triage_accept" value="{reply_id}">{escape(accept)}</button>
<button name="triage_dismiss" value="{reply_id}">Dismiss suggestion</button></form></div>''')
        return "".join(cards)

    def replies_panel(self, mailbox, smtp, cases, replies, notice, suggestions):
        escape = html.escape
        to_review = {
            case[0] for case in cases if case[3] in OPEN_STATUSES
            and any(state == "pending" for _, state, _ in suggestions.get(case[0], []))
        }
        items = "".join(
            f'<li><a href="#case-{case[0]}">{escape(case[1])}</a> · {replies[case[0]][0]} '
            f'matched · {escape(replies[case[0]][1])}{" · <strong>Suggestion to review</strong>" if case[0] in to_review else ""}</li>'
            for case in cases if case[0] in replies
        )
        result = f"<ul>{items}</ul>" if items else "<p>No matched replies yet.</p>"
        check = ""
        if mailbox:
            check = f'''<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<button name="imap_action" value="check">Check for replies</button></form>'''
        else:
            check = '<p><a href="#settings">Set up reply matching</a> to check your mailbox.</p>'
        test = ""
        if mailbox and smtp.get("smtp_enabled"):
            test = f'''<details><summary>Test reply matching</summary>
<p>Use a second email address you control. Send the test, reply in the same email thread, then check for replies here.</p>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<label>Second email address <input type="email" name="reply_test_recipient" required maxlength="254"></label>
<button>Prepare reply test</button></form></details>'''
        return f'''<section id="replies" class="panel"><h2>Replies</h2>{notice}{result}{check}{test}</section>'''

    def provider_form(self):
        choices = "".join(
            f'<option value="{key}">{html.escape(values[0])}</option>'
            for key, values in MAIL_PROVIDERS.items()
        )
        instructions = "".join(
            f'<div data-provider-help="{key}" hidden><p>{html.escape(values[5])} '
            f'<a href="{values[6]}" target="_blank" rel="noopener noreferrer">Provider instructions</a></p>'
            f'<p class="muted">SMTP {values[1]}:{values[2]} · IMAP {values[4]}:993</p></div>'
            for key, values in MAIL_PROVIDERS.items()
        )
        return f'''<details class="panel" id="provider-settings"><summary>Connect a mail account</summary>
<form method="post" id="provider-form" class="provider-form">
<input type="hidden" name="token" value="{TOKEN}">
<label>Mail provider <select name="mail_provider" id="provider-select" required>
<option value="">Choose your provider</option>{choices}<option value="manual">Other / manual</option>
</select></label>
<div class="provider-help" aria-live="polite">{instructions}
<p data-provider-help="manual" hidden>Use your provider’s server details. <a href="#mail-settings" data-open-panel>Set up SMTP manually</a>
or <a href="#imap-settings" data-open-panel>set up IMAP manually</a>.</p></div>
<fieldset id="provider-credentials" hidden disabled>
<legend>Mailbox credentials</legend>
<div class="field-grid"><label>Email address <input name="provider_email" type="email" autocomplete="email" required></label>
<label>App password <input name="provider_password" type="password" autocomplete="new-password" required></label></div>
<div class="actions"><button>Save sending and reply settings</button></div>
</fieldset></form>
<script>
const providerSelect = document.getElementById("provider-select");
const providerCredentials = document.getElementById("provider-credentials");
function showProvider() {{
    const value = providerSelect.value;
    providerCredentials.hidden = providerCredentials.disabled = !value || value === "manual";
    document.querySelectorAll("[data-provider-help]").forEach(item => {{
        item.hidden = item.dataset.providerHelp !== value;
    }});
}}
providerSelect.addEventListener("change", showProvider);
showProvider();
document.querySelectorAll("[data-open-panel]").forEach(link => {{
    link.addEventListener("click", () => {{
        const panel = document.querySelector(link.getAttribute("href"));
        if (panel) panel.open = true;
    }});
}});
</script></details>'''

    def mail_form(self, smtp):
        escape = html.escape
        sender = escape(smtp.get("smtp_sender", ""))
        enabled = smtp.get("smtp_enabled")
        security = smtp.get("smtp_security", "tls")
        test = ""
        if enabled:
            test = f'''<form method="post" class="actions"><input type="hidden" name="token" value="{TOKEN}">
<button name="test_smtp" value="yes">Send SMTP test</button>
<button name="mail_action" value="disconnect">Disconnect</button></form>'''
        return f'''<details class="panel" id="mail-settings"><summary>SMTP settings · {"Configured" if enabled else "Set up"}</summary>
<p>Use your own mail provider. Gmail and iCloud Mail use an app password.</p>
<form method="post" id="mail-form"><input type="hidden" name="token" value="{TOKEN}">
<div class="field-grid">
<label>Sender email <input name="smtp_sender" type="email" value="{sender}" required></label>
<label>SMTP username <input name="smtp_username" value="{escape(smtp.get("smtp_username", ""))}"></label>
<label>SMTP host <input name="smtp_host" value="{escape(smtp.get("smtp_host", ""))}" required></label>
<label>Port <input name="smtp_port" type="number" min="1" max="65535" value="{int(smtp.get("smtp_port", 465))}" required></label>
<label>Security <select name="smtp_security"><option value="tls" {"selected" if security == "tls" else ""}>TLS</option>
<option value="starttls" {"selected" if security == "starttls" else ""}>STARTTLS</option></select></label>
<label>App password <input name="smtp_password" type="password" autocomplete="new-password"
 placeholder="{"Leave blank to keep existing password" if smtp.get("smtp_password") else "Enter app password"}"></label>
</div><div class="actions"><button name="mail_action" value="save">Save email settings</button></div></form>{test}</details>'''

    def reply_form(self, mailbox, use_triage):
        escape = html.escape
        buttons = ""
        if mailbox:
            buttons = f'''<form method="post" class="actions"><input type="hidden" name="token" value="{TOKEN}">
<button name="imap_action" value="check">Check for replies</button>
<button name="imap_action" value="disconnect">Disconnect mailbox</button></form>
<h3>Suggested outcomes · {"On" if use_triage else "Off"}</h3>
<p>Reads the text of matched replies on this device and suggests an outcome for you to approve. No AI model is used.
Shutline keeps a short quote until you review it, and does not store the message. Attachments are not opened.</p>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<button name="triage_enabled" value="{"no" if use_triage else "yes"}">Turn {"off" if use_triage else "on"} suggested outcomes</button></form>'''
        return f'''<details class="panel" id="imap-settings"><summary>IMAP settings · {"Configured" if mailbox else "Set up"}</summary>
<p>Choose a dedicated mailbox or folder. Shutline checks the latest 100 message headers every 15 minutes.</p>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<div class="field-grid">
<label>IMAP host <input name="imap_host" value="{escape(mailbox.get("host", ""))}" required></label>
<label>IMAP TLS port <input name="imap_port" type="number" min="1" max="65535" value="{mailbox.get("port", 993)}" required></label>
<label>Mailbox username <input name="imap_username" value="{escape(mailbox.get("username", ""))}" required></label>
<label>Folder <input name="imap_folder" value="{escape(mailbox.get("folder", "INBOX"))}" required></label>
<label>App password <input name="imap_password" type="password" autocomplete="new-password"></label>
</div><button name="imap_action" value="save">Save reply settings</button></form>{buttons}</details>'''

    def do_GET(self):
        if not self.authorised():
            return
        if urlsplit(self.path).path.endswith("/dashboard.css"):
            css = Path(__file__).with_name("dashboard.css").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/css; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(css)
            return
        if urlsplit(self.path).path.endswith("/icon.png"):
            icon = Path(__file__).with_name("icon.png").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(icon)))
            self.end_headers()
            self.wfile.write(icon)
            return
        self.render(self.dashboard())

    def deliver_case(self, case_id, body):
        if not body.strip() or len(body) > 2000:
            raise ValueError
        options = smtp_options()
        if not options.get("smtp_enabled") or not options.get("smtp_host"):
            raise ValueError
        address(options.get("smtp_sender", ""))
        with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            case = db.execute(
                "SELECT email, broker_id, is_test FROM cases WHERE id = ? AND status = 'Draft' AND request_url IS NULL",
                (case_id,),
            ).fetchone()
            if not case or not case[0]:
                raise ValueError
            recipient = address(case[0])
            if case[1] and db.execute(
                """SELECT 1 FROM cases LEFT JOIN deliveries ON deliveries.case_id = cases.id
                   WHERE cases.broker_id = ? AND cases.id != ?
                   AND (cases.status IN ('Queued', 'Sent') OR deliveries.case_id IS NOT NULL)""",
                (case[1], case_id),
            ).fetchone():
                self.render('<p>Another request to this broker has already been sent or attempted.</p><p><a href="./#requests">Return to cases</a></p>', 409)
                return
            message_id = make_msgid(domain=address(options["smtp_sender"]).rsplit("@", 1)[1])
            claim = db.execute(
                "INSERT OR IGNORE INTO deliveries (case_id, state, message_id) VALUES (?, 'review', ?)",
                (case_id, message_id),
            )
            if not claim.rowcount:
                self.render('<p>An SMTP attempt already exists for this case. Check your provider before sending again.</p>', 409)
                return
        try:
            send_email(options, recipient, TEST_SUBJECT if case[2] else SUBJECT, body, message_id)
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPAuthenticationError,
                smtplib.SMTPSenderRefused, smtplib.SMTPConnectError, smtplib.SMTPDataError):
            with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
                db.execute("DELETE FROM deliveries WHERE case_id = ?", (case_id,))
            raise
        with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
            db.execute("UPDATE deliveries SET state = 'accepted' WHERE case_id = ?", (case_id,))
            db.execute("UPDATE cases SET status = 'Sent' WHERE id = ? AND status = 'Draft'", (case_id,))
        self.redirect(f"#case-{case_id}")

    def do_POST(self):
        if not self.authorised():
            return
        destination = ""
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 24576:
                raise ValueError
            fields = parse_qs(self.rfile.read(length).decode(), max_num_fields=12)
            if not secrets.compare_digest(fields["token"][0].encode(), TOKEN.encode()):
                self.send_error(403)
                return
            if "batch_approve" in fields:
                queue_batch(fields["batch_broker"])
                self.redirect("?batch_queued=yes#requests")
                return
            if "cancel_queued" in fields:
                case_id = int(fields["cancel_queued"][0])
                with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
                    if db.execute("DELETE FROM send_queue WHERE case_id = ?", (case_id,)).rowcount:
                        db.execute("UPDATE cases SET status = 'Draft' WHERE id = ?", (case_id,))
                self.redirect(f"#case-{case_id}")
                return
            if "triage_enabled" in fields:
                set_triage({"yes": True, "no": False}[fields["triage_enabled"][0]])
                self.redirect("#imap-settings")
                return
            if "triage_accept" in fields or "triage_dismiss" in fields:
                accept = "triage_accept" in fields
                case_id = review_suggestion(int(fields["triage_accept" if accept else "triage_dismiss"][0]), accept)
                self.redirect(f"#case-{case_id}" if case_id else "#requests")
                return
            if "mail_provider" in fields:
                connect_provider(fields["mail_provider"][0], fields["provider_email"][0], fields["provider_password"][0])
                self.redirect("?mail_setup=saved#settings")
                return
            if "reply_test_recipient" in fields:
                recipient = address(fields["reply_test_recipient"][0])
                smtp = smtp_options()
                if not smtp.get("smtp_enabled") or recipient.lower() == smtp.get("smtp_sender", "").lower():
                    self.render('<p>Use a second email address you control for this test.</p><p><a href="./#replies">Return to Replies</a></p>', 400)
                    return
                with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
                    if not mailbox_settings(db):
                        raise ValueError
                    db.execute("BEGIN IMMEDIATE")
                    row = db.execute(
                        "SELECT id FROM cases WHERE is_test = 1 AND email = ? AND status = 'Draft' ORDER BY id LIMIT 1",
                        (recipient,),
                    ).fetchone()
                    case_id = row[0] if row else db.execute(
                        "INSERT INTO cases (company, email, is_test) VALUES (?, ?, 1)",
                        ("Reply-matching test", recipient),
                    ).lastrowid
                self.redirect(f"?review={case_id}#preview-{case_id}")
                return
            if "imap_action" in fields:
                action = fields["imap_action"][0]
                if action == "save":
                    save_mailbox(fields)
                elif action == "disconnect":
                    with REPLY_LOCK, closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
                        db.execute("DELETE FROM mailbox")
                elif action == "check":
                    count = sync_replies(check_connection=True)
                    self.redirect(f"?reply_check={count}")
                    return
                else:
                    raise ValueError
                self.redirect("#settings")
                return
            if "mail_action" in fields:
                action = fields["mail_action"][0]
                if action == "save":
                    save_mail_settings(fields)
                elif action == "disconnect":
                    disconnect_mail()
                else:
                    raise ValueError
                self.redirect("#settings")
                return
            if "test_smtp" in fields:
                options = smtp_options()
                send_email(options, options.get("smtp_sender", ""), "Shutline SMTP test", "Your SMTP provider accepted this test email from Shutline.")
                self.render('<p>Your SMTP provider accepted the test email. Check your inbox.</p><p><a href="./">Return to Shutline</a></p>')
                return
            if "send_case" in fields:
                self.deliver_case(int(fields["send_case"][0]), fields["body"][0])
                return
            with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
                if "profile_action" in fields:
                    action = fields["profile_action"][0]
                    if action == "save":
                        save_profile(db, fields)
                    elif action == "clear":
                        db.execute("DELETE FROM profile WHERE id = 1")
                    else:
                        raise ValueError
                elif "id" in fields:
                    status = fields["status"][0]
                    if status not in STATUSES:
                        raise ValueError
                    if status in ("Queued", "Delivery needs review"):
                        raise ValueError
                    db.execute("UPDATE cases SET status = ? WHERE id = ? AND status != 'Queued'", (status, int(fields["id"][0])))
                    settle_suggestions(db, int(fields["id"][0]))
                elif "broker" in fields:
                    broker = BROKERS[fields["broker"][0]]
                    if "prepare_email" in fields:
                        profile = read_profile(db)
                        if not broker.get("email") or profile.get("region") not in broker["regions"]:
                            raise ValueError
                        db.execute("BEGIN IMMEDIATE")
                        existing = db.execute(
                            """SELECT id, status FROM cases WHERE broker_id = ? AND status != 'Archived'
                               ORDER BY CASE WHEN status = 'Draft' THEN 1 ELSE 0 END, id LIMIT 1""",
                            (broker["id"],),
                        ).fetchone()
                        if existing is None:
                            cursor = db.execute(
                                "INSERT INTO cases (company, email, broker_id) VALUES (?, ?, ?)",
                                (broker["name"], address(broker["email"]), broker["id"]),
                            )
                            existing = (cursor.lastrowid, "Draft")
                        case_id, status = existing
                        destination = f"?review={case_id}#preview-{case_id}" if status == "Draft" else f"#case-{case_id}"
                    else:
                        db.execute(
                            "INSERT INTO cases (company, email, status, request_url) VALUES (?, '', ?, ?)",
                            (broker["name"], "Action needed", broker["route"]),
                        )
                else:
                    company = fields["company"][0].strip()
                    email = fields["email"][0].strip()
                    email = address(email)
                    if not company or len(company) > 120 or len(email) > 254:
                        raise ValueError
                    db.execute("INSERT INTO cases (company, email) VALUES (?, ?)", (company, email))
        except (HeaderParseError, KeyError, ValueError):
            self.render('<p>Check the submitted details and return to the dashboard.</p>', 400)
            return
        except (imaplib.IMAP4.error, UnicodeError):
            self.render('<p>Could not check the mailbox. Verify the IMAP settings and folder.</p><p><a href="./#settings">Return to settings</a></p>', 502)
            return
        except OSError:
            if "imap_action" in fields:
                self.render('<p>Could not reach the IMAP server. Check the host and TLS port.</p><p><a href="./#settings">Return to settings</a></p>', 502)
                return
            self.render('<p>SMTP delivery failed or could not be confirmed. Check the configuration and delivery status.</p><p><a href="./">Return to Shutline</a></p>', 502)
            return
        self.redirect(destination)

    def redirect(self, fragment=""):
        self.send_response(303)
        self.send_header("Location", "./" + fragment)
        self.end_headers()


def initialise_database():
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS cases (
            id INTEGER PRIMARY KEY,
            company TEXT NOT NULL,
            email TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Draft'
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS send_queue (
            case_id INTEGER PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL, body TEXT NOT NULL
        )""")
        db.execute("CREATE TABLE IF NOT EXISTS deliveries (case_id INTEGER PRIMARY KEY, state TEXT NOT NULL)")
        if "message_id" not in {col[1] for col in db.execute("PRAGMA table_info(deliveries)")}:
            db.execute("ALTER TABLE deliveries ADD COLUMN message_id TEXT")
        db.execute("CREATE TABLE IF NOT EXISTS mailbox (id INTEGER PRIMARY KEY CHECK (id = 1), settings TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS replies (
            case_id INTEGER NOT NULL, message_key TEXT NOT NULL, subject TEXT NOT NULL,
            PRIMARY KEY (case_id, message_key)
        )""")
        reply_columns = {column[1] for column in db.execute("PRAGMA table_info(replies)")}
        for column in ("suggestion", "triage_state"):
            if column not in reply_columns:
                db.execute(f"ALTER TABLE replies ADD COLUMN {column} TEXT")
        db.execute("CREATE TABLE IF NOT EXISTS triage_settings (id INTEGER PRIMARY KEY CHECK (id = 1), enabled INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS mail_settings (id INTEGER PRIMARY KEY CHECK (id = 1), settings TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS profile (id INTEGER PRIMARY KEY CHECK (id = 1), details TEXT NOT NULL)")
        columns = {column[1] for column in db.execute("PRAGMA table_info(cases)")}
        if "request_url" not in columns:
            db.execute("ALTER TABLE cases ADD COLUMN request_url TEXT")
        if "is_test" not in columns:
            db.execute("ALTER TABLE cases ADD COLUMN is_test INTEGER NOT NULL DEFAULT 0")
        if "broker_id" not in columns:
            db.execute("ALTER TABLE cases ADD COLUMN broker_id TEXT")

        db.execute("""UPDATE cases SET status = 'Delivery needs review' WHERE status = 'Queued'
            AND id NOT IN (SELECT case_id FROM send_queue)""")


def main():
    if OPTIONS.exists():
        SMTP_OPTIONS.update(json.loads(OPTIONS.read_text(encoding="utf-8")))
    os.umask(0o077)
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    account = pwd.getpwnam("shutline")
    os.chown(DATA, account.pw_uid, account.pw_gid)
    os.chmod(DATA, 0o700)
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    initialise_database()
    threading.Thread(target=poll_send_queue, daemon=True).start()
    threading.Thread(target=poll_replies, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()


if __name__ == "__main__":
    main()
