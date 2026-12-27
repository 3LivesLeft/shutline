"""Approvals, the send queue, pausing, and working out what needs the user."""

import hmac
import json
import re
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
REPEAT_DAYS = 365  # Brokers can collect the same data again, so a finished request is repeated.
REPLY_DAYS, EXTRA_DAYS = 30, 14  # How long to wait for a first reply, and after a reminder or "two more weeks".
FRESH = timedelta(days=2)  # Shutline only says that nobody replied if it has looked this recently.
# Events that start the wait for an answer. An acknowledgement does not start it again.
WAIT_EVENTS = ("sent", "sent_checked", "form_sent", "confirmed", "you_replied", "addition_sent")
# Notices from a mail server about an email that did not arrive.
BOUNCE = re.compile(r"mailer-daemon|postmaster@|mail delivery (?:sub)?system", re.I)
FAILED = re.compile(r"fail|undeliver|returned|not (?:be )?delivered|rejected", re.I)
DELAYED = re.compile(r"delay|warning", re.I)
REPEAT = (*DONE, "No reply")
ADD_TO = ("Sent", "No reply", *DONE)  # Requests that can take more details.
ANSWER_TO = ("Action needed", *ADD_TO)  # Requests where the user can answer a question from the broker.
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
    "Delivery needs review", "Sent", "Deleted", "Suppressed", "No data held", "Refused", "No reply", "Archived",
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


def repeats(db):
    return store.get_state(db, "repeat", True)


def repeat_due(db):
    """When each finished request may be repeated, as {case_id: time}. An unrecorded date is not guessed: the wait starts
    when this version first ran."""
    began = store.get_state(db, "repeat_from")
    due = {}
    for case_id, ended in db.execute(
        f"""SELECT c.id, (SELECT MAX(at) FROM events e WHERE e.case_id = c.id AND e.kind = 'status') FROM cases c
            WHERE c.is_test = 0 AND c.replaced_by IS NULL AND c.status IN ({','.join('?' * len(REPEAT))})""", REPEAT):
        if ended or began:
            due[case_id] = datetime.fromisoformat(ended or began) + timedelta(days=REPEAT_DAYS)
    return due


def advertising(db):
    """True unless the user turned off companies that use data for advertising."""
    return store.get_state(db, "advertising", True)


def _set_advertising(db, on):
    """Turning them off also stops emails that have not been sent and removes forms that have not been started. Requests
    already sent carry on. Nothing goes in the list of left-out brokers, so turning them on again restores each choice."""
    if advertising(db) == on:
        return
    store.set_state(db, "advertising", on)
    if on:
        return
    for case_id, broker_id in db.execute("SELECT q.case_id, c.broker_id FROM send_queue q JOIN cases c ON c.id = q.case_id").fetchall():
        if directory.BROKERS.get(broker_id, {}).get("advertising"):
            _unqueue(db, case_id)
            store.log(db, "cancelled", case_id)
    for case_id, broker_id in _untouched_forms(db):
        if directory.BROKERS.get(broker_id, {}).get("advertising"):
            db.execute("UPDATE cases SET status = 'Draft', request_url = NULL WHERE id = ?", (case_id,))
            db.execute("UPDATE cases SET replaced_by = NULL WHERE replaced_by = ?", (case_id,))
            store.log(db, "form_dropped", case_id)


def set_advertising(on):
    with store.connect(write=True) as db:
        _set_advertising(db, bool(on))


def to_approve(db):
    """Brokers for the user's country that have no request, or one that is due again, and have not been left out."""
    region = store.read_profile(db).get("region")
    skipped = {row[0] for row in db.execute("SELECT broker_id FROM skipped_brokers")}
    used, now = set(), datetime.now(timezone.utc)
    again = {case_id for case_id, at in repeat_due(db).items() if at <= now} if repeats(db) else set()
    for case_id, broker_id, url, status, delivery in db.execute(
        """SELECT c.id, c.broker_id, c.request_url, c.status, d.case_id FROM cases c LEFT JOIN deliveries d ON d.case_id = c.id
           WHERE c.replaced_by IS NULL"""
    ):
        broker = directory.for_case(broker_id, url)
        if broker and case_id not in again and (delivery is not None or status != "Draft"):
            used.add(broker["id"])
    adverts = advertising(db)
    return [b for b in directory.for_region(region) if b["id"] not in skipped | used and (adverts or not b.get("advertising"))]


def _replace(db, broker, new_id):
    """A new request takes over from a finished one. Returns True if there was one."""
    old = [case_id for case_id, broker_id, url in db.execute(
        f"""SELECT id, broker_id, request_url FROM cases WHERE id != ? AND is_test = 0 AND replaced_by IS NULL
            AND status IN ({','.join('?' * len(REPEAT))})""", (new_id, *REPEAT)) if directory.for_case(broker_id, url) is broker]
    db.executemany("UPDATE cases SET replaced_by = ? WHERE id = ?", [(new_id, case_id) for case_id in old])
    db.executemany("DELETE FROM reminders WHERE case_id = ? AND state = 'queued'", [(case_id,) for case_id in old])
    db.executemany("DELETE FROM additions WHERE case_id = ? AND state = 'queued'", [(case_id,) for case_id in old])
    return bool(old)


