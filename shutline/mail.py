"""Sending, connection tests and read-only reply matching."""

import hashlib
import imaplib
import json
import re
import smtplib
import ssl
import threading
import unicodedata
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from email.policy import default
from email.utils import parseaddr, parsedate_to_datetime

import directory
import store
import triage
from store import address

MAIL_PROVIDERS = {
    "gmail": {
        "name": "Gmail", "company": "Google", "smtp": ("smtp.gmail.com", 465, "tls"), "imap": "imap.gmail.com",
        "page": "https://myaccount.google.com/apppasswords",
        "help": "https://support.google.com/mail/answer/185833?hl=en-GB",
        "steps": (
            ("Open Google’s app password page", "Sign in if asked. 2-Step Verification must be on."),
            ("Create a password named “Shutline”", "Google shows 16 letters. Copy them."),
        ),
    },
    "icloud": {
        "name": "iCloud Mail", "company": "Apple", "smtp": ("smtp.mail.me.com", 587, "starttls"), "imap": "imap.mail.me.com",
        "page": "https://account.apple.com", "help": "https://support.apple.com/en-gb/102654",
        "steps": (
            ("Open your Apple Account page", "Sign in, then choose Sign-In and Security."),
            ("Choose App-Specific Passwords", "Create one named “Shutline” and copy it."),
        ),
    },
    "yahoo": {
        "name": "Yahoo Mail", "company": "Yahoo", "smtp": ("smtp.mail.yahoo.com", 465, "tls"), "imap": "imap.mail.yahoo.com",
        "page": "https://login.yahoo.com/account/security", "help": "https://help.yahoo.com/kb/account/sln15241.html",
        "steps": (
            ("Open Yahoo’s account security page", "Sign in, then find External connections."),
            ("Choose Create app password", "Name it “Shutline” and copy the password."),
        ),
    },
    "fastmail": {
        "name": "Fastmail", "company": "Fastmail", "smtp": ("smtp.fastmail.com", 465, "tls"), "imap": "imap.fastmail.com",
        "page": "https://app.fastmail.com/settings/security",
        "help": "https://www.fastmail.help/hc/en-us/articles/360058752854-App-passwords",
        "steps": (
            ("Open Fastmail’s privacy and security settings", "Sign in, then find App passwords."),
            ("Create a password for Mail", "Name it “Shutline” and copy the password."),
        ),
    },
}
REPLY_LOCK = threading.Lock()
REPLY_HEADERS = "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO REFERENCES SUBJECT FROM REPLY-TO DATE AUTHENTICATION-RESULTS)])"
# Subjects a help desk writes itself when it answers a privacy request.
ABOUT_REQUEST = re.compile(
    r"\byour (?:(?:privacy|data|personal|removal|deletion|erasure|opt[- ]?out) ){0,2}request\b|\bdata subject\b|\bopt[- ]?out\b|\berasure\b"
    r"|\b(?:privacy|data|removal|deletion|dsar) request\b", re.I)
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# Have I Been Pwned says that all its email comes from this address: https://haveibeenpwned.com/FAQs
BREACH_SENDER = "noreply@haveibeenpwned.com"
NOT_AN_ALERT = re.compile(r"\b(?:verify|verification|confirm|confirmation|sign[- ]?in|log[- ]?in|api key|receipt|invoice|unsubscribed?)\b", re.I)
BREACH_NAME = re.compile(r"\bin the (.{1,80}?) (?:data )?breach\b", re.I)
OPEN_STATUSES = ("Sent", "Action needed", "Awaiting email confirmation", "Confirmation link failed", "No reply")


class NotSent(Exception):
    """The provider definitely did not accept the message.

    kind: "auth" and "sender" need the user, "later" can be tried again, "rejected" is final.
    """

    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def _kind(code, final):
    return "later" if 400 <= code < 500 else final


