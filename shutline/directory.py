"""The broker directory, country names and the exact message each broker would receive."""

import json
from pathlib import Path
from string import Formatter

from store import address

SUBJECT = "Personal data removal request"
EVERYWHERE = "*"


def _load(name):
    return json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"))


BROKERS = {broker["id"]: broker for broker in _load("brokers.json")}
COUNTRIES = dict(_load("countries.json"))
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


def message(broker, profile):
    """Return (recipient, subject, body) exactly as they would be sent."""
    details = {**profile, "country": country(profile["region"])}
    return address(broker["email"]), SUBJECT, broker["email_template"].format_map(details)


def shared_details(broker):
    """Name the personal details in a message, taken from the message itself."""
    if not broker.get("email"):
        return broker.get("form_fields", "See the official page.")
    names = {**FIELD_NAMES, "country": "country"}
    used = {names[field] for _, field, _, _ in Formatter().parse(broker["email_template"]) if field}
    words = [name for name in ("name", "email address", "country") if name in used]
    return "your " + (", ".join(words[:-1]) + " and " + words[-1] if len(words) > 1 else words[0])