def _queue(db, broker, sender, recipient, subject, body, event):
    draft = db.execute("SELECT id FROM cases WHERE broker_id = ? AND status = 'Draft' ORDER BY id LIMIT 1", (broker["id"],)).fetchone()
    case_id = draft[0] if draft else db.execute(
        "INSERT INTO cases (company, email, broker_id) VALUES (?, ?, ?)", (broker["name"], recipient, broker["id"])).lastrowid
    db.execute("UPDATE cases SET status = 'Queued', email = ? WHERE id = ?", (recipient, case_id))
    db.execute("INSERT INTO send_queue VALUES (?, ?, ?, ?)", (case_id, sender, recipient, body))
    db.execute("INSERT OR REPLACE INTO approvals VALUES (?, ?, ?, ?, ?, ?)", (case_id, sender, recipient, subject, body, store.now()))
    again = _replace(db, broker, case_id)
    store.log(db, "repeat_queued" if again and event == "auto_queued" else event, case_id)


def _add_form(db, broker, event=None):
    draft = db.execute("SELECT id FROM cases WHERE broker_id = ? AND status = 'Draft' ORDER BY id LIMIT 1", (broker["id"],)).fetchone()
    case_id = draft[0] if draft else db.execute(
        "INSERT INTO cases (company, email, broker_id) VALUES (?, '', ?)", (broker["name"], broker["id"])).lastrowid
    db.execute("UPDATE cases SET status = 'Action needed', email = '', request_url = ? WHERE id = ?", (broker["route"], case_id))
    again = _replace(db, broker, case_id)
    store.log(db, event or ("repeat_form" if again else "form_added"), case_id)


def approve(approvals, forms, shown, adverts=None):
    """Save the approved messages, queue them and add form tasks. Anything shown but unticked is left out."""
    with store.connect(write=True) as db:
        if adverts is not None:
            _set_advertising(db, adverts)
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
            _queue(db, broker, sender, recipient, subject, body, "approved")
            queued += 1
        for broker_id in dict.fromkeys(forms):
            broker = directory.BROKERS[broker_id]
            chosen.add(broker_id)
            if broker_id not in open_brokers or broker.get("email"):
                continue
            _add_form(db, broker)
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


def _unqueue(db, case_id):
    db.execute("DELETE FROM send_queue WHERE case_id = ?", (case_id,))
    db.execute("DELETE FROM approvals WHERE case_id = ?", (case_id,))
    db.execute("UPDATE cases SET status = 'Draft' WHERE id = ?", (case_id,))
    db.execute("UPDATE cases SET replaced_by = NULL WHERE replaced_by = ?", (case_id,))  # The earlier result stands.


def hold(db, case_id, reason):
    """Take an unsent email out of the queue. It needs a new approval."""
    _unqueue(db, case_id)
    store.log(db, "held", case_id, reason)


def hold_changed(db, details_changed=False):
    """Hold every queued email that no longer matches its approval."""
    for case_id, sender, recipient, body in db.execute("SELECT case_id, sender, recipient, body FROM send_queue").fetchall():
        reason = changed_reason(db, case_id, sender, recipient, body)
        if reason or details_changed:
            hold(db, case_id, reason or "details")
    for case_id, *approved in db.execute("SELECT case_id, sender, recipient, subject, body FROM reminders WHERE state = 'queued'").fetchall():
        if details_changed or tuple(approved) != reminder(db, case_id):
            db.execute("DELETE FROM reminders WHERE case_id = ?", (case_id,))
            store.log(db, "reminder_held", case_id)
    for row_id, case_id, asked, *approved in db.execute("SELECT id, case_id, asked, sender, recipient, subject, body FROM additions WHERE state = 'queued'").fetchall():
        if asked:  # The user picked these, so only a change to one of them or to an address matters.
            now = answer(db, case_id)
            if now and tuple(approved[:3]) == now[:3] and approved[3] == answer_body(db, case_id, [x for x in now[3] if x in approved[3].splitlines()]):
                continue
        if asked or details_changed or tuple(approved) != addition(db, case_id):
            db.execute("DELETE FROM additions WHERE id = ?", (row_id,))
            store.log(db, "addition_held", case_id)


def _in_messages(profile):
    """The details that every message is built from."""
    return [profile.get(key) for key in store.PROFILE_FIELDS], directory.extra_lines(profile)


def save_details(fields):
    with store.connect(write=True) as db:
        before = store.read_profile(db)
        store.save_profile(db, fields)
        after = store.read_profile(db)
        if before and _in_messages(before) != _in_messages(after):
            hold_changed(db, details_changed=True)
        elif before:
            hold_changed(db)
        if before and {**before, "ask": store.kept_back(before)} != {**after, "ask": store.kept_back(after)}:
            store.log(db, "details_changed")


def clear_details():
    with store.connect(write=True) as db:
        db.execute("DELETE FROM profile WHERE id = 1")
        hold_changed(db, details_changed=True)