def send_email(options, recipient, subject, body, message_id=None, reply_to=None):
    """Send one message. NotSent means it was not accepted. Any other error leaves delivery uncertain."""
    if not store.can_send(options):
        raise NotSent("auth")
    sender, recipient = address(options.get("smtp_sender", "")), address(recipient)
    security = options["smtp_security"]
    if security not in ("tls", "starttls"):
        raise ValueError("Use TLS or STARTTLS.")
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, recipient, subject
    if message_id:
        message["Message-ID"] = message_id
    if reply_to:
        message["In-Reply-To"] = message["References"] = reply_to
    message.set_content(body)
    context = ssl.create_default_context()
    connection = None
    try:
        try:
            host, port = options["smtp_host"], options["smtp_port"]
            if security == "tls":
                connection = smtplib.SMTP_SSL(host, port, timeout=10, context=context)
            else:
                connection = smtplib.SMTP(host, port, timeout=10)
                connection.starttls(context=context)
            if options.get("smtp_username"):
                connection.login(options["smtp_username"], options.get("smtp_password", ""))
        except smtplib.SMTPAuthenticationError as error:
            raise NotSent(_kind(error.smtp_code, "auth")) from error
        except (OSError, UnicodeError) as error:  # smtplib errors are OSErrors. Nothing has been sent yet.
            raise NotSent("later") from error
        try:
            connection.send_message(message)
        except smtplib.SMTPSenderRefused as error:
            raise NotSent(_kind(error.smtp_code, "sender")) from error
        except smtplib.SMTPRecipientsRefused as error:
            raise NotSent(_kind(next(iter(error.recipients.values()))[0], "rejected")) from error
        except smtplib.SMTPDataError as error:
            raise NotSent(_kind(error.smtp_code, "rejected")) from error
    finally:
        if connection is not None:
            connection.close()


def open_mailbox(settings):
    """Log in and select the folder read-only. The caller closes the connection."""
    mailbox = imaplib.IMAP4_SSL(settings["host"], settings["port"], ssl_context=ssl.create_default_context(), timeout=10)
    mailbox.login(settings["username"], settings["password"])
    folder = settings["folder"].replace(chr(92), chr(92) * 2).replace('"', chr(92) + '"')
    status, _ = mailbox.select(f'"{folder}"', readonly=True)
    if status != "OK":
        raise imaplib.IMAP4.error("Could not open the configured folder.")
    return mailbox


def test_sending(options):
    """Email the user's own address. Returns "ok" or a reason the pages can explain."""
    try:
        send_email(
            options, options["smtp_sender"], "Shutline is connected",
            "This is a test from Shutline. Your email can send removal requests. You can delete this message.",
        )
    except NotSent as error:
        return {"auth": "auth", "sender": "sender"}.get(error.kind, "network" if error.kind == "later" else "refused")
    except (OSError, ValueError):
        return "network"
    return "ok"


def test_replies(settings):
    try:
        with open_mailbox(settings):
            return "ok"
    except imaplib.IMAP4.abort:
        return "network"
    except imaplib.IMAP4.error as error:
        return "folder" if "folder" in str(error) else "auth"
    except (OSError, UnicodeError):
        return "network"


def provider_settings(provider, email, password, folder="INBOX"):
    """Settings for one of the built-in providers, not yet saved."""
    details = MAIL_PROVIDERS[provider]
    email, password = address(email.strip()), password.strip()
    if provider == "gmail":
        password = password.replace(" ", "").replace("\xa0", "")  # Google displays its app passwords in groups of four.
    if not password or len(password) > 512 or len(email) > 254:
        raise ValueError
    host, port, security = details["smtp"]
    outgoing = {
        "smtp_enabled": True, "smtp_host": host, "smtp_port": port, "smtp_security": security,
        "smtp_sender": email, "smtp_username": email, "smtp_password": password,
    }
    return outgoing, {"host": details["imap"], "port": 993, "username": email, "password": password, "folder": folder}


def provider_of(options):
    host = options.get("smtp_host")
    return next((key for key, details in MAIL_PROVIDERS.items() if details["smtp"][0] == host), "custom" if host else None)


def read_outgoing(fields, current):
    """Validate manual sending settings. A blank password keeps the saved one for the same account."""
    keys = ("smtp_host", "smtp_security", "smtp_sender", "smtp_username", "smtp_password")
    settings = {key: fields[key][0].strip() for key in keys if key in fields}
    host, port = settings.get("smtp_host", ""), int(fields["smtp_port"][0])
    if not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", host) or not 1 <= port <= 65535:
        raise ValueError
    if settings.get("smtp_security") not in ("tls", "starttls"):
        raise ValueError
    settings.update(smtp_port=port, smtp_sender=address(settings.get("smtp_sender", "")), smtp_enabled=True)
    settings.setdefault("smtp_username", "")
    same = all(settings[key] == current.get(key, "") for key in ("smtp_host", "smtp_port", "smtp_security", "smtp_username"))
    if not settings.get("smtp_password") and same:
        settings["smtp_password"] = current.get("smtp_password", "")
    if settings["smtp_username"] and not settings.get("smtp_password"):
        raise ValueError
    return settings


