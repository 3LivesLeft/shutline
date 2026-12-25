"""Approvals, the send queue, pausing, and working out what needs the user."""

import hmac
import json
import secrets
import sqlite3
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import make_msgid

import directory
import mail
import store
from mail import OPEN_STATUSES, NotSent
from store import DONE, address

TOKEN = secrets.token_urlsafe()
RETRY = timedelta(minutes=15)
# Reply outcomes and the status each one suggests. An acknowledgement leaves the status alone.
OUTCOMES = {
    "acknowledged": ("They received your request", None),
    "deleted": ("They deleted your data", "Deleted"),
    "suppressed": ("They won’t use or share your data for marketing", "Suppressed"),
    "no_data": ("They hold no data about you", "No data held"),
    "refused": ("They refused your request", "Refused"),
    "action_needed": ("They need something from you", "Action needed"),
}
STATUSES = (
    "Draft", "Action needed", "Awaiting email confirmation", "Confirmation link failed", "Queued",
    "Delivery needs review", "Sent", "Deleted", "Suppressed", "No data held", "Refused", "Archived",
)
ACTION_STATUSES = ("Action needed", "Awaiting email confirmation", "Confirmation link failed", "Delivery needs review")


class Stale(Exception):
    """The messages changed after the page was shown, so nothing was approved."""


# Approval

def fingerprint(broker_id, sender, recipient, subject, body):
    payload = json.dumps([broker_id, sender, recipient, subject, body], ensure_ascii=False)
    return hmac.digest(TOKEN.encode(), payload.encode(), "sha256").hex()


def snapshot(broker, profile, options):
    """The exact email that would be sent, and a signature that ties an approval to it."""
    if not store.can_send(options) or not broker.get("email") or not directory.in_region(broker, profile.get("region")):
        raise ValueError
    recipient, subject, body = directory.message(broker, profile)
    sender = address(options.get("smtp_sender", ""))
    return sender, recipient, subject, body, fingerprint(broker["id"], sender, recipient, subject, body)


def to_approve(db):
    """Brokers for the user's country that have no request and have not been left out."""
    region = store.read_profile(db).get("region")
    skipped = {row[0] for row in db.execute("SELECT broker_id FROM skipped_brokers")}
    used = set()
    for broker_id, url, status, delivery in db.execute(
        "SELECT c.broker_id, c.request_url, c.status, d.case_id FROM cases c LEFT JOIN deliveries d ON d.case_id = c.id"
    ):
        broker = directory.for_case(broker_id, url)
        if broker and (delivery is not None or status != "Draft"):
            used.add(broker["id"])
    return [b for b in directory.for_region(region) if b["id"] not in skipped | used]


def approve(approvals, forms, shown):
    """Save the approved messages, queue them and add form tasks. Anything shown but unticked is left out."""
    with store.connect(write=True) as db:
        profile, options = store.read_profile(db), store.smtp_options(db)
        open_brokers = {broker["id"]: broker for broker in to_approve(db)}
        chosen, queued = set(), 0
        for approval in dict.fromkeys(approvals):
            broker_id, signature = approval.split(":", 1)
            broker = directory.BROKERS[broker_id]
            chosen.add(broker_id)
            if broker_id not in open_brokers:
                continue  # Already approved, for example by a second click.
            sender, recipient, subject, body, expected = snapshot(broker, profile, options)
            if not secrets.compare_digest(signature.encode(), expected.encode()):
                raise Stale
            draft = db.execute("SELECT id FROM cases WHERE broker_id = ? AND status = 'Draft' ORDER BY id LIMIT 1", (broker_id,)).fetchone()
            case_id = draft[0] if draft else db.execute(
                "INSERT INTO cases (company, email, broker_id) VALUES (?, ?, ?)", (broker["name"], recipient, broker_id)
            ).lastrowid
            db.execute("UPDATE cases SET status = 'Queued', email = ? WHERE id = ?", (recipient, case_id))
            db.execute("INSERT INTO send_queue VALUES (?, ?, ?, ?)", (case_id, sender, recipient, body))
            db.execute(
                "INSERT OR REPLACE INTO approvals VALUES (?, ?, ?, ?, ?, ?)",
                (case_id, sender, recipient, subject, body, store.now()),
            )
            store.log(db, "approved", case_id)
            queued += 1
        for broker_id in dict.fromkeys(forms):
            broker = directory.BROKERS[broker_id]
            chosen.add(broker_id)
            if broker_id not in open_brokers or broker.get("email"):
                continue
            case_id = db.execute(
                "INSERT INTO cases (company, email, status, request_url, broker_id) VALUES (?, '', 'Action needed', ?, ?)",
                (broker["name"], broker["route"], broker_id),
            ).lastrowid
            store.log(db, "form_added", case_id)
        for broker_id in set(shown) & set(open_brokers) - chosen:
            db.execute("INSERT OR IGNORE INTO skipped_brokers VALUES (?)", (broker_id,))
        return queued