def cancel_queued(case_id):
    """Stop one unsent email. The broker is left out until the user adds it back."""
    with store.connect(write=True) as db:
        if db.execute("SELECT 1 FROM send_queue WHERE case_id = ?", (case_id,)).fetchone():
            _unqueue(db, case_id)
            db.execute("INSERT OR IGNORE INTO skipped_brokers SELECT broker_id FROM cases WHERE id = ? AND broker_id IS NOT NULL", (case_id,))
            store.log(db, "cancelled", case_id)
            return True
    return False


def set_paused(paused):
    with store.connect(write=True) as db:
        if bool(store.get_state(db, "paused")) != paused:
            store.set_state(db, "paused", True if paused else None)
            store.log(db, "paused" if paused else "resumed")


# Working without being asked

def is_automatic(db):
    """True once the user has agreed that Shutline handles everything it can."""
    return bool(store.get_state(db, "automatic"))


def set_automatic(automatic):
    """Save the choice. It also controls whether replies are read, because outcomes come from them."""
    with store.connect(write=True) as db:
        if is_automatic(db) != automatic:
            store.log(db, "automatic_on" if automatic else "automatic_off")
        store.set_state(db, "automatic", automatic)
    if automatic:
        mail.set_triage(True)


def _untouched_forms(db):
    return db.execute(
        """SELECT id, broker_id FROM cases c WHERE status = 'Action needed' AND email = '' AND broker_id IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.case_id = c.id)
           AND NOT EXISTS (SELECT 1 FROM events e WHERE e.case_id = c.id AND e.kind NOT IN ('form_added', 'repeat_form', 'form_dropped'))"""
    ).fetchall()


def switch_to_email(db):
    """A broker that used to need a form now accepts email. Only an untouched form task changes, and it still needs approval."""
    for case_id, broker_id in _untouched_forms(db):
        if directory.BROKERS.get(broker_id, {}).get("email"):
            db.execute("UPDATE cases SET status = 'Draft', request_url = NULL WHERE id = ?", (case_id,))
            store.log(db, "email_instead", case_id)


def run_automatic(db):
    """Do everything the user agreed to: record outcomes, then queue what is ready. Sending still follows every other rule."""
    if not is_automatic(db):
        return
    for reply_id, in db.execute("SELECT rowid FROM replies WHERE triage_state IN ('pending', 'unclear') ORDER BY rowid").fetchall():
        _apply_reply(db, reply_id)
    profile, options = store.read_profile(db), store.smtp_options(db)
    if not profile or not store.can_send(options):
        return
    for broker in to_approve(db):
        if broker.get("email"):
            _queue(db, broker, *snapshot(broker, profile, options)[:4], "auto_queued")
        else:
            _add_form(db, broker)
    for case in load_cases(db):
        if case["late"] == "remind":
            db.execute("INSERT INTO reminders VALUES (?, 'queued', ?, ?, ?, ?, ?, NULL)", (case["id"], *case["proposal"], store.now()))
            store.log(db, "reminder_queued", case["id"])
        elif case["addition"] and case["status"] == "Sent":  # Finished requests are left alone.
            _queue_addition(db, case["id"], "queued", case["addition"])
            store.log(db, "addition_queued", case["id"])


def _apply_reply(db, reply_id):
    """Record what a reply means. The sentence and the earlier status are kept, so that the user can undo it."""
    case_id, state, suggestion, sender, subject, received, status = db.execute(
        """SELECT r.case_id, r.triage_state, r.suggestion, r.sender, r.subject, r.received, c.status FROM replies r JOIN cases c ON c.id = r.case_id
           WHERE r.rowid = ?""", (reply_id,)).fetchone()
    if status not in OPEN_STATUSES:
        if state == "pending":
            settle_suggestions(db, case_id, reply_id)
        return
    if BOUNCE.search(sender or ""):
        # Not from the broker. A delay notice needs nothing, because the provider keeps trying.
        if DELAYED.search(subject or ""):
            settle_suggestions(db, case_id, reply_id)
        elif FAILED.search(subject or ""):
            db.execute("UPDATE deliveries SET state = 'rejected' WHERE case_id = ?", (case_id,))
            store.set_status(db, case_id, "Action needed", "bounced")
            settle_suggestions(db, case_id, reply_id)
        elif state == "pending":
            db.execute("UPDATE replies SET suggestion = NULL, triage_state = 'unclear' WHERE rowid = ?", (reply_id,))
        return
    if state != "pending":
        return
    target = OUTCOMES[json.loads(suggestion)["outcome"]][1]
    settle_suggestions(db, case_id, reply_id)
    if target:
        db.execute("UPDATE replies SET triage_state = 'applied', suggestion = ?, previous = ? WHERE rowid = ?", (suggestion, status, reply_id))
        if target != status:
            store.set_status(db, case_id, target)
    else:
        _acknowledge(db, case_id, status, received)


def undo_reply(reply_id):
    """Put a request back as it was, and ask the user what the reply said."""
    with store.connect(write=True) as db:
        row = db.execute(
            """SELECT r.case_id, r.suggestion, r.previous, c.status FROM replies r JOIN cases c ON c.id = r.case_id
               WHERE r.rowid = ? AND r.triage_state = 'applied'""", (reply_id,)).fetchone()
        if not row or OUTCOMES[json.loads(row[1])["outcome"]][1] != row[3]:
            return None
        db.execute("UPDATE replies SET triage_state = 'asked', suggestion = NULL, previous = NULL WHERE rowid = ?", (reply_id,))
        store.set_status(db, row[0], row[2], "undone")
        return row[0]