def read_incoming(fields, current):
    """Validate manual reply settings."""
    host, folder, username = (fields[f"imap_{key}"][0].strip() for key in ("host", "folder", "username"))
    port, password = int(fields["imap_port"][0]), fields.get("imap_password", [""])[0].strip()
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host) or not 1 <= port <= 65535:
        raise ValueError
    if not folder or len(folder) > 120 or not folder.isascii() or any(ord(c) < 32 for c in folder):
        raise ValueError
    if not username or len(username) > 254:
        raise ValueError
    settings = {"host": host, "folder": folder, "username": username, "port": port}
    if not password and all(current.get(key) == settings[key] for key in ("host", "port", "username")):
        password = current.get("password", "")
    if not password:
        raise ValueError
    return {**settings, "password": password}


def save_outgoing(db, settings):
    db.execute("INSERT OR REPLACE INTO mail_settings VALUES (1, ?)", (json.dumps(settings),))
    store.set_state(db, "mail_problem", None)


def save_incoming(db, settings):
    db.execute("INSERT OR REPLACE INTO mailbox VALUES (1, ?)", (json.dumps(settings),))
    store.set_state(db, "reply_problem", None)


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


def without_own_words(text, sent):
    """Drop sentences from the user's own message, which some mail apps copy into a reply without marking them."""
    for sentence in {part.strip() for part in re.split(r"(?<=[.?!])\s|\n", sent)}:
        words = sentence.split()
        if len(words) > 3:
            text = re.sub(r"[\s>]+".join(map(re.escape, words)), " ", text, flags=re.I)
    return text


def suggest_outcomes(mailbox, matched, sent=None, companies=None):
    """Return review suggestions. The reply text is dropped as soon as it is classified."""
    results = []
    for case_id, key, uid in matched[-20:]:
        try:
            suggestion = triage.suggest(without_own_words(fetch_reply_text(mailbox, uid) or "", (sent or {}).get(case_id, "")), (companies or {}).get(case_id, ""))
        except (imaplib.IMAP4.abort, OSError):
            break  # The connection is gone. Unread replies are tried again on the next check.
        except (imaplib.IMAP4.error, ValueError, IndexError, TypeError, AttributeError):
            suggestion = None
        state = "pending" if suggestion else "unclear"
        results.append((json.dumps(suggestion) if suggestion else None, state, case_id, key))
    return results


def read_unclear_again():
    """After the rules improve, look again at replies they could not understand or took for a receipt, and at emails they didn't match.
    An outcome the user undid is left alone."""
    with REPLY_LOCK, store.connect(write=True) as db:
        if store.get_state(db, "rules") != triage.RULES:
            db.execute("""UPDATE replies SET triage_state = NULL WHERE triage_state = 'unclear'
                          AND case_id NOT IN (SELECT case_id FROM events WHERE kind = 'undone')""")
            if store.get_state(db, "automatic"):
                db.execute("""UPDATE replies SET triage_state = NULL WHERE triage_state = 'reviewed' AND case_id IN
                              (SELECT id FROM cases WHERE status = 'Sent' AND id IN (SELECT case_id FROM events WHERE kind = 'acknowledged'))
                              AND case_id NOT IN (SELECT case_id FROM events WHERE kind IN ('undone', 'you_replied'))""")
            store.set_state(db, "reply_seen", {})  # The next check goes back to the first open request.
            store.set_state(db, "rules", triage.RULES)


def set_triage(enabled):
    with REPLY_LOCK, store.connect(write=True) as db:
        db.execute("INSERT OR REPLACE INTO triage_settings VALUES (1, ?)", (int(enabled),))
        if not enabled:
            db.execute("UPDATE replies SET suggestion = NULL, triage_state = NULL WHERE triage_state NOT IN ('reviewed', 'applied')")
            db.execute("UPDATE replies SET suggestion = NULL, triage_state = 'reviewed' WHERE triage_state = 'applied'")


def _header(header, name):
    """One header as a short line of visible text. Anyone can write these, so they are only ever shown."""
    try:
        text = str(header.get(name, ""))
    except (ValueError, IndexError, AttributeError, TypeError):  # Some malformed headers cannot be parsed.
        return ""
    return " ".join("".join(c if unicodedata.category(c)[0] != "C" else " " for c in text).split())[:240]