def changed_reason(db, case_id, sender, recipient, body):
    """Say why a queued email no longer matches what would be shown for approval, or None."""
    options = store.smtp_options(db)
    if store.can_send(options) and sender != options.get("smtp_sender"):
        return "sender"
    row = db.execute(
        "SELECT c.broker_id, a.approved_at FROM cases c LEFT JOIN approvals a ON a.case_id = c.id WHERE c.id = ?", (case_id,)
    ).fetchone()
    if not row or not row[0]:
        return None
    broker, profile = directory.BROKERS.get(row[0]), store.read_profile(db)
    if not broker or not broker.get("email") or broker["email"] != recipient:
        return "recipient"
    if row[1] is None:
        return None  # Queued by an older version, which showed the exact text for approval.
    if not profile or not directory.in_region(broker, profile["region"]):
        return "details"
    return "details" if directory.message(broker, profile)[2] != body else None


def hold(db, case_id, reason):
    """Take an unsent email out of the queue. It needs a new approval."""
    db.execute("DELETE FROM send_queue WHERE case_id = ?", (case_id,))
    db.execute("DELETE FROM approvals WHERE case_id = ?", (case_id,))
    db.execute("UPDATE cases SET status = 'Draft' WHERE id = ?", (case_id,))
    store.log(db, "held", case_id, reason)


def hold_changed(db, details_changed=False):
    """Hold every queued email that no longer matches its approval."""
    for case_id, sender, recipient, body in db.execute("SELECT case_id, sender, recipient, body FROM send_queue").fetchall():
        reason = changed_reason(db, case_id, sender, recipient, body)
        if reason or details_changed:
            hold(db, case_id, reason or "details")


def save_details(fields):
    with store.connect(write=True) as db:
        before = store.read_profile(db)
        store.save_profile(db, fields)
        if before and before != store.read_profile(db):
            hold_changed(db, details_changed=True)
            store.log(db, "details_changed")


def clear_details():
    with store.connect(write=True) as db:
        db.execute("DELETE FROM profile WHERE id = 1")
        hold_changed(db, details_changed=True)


def cancel_queued(case_id):
    """Stop one unsent email. The broker is left out until the user adds it back."""
    with store.connect(write=True) as db:
        if db.execute("DELETE FROM send_queue WHERE case_id = ?", (case_id,)).rowcount:
            db.execute("DELETE FROM approvals WHERE case_id = ?", (case_id,))
            db.execute("UPDATE cases SET status = 'Draft' WHERE id = ?", (case_id,))
            db.execute("INSERT OR IGNORE INTO skipped_brokers SELECT broker_id FROM cases WHERE id = ? AND broker_id IS NOT NULL", (case_id,))
            store.log(db, "cancelled", case_id)
            return True
    return False


def set_paused(paused):
    with store.connect(write=True) as db:
        if bool(store.get_state(db, "paused")) != paused:
            store.set_state(db, "paused", True if paused else None)
            store.log(db, "paused" if paused else "resumed")


# Sending