# Sending

def drain_one():
    """Send at most one approved email. Pausing and changes are checked in the same transaction as the claim."""
    with store.connect(write=True) as db:
        if not store.get_state(db, "repeat_from"):
            store.set_state(db, "repeat_from", store.now())
        switch_to_email(db)
        run_automatic(db)
        options = store.smtp_options(db)
        problem = store.get_state(db, "mail_problem") or {}
        if store.get_state(db, "paused") or not store.can_send(options) or problem.get("kind") in ("auth", "sender"):
            return
        if problem.get("retry_at", "") > store.now():
            return
        hold_changed(db)
        row = db.execute("SELECT case_id, sender, recipient, body FROM send_queue ORDER BY case_id LIMIT 1").fetchone()
        if row is None:
            job = _claim_follow_up(db)
        else:
            case_id, sender, recipient, body = row
            saved = db.execute("SELECT subject FROM approvals WHERE case_id = ?", (case_id,)).fetchone()
            subject = saved[0] if saved else directory.SUBJECT
            message_id = make_msgid(domain=sender.rsplit("@", 1)[1])
            # The claim is saved before sending. If anything goes wrong from here, the email is not sent again.
            db.execute("INSERT INTO deliveries (case_id, state, message_id) VALUES (?, 'review', ?)", (case_id, message_id))
            db.execute("DELETE FROM send_queue WHERE case_id = ?", (case_id,))
            db.execute("UPDATE cases SET status = 'Delivery needs review' WHERE id = ?", (case_id,))
    if row is None:
        if job:
            _send_follow_up(options, *job)
        return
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
            _note_problem(db, options, result)


def _note_problem(db, options, kind):
    if store.smtp_options(db) == options:
        retry = (datetime.now(timezone.utc) + RETRY).isoformat(timespec="seconds")
        store.set_state(db, "mail_problem", {"kind": kind, "retry_at": retry})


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
                _acknowledge(db, case_id, status)
            settle_suggestions(db, case_id, reply_id)
        else:
            # The quote is forgotten, and the user is asked what the reply said instead.
            db.execute("UPDATE replies SET suggestion = NULL, triage_state = 'asked' WHERE rowid = ?", (reply_id,))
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
                _acknowledge(db, case_id, row[0])
            settle_suggestions(db, case_id)


def _acknowledge(db, case_id, status, received=None):
    # A reply that is read again after an update is already in the history.
    if not received or not db.execute("SELECT 1 FROM events WHERE case_id = ? AND kind = 'acknowledged' AND at >= ?", (case_id, received)).fetchone():
        store.log(db, "acknowledged", case_id)
    if status == "No reply":  # They answered after the user stopped waiting.
        store.set_status(db, case_id, "Sent")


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
        elif step == "wait" and status == "Sent":
            store.log(db, "waiting", case_id)
        elif step == "not_listed" and status == "Action needed" and not email and broker.get("search"):
            store.log(db, "not_listed", case_id)
            store.set_status(db, case_id, "No data held")
        elif step == "listed_again" and status in REPEAT and broker.get("search"):
            if not db.execute("SELECT 1 FROM cases WHERE id = ? AND replaced_by IS NOT NULL", (case_id,)).fetchone():
                _add_form(db, broker, "listed_again")
        elif step == "keep_private":
            store.log(db, "keep_private", case_id)
        elif step == "repeat_off" and broker:
            db.execute("INSERT OR IGNORE INTO skipped_brokers VALUES (?)", (broker["id"],))
        elif step == "repeat_on" and broker:
            db.execute("DELETE FROM skipped_brokers WHERE broker_id = ?", (broker["id"],))
        elif step == "stop_waiting" and status == "Sent":
            db.execute("DELETE FROM reminders WHERE case_id = ? AND state = 'queued'", (case_id,))
            store.set_status(db, case_id, "No reply")
        elif step == "cancel_reminder":
            if db.execute("DELETE FROM reminders WHERE case_id = ? AND state = 'queued'", (case_id,)).rowcount:
                store.log(db, "reminder_cancelled", case_id)
                if is_automatic(db):  # Otherwise it would be queued again straight away.
                    store.log(db, "waiting", case_id)
        elif step == "cancel_addition":
            stopped = db.execute("DELETE FROM additions WHERE case_id = ? AND state = 'queued' AND asked = 1", (case_id,)).rowcount
            stopped += db.execute("UPDATE additions SET state = 'skipped' WHERE case_id = ? AND state = 'queued'", (case_id,)).rowcount
            if stopped:
                store.log(db, "addition_cancelled", case_id)


def set_repeats(on):
    with store.connect(write=True) as db:
        store.set_state(db, "repeat", bool(on))


def restore_broker(broker_id):
    if broker_id not in directory.BROKERS:
        raise ValueError
    with store.connect(write=True) as db:
        db.execute("DELETE FROM skipped_brokers WHERE broker_id = ?", (broker_id,))
        return is_automatic(db)


# Late replies