def _received(header):
    try:
        return parsedate_to_datetime(_header(header, "Date")).astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError, TypeError, OverflowError, IndexError):
        return None


def _verdict(header):
    """What the mail provider says about the sender: "fail", "pass" or None. Read in full, because the result can come late in a long header."""
    try:
        results = " ".join(str(value) for value in header.get_all("Authentication-Results", ()))
    except (ValueError, IndexError, AttributeError, TypeError):
        return None
    if re.search(r"\bdmarc=fail", results, re.I):
        return "fail"
    return "pass" if re.search(r"\bdmarc=pass", results, re.I) else None


def _reply_senders(db):
    """Who may answer each open request, for help desks that reply without the reference to the original email."""
    rows = db.execute(
        f"""SELECT c.id, COALESCE(a.recipient, c.email), c.broker_id,
                   (SELECT MIN(at) FROM events e WHERE e.case_id = c.id AND e.kind IN ('sent', 'uncertain'))
            FROM cases c JOIN deliveries d ON d.case_id = c.id AND d.state = 'accepted' LEFT JOIN approvals a ON a.case_id = c.id
            WHERE c.is_test = 0 AND c.replaced_by IS NULL AND c.status IN ({','.join('?' * len(OPEN_STATUSES))})""", OPEN_STATUSES
    ).fetchall()
    # A whole domain counts only for brokers in the directory. Others could use a shared one, such as gmail.com.
    senders = []
    for case_id, recipient, broker, sent in rows:
        if "@" not in recipient:
            continue
        listed, recipient = directory.BROKERS.get(broker), recipient.lower()
        own = "@" + recipient.rpartition("@")[2] if listed else recipient
        senders.append((case_id, own, None, sent))
        if listed:
            # Some brokers answer from another address of theirs, or through a service that also writes for other companies.
            # Mail from such a service counts only if replies to it go to the broker.
            senders += [(case_id, other, None, sent) for other in listed.get("reply_from", ())]
            senders += [(case_id, other, own, sent) for other in listed.get("reply_via", ())]
    return senders


def _allows(allowed, sender):
    """An allowed sender is one address, or a domain with everything below it."""
    return sender == allowed or allowed[0] == "@" and (sender.endswith(allowed) or sender.endswith("." + allowed[1:]))


def _match_sender(header, senders):
    """The one open request this message can belong to, or None if there is any doubt."""
    sender = parseaddr(_header(header, "From"))[1].lower()
    subject = _header(header, "Subject")
    if "@" not in sender or directory.SUBJECT.lower() not in subject.lower() and not ABOUT_REQUEST.search(subject):
        return None
    if _verdict(header) == "fail":
        return None  # The mail provider says the sender's address is forged.
    reply_to = parseaddr(_header(header, "Reply-To"))[1].lower()
    matches = [
        (case_id, sent) for case_id, allowed, answers_to, sent in senders
        if _allows(allowed, sender) and (answers_to is None or _allows(answers_to, reply_to))
    ]
    if len(matches) != 1:
        return None
    (case_id, sent), received = matches[0], _received(header)
    return None if sent and (not received or received < sent) else case_id


def _search(mailbox, *criteria):
    status, ids = mailbox.uid("search", None, *criteria)
    if status != "OK":
        raise imaplib.IMAP4.error("Could not search the configured folder.")
    return ids[0].split() if ids and ids[0] else []


def _imap_day(moment):
    """The day before, because the server may use another time zone."""
    day = datetime.fromisoformat(moment) - timedelta(days=1)
    return f"{day.day}-{MONTHS[day.month - 1]}-{day.year}"


def _folder_id(mailbox, settings):
    """Names the folder whose message numbers can be compared, or None if the server doesn't say."""
    validity = mailbox.response("UIDVALIDITY")[1]
    if not validity or not validity[0]:
        return None
    return [settings["host"], settings["username"], settings["folder"], validity[0].decode("ascii")]