def drain_one():
    """Send at most one approved email. Pausing and changes are checked in the same transaction as the claim."""
    with store.connect(write=True) as db:
        options = store.smtp_options(db)
        problem = store.get_state(db, "mail_problem") or {}
        if store.get_state(db, "paused") or not store.can_send(options) or problem.get("kind") in ("auth", "sender"):
            return
        if problem.get("retry_at", "") > store.now():
            return
        hold_changed(db)
        row = db.execute("SELECT case_id, sender, recipient, body FROM send_queue ORDER BY case_id LIMIT 1").fetchone()
        if row is None:
            return
        case_id, sender, recipient, body = row
        saved = db.execute("SELECT subject FROM approvals WHERE case_id = ?", (case_id,)).fetchone()
        subject = saved[0] if saved else directory.SUBJECT
        message_id = make_msgid(domain=sender.rsplit("@", 1)[1])
        # The claim is saved before sending. If anything goes wrong from here, the email is not sent again.
        db.execute("INSERT INTO deliveries (case_id, state, message_id) VALUES (?, 'review', ?)", (case_id, message_id))
        db.execute("DELETE FROM send_queue WHERE case_id = ?", (case_id,))
        db.execute("UPDATE cases SET status = 'Delivery needs review' WHERE id = ?", (case_id,))
    result = "uncertain"
    try:
        mail.send_email(options, recipient, subject, body, message_id)
        result = "sent"
    except NotSent as error:
        result = error.kind
    except (OSError, ValueError):
        pass
    with store.connect(write=True) as db:
        if result == "sent":
            db.execute("UPDATE deliveries SET state = 'accepted' WHERE case_id = ?", (case_id,))
            db.execute("UPDATE cases SET status = 'Sent' WHERE id = ?", (case_id,))
            store.log(db, "sent", case_id)
            store.set_state(db, "mail_problem", None)
        elif result == "uncertain":
            store.log(db, "uncertain", case_id)
        elif result == "rejected":
            db.execute("UPDATE deliveries SET state = 'rejected' WHERE case_id = ?", (case_id,))
            db.execute("UPDATE cases SET status = 'Action needed' WHERE id = ?", (case_id,))
            store.log(db, "rejected", case_id)
        else:
            # The provider said no before accepting anything, so the same approval still stands.
            db.execute("DELETE FROM deliveries WHERE case_id = ?", (case_id,))
            db.execute("INSERT INTO send_queue VALUES (?, ?, ?, ?)", (case_id, sender, recipient, body))
            db.execute("UPDATE cases SET status = 'Queued' WHERE id = ?", (case_id,))
            if store.smtp_options(db) == options:
                retry = (datetime.now(timezone.utc) + RETRY).isoformat(timespec="seconds")
                store.set_state(db, "mail_problem", {"kind": result, "retry_at": retry})


def poll_send_queue():
    while True:
        try:
            drain_one()
        except sqlite3.Error:
            # A claimed request stays on record for review if delivery is uncertain.
            pass
        threading.Event().wait(30)


# Replies and tasks

def settle_suggestions(db, case_id, up_to=None):
    """Forget the quotes once a person has dealt with them."""
    db.execute(
        """UPDATE replies SET suggestion = NULL, triage_state = 'reviewed'
           WHERE case_id = ? AND triage_state IS NOT 'reviewed' AND rowid <= COALESCE(?, rowid)""",
        (case_id, up_to),
    )


def review_suggestion(reply_id, accept):
    """Apply a suggestion the user approved. Only an open case can change status."""
    with store.connect(write=True) as db:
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
                store.set_status(db, case_id, target)
            elif not target:
                store.log(db, "acknowledged", case_id)
            settle_suggestions(db, case_id, reply_id)
        else:
            # The quote is forgotten, and the user is asked what the reply said instead.
            db.execute("UPDATE replies SET suggestion = NULL, triage_state = 'unclear' WHERE rowid = ?", (reply_id,))
        return case_id


def record_outcome(case_id, outcome):
    """The user says what a reply meant."""
    target = OUTCOMES[outcome][1]
    with store.connect(write=True) as db:
        row = db.execute("SELECT status FROM cases WHERE id = ?", (case_id,)).fetchone()
        if row and row[0] in OPEN_STATUSES:
            if target:
                store.set_status(db, case_id, target)
            else:
                store.log(db, "acknowledged", case_id)
            settle_suggestions(db, case_id)


