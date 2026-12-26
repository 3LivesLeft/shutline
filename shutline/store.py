"""SQLite storage: schema, upgrades, saved details, app state and the event history."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from email.headerregistry import Address
from pathlib import Path

DATA = Path("/data/shutline")
PROFILE_FIELDS = ("first_name", "last_name", "email", "region")
EXTRA_FIELDS = ("other_emails", "phones", "other_names", "addresses", "handles")  # Optional, one per line.
KEPT_BACK = ("phones", "addresses", "handles")  # Sent only when a broker asks, unless the user chooses otherwise.
EXTRA_LIMIT = 10
DONE = ("Deleted", "Suppressed", "No data held")
# Settings from the Home Assistant app configuration, used until an account is saved in the app.
SMTP_OPTIONS = {}


@contextmanager
def connect(write=False):
    """Open the database for one transaction. Writers lock first so that checks stay true."""
    with closing(sqlite3.connect(DATA / "cases.sqlite3", timeout=15)) as db, db:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(db, kind, case_id=None, detail=None):
    """Record something that has just happened."""
    db.execute("INSERT INTO events (case_id, kind, at, detail) VALUES (?, ?, ?, ?)", (case_id, kind, now(), detail))


def set_status(db, case_id, status, kind="status"):
    """Change a case and record it. Returns False when nothing changed."""
    changed = db.execute("UPDATE cases SET status = ? WHERE id = ? AND status != ?", (status, case_id, status)).rowcount
    if changed:
        log(db, kind, case_id, status)
    return bool(changed)


def get_state(db, key, default=None):
    row = db.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_state(db, key, value):
    if value is None:
        db.execute("DELETE FROM app_state WHERE key = ?", (key,))
    else:
        db.execute("INSERT OR REPLACE INTO app_state VALUES (?, ?)", (key, json.dumps(value)))


def address(value):
    parsed = Address(addr_spec=value)
    if not parsed.username or not parsed.domain:
        raise ValueError("A complete email address is required.")
    return parsed.addr_spec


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
    for key in EXTRA_FIELDS:
        values = _extra_values(key, fields.get(key, [""])[0], profile)
        if values:
            profile[key] = values
    if "share_shown" in fields:
        profile["ask"] = [key for key in EXTRA_FIELDS if fields.get(f"share_{key}") != ["yes"]]
    else:
        profile["ask"] = read_profile(db).get("ask", ["handles"])
    db.execute("INSERT OR REPLACE INTO profile (id, details) VALUES (1, ?)", (json.dumps(profile),))


def kept_back(profile):
    """The kinds of detail that wait until a broker asks. Versions before 0.15 sent every kind to every broker."""
    return profile.get("ask", ["handles"])


def _extra_values(key, text, profile):
    values = {}
    for line in text.splitlines():
        value = " ".join(line.split())
        if not value:
            continue
        if len(value) > 200 or not value.isprintable():
            raise ValueError
        if key == "other_emails":
            value = address(value)
            if value.lower() == profile["email"].lower():
                continue
        elif key == "phones" and not re.fullmatch(r"[+0-9 ().-]{5,30}", value):
            raise ValueError
        values.setdefault(value.lower(), value)
    if len(values) > EXTRA_LIMIT:
        raise ValueError
    return list(values.values())


def smtp_options(db):
    row = db.execute("SELECT settings FROM mail_settings WHERE id = 1").fetchone()
    return json.loads(row[0]) if row else dict(SMTP_OPTIONS)


def can_send(options):
    return bool(options.get("smtp_enabled") and options.get("smtp_host"))


def mailbox_settings(db):
    row = db.execute("SELECT settings FROM mailbox WHERE id = 1").fetchone()
    return json.loads(row[0]) if row else {}


def triage_enabled(db):
    return db.execute("SELECT 1 FROM triage_settings WHERE enabled = 1").fetchone() is not None


def initialise():
    """Create or upgrade the database. Existing rows are never rewritten."""
    with connect(write=True) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for statement in (
            """CREATE TABLE IF NOT EXISTS cases (id INTEGER PRIMARY KEY, company TEXT NOT NULL,
               email TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Draft')""",
            """CREATE TABLE IF NOT EXISTS send_queue (case_id INTEGER PRIMARY KEY, sender TEXT NOT NULL,
               recipient TEXT NOT NULL, body TEXT NOT NULL)""",
            "CREATE TABLE IF NOT EXISTS deliveries (case_id INTEGER PRIMARY KEY, state TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS mailbox (id INTEGER PRIMARY KEY CHECK (id = 1), settings TEXT NOT NULL)",
            """CREATE TABLE IF NOT EXISTS replies (case_id INTEGER NOT NULL, message_key TEXT NOT NULL,
               subject TEXT NOT NULL, PRIMARY KEY (case_id, message_key))""",
            "CREATE TABLE IF NOT EXISTS triage_settings (id INTEGER PRIMARY KEY CHECK (id = 1), enabled INTEGER NOT NULL)",
            "CREATE TABLE IF NOT EXISTS mail_settings (id INTEGER PRIMARY KEY CHECK (id = 1), settings TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS profile (id INTEGER PRIMARY KEY CHECK (id = 1), details TEXT NOT NULL)",
            # A NULL time means the date was not recorded. It is never guessed.
            """CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, case_id INTEGER, kind TEXT NOT NULL,
               at TEXT, detail TEXT)""",
            """CREATE TABLE IF NOT EXISTS approvals (case_id INTEGER PRIMARY KEY, sender TEXT NOT NULL,
               recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, approved_at TEXT)""",
            # One row per request, so a second reminder is never sent.
            """CREATE TABLE IF NOT EXISTS reminders (case_id INTEGER PRIMARY KEY, state TEXT NOT NULL, sender TEXT NOT NULL,
               recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, approved_at TEXT NOT NULL, message_id TEXT)""",
            # Details added after a request was sent. A row stays, so the same detail is never sent twice.
            """CREATE TABLE IF NOT EXISTS additions (id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL, state TEXT NOT NULL,
               sender TEXT NOT NULL, recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
               approved_at TEXT NOT NULL, message_id TEXT)""",
            "CREATE TABLE IF NOT EXISTS skipped_brokers (broker_id TEXT PRIMARY KEY)",
            "CREATE TABLE IF NOT EXISTS app_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        ):
            db.execute(statement)
        for table, column, kind in (
            ("deliveries", "message_id", "TEXT"), ("replies", "suggestion", "TEXT"), ("replies", "triage_state", "TEXT"),
            ("replies", "sender", "TEXT"), ("replies", "received", "TEXT"), ("replies", "previous", "TEXT"),
            ("cases", "request_url", "TEXT"), ("cases", "is_test", "INTEGER NOT NULL DEFAULT 0"), ("cases", "broker_id", "TEXT"),
            ("additions", "asked", "INTEGER NOT NULL DEFAULT 0"),  # 1 when the user picked these details to answer the broker.
            ("cases", "replaced_by", "INTEGER"),  # The newer request to the same broker. The old one stays as history.
        ):
            if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        db.execute("CREATE INDEX IF NOT EXISTS events_by_case ON events (case_id)")
        db.execute("""UPDATE cases SET status = 'Delivery needs review' WHERE status = 'Queued'
            AND id NOT IN (SELECT case_id FROM send_queue)""")
        if "events" not in tables:
            _record_existing_cases(db)
        if "app_state" not in tables:
            tracked = db.execute("SELECT 1 FROM cases WHERE is_test = 0 LIMIT 1").fetchone()
            if read_profile(db) and can_send(smtp_options(db)) and mailbox_settings(db) and tracked:
                set_state(db, "setup", "done")


def _record_existing_cases(db):
    """Give cases from older versions the history that is certain, with no dates."""
    def add(kind, case_id, detail=None):
        db.execute("INSERT INTO events (case_id, kind, at, detail) VALUES (?, ?, NULL, ?)", (case_id, kind, detail))

    deliveries = dict(db.execute("SELECT case_id, state FROM deliveries"))
    for case_id, status in db.execute("SELECT id, status FROM cases ORDER BY id").fetchall():
        add("existing", case_id)
        if deliveries.get(case_id) == "accepted" or status == "Sent":
            add("sent", case_id)
        elif deliveries.get(case_id) == "review":
            add("uncertain", case_id)
        for _ in db.execute("SELECT 1 FROM replies WHERE case_id = ?", (case_id,)).fetchall():
            add("reply", case_id)
        if status in DONE or status == "Refused":
            add("status", case_id, status)
    db.execute("""INSERT INTO approvals SELECT case_id, sender, recipient, 'Personal data removal request', body, NULL
                  FROM send_queue""")
    db.execute("INSERT INTO events (case_id, kind, at) SELECT case_id, 'approved', NULL FROM send_queue ORDER BY case_id")
