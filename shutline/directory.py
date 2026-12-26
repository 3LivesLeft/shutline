"""The broker directory, country names and the exact message each broker would receive."""

import json
from pathlib import Path
from string import Formatter

from store import address, kept_back

SUBJECT = "Personal data removal request"
EVERYWHERE = "*"


def _load(name):
    return json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"))


BROKERS = {broker["id"]: broker for broker in _load("brokers.json")}
COUNTRIES = dict(_load("countries.json"))
EXTRA_LABELS = {
    "other_emails": ("Other email", "other email address", "other email addresses"), "phones": ("Phone", "phone number", "phone numbers"),
    "other_names": ("Other name", "other name", "other names"), "addresses": ("Address", "postal address", "postal addresses"),
    "handles": ("Social media", "social media handle", "social media handles"),
}
FIELD_NAMES = {"first_name": "name", "last_name": "name", "email": "email address", "region": "country"}


def country(code):
    return COUNTRIES.get(code, code or "your country")


def in_region(broker, region):
    return region in broker["regions"] or EVERYWHERE in broker["regions"]


def for_region(region):
    """Brokers for a country, the ones specific to it first."""
    found = [broker for broker in BROKERS.values() if in_region(broker, region)]
    return sorted(found, key=lambda broker: EVERYWHERE in broker["regions"])


def for_case(broker_id, request_url):
    """Older form cases saved the route but not the broker."""
    if broker_id in BROKERS:
        return BROKERS[broker_id]
    return next((b for b in BROKERS.values() if request_url and b["route"] == request_url), None)


def extra_lines(profile, broker=None, everything=False):
    """The optional details as they appear in a message, one per line. Kinds that wait until a broker asks are left out,
    unless `everything` is wanted. Some brokers match only on email addresses, so they get nothing else."""
    back = () if everything else kept_back(profile)
    only = ("other_emails",) if (broker or {}).get("email_only") and not everything else EXTRA_LABELS
    return [f"{label}: {value}" for key, (label, *_) in EXTRA_LABELS.items() if key in only and key not in back for value in profile.get(key, ())]


def message(broker, profile):
    """Return (recipient, subject, body) exactly as they would be sent."""
    details = {**profile, "country": country(profile["region"])}
    details["email"] = "\n".join([profile["email"], *extra_lines(profile, broker)])  # Templates end a line with the email address.
    return address(broker["email"]), SUBJECT, broker["email_template"].format_map(details)


def shared_details(broker, body):
    """Name the personal details in a message, taken from the message itself."""
    names = {**FIELD_NAMES, "region": "country", "country": "country"}
    used = {names[field] for _, field, _, _ in Formatter().parse(broker["email_template"]) if field}
    words = [name for name in ("name", "email address", "country") if name in used] + extra_words(body)
    return "your " + (", ".join(words[:-1]) + " and " + words[-1] if len(words) > 1 else words[0])


def extra_words(body):
    counts = [(sum(line.startswith(label + ": ") for line in body.splitlines()), one, many) for label, one, many in EXTRA_LABELS.values()]
    return [f"{count} {one if count == 1 else many}" for count, one, many in counts if count]