def finish_task(case_id, step):
    """Move a task on after the user says they have done their part."""
    with store.connect(write=True) as db:
        row = db.execute("SELECT status, broker_id, request_url, email FROM cases WHERE id = ?", (case_id,)).fetchone()
        if not row:
            raise ValueError
        status, broker_id, url, email = row
        broker = directory.for_case(broker_id, url) or {}
        state = db.execute("SELECT state FROM deliveries WHERE case_id = ?", (case_id,)).fetchone()
        if step == "form_sent" and status == "Action needed" and (not email or state == ("rejected",)):
            target = "Awaiting email confirmation" if broker.get("confirms_by_email") else "Sent"
            store.set_status(db, case_id, target, "form_sent")
        elif step == "replied" and status == "Action needed":
            store.set_status(db, case_id, "Sent", "you_replied")
        elif step == "confirmed" and status in ("Awaiting email confirmation", "Confirmation link failed"):
            store.set_status(db, case_id, "Sent", "confirmed")
        elif step == "link_failed" and status == "Awaiting email confirmation":
            store.set_status(db, case_id, "Confirmation link failed", "link_failed")
        elif step == "was_sent" and status == "Delivery needs review":
            db.execute("UPDATE deliveries SET state = 'accepted' WHERE case_id = ?", (case_id,))
            store.set_status(db, case_id, "Sent", "sent_checked")
        elif step == "not_sent" and status == "Delivery needs review":
            # The delivery record stays, so Shutline never sends this request a second time.
            db.execute("UPDATE deliveries SET state = 'rejected' WHERE case_id = ?", (case_id,))
            store.set_status(db, case_id, "Action needed", "not_found")


def restore_broker(broker_id):
    if broker_id not in directory.BROKERS:
        raise ValueError
    with store.connect(write=True) as db:
        db.execute("DELETE FROM skipped_brokers WHERE broker_id = ?", (broker_id,))


# The overview used by Home and Brokers

def load_cases(db):
    """Tracked requests with everything the pages need. Tests and archived cases are left out."""
    deliveries = dict(db.execute("SELECT case_id, state FROM deliveries"))
    sent = {row[0] for row in db.execute(
        "SELECT DISTINCT case_id FROM events WHERE kind IN ('sent', 'sent_checked', 'form_sent')")}
    replies = {}
    for reply_id, case_id, state, suggestion in db.execute(
        "SELECT rowid, case_id, triage_state, suggestion FROM replies ORDER BY rowid DESC"
    ):
        replies.setdefault(case_id, []).append(
            {"id": reply_id, "state": state, "suggestion": json.loads(suggestion) if suggestion else None})
    cases = []
    for case_id, company, email, status, url, broker_id in db.execute(
        "SELECT id, company, email, status, request_url, broker_id FROM cases WHERE is_test = 0 AND status != 'Archived' ORDER BY id"
    ):
        waiting = [r for r in replies.get(case_id, []) if r["state"] != "reviewed"] if status in OPEN_STATUSES else []
        case = {
            "id": case_id, "company": company, "email": email, "status": status, "url": url,
            "broker": directory.for_case(broker_id, url), "delivery": deliveries.get(case_id), "replies": waiting,
            "sent": deliveries.get(case_id) == "accepted" or case_id in sent,
        }
        case["group"] = (
            "completed" if status in DONE else "refused" if status == "Refused" else "draft" if status == "Draft"
            else "needs" if status in ACTION_STATUSES or waiting else "waiting" if status == "Queued" else "progress"
        )
        cases.append(case)
    return cases


def overview(db):
    cases = [case for case in load_cases(db) if case["group"] != "draft"]
    groups = Counter(case["group"] for case in cases)
    profile, options = store.read_profile(db), store.smtp_options(db)
    problem = store.get_state(db, "mail_problem") or {}
    needs = []
    if not profile:
        needs.append({"kind": "details"})
    if not store.can_send(options) or not store.mailbox_settings(db):
        needs.append({"kind": "connect"})
    elif problem.get("kind") in ("auth", "sender"):
        needs.append({"kind": "reconnect"})
    elif store.get_state(db, "reply_problem") == "auth":
        needs.append({"kind": "reconnect"})
    pending = to_approve(db) if profile and store.can_send(options) else []
    if pending:
        needs.append({"kind": "approve", "brokers": pending, "held": bool(db.execute(
            """SELECT 1 FROM cases c WHERE c.status = 'Draft' AND c.broker_id IS NOT NULL
               AND (SELECT kind FROM events e WHERE e.case_id = c.id ORDER BY e.id DESC LIMIT 1) = 'held' LIMIT 1""").fetchone())})
    waiting = [case for case in cases if case["group"] == "needs"]
    forms = [case for case in waiting if case["status"] == "Action needed" and not case["email"] and not case["replies"]]
    needs += [{"kind": "case", "case": case} for case in waiting if len(forms) < 3 or case not in forms]
    if len(forms) > 2:  # Keep the list short: one item that leads to the next form.
        needs.append({"kind": "forms", "cases": forms})
    return {
        "cases": cases, "groups": groups, "needs": needs, "total": len(cases),
        "sent": sum(case["sent"] for case in cases), "progress": groups["progress"] + groups["waiting"],
        "waiting": groups["waiting"], "completed": groups["completed"], "refused": groups["refused"],
        "paused": bool(store.get_state(db, "paused")), "retrying": problem.get("kind") == "later",
        "blocked": not store.can_send(options) or problem.get("kind") in ("auth", "sender"),
        "outcomes": Counter(case["status"] for case in cases),
    }