def _unread(db, case_id):
    return db.execute("SELECT 1 FROM replies WHERE case_id = ? AND (triage_state IS NULL OR triage_state NOT IN ('reviewed', 'applied'))", (case_id,)).fetchone()


def _sent_on(db, case_id):
    sent = db.execute(
        "SELECT MIN(at) FROM events WHERE case_id = ? AND kind IN ('sent', 'uncertain') AND at IS NOT NULL", (case_id,)).fetchone()[0]
    day = datetime.fromisoformat(sent).astimezone() if sent else None
    return f" on {day.day} {day:%B %Y}" if day else ""


def reminder(db, case_id):
    """The exact reminder for one request as (sender, recipient, subject, body), or None if there is nobody to email."""
    options = store.smtp_options(db)
    row = db.execute(
        """SELECT c.email, c.broker_id, a.subject, a.body FROM cases c JOIN deliveries d ON d.case_id = c.id
           JOIN approvals a ON a.case_id = c.id
           WHERE c.id = ? AND c.is_test = 0 AND c.status = 'Sent' AND d.state = 'accepted' AND d.message_id IS NOT NULL""", (case_id,)
    ).fetchone()
    if not row or _unread(db, case_id) or not store.can_send(options):
        return None
    recipient, broker_id, subject, original = row
    if broker_id:
        recipient = directory.BROKERS.get(broker_id, {}).get("email")
        if not recipient:
            return None
    later = [line for (added,) in db.execute("SELECT body FROM additions WHERE case_id = ? AND state = 'accepted' ORDER BY id", (case_id,))
             for line in added.splitlines() if line.startswith(tuple(label + ": " for label, *_ in directory.EXTRA_LABELS.values()))]
    if later:
        original += "\n\n--- Details I added later ---\n\n" + "\n".join(later)
    body = (f"Hello,\n\nI sent you the request below{_sent_on(db, case_id)} and have not seen a final answer. "
            "What is the outcome, or when can I expect one?\n\nThank you.\n\n"
            f"--- My original request ---\n\n{original}")
    return address(options["smtp_sender"]), address(recipient), f"Re: {subject}", body


def remind(approvals, shown):
    """Queue the approved reminders. Anyone shown but left out gets two more weeks."""
    with store.connect(write=True) as db:
        late = {case["id"]: case["proposal"] for case in load_cases(db) if case["late"] == "remind"}
        chosen = set()
        for approval in dict.fromkeys(approvals):
            case_id, signature = approval.split(":", 1)
            case_id = int(case_id)
            chosen.add(case_id)
            if case_id not in late:
                if db.execute("SELECT 1 FROM reminders WHERE case_id = ?", (case_id,)).fetchone():
                    continue  # A second click.
                raise Stale
            message = late[case_id]
            if not secrets.compare_digest(signature.encode(), fingerprint(f"reminder-{case_id}", *message).encode()):
                raise Stale
            db.execute("INSERT INTO reminders VALUES (?, 'queued', ?, ?, ?, ?, ?, NULL)", (case_id, *message, store.now()))
            store.log(db, "reminder_approved", case_id)
        for case_id in {int(value) for value in shown} & set(late) - chosen:
            store.log(db, "waiting", case_id)
        return len(chosen)


# Details added after a request was sent

def addition(db, case_id):
    """A follow-up with only the details this broker has not had, as (sender, recipient, subject, body), or None."""
    options, profile = store.smtp_options(db), store.read_profile(db)
    if not directory.extra_lines(profile) or not store.can_send(options):
        return None
    row = db.execute(
        f"""SELECT c.email, c.broker_id, a.subject, a.body FROM cases c JOIN deliveries d ON d.case_id = c.id
            LEFT JOIN approvals a ON a.case_id = c.id
            WHERE c.id = ? AND c.is_test = 0 AND c.status IN ({','.join('?' * len(ADD_TO))}) AND d.state = 'accepted' AND d.message_id IS NOT NULL""",
        (case_id, *ADD_TO)).fetchone()
    if not row or _unread(db, case_id):
        return None
    recipient, broker_id, subject, original = row
    if broker_id:
        recipient = directory.BROKERS.get(broker_id, {}).get("email")
        if not recipient:
            return None
    broker = directory.BROKERS.get(broker_id)
    told = set((original or "").splitlines())
    for (body,) in db.execute("SELECT body FROM additions WHERE case_id = ? AND state != 'queued'", (case_id,)):
        told.update(body.splitlines())
    lines = [line for line in directory.extra_lines(profile, broker) if line not in told]
    if not lines:
        return None
    name = "" if broker and broker.get("email_only") else f"Name: {profile['first_name']} {profile['last_name']}\n"
    body = (f"Hello,\n\nI sent you a personal data removal request{_sent_on(db, case_id)}. "
            "Please also apply it to any records that match the details below.\n\n"
            f"{name}Email: {profile['email']}\n" + "\n".join(lines) + "\n\nThank you.")
    return address(options["smtp_sender"]), address(recipient), f"Re: {subject or directory.SUBJECT}", body


def _queue_addition(db, case_id, state, message, asked=0):
    db.execute("INSERT INTO additions (case_id, state, sender, recipient, subject, body, approved_at, asked) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
               (case_id, state, *message, store.now(), asked))


# Answering a broker that asks for more details. Only the user can start this, even when Shutline handles everything else.