def _find_replies(mailbox, known, senders=(), after=None, since=None):
    """Match message headers to requests. Looks at the latest 100 messages and every one numbered above `after`, or else dated from `since`.
    Returns replies, their mailbox IDs and the highest number seen."""
    everything = sorted(_search(mailbox, "ALL"), key=int)
    newest = int(everything[-1]) if everything else after
    recent = set(everything[-100:])
    if after is not None:
        recent.update(uid for uid in everything if int(uid) > after)
    elif since:
        recent.update(_search(mailbox, "SINCE", _imap_day(since)))
    try:  # In a busy inbox, replies are soon no longer among the latest messages.
        recent.update(_search(mailbox, "SUBJECT", f'"{directory.SUBJECT}"')[-100:])
    except imaplib.IMAP4.abort:
        raise
    except imaplib.IMAP4.error:
        pass
    recent = sorted(recent, key=int)
    rows = []
    for start in range(0, len(recent), 200):  # A long list could exceed the server's limit for one command.
        status, part = mailbox.uid("fetch", b",".join(recent[start:start + 200]).decode("ascii"), REPLY_HEADERS)
        if status != "OK":
            raise imaplib.IMAP4.error("Could not read reply headers.")
        rows += part
    found, uids = [], {}
    parser = BytesHeaderParser(policy=default)
    for index, row in enumerate(rows):
        if not isinstance(row, tuple) or not isinstance(row[1], bytes):
            continue
        raw = row[1]
        header = parser.parsebytes(raw)
        candidates = re.findall(r"<[^<>\s]+>", str(header.get("In-Reply-To", "")))
        candidates.extend(reversed(re.findall(r"<[^<>\s]+>", str(header.get("References", "")))))
        case_id = next((known[ref] for ref in candidates if ref in known), None)
        if case_id is None:
            case_id = _match_sender(header, senders)
        if case_id is None:
            continue
        key = str(header.get("Message-ID") or hashlib.sha256(raw).hexdigest())
        found.append((case_id, key, _header(header, "Subject"), _header(header, "From"), _received(header)))
        # A server may send the UID before or after the header text.
        trailer = rows[index + 1] if index + 1 < len(rows) and isinstance(rows[index + 1], bytes) else b""
        uid = re.search(rb"\bUID (\d+)", row[0]) or re.search(rb"\bUID (\d+)", trailer)
        if uid:
            uids[case_id, key] = uid[1].decode("ascii")
    return found, uids, newest


def set_breach_alerts(enabled):
    """Off unless the user turns it on. Turning it off forgets the alerts."""
    with REPLY_LOCK, store.connect(write=True) as db:
        if enabled != bool(store.get_state(db, "breach_alerts")):
            store.set_state(db, "breach_alerts", store.now() if enabled else None)
            store.set_state(db, "breaches", None)


def finish_breach(key):
    with store.connect(write=True) as db:
        store.set_state(db, "breaches", [{**item, "done": item["done"] or item["key"] == key} for item in store.get_state(db, "breaches", [])])


def _find_breaches(mailbox, since):
    """Breach alerts that arrived after the user turned this on. Only headers are requested, never the message."""
    day = _imap_day(since)
    uids = _search(mailbox, "FROM", f'"{BREACH_SENDER}"', "SINCE", day)[-50:]
    if not uids:
        return []
    status, rows = mailbox.uid("fetch", b",".join(uids).decode("ascii"), REPLY_HEADERS)
    if status != "OK":
        raise imaplib.IMAP4.error("Could not read alert headers.")
    found, parser = [], BytesHeaderParser(policy=default)
    for row in rows:
        if not isinstance(row, tuple) or not isinstance(row[1], bytes):
            continue
        header = parser.parsebytes(row[1])
        subject, received = _header(header, "Subject"), _received(header)
        # Fake breach alerts are a common scam, so the provider has to vouch for this one.
        if parseaddr(_header(header, "From"))[1].lower() != BREACH_SENDER or _verdict(header) != "pass":
            continue
        if NOT_AN_ALERT.search(subject) or not received or received < since:
            continue
        name = BREACH_NAME.search(subject)
        key = hashlib.sha256(str(header.get("Message-ID") or row[1]).encode()).hexdigest()
        found.append({"key": key, "name": name[1] if name else None, "at": received, "done": False})
    return found


def _save_breaches(found, since):
    with store.connect(write=True) as db:
        if found and store.get_state(db, "breach_alerts") == since:
            saved = store.get_state(db, "breaches", [])
            known = {item["key"] for item in saved}
            store.set_state(db, "breaches", saved + [item for item in found if item["key"] not in known])