# Requests the user adds by hand under Advanced

def add_manual_case(company, email):
    company, email = company.strip(), address(email.strip())
    if not company or len(company) > 120 or len(email) > 254:
        raise ValueError
    with store.connect(write=True) as db:
        case_id = db.execute("INSERT INTO cases (company, email) VALUES (?, ?)", (company, email)).lastrowid
        store.log(db, "added", case_id)


def prepare_reply_test(recipient):
    recipient = address(recipient.strip())
    with store.connect(write=True) as db:
        options = store.smtp_options(db)
        if not store.can_send(options) or not store.mailbox_settings(db) or recipient.lower() == options["smtp_sender"].lower():
            raise ValueError
        if not db.execute("SELECT 1 FROM cases WHERE is_test = 1 AND email = ? AND status = 'Draft'", (recipient,)).fetchone():
            db.execute("INSERT INTO cases (company, email, is_test) VALUES ('Reply test', ?, 1)", (recipient,))


def send_manual(case_id, body, subject, test_subject):
    """Send a reviewed manual request or a reply test straight away. Never more than once if delivery is uncertain."""
    body = body.strip()
    if not body or len(body) > 4000:
        raise ValueError
    with store.connect(write=True) as db:
        options = store.smtp_options(db)
        case = db.execute(
            "SELECT email, is_test FROM cases WHERE id = ? AND status = 'Draft' AND request_url IS NULL AND broker_id IS NULL",
            (case_id,),
        ).fetchone()
        if not case or not store.can_send(options):
            raise ValueError
        recipient, sender = address(case[0]), address(options["smtp_sender"])
        subject = test_subject if case[1] else subject
        message_id = make_msgid(domain=sender.rsplit("@", 1)[1])
        claim = db.execute("INSERT OR IGNORE INTO deliveries (case_id, state, message_id) VALUES (?, 'review', ?)", (case_id, message_id))
        if not claim.rowcount:
            raise ValueError
        db.execute("INSERT OR REPLACE INTO approvals VALUES (?, ?, ?, ?, ?, ?)", (case_id, sender, recipient, subject, body, store.now()))
        store.log(db, "approved", case_id)
    try:
        mail.send_email(options, recipient, subject, body, message_id)
    except NotSent:
        with store.connect(write=True) as db:
            db.execute("DELETE FROM deliveries WHERE case_id = ?", (case_id,))
            db.execute("DELETE FROM approvals WHERE case_id = ?", (case_id,))
            store.log(db, "not_accepted", case_id)
        raise
    except (OSError, ValueError):
        with store.connect(write=True) as db:
            store.set_status(db, case_id, "Delivery needs review", "uncertain")
        return "uncertain"
    with store.connect(write=True) as db:
        db.execute("UPDATE deliveries SET state = 'accepted' WHERE case_id = ?", (case_id,))
        store.set_status(db, case_id, "Sent", "sent")
    return "sent"


def set_case_status(case_id, status):
    if status not in STATUSES or status in ("Queued", "Delivery needs review"):
        raise ValueError
    with store.connect(write=True) as db:
        if db.execute("SELECT 1 FROM cases WHERE id = ? AND status != 'Queued'", (case_id,)).fetchone():
            store.set_status(db, case_id, status)
            settle_suggestions(db, case_id)