def answer(db, case_id):
    """Where an answer would go and every saved detail this broker has not had, as (sender, recipient, subject, lines), or None."""
    options, profile = store.smtp_options(db), store.read_profile(db)
    row = db.execute(
        f"""SELECT c.email, c.broker_id, a.subject, a.body FROM cases c JOIN deliveries d ON d.case_id = c.id
            LEFT JOIN approvals a ON a.case_id = c.id
            WHERE c.id = ? AND c.is_test = 0 AND c.replaced_by IS NULL AND c.status IN ({','.join('?' * len(ANSWER_TO))})
            AND d.state = 'accepted' AND d.message_id IS NOT NULL""", (case_id, *ANSWER_TO)).fetchone()
    if not row or not profile or not store.can_send(options):
        return None
    recipient, broker_id, subject, original = row
    if broker_id:
        recipient = directory.BROKERS.get(broker_id, {}).get("email")
        if not recipient:
            return None
    told = set((original or "").splitlines())
    for (body,) in db.execute("SELECT body FROM additions WHERE case_id = ? AND state NOT IN ('queued', 'skipped')", (case_id,)):
        told.update(body.splitlines())
    lines = [f"Name: {profile['first_name']} {profile['last_name']}", *directory.extra_lines(profile, everything=True)]
    return address(options["smtp_sender"]), address(recipient), f"Re: {subject or directory.SUBJECT}", [line for line in lines if line not in told]


def answer_parts(db, case_id):
    """The text before and after the chosen details."""
    return (f"Hello,\n\nHere are more details for the personal data removal request I sent you{_sent_on(db, case_id)}. "
            "Please use them only to find my records.",
            "If you find any, please apply my request to them and confirm the outcome.\n\nThank you.")


def answer_body(db, case_id, lines):
    before, after = answer_parts(db, case_id)
    return f"{before}\n\n" + "\n".join(lines) + f"\n\n{after}"


def send_answer(case_id, chosen, signature):
    """Queue an answer with only the details the user ticked."""
    with store.connect(write=True) as db:
        if db.execute("SELECT 1 FROM additions WHERE case_id = ? AND state = 'queued'", (case_id,)).fetchone():
            return  # A second click.
        ready = answer(db, case_id)
        if not ready:
            raise Stale
        *envelope, lines = ready
        expected = fingerprint(f"answer-{case_id}", *envelope, answer_body(db, case_id, lines))
        if not secrets.compare_digest(signature.encode(), expected.encode()) or not chosen or not set(chosen) <= set(lines):
            raise Stale
        _queue_addition(db, case_id, "queued", (*envelope, answer_body(db, case_id, [line for line in lines if line in chosen])), asked=1)
        store.log(db, "answer_approved", case_id)
        # The user has dealt with the reply. A result that Shutline recorded stays until the answer is sent.
        db.execute("""UPDATE replies SET suggestion = NULL, triage_state = 'reviewed'
                      WHERE case_id = ? AND (triage_state IS NULL OR triage_state NOT IN ('reviewed', 'applied'))""", (case_id,))


def add_details(approvals, shown):
    """Queue the approved follow-ups. Anyone shown but left out is not asked about the same details again."""
    with store.connect(write=True) as db:
        ready = {case["id"]: case["addition"] for case in load_cases(db) if case["addition"]}
        chosen = set()
        for approval in dict.fromkeys(approvals):
            case_id, signature = approval.split(":", 1)
            case_id = int(case_id)
            chosen.add(case_id)
            if case_id not in ready:
                if db.execute("SELECT 1 FROM additions WHERE case_id = ? AND state = 'queued'", (case_id,)).fetchone():
                    continue  # A second click.
                raise Stale
            if not secrets.compare_digest(signature.encode(), fingerprint(f"addition-{case_id}", *ready[case_id]).encode()):
                raise Stale
        for case_id in chosen | {int(value) for value in shown} & set(ready):
            if case_id in ready:
                _queue_addition(db, case_id, "queued" if case_id in chosen else "skipped", ready[case_id])
                if case_id in chosen:
                    store.log(db, "addition_approved", case_id)
        return len(chosen)


# Sending follow-ups. Reminders and added details work the same way.

def _claim_follow_up(db):
    """Mark the next one as handled before sending it. hold_changed has just checked that it is still right."""
    for table in ("additions", "reminders"):
        row = db.execute(
            f"""SELECT r.rowid, r.case_id, r.sender, r.recipient, r.subject, r.body, d.message_id FROM {table} r
                JOIN deliveries d ON d.case_id = r.case_id WHERE r.state = 'queued' ORDER BY r.rowid LIMIT 1""").fetchone()
        if row:
            message_id = make_msgid(domain=row[2].rsplit("@", 1)[1])
            db.execute(f"UPDATE {table} SET state = 'review', message_id = ? WHERE rowid = ?", (message_id, row[0]))
            return (table, *row, message_id)
    return None