def sync_replies(check_connection=False):
    """Match new replies and suggest outcomes. Returns how many replies are new."""
    with REPLY_LOCK:
        with store.connect() as db:
            settings = store.mailbox_settings(db)
            known = dict(db.execute(
                """SELECT message_id, case_id FROM deliveries WHERE message_id IS NOT NULL AND state = 'accepted'
                   UNION SELECT message_id, case_id FROM reminders WHERE message_id IS NOT NULL AND state IN ('accepted', 'review')
                   UNION SELECT message_id, case_id FROM additions WHERE message_id IS NOT NULL AND state IN ('accepted', 'review')"""
            ))
            senders = _reply_senders(db)
            use_triage = store.triage_enabled(db)
            seen = store.get_state(db, "reply_seen", {})
            sent = {}
            for case_id, body in db.execute("""SELECT case_id, body FROM approvals UNION ALL SELECT case_id, body FROM reminders
                    UNION ALL SELECT case_id, body FROM additions WHERE state != 'skipped'"""):
                sent[case_id] = sent.get(case_id, "") + "\n" + body
            alerts_since = store.get_state(db, "breach_alerts")
            companies = dict(db.execute("SELECT id, company FROM cases"))
            settled = set(db.execute("SELECT case_id, message_key FROM replies WHERE triage_state IS NOT NULL"))
            still_open = {row[0] for row in db.execute(
                f"SELECT id FROM cases WHERE replaced_by IS NULL AND status IN ({','.join('?' * len(OPEN_STATUSES))})", OPEN_STATUSES
            )}
        if not settings or not known and not check_connection:
            return 0
        suggestions, unread = [], []
        with open_mailbox(settings) as mailbox:
            if alerts_since:
                try:
                    _save_breaches(_find_breaches(mailbox, alerts_since), alerts_since)
                except imaplib.IMAP4.abort:
                    raise
                except imaplib.IMAP4.error:
                    pass  # Replies matter more. Alerts are looked for again next time.
            if not known:
                return 0
            folder = _folder_id(mailbox, settings)
            after = seen["uid"] if folder and seen.get("folder") == folder else None
            since = min((at for *_, at in senders if at), default=None) if folder else None
            found, uids, newest = _find_replies(mailbox, known, senders, after, since)
            if use_triage:
                unread = [(*reply, uid) for reply, uid in uids.items() if reply not in settled and reply[0] in still_open]
                suggestions = suggest_outcomes(mailbox, unread, sent, companies)
        new = 0
        with store.connect(write=True) as db:
            for reply in found:
                added = db.execute("INSERT OR IGNORE INTO replies (case_id, message_key, subject, sender, received) VALUES (?, ?, ?, ?, ?)", reply)
                if added.rowcount:
                    new += 1
                    store.log(db, "reply", reply[0])
                else:  # Replies found by an older version have no sender yet.
                    db.execute("UPDATE replies SET sender = ?, received = ? WHERE case_id = ? AND message_key = ? AND sender IS NULL",
                               (reply[3], reply[4], reply[0], reply[1]))
            db.executemany(
                """UPDATE replies SET suggestion = ?, triage_state = ?
                   WHERE case_id = ? AND message_key = ? AND triage_state IS NULL""", suggestions
            )
            # Saved only after a complete check, so one that failed or left replies unread is repeated in full.
            if folder and newest is not None and len(suggestions) == len(unread):
                store.set_state(db, "reply_seen", {"folder": folder, "uid": newest})
        return new


def check_replies():
    """Check now and remember the result, so that Home can say when replies cannot be read."""
    problem, new = None, 0
    try:
        new = sync_replies(check_connection=True)
    except (imaplib.IMAP4.abort, OSError):
        problem = "network"
    except (imaplib.IMAP4.error, UnicodeError):
        problem = "auth"
    with store.connect(write=True) as db:
        store.set_state(db, "reply_problem", problem)
        if problem is None:
            store.set_state(db, "reply_checked", store.now())
    return new, problem


def poll_replies():
    pause = 60  # The first check comes soon after a start, for example after an update.
    while True:
        threading.Event().wait(pause)
        pause = 900
        with store.connect() as db:
            wanted = store.mailbox_settings(db) and (
                store.get_state(db, "breach_alerts") or db.execute("SELECT 1 FROM deliveries WHERE state = 'accepted' LIMIT 1").fetchone())
        if wanted:
            check_replies()