def _send_follow_up(options, table, row_id, case_id, _sender, recipient, subject, body, reply_to, message_id):
    result = "uncertain"
    try:
        mail.send_email(options, recipient, subject, body, message_id, reply_to=reply_to)
        result = "sent"
    except NotSent as error:
        result = error.kind
    except (OSError, ValueError):
        pass
    name = table[:-1]
    with store.connect(write=True) as db:
        if result in ("sent", "rejected"):
            db.execute(f"UPDATE {table} SET state = ? WHERE rowid = ?", ("accepted" if result == "sent" else "rejected", row_id))
        elif result != "uncertain":
            db.execute(f"UPDATE {table} SET state = 'queued', message_id = NULL WHERE rowid = ?", (row_id,))
            _note_problem(db, options, result)
            return
        store.log(db, f"{name}_{result}", case_id)
        if result == "sent":
            store.set_state(db, "mail_problem", None)
            if table == "additions":  # There is something new to answer, so a finished request is open again.
                db.execute(f"UPDATE cases SET status = 'Sent' WHERE id = ? AND status IN ({','.join('?' * len(ANSWER_TO))})", (case_id, *ANSWER_TO))


def _wait_ends(started, extended, sent_reminder):
    """The local day on which a request becomes late, or None when its date was not recorded."""
    if not started:
        return None
    def day(at, days):
        return datetime.fromisoformat(at).astimezone().date() + timedelta(days=days)
    ends = [day(started, REPLY_DAYS)]
    if extended:
        ends.append(day(extended, EXTRA_DAYS))
    if sent_reminder and sent_reminder["state"] != "rejected":
        ends.append(day(sent_reminder["approved_at"], EXTRA_DAYS))
    return max(ends)


# The overview used by Home and Brokers

def load_cases(db):
    """Tracked requests with everything the pages need. Tests and archived cases are left out."""
    deliveries = dict(db.execute("SELECT case_id, state FROM deliveries"))
    sent = {row[0] for row in db.execute(
        "SELECT DISTINCT case_id FROM events WHERE kind IN ('sent', 'sent_checked', 'form_sent')")}
    replies = {}
    for reply_id, case_id, state, suggestion, *found in db.execute(
        "SELECT rowid, case_id, triage_state, suggestion, sender, subject, received FROM replies ORDER BY rowid DESC"
    ):
        replies.setdefault(case_id, []).append(
            {"id": reply_id, "state": state, "suggestion": json.loads(suggestion) if suggestion else None,
             **dict(zip(("sender", "subject", "received"), found))})
    reminders = {row[0]: dict(zip(("state", "sender", "recipient", "subject", "body", "approved_at"), row[1:])) for row in db.execute(
        "SELECT case_id, state, sender, recipient, subject, body, approved_at FROM reminders")}
    additions = {}
    for case_id, *values in db.execute("SELECT case_id, state, sender, recipient, subject, body, asked FROM additions WHERE state != 'skipped' ORDER BY id"):
        additions.setdefault(case_id, []).append(dict(zip(("state", "sender", "recipient", "subject", "body", "asked"), values)))
    private = {row[0] for row in db.execute("SELECT DISTINCT case_id FROM events WHERE kind = 'keep_private'")}
    started = dict(db.execute(
        f"""SELECT case_id, MAX(at) FROM events WHERE kind IN ({','.join('?' * len(WAIT_EVENTS))}) OR kind = 'status' AND detail = 'Sent'
            GROUP BY case_id""", WAIT_EVENTS))
    extended = dict(db.execute("SELECT case_id, MAX(at) FROM events WHERE kind = 'waiting' GROUP BY case_id"))
    checked = store.get_state(db, "reply_checked")
    looked = bool(store.mailbox_settings(db) and checked and datetime.now(timezone.utc) - datetime.fromisoformat(checked) < FRESH)
    today = datetime.now().astimezone().date()
    # Replies that Shutline understood are recorded at the next run, so they are not shown as tasks.
    due, skipped = repeat_due(db) if repeats(db) else {}, {row[0] for row in db.execute("SELECT broker_id FROM skipped_brokers")}
    adverts = advertising(db)
    settled = ("reviewed", "applied", "pending") if is_automatic(db) else ("reviewed", "applied")
    cases = []
    for case_id, company, email, status, url, broker_id in db.execute(
        "SELECT id, company, email, status, request_url, broker_id FROM cases WHERE is_test = 0 AND replaced_by IS NULL AND status != 'Archived' ORDER BY id"
    ):
        waiting = [r for r in replies.get(case_id, []) if r["state"] not in settled] if status in OPEN_STATUSES else []
        applied = next((r for r in replies.get(case_id, []) if r["state"] == "applied"), None)
        case = {
            "id": case_id, "company": company, "email": email, "status": status, "url": url,
            "broker": directory.for_case(broker_id, url), "delivery": deliveries.get(case_id), "replies": waiting,
            "applied": applied if applied and OUTCOMES[applied["suggestion"]["outcome"]][1] == status else None,
            "sent": deliveries.get(case_id) == "accepted" or case_id in sent,
            "reminder": reminders.get(case_id), "since": started.get(case_id), "late": None, "proposal": None,
            "additions": additions.get(case_id, []), "repeat": due.get(case_id),
        }
        case["repeat_off"] = bool(case["broker"]) and case["broker"]["id"] in skipped
        case["category_off"] = bool(case["broker"]) and bool(case["broker"].get("advertising")) and not adverts
        by_email = case["delivery"] == "accepted"
        ends = _wait_ends(case["since"], extended.get(case_id), case["reminder"])
        queued = case["reminder"] and case["reminder"]["state"] == "queued"
        adding = any(item["state"] == "queued" for item in case["additions"])
        case["addition"] = None if adding or not by_email else addition(db, case_id)
        found = (waiting or [applied or {}])[0].get("suggestion") or {}
        wants = status == "Action needed" or bool(waiting) or case["applied"] and found.get("asks_details")
        case["answer"] = answer(db, case_id) if wants and by_email and not adding else None
        # They found nothing but offered to look again with other details, and there are some they have not had.
        case["offer"] = status == "No data held" and bool(case["answer"] and case["answer"][3]) and case_id not in private
        if case["answer"]:
            *envelope, lines = case["answer"]
            case["answer_text"] = answer_parts(db, case_id)
            case["answer_key"] = fingerprint(f"answer-{case_id}", *envelope, answer_body(db, case_id, lines))
        if status == "Sent" and not waiting and not queued and not adding and not case["addition"] and ends and ends <= today and (looked or not by_email):
            case["proposal"] = None if case["reminder"] else reminder(db, case_id)
            case["late"] = "remind" if case["proposal"] else "check"
        case["group"] = (
            "progress" if status == "Action needed" and adding else "completed" if status in DONE else "refused" if status == "Refused" else "closed" if status == "No reply" and not waiting else "draft" if status == "Draft"
            else "needs" if status in ACTION_STATUSES or waiting or case["late"] else "waiting" if status == "Queued" else "progress"
        )
        cases.append(case)
    return cases


def removal_score(db, cases, region):
    """(confirmed, brokers): how many brokers for the country have confirmed that they deleted the data, hold none or won't
    use it for marketing. Left-out brokers count as unconfirmed. An answer counts until it is time to ask again."""
    if not region:
        return 0, 0
    brokers = {broker["id"] for broker in directory.for_region(region)}
    due, now = repeat_due(db), datetime.now(timezone.utc)
    confirmed = {case["broker"]["id"] for case in cases
                 if case["broker"] and case["status"] in DONE and (case["id"] not in due or due[case["id"]] > now)}
    return len(confirmed & brokers), len(brokers)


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
    needs += [{"kind": "breach", "breach": item} for item in store.get_state(db, "breaches", []) if not item["done"]]
    automatic = is_automatic(db)
    if store.get_state(db, "automatic") is None and profile and store.can_send(options) and store.mailbox_settings(db):
        needs.append({"kind": "automatic"})  # Asked once, after an update from a version that asked about every step.
    pending = to_approve(db) if profile and store.can_send(options) and not automatic else []
    if pending:
        asked = {case["broker"]["id"] for case in cases if case["broker"]}
        needs.append({"kind": "approve", "brokers": pending, "again": all(b["id"] in asked for b in pending), "held": bool(db.execute(
            """SELECT 1 FROM cases c WHERE c.status = 'Draft' AND c.broker_id IS NOT NULL
               AND (SELECT kind FROM events e WHERE e.case_id = c.id ORDER BY e.id DESC LIMIT 1) = 'held' LIMIT 1""").fetchone())})
    adding = [case for case in cases if case["addition"] and not automatic]
    if adding:
        needs.append({"kind": "additions", "cases": adding})
    late = [case for case in cases if case["late"] == "remind"]
    if late and not automatic:
        needs.append({"kind": "reminders", "cases": late})
    checks = [case for case in cases if case["late"] == "check"]
    waiting = [case for case in cases if case["group"] == "needs" and case not in late and (len(checks) < 3 or case not in checks)]
    forms = [case for case in waiting if case["status"] == "Action needed" and not case["email"] and not case["replies"]]
    needs += [{"kind": "case", "case": case} for case in waiting if len(forms) < 3 or case not in forms]
    if len(forms) > 2:  # Keep the list short: one item that leads to the next form.
        needs.append({"kind": "forms", "cases": forms})
    offers = [case for case in cases if case["offer"]]
    if offers:
        needs.append({"kind": "offers", "cases": offers})
    if len(checks) > 2:
        needs.append({"kind": "checks", "cases": checks})
    follow_ups = sum(bool(case["reminder"]) and case["reminder"]["state"] == "queued" and case["status"] == "Sent" for case in cases)
    follow_ups += sum(item["state"] == "queued" for case in cases for item in case["additions"])
    return {
        "cases": cases, "groups": groups, "automatic": automatic, "repeats": repeats(db), "advertising": advertising(db), "breach_alerts": bool(store.get_state(db, "breach_alerts")), "needs": needs, "total": len(cases),
        "sent": sum(case["sent"] for case in cases), "progress": groups["progress"] + groups["waiting"],
        "waiting": groups["waiting"] + follow_ups, "completed": groups["completed"], "refused": groups["refused"], "closed": groups["closed"],
        "paused": bool(store.get_state(db, "paused")), "retrying": problem.get("kind") == "later",
        "blocked": not store.can_send(options) or problem.get("kind") in ("auth", "sender"),
        "outcomes": Counter(case["status"] for case in cases), "score": removal_score(db, cases, profile.get("region")),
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
