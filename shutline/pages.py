"""HTML for every screen. Text from outside is always escaped, and links are relative for Home Assistant Ingress."""

import html
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

import automation
import charts
import directory
import mail
import store
from automation import OUTCOMES, TOKEN
from store import DONE

REQUEST_BODY = (
    "Hello,\n\nPlease confirm whether you hold personal data about me "
    "and erase it where applicable. Please let me know the outcome or what "
    "information you need to identify my records.\n\nThank you."
)
TEST_SUBJECT = "Shutline reply test"
TEST_BODY = "This is a Shutline reply test. Please reply to this message in the same email thread."
e = html.escape

ICONS = {
    "ok": '<path d="M5 12.5l4.5 4.5L19 7.5"/>', "x": '<path d="M7 7l10 10M17 7L7 17"/>', "go": '<path d="M9 6l6 6-6 6"/>',
    "back": '<path d="M15 6l-6 6 6 6"/>', "send": '<path d="M4 12l16-7-6 15-3-6z"/>',
    "mail": '<path d="M4 6h16v12H4zM4 7l8 6 8-6"/>', "clock": '<path d="M12 8v4.5l3 2"/><circle cx="12" cy="12" r="8.5"/>',
    "you": '<path d="M12 7v6M12 16.8v.2"/><circle cx="12" cy="12" r="9"/>',
    "home": '<path d="M4 11l8-7 8 7v9h-5v-6H9v6H4z"/>', "list": '<path d="M9 6h11M9 12h11M9 18h11M4.5 6h.1M4.5 12h.1M4.5 18h.1"/>',
    "gear": '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
    "form": '<path d="M6 3h9l4 4v14H6zM9.5 11h6M9.5 15h6"/>', "pause": '<path d="M9 6v12M15 6v12"/>',
    "play": '<path d="M8 5.5v13l10-6.5z"/>', "out": '<path d="M10 5H5v14h14v-5M14 4h6v6M20 4l-9 9"/>',
}
# The two slats from the icon, drawn in the text colour.
LOGO = '<svg class="logo" viewBox="50 74 156 108" width="35" height="24" aria-hidden="true"><path d="M83 74h122l-36 46H50zM87 136h118v46H51z"/></svg>'
MESSAGES = {
    "saved": "Your details are saved.", "started": "Approved. Your requests are being sent in the background.",
    "approved": "Approved. Your new requests will be sent in the background.", "choices": "Your choices are saved.",
    "outcome": "Saved.", "connected": "Your email is connected.", "disconnected": "Your email is disconnected.",
    "cancelled": "That email won’t be sent.", "paused": "Sending is paused.", "resumed": "Sending is on again.",
    "mail_saved": "Mail settings saved.", "test_ok": "Both checks passed. Your email is working.",
    "added": "Added.", "auto_on": "Done. Shutline takes it from here.", "restored": "Added back. Shutline will contact them shortly.", "undone": "Undone. Tell us what they said.", "reminded": "Approved. Your reminders will be sent in the background.", "waiting": "OK. Shutline will check again in two weeks.",
    "reminder_cancelled": "That reminder won’t be sent.", "added_details": "Approved. Those details will be sent in the background.",
    "cancel_addition": "Those details won’t be sent to this broker.", "saved_more": "Your details are saved. Choose who should get the new ones.", "sent": "Sent.", "suggest_on": "Suggested outcomes are on.", "suggest_off": "Suggested outcomes are off.",
    "breach_on": "Shutline will look for breach alerts.", "breach_off": "Shutline won’t look for breach alerts. Any it had found are forgotten.",
}
ERRORS = {
    "invalid": "Something in that form wasn’t right. Check it and try again.",
    "details": "Check your details. Each email address and phone number needs its own line, with up to 10 of each.",
    "stale": "The messages changed since you opened this page. Check them again below. Nothing was sent.",
    "nothing": "Tick at least one broker to start.",
    "no_details": "Tick at least one detail to send.",
    "check_network": "Couldn’t reach your mailbox. Shutline will try again in 15 minutes.",
    "check_auth": "Your email provider didn’t let Shutline in. Reconnect your email.",
    "uncertain": "Shutline couldn’t confirm that the email was sent. It won’t try again.",
    "not_sent": "Your email provider didn’t accept that message. It wasn’t sent.",
    "same_address": "Use a second email address that you control for the reply test.",
}


# Building blocks

def icon(name, size=20):
    return f'<svg class="i" width="{size}" height="{size}" viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>'


def plural(count, one, many=None):
    return f"{count} {one if count == 1 else many or one + 's'}"


def when(at):
    if not at:
        return "Date not recorded"
    moment = datetime.fromisoformat(at).astimezone()
    day, today = moment.date(), date.today()
    name = "Today" if day == today else "Yesterday" if day == today - timedelta(days=1) else f"{day.day} {day:%B}"
    if day.year != today.year:
        name += f" {day.year}"
    return f"{name}, {moment:%H:%M}"


def form(content, action="./", style=""):
    return f'<form method="post" action="{action}" class="{style}"><input type="hidden" name="token" value="{TOKEN}">{content}</form>'


def button(label, name="", value="", style="primary", busy="", symbol=""):
    attributes = f' name="{name}" value="{e(str(value))}"' if name else ""
    waiting = f' data-busy="{e(busy)}"' if busy else ""
    return f'<button class="{style}"{attributes}{waiting}>{icon(symbol, 18) if symbol else ""}{e(label)}</button>'


def link_out(url, label, style=""):
    return (f'<a class="{style}" href="{e(url)}" target="_blank" rel="noopener noreferrer">{e(label)} {icon("out", 15)}'
            '<span class="hidden"> (opens in a new tab)</span></a>')


def title(heading, text=""):
    return f'<div class="title"><h1>{heading}</h1>{f"<p>{text}</p>" if text else ""}</div>'


def row(symbol, tone, heading, text, action=""):
    return f'<li><span class="mark {tone}">{icon(symbol)}</span><div class="grow"><h3>{heading}</h3><p class="small">{text}</p></div>{action}</li>'


def notice(query):
    message, error = query.get("ok", [""])[0], query.get("error", [""])[0]
    if message.startswith("replies-") and message[8:].isdigit():
        count = int(message[8:])
        return f'<p class="notice" role="status">{"No new replies." if not count else plural(count, "new reply", "new replies") + " found."}</p>'
    if error in ERRORS:
        return f'<p class="notice bad" role="alert">{ERRORS[error]}</p>'
    return f'<p class="notice" role="status">{MESSAGES[message]}</p>' if message in MESSAGES else ""


def document(name, body, live=""):
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark"><meta name="theme-color" content="#66fbb5" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#01052e" media="(prefers-color-scheme: dark)"><title>{e(name)} · Shutline</title>
<link rel="icon" href="./icon.png"><link rel="stylesheet" href="./app.css"><script src="./app.js" defer></script></head>
<body{f' data-live="{live}"' if live else ""}><a class="skip" href="#main">Skip to content</a>{body}</body></html>'''


def shell(section, name, content, query=None, live=""):
    def tabs(size):
        return "".join(
            f'<a href="{url}"{" aria-current=page" if label == section else ""}>{icon(symbol, size) if size else ""}{label}</a>'
            for label, symbol, url in (("Home", "home", "./"), ("Brokers", "list", "./brokers"), ("Settings", "gear", "./settings"))
        )
    return document(name, f'''<header class="top">{LOGO}<span>Shutline</span>
<nav class="wide-only" aria-label="Main">{tabs(0)}</nav></header>
<main id="main">{notice(query or {})}{content}</main><nav class="tabbar" aria-label="Main">{tabs(24)}</nav>''', live)


def simple(name, text, url="./", label="Go to Home"):
    return document(name, f'''<header class="top">{LOGO}<span>Shutline</span></header>
<main id="main">{title(e(name), e(text))}<a class="button primary" href="{url}">{e(label)}</a></main>''')


# Setup

SETUP = ("details", "email", "review")


def setup_page(number, name, content, query):
    steps = "".join(
        f'<li class="{"now" if index == number else "past" if index < number else ""}"{" aria-current=step" if index == number else ""}>{label}</li>'
        for index, label in enumerate(("Your details", "Connect email", "Review"), 1)
    )
    return document(name, f'''<header class="top">{LOGO}<span>Shutline</span>
<span class="step">Step {number} of 3</span></header><nav aria-label="Setup progress"><ol class="steps">{steps}</ol></nav>
<main id="main" class="{"" if number == 3 else "slim"}">{notice(query)}{content}</main>''')


EXTRA_HELP = {"other_emails": "Other email addresses", "phones": "Phone numbers", "other_names": "Other names you’ve used", "addresses": "Postal addresses", "handles": "Social media handles or profile links"}


CHECKS = {
    "other_emails": ' inputmode="email" autocapitalize="off" spellcheck="false" data-lines="[^\\s@]+@[^\\s@]+" data-problem="Put one complete email address on each line."',
    "phones": ' data-lines="[+0-9 ().\\-]{5,30}" data-problem="Put one phone number on each line, using only numbers and + ( ) . -"',
}


def detail_fields(profile):
    # Details saved before this choice existed keep going to every broker.
    back = profile["ask"] if "ask" in profile else [key for key in store.KEPT_BACK if not profile.get(key)]
    extras = "".join(
        f'''<div class="extra"><label>{label}<textarea name="{key}" rows="{max(2, len(profile.get(key, ())))}" maxlength="2100"{CHECKS.get(key, "")}>{e(chr(10).join(profile.get(key, ())))}</textarea></label>
<label class="tick"><input type="checkbox" name="share_{key}" value="yes"{" checked" if key not in back else ""}>Send to every broker<span class="hidden">: {label.lower()}</span></label></div>'''
        for key, label in EXTRA_HELP.items())
    region = profile.get("region", "")
    options = "".join(
        f'<option value="{code}"{" selected" if code == region else ""}>{e(name)}</option>' for code, name in directory.COUNTRIES.items())
    if region and region not in directory.COUNTRIES:
        options += f'<option value="{e(region)}" selected>{e(region)}</option>'
    return f'''<label>First name<input name="first_name" autocomplete="given-name" maxlength="254" required value="{e(profile.get("first_name", ""))}"></label>
<label>Last name<input name="last_name" autocomplete="family-name" maxlength="254" required value="{e(profile.get("last_name", ""))}"></label>
<label>Email address<input name="email" type="email" autocomplete="email" maxlength="254" required aria-describedby="email-help" value="{e(profile.get("email", ""))}"></label>
<p class="help" id="email-help">Use the address companies are most likely to have.</p>
<label>Country<select name="region" autocomplete="country" required aria-describedby="country-help"><option value="">Choose your country</option>{options}</select></label>
<p class="help" id="country-help">This decides which brokers we show you.</p>
<details class="more"{" open" if any(profile.get(key) for key in EXTRA_HELP) else ""}><summary>Other details (optional)</summary><div class="fields">
<p class="small">Brokers may hold an old email address or name. Tick “Send to every broker” to put a detail in every request. Leave it unticked and Shutline keeps it until a broker asks for more. Then you choose what to send. Put each one on its own line.</p><input type="hidden" name="share_shown" value="1">
{extras}</div></details>'''


def setup_details(profile, query):
    return setup_page(1, "Your details", title(
        "Let’s start with you", "Brokers need these details to find your records. They stay on this device until you approve a message."
    ) + form(detail_fields(profile) + button("Continue", "do", "save_details"), "./setup", "fields draft"), query)


def likely_address(provider, email):
    """Suggest the address from the user's details, unless it clearly belongs to another provider."""
    domain = email.rpartition("@")[2].lower()
    known = {"gmail": ("gmail.", "googlemail."), "icloud": ("icloud.", "me.com", "mac.com"), "yahoo": ("yahoo.", "ymail."),
             "fastmail": ("fastmail.",), "none": ("outlook.", "hotmail.", "live.", "msn.")}
    owner = next((key for key, starts in known.items() if domain.startswith(starts)), provider)
    return email if owner == provider else ""


def connect_view(provider, attempt, options, mailbox, profile, action, choose):
    """Choose a provider, follow its steps, then see what the test found."""
    if provider not in mail.MAIL_PROVIDERS and provider != "custom":
        picks = "".join(
            f'<a class="pick" href="{action}?provider={key}"><b aria-hidden="true">{details["name"][0]}</b><span>{details["name"]}</span>{icon("go")}</a>'
            for key, details in mail.MAIL_PROVIDERS.items())
        return title("Connect your email", "Shutline sends requests from your own address, then watches for replies to them.") + f'''
<div class="picks">{picks}<a class="pick" href="{action}?provider=custom"><b aria-hidden="true">…</b>
<span>Another provider<small>You’ll need its mail server details</small></span>{icon("go")}</a></div>
<p class="small">Outlook.com and Hotmail can’t connect yet. They need a sign-in method Shutline doesn’t support.</p>'''
    details = mail.MAIL_PROVIDERS.get(provider, {"name": "your provider", "company": "Your provider"})
    failed = attempt.get("provider") == provider and attempt.get("sending")
    result = failure(details, provider, attempt) if failed else ""
    email = attempt.get("email") or (options.get("smtp_sender", "") if mail.provider_of(options) == provider else "")
    email = email or likely_address(provider, profile.get("email", ""))
    kept = bool(failed and attempt.get("kept"))
    password_help = f"This isn’t your normal {details['company']} password." if provider != "custom" else "Many providers need an app password here."
    fields = f'''<input type="hidden" name="provider" value="{provider}">
<label>{e(details["name"] if provider != "custom" else "Email")} address<input name="provider_email" type="email" autocomplete="email" maxlength="254" required value="{e(email)}"></label>
<label>App password<input name="provider_password" type="password" autocomplete="off" maxlength="512" aria-describedby="password-help"{"" if kept else " required"}></label>
<p class="help" id="password-help">{"Leave this blank to test the same password again." if kept else e(password_help)}</p>'''
    if provider == "custom":
        saved = attempt.get("servers") or {
            "smtp_host": options.get("smtp_host", ""), "smtp_port": options.get("smtp_port", 465), "smtp_security": options.get("smtp_security", "tls"),
            "imap_host": mailbox.get("host", ""), "imap_port": mailbox.get("port", 993)}
        starttls = " selected" if saved["smtp_security"] == "starttls" else ""
        fields += f'''<h2>Mail server details</h2><p class="small">Your provider’s help pages list these.</p>
<label>Server for sending<input name="smtp_host" required maxlength="253" placeholder="smtp.example.com" value="{e(str(saved["smtp_host"]))}"></label>
<div class="pair"><label>Port<input name="smtp_port" type="number" min="1" max="65535" required value="{e(str(saved["smtp_port"]))}"></label>
<label>Security<select name="smtp_security"><option value="tls">SSL/TLS</option><option value="starttls"{starttls}>STARTTLS</option></select></label></div>
<label>Server for receiving<input name="imap_host" required maxlength="253" placeholder="imap.example.com" value="{e(str(saved["imap_host"]))}"></label>
<label>Port<input name="imap_port" type="number" min="1" max="65535" required value="{e(str(saved["imap_port"]))}"></label>'''
    guide = ""
    if provider != "custom" and not failed:
        (first, first_help), (second, second_help) = details["steps"]
        guide = f'''<h2 class="hidden">How to get an app password</h2><ol class="card numbered"><li><b aria-hidden="true">1</b><div><h3>{first}</h3><p class="small">{first_help}</p>
{link_out(details["page"], f"Open {details['company']}’s page")}</div></li><li><b aria-hidden="true">2</b><div><h3>{second}</h3><p class="small">{second_help}</p></div></li>
<li><b aria-hidden="true">3</b><div><h3>Paste it below</h3><p class="small">{link_out(details["help"], f"{details['company']}’s own guide")}</p></div></li></ol>'''
    heading = result or title(
        f"Connect {e(details['name'])}",
        "An app password lets Shutline use your mail without knowing your main password. You can cancel it at any time."
        if provider != "custom" else "Shutline tests sending and reply checking before it saves anything.")
    submit = button("Try again" if failed else "Connect and test", "do", "connect",
                    busy="Testing your email. This can take up to 30 seconds.")
    return f'''{heading}{guide}{form(fields + submit, action, "fields")}
<a class="quiet" href="{choose}">Choose a different provider</a>'''


def failure(details, provider, attempt):
    """Say what went wrong and the most likely fix, without mail jargon."""
    name, company = e(details["name"]), e(details["company"])
    sending, replies = attempt["sending"], attempt.get("replies")
    reason = replies if sending == "ok" else sending
    extra = f'<p>{link_out(details["page"], "Create a new app password")}</p>' if provider != "custom" else ""
    heading, fix = {
        "auth": ("That password didn’t work", (
            f"Use the 16-letter app password, not your normal Google password. If you’re unsure, create a new one and paste it here."
            if provider == "gmail" else "Use an app password, not your normal password, and check the email address. If you’re unsure, create a new app password.")),
        "sender": ("That address can’t send", "Check that the email address belongs to this account."),
        "refused": ("The test email wasn’t accepted", f"{company} wouldn’t deliver a test to your own address. Check the address for typing mistakes."),
        "folder": ("Your inbox didn’t open", "The sign-in worked, but the inbox couldn’t be opened. Check that mail access is allowed in your account’s settings."),
        "network": (f"We couldn’t reach {name}", "Check that Home Assistant has an internet connection, then try again."
                    + (" Check the server names and ports too." if provider == "custom" else "")),
    }[reason]
    if sending == "ok" and reason == "auth":
        heading, fix = "Reply checking didn’t work", (
            "Sending worked, but the mailbox didn’t open. The app password may not cover reading mail. Create one that allows both sending and reading.")
    if reason != "auth":
        extra = ""
    said = {"auth": f"{company} didn’t accept the app password", "network": "No connection", "sender": "The address wasn’t accepted",
            "refused": "The test email wasn’t accepted", "folder": "The inbox couldn’t be opened"}
    rows = row("ok", "", "Sending email", f"Test sent to {e(attempt.get('email', ''))}") if sending == "ok" else row("x", "bad", "Sending email", said[sending])
    rows += row("x", "bad", "Checking for replies", said[replies]) if replies else row("clock", "plain", "Checking for replies", "Not tested yet")
    return f'''{title(heading, "Nothing was sent to any broker. This is usually quick to fix.")}<h2 class="hidden">Test results</h2><ul class="card rows">{rows}</ul>
<div class="notice bad" role="alert"><h2>How to fix it</h2><p>{fix}</p>{extra}</div>'''


def setup_email(attempt, options, mailbox, profile, query):
    if "provider" not in query and not attempt.get("sending") and store.can_send(options) and mailbox:
        return setup_page(2, "Connect your email", title("Your email is already connected", f"Shutline will use {e(options['smtp_sender'])}. Test it to carry on.")
                          + form(button("Test and continue", "do", "test_connection", busy="Testing your email. This can take up to 30 seconds."), "./setup")
                          + '<a class="quiet" href="./setup?provider=">Use a different email account</a>', query)
    provider = query.get("provider", [attempt.get("provider", "")])[0]
    view = connect_view(provider, attempt, options, mailbox, profile, "./setup", "./setup?provider=")
    back = "" if provider else '<a class="quiet" href="./setup?step=details">Back</a>'
    return setup_page(2, "Connect your email", view + back, query)


DOES = ("Sends your requests, and contacts new brokers we add for your country", "Reads replies to those requests, on this device only",
        "Records each outcome, and you can undo it", "Sends one reminder if there’s no answer after 30 days",
        "Shares details you marked “Send to every broker”, including any you add later",
        "Asks again about once a year, because brokers can collect your data again")


def mode_choice(automatic, suggest):
    modes = (("auto", automatic, "Do it all for me", "Shutline sends, reads replies, records outcomes and follows up. You only see what it can’t do."),
             ("yes", suggest and not automatic, "Ask me first", "It suggests what each reply means and asks before every step."),
             ("no", not suggest and not automatic, "Don’t read my replies", "It tells you a reply arrived and never opens the text."))
    return '<fieldset class="choices"><legend>How should Shutline work?</legend>' + "".join(
        f'''<label class="choice"><input type="radio" name="suggest" value="{value}"{" checked" if chosen else ""}><span><strong>{label}</strong>
<small>{text}</small></span></label>''' for value, chosen, label, text in modes) + "</fieldset>"


def automatic_page(query):
    """Shown once after an update, because the user had only agreed to approve each step."""
    points = "".join(f"<li>{icon('ok')}<span>{text}</span></li>" for text in DOES)
    return shell("Home", "Let Shutline do the rest", f'<a class="back" href="./">{icon("back", 18)}Home</a>' + title(
        "Let Shutline do the rest?", "You won’t need to approve each step. You’ll only see what it can’t do, such as forms and ID checks.") + form(
        f'''<section class="card"><h2>What it does by itself</h2><ul class="points">{points}</ul>
<p class="small">Brokers you left out stay left out. You can pause or change this in Settings.</p></section>
{button("Do it all for me", "suggest", "auto")}{button("Keep asking me", "suggest", "yes", "")}''', "./", "narrow stack"), query)


def message_box(sender, recipient, subject, body):
    return f'''<dl class="envelope"><div><dt>From</dt><dd>{e(sender)}</dd></div><div><dt>To</dt><dd>{e(recipient)}</dd></div>
<div><dt>Subject</dt><dd>{e(subject)}</dd></div></dl><p class="message">{e(body)}</p>'''


def form_asks(broker, label):
    if not broker.get("form_fields"):
        return "We couldn’t check which details this form needs. Look before you fill it in."
    return f"<strong>{label}</strong> {e(broker['form_fields'])}"


def advertising_choice(checked, text):
    return f'''<input type="hidden" name="advertising_shown" value="1"><label class="choice"><input type="checkbox" name="advertising" value="yes"{" checked" if checked else ""}><span><strong>Include advertising companies</strong>
<small>{text}</small></span></label>'''


def approval_form(brokers, profile, options, setup, tracked=0):
    """Every message exactly as it would be sent. Used by setup and by later approvals."""
    emails, forms = [], []
    for broker in brokers:
        key, name = e(broker["id"]), e(broker["name"])
        why = e(broker.get("relevance", broker["guidance"]))
        item = "<li data-advert>" if broker.get("advertising") else "<li>"
        shown = f'<input type="hidden" name="shown" value="{key}">'
        if broker.get("email"):
            sender, recipient, subject, body, signature = automation.snapshot(broker, profile, options)
            emails.append(f'''{item}{shown}<input type="checkbox" id="b-{key}" name="approve" value="{key}:{signature}" checked data-email>
<div class="grow"><h3><label for="b-{key}">{name}</label></h3><p class="small">{why}</p>
<p class="small ink"><strong>Will receive:</strong> {e(directory.shared_details(broker, body))}</p>
<details class="more"><summary>Read the exact message</summary>{message_box(sender, recipient, subject, body)}
<p class="small">{link_out(broker["source"], "Where this address comes from")}</p></details></div></li>''')
        else:
            forms.append(f'''{item}{shown}<input type="checkbox" id="b-{key}" name="form" value="{key}" checked>
<div class="grow"><h3><label for="b-{key}">{name}</label></h3><p class="small">{why}</p>
<p class="small ink">{form_asks(broker, "Their form asks for:")}</p></div></li>''')
    place = e(directory.country(profile["region"]))
    lists, adverts = "", sum(bool(broker.get("advertising")) for broker in brokers)
    if adverts:
        lists += advertising_choice(True, f"{adverts} of these companies {'uses' if adverts == 1 else 'use'} data about people to target adverts. Asking them to stop means sending them your email address, and some may not be able to find you. Untick to leave {'it' if adverts == 1 else 'them all'} out.")
    if emails:
        lists += f'<section><h2>{"We’ll email these" if len(emails) > 1 else "We’ll email"} <span data-count>{len(emails)}</span></h2><ul class="card rows ticks">{"".join(emails)}</ul></section>'
    if forms:
        many = len(forms) > 1
        lists += f'''<section><h2>{"For you to do" if many else "One for you to do"}</h2>
<p class="small">{"These brokers use forms" if many else "This broker uses a form"}. We’ll add {"them" if many else "it"} to “Needs you” with the official link. Nothing is sent for you.</p>
<ul class="card rows ticks">{"".join(forms)}</ul></section>'''
    if not lists:
        done = "You’ve already contacted every broker we have for" if tracked else "We don’t have any checked brokers yet for"
        return f'''<section class="card"><h2>{done} {place}</h2><p>New ones arrive with app updates. When one fits your country, Shutline asks you before it sends anything.</p>
{form(button("Finish setup" if setup else "Back to Home", "do", "approve"), "./setup" if setup else "./approve")}</section>'''
    sender = e(options.get("smtp_sender", ""))
    label = "Start removing my data" if setup else "Approve and send" if emails else "Add to my list"
    points = "".join(f"<li>{icon(symbol)}<span>{text}</span></li>" for symbol, text in (
        *((("send", f"Emails go out from {sender}, one at a time"),) if emails else ()),
        *((("mail", "Replies are matched and shown on Home"),) if emails and not setup else ()),
        ("pause", "You can pause at any time")))
    promise = "You’re approving only the messages shown here. If your details, a message or an address changes, Shutline asks again."
    choice = ""
    if setup:
        does = "".join(f"<li>{icon('ok')}<span>{text}</span></li>" for text in DOES)
        choice = f'''<label class="choice"><input type="checkbox" name="automatic" value="yes" checked><span><strong>Do it all for me</strong>
<small>You only see what Shutline can’t do, such as forms and ID checks.</small></span></label><ul class="points">{does}</ul>'''
        promise = "Untick “Do it all for me” and Shutline only suggests what replies mean, then asks before each step. You can change this in Settings."
    side = f'''<aside class="card side"><h2>What happens next</h2>{choice}<ul class="points">{points}</ul>{button(label, "do", "approve", busy="Saving your approval.")}
<p class="small">{promise}</p>
<p class="small">These companies handle data about people. Being listed here doesn’t mean they hold yours.</p></aside>'''
    return form(f'<div class="split"><div class="column">{lists}</div>{side}</div>', "./setup" if setup else "./approve", "approval" + (" draft" if setup else ""))


def setup_review(brokers, profile, options, tracked, query):
    return setup_page(3, "Review and start", title("Review and start", "Untick anyone you don’t want to contact." if brokers else "")
                      + approval_form(brokers, profile, options, True, tracked) + '<a class="quiet" href="./setup?step=details">Change my details</a>', query)


def approve_page(brokers, profile, options, tracked, query):
    return shell("Home", "Approve messages", f'<a class="back" href="./">{icon("back", 18)}Home</a>' + title(
        "Check before we send" if brokers else "Nothing to approve", "Untick anyone you don’t want to contact." if brokers else "")
        + (approval_form(brokers, profile, options, False, tracked) if brokers else '<a class="button primary" href="./">Back to Home</a>'), query)


# Home

def case_url(case):
    return f"./broker?id={quote(case['broker']['id'])}" if case["broker"] else f"./broker?case={case['id']}"


def task(case):
    """(icon, heading, explanation, button) for something only the user can do."""
    name, status, broker = e(case["company"]), case["status"], case["broker"]
    if status == "Delivery needs review":
        return "you", f"Did your email to {name} go?", "We couldn’t confirm it. Check your Sent folder.", "Check"
    if case["replies"]:
        latest = case["replies"][0]
        if latest["state"] == "pending":
            meaning = OUTCOMES[latest["suggestion"]["outcome"]][0]
            return "mail", f"{name} replied", f"It looks like {meaning[0].lower()}{meaning[1:]}.", "Check the reply"
        return "mail", f"{name} replied", "Read it in your inbox, then tell us what they said.", "Record the reply"
    if status == "Awaiting email confirmation":
        return "mail", f"Confirm your request to {name}", "Click the link in the email they sent you.", "Open steps"
    if status == "Confirmation link failed":
        return "you", f"{name}’s link didn’t work", "Ask them for a new one.", "Open steps"
    if case["late"]:
        return "clock", f"No answer from {name} yet", "Decide what to do next.", "See options"
    if broker and not broker.get("email") or not case["email"]:
        return "form", f"{name} has a form", "Fill it in on their official page.", "Open steps"
    if case["delivery"] == "rejected":
        return "form", f"Your email didn’t reach {name}", "Use their official page instead.", "Open steps"
    return "you", f"{name} needs something from you", "Check their reply in your inbox.", "Open steps"


def breach_row(breach, first):
    """Links only to the Have I Been Pwned home page, never to anything in the email."""
    heading = f"Your details were in the {e(breach['name'])} breach" if breach["name"] else "Have I Been Pwned sent you an alert"
    action = link_out("https://haveibeenpwned.com/", "See what leaked", "button small-button" + (" primary" if first else ""))
    done = form(f'<input type="hidden" name="breach" value="{e(breach["key"])}">' + button("Done", "do", "breach_done", "small-button"))
    return row("you", "warn", heading, f"Alert sent: {when(breach['at'])}. Search for your email address on their site, then change any password that leaked.",
               f'<div class="actions">{action}{done}</div>')


def breach_card(enabled, connected):
    choice = form(f'''<label class="choice"><input type="checkbox" name="alerts" value="yes"{" checked" if enabled else ""}><span><strong>Look for breach alerts</strong>
<small>Shutline checks your inbox for emails from Have I Been Pwned and shows new alerts on Home. It looks only at the sender, subject and date.</small></span></label>'''
                  + button("Save", "do", "breach_alerts", ""), "./settings", "fields") if connected else ""
    return f'''<section class="card" id="breaches"><h2>Data breaches</h2>
<p class="small">Have I Been Pwned is a free service that emails you if your address appears in a new data breach. Sign up once for each address you use. Shutline doesn’t send them anything.</p>
<p>{link_out("https://haveibeenpwned.com/NotifyMe", "Get breach alerts", "button")}</p>{choice}</section>'''


def needs_list(view):
    items = []
    for index, need in enumerate(view["needs"]):
        kind = need["kind"]
        if kind == "breach":
            items.append(breach_row(need["breach"], index == 0))
            continue
        if kind == "case":
            symbol, heading, text, label = task(need["case"])
            url = case_url(need["case"])
        elif kind == "approve":
            emails, count = sum(bool(b.get("email")) for b in need["brokers"]), len(need["brokers"])
            symbol, label, url = "send", "Review", "./approve"
            heading = f"Approve {plural(emails, 'message')}" if emails else f"{plural(count, 'broker')} to review"
            text = "Something changed, so we need your OK again." if need["held"] else "It’s been a year, so it’s time to ask again." if need["again"] else "Nothing is sent until you say so."
        elif kind == "automatic":
            symbol, label, url = "ok", "Take a look", "./automatic"
            heading, text = "Let Shutline do the rest?", "It can now handle replies and reminders without asking you."
        elif kind == "additions":
            count, first = len(need["cases"]), e(need["cases"][0]["company"])
            symbol, label, url = "send", "Review", "./more"
            heading = f"Tell {first if count == 1 else f'{count} brokers'} about your new details?"
            text = "You added details after your request was sent."
        elif kind == "reminders":
            count, first = len(need["cases"]), e(need["cases"][0]["company"])
            symbol, label, url = "clock", "Review reminder" + ("s" if count > 1 else ""), "./reminders"
            heading = f"No answer from {first} yet" if count == 1 else f"No answer from {count} brokers yet"
            text = "It’s been a while. Send a polite reminder?"
        elif kind == "offers":
            following, count = need["cases"][0], len(need["cases"])
            symbol, label, url = "mail", "Take a look", case_url(following)
            heading = f"{e(following['company'])} can look again" if count == 1 else f"{count} brokers can look again"
            text = "They found nothing, but may with other details. You choose what to send." + ("" if count == 1 else f" Next: {e(following['company'])}.")
        elif kind == "checks":
            following = need["cases"][0]
            symbol, label, url = "clock", "Open the next one", case_url(following)
            heading, text = f"{len(need['cases'])} requests with no answer yet", f"Decide what to do with each. Next: {e(following['company'])}."
        elif kind == "forms":
            following = need["cases"][0]
            symbol, label, url = "form", "Open the next one", case_url(following)
            heading, text = f"{len(need['cases'])} forms to fill in", f"Do them whenever you like. Next: {e(following['company'])}."
        else:
            symbol = "mail"
            heading, text, label, url = {
                "details": ("Add your details", "Brokers need them to find your records.", "Add details", "./settings"),
                "connect": ("Connect your email", "Shutline can’t send or check replies without it.", "Connect", "./email"),
                "reconnect": ("Reconnect your email", "Your provider stopped accepting the app password. Nothing is lost.", "Reconnect", "./email"),
            }[kind]
        items.append(row(symbol, "warn", heading, text, f'<a class="button small-button{" primary" if index == 0 else ""}" href="{url}">{label}</a>'))
    return f'<section><h2>Needs you</h2><ul class="card rows needs">{"".join(items)}</ul></section>' if items else ""


def headline(view):
    needs, progress, waiting = len(view["needs"]), view["progress"], view["waiting"]
    if needs:
        text = ("Your other request is in progress." if progress == 1 else f"Your other {progress} requests are in progress.") if progress else "Nothing else to do."
        if view["paused"] and waiting:
            text += " Sending is paused."
        return f"{needs} thing{'s need' if needs > 1 else ' needs'} you", text
    if view["paused"] and waiting:
        return "Sending is paused", f"{plural(waiting, 'email')} won’t go until you resume."
    if waiting:
        return "Your requests are on their way", f"{plural(waiting, 'email')} waiting to go. Nothing needed from you."
    if progress:
        return f"{plural(progress, 'request')} in progress", "Nothing needed from you."
    if view["total"]:
        return "Every request has an outcome", "Nothing needed from you."
    return "Nothing to send yet", "When there’s a broker for your country, you’ll see it here."


def sending_card(view, action_url="./"):
    waiting = view["waiting"]
    if view["paused"]:
        text = f"{plural(waiting, 'email')} held until you resume." if waiting else "Nothing will be sent until you resume."
        action, heading, style = button("Resume", "do", "resume", "primary small-button", symbol="play"), "Sending is paused", " paused"
    else:
        text = f"{plural(waiting, 'email is', 'emails are')} waiting to go." if waiting else "Nothing is waiting to send."
        if view["retrying"] and waiting:
            text = "Can’t reach your email provider right now. We’ll try again soon."
        heading = "Automatic sending is on"
        if view["blocked"]:
            heading = "Sending has stopped"
            text = f"{plural(waiting, 'email')} held until you reconnect." if waiting else "Reconnect your email to send requests."
        action, style = button("Pause", "do", "pause", "small-button", symbol="pause"), ""
    return f'<section class="card sending{style}"><div class="grow"><h2>{heading}</h2><p class="small">{text}</p></div>{form(action, action_url)}</section>'


EVENTS = {
    "existing": ("clock", "{0} was already in your list", "Already in your list"),
    "added": ("list", "You added {0}", "You added this request"),
    "approved": ("ok", "You approved the message to {0}", "You approved the message"),
    "sent": ("send", "Your request to {0} was sent", "Request sent"),
    "sent_checked": ("send", "You confirmed that your request to {0} was sent", "You found it in your Sent folder"),
    "form_added": ("form", "{0}’s form was added to your list", "Added to your list"),
    "form_sent": ("send", "You sent {0}’s form", "You sent their form"),
    "you_replied": ("mail", "You replied to {0}", "You dealt with their question"),
    "confirmed": ("ok", "You confirmed your request to {0}", "You confirmed your request"),
    "link_failed": ("you", "{0}’s confirmation link didn’t work", "The confirmation link didn’t work"),
    "uncertain": ("you", "We couldn’t confirm your request to {0} was sent", "We couldn’t confirm this was sent"),
    "rejected": ("x", "Your email to {0} wasn’t accepted", "Your email provider couldn’t deliver this"),
    "not_accepted": ("x", "Your email to {0} wasn’t accepted", "Your email provider didn’t accept this"),
    "not_found": ("x", "You said your request to {0} wasn’t sent", "It wasn’t in your Sent folder"),
    "held": ("you", "Your message to {0} needs approval again", "Stopped before sending. It needs your approval again"),
    "form_dropped": ("x", "{0}’s form was taken off your list", "Taken off your list"),
    "cancelled": ("x", "You stopped the email to {0}", "You stopped this email"),
    "waiting": ("clock", "You gave {0} two more weeks", "You gave them two more weeks"),
    "reminder_approved": ("ok", "You approved a reminder to {0}", "You approved a reminder"),
    "reminder_sent": ("send", "Your reminder to {0} was sent", "Reminder sent"),
    "reminder_uncertain": ("you", "We couldn’t confirm your reminder to {0} was sent", "We couldn’t confirm the reminder was sent. Shutline won’t send it again"),
    "reminder_rejected": ("x", "Your reminder to {0} wasn’t accepted", "Your email provider couldn’t deliver the reminder"),
    "reminder_held": ("you", "Your reminder to {0} was stopped because something changed", "The reminder was stopped because something changed"),
    "reminder_cancelled": ("x", "You stopped the reminder to {0}", "You stopped the reminder"),
    "email_instead": ("mail", "{0} accepts email, so there’s no form to fill in", "They accept email, so there’s no form to fill in"),
    "auto_queued": ("ok", "Shutline prepared your request to {0}", "Shutline prepared your request"),
    "repeat_queued": ("clock", "It’s time to ask {0} again", "A year has passed, so Shutline is asking again"),
    "repeat_form": ("clock", "It’s time to ask {0} again", "A year has passed, so it’s time to ask again"),
    "not_listed": ("ok", "You checked {0} and weren’t listed", "You checked and weren’t listed"),
    "listed_again": ("you", "You found yourself on {0} again", "You found yourself listed again"),
    "reminder_queued": ("clock", "No answer from {0} yet, so a reminder is going out", "No answer yet, so a reminder is going out"),
    "addition_queued": ("ok", "Your new details are going to {0}", "Your new details are going out"),
    "bounced": ("x", "Your email didn’t reach {0}", "Your email was returned as undeliverable"),
    "undone": ("you", "You undid the outcome for {0}", "You undid the outcome"),
    "automatic_on": ("ok", "You let Shutline do the rest", "You let Shutline do the rest"),
    "automatic_off": ("you", "You asked Shutline to check with you first", "You asked Shutline to check with you first"),
    "answer_approved": ("ok", "You chose more details to send to {0}", "You chose more details to send"),
    "keep_private": ("x", "You didn’t send {0} more details", "You decided not to send more details"),
    "addition_approved": ("ok", "You approved sending more details to {0}", "You approved sending more details"),
    "addition_sent": ("send", "Your new details were sent to {0}", "New details sent"),
    "addition_uncertain": ("you", "We couldn’t confirm your new details reached {0}", "We couldn’t confirm the new details were sent. Shutline won’t send them again"),
    "addition_rejected": ("x", "Your new details for {0} weren’t accepted", "Your email provider couldn’t deliver the new details"),
    "addition_held": ("you", "The follow-up to {0} was stopped because something changed", "The follow-up was stopped because something changed"),
    "addition_cancelled": ("x", "You stopped the follow-up to {0}", "You stopped the follow-up"),
    "reply": ("mail", "{0} replied", "Reply received"),
    "acknowledged": ("mail", "{0} has your request", "They have your request. No outcome yet"),
    "details_changed": ("you", "You changed your details", ""),
    "connected": ("mail", "You connected your email", ""),
    "paused": ("pause", "You paused sending", ""),
    "resumed": ("play", "You resumed sending", ""),
}
OUTCOME_TEXT = {
    "Deleted": ("ok", "{0} deleted your data", "They deleted your data"),
    "Suppressed": ("ok", "{0} won’t use your data for marketing", "They won’t use or share your data for marketing"),
    "No data held": ("ok", "{0} holds no data about you", "They hold no data about you"),
    "Refused": ("x", "{0} refused your request", "They refused your request"),
    "Action needed": ("you", "{0} needs something from you", "They need something from you"),
    "No reply": ("x", "You stopped waiting for {0}", "You stopped waiting for an answer"),
}


def describe(kind, detail):
    if kind == "status":
        return OUTCOME_TEXT.get(detail, ("clock", "{0} changed to “" + (detail or "") + "”", f"Changed to “{detail}”"))
    return EVENTS.get(kind, ("clock", "{0} was updated", "Updated"))


def activity(rows, existing):
    if not rows and not existing:
        return '<section class="card"><h2>Recent activity</h2><p class="soft">What Shutline does will appear here.</p></section>'
    items = "".join(
        row(symbol := describe(kind, detail)[0], "" if symbol == "ok" else "plain", describe(kind, detail)[1].format(e(company or "")), when(at))
        for kind, at, detail, company in rows)
    if existing and len(rows) < 8:
        items += row("clock", "plain", f"{plural(existing, 'request was', 'requests were')} already in your list", when(None))
    return f'<section><h2>Recent activity</h2><ul class="card rows feed">{items}</ul></section>'


def home(view, chart_days, rows, existing, version, query):
    sent, completed, undated = chart_days
    chart = charts.over_time(sent, completed)
    if undated and (sent or completed):
        note = f'<p class="small">{plural(undated, "older request is", "older requests are")} missing here, because {"its date wasn’t" if undated == 1 else "their dates weren’t"} recorded.</p>'
    elif undated:
        note = '<p class="small">Your older requests aren’t shown, because their dates weren’t recorded.</p>'
    else:
        note = ""
    over_time = f'<section class="card"><h2>Requests over time</h2>{chart or "<p class=soft>Your chart starts once there’s more than one day to show.</p>"}{note}</section>'
    outcomes = view["outcomes"]
    open_cases = view["total"] - view["completed"] - view["refused"] - view["closed"]
    if view["completed"] or view["refused"] or view["closed"]:
        breakdown = charts.bars([
            ("Data deleted", outcomes["Deleted"], "bar"), ("Won’t use it for marketing", outcomes["Suppressed"], "bar"),
            ("No data held", outcomes["No data held"], "bar"), ("Refused", outcomes["Refused"], "bar"),
            *([("Stopped waiting", view["closed"], "bar")] if view["closed"] else []), ("No outcome yet", open_cases, "bar quiet-bar")])
    else:
        breakdown = '<p class="soft">No outcomes yet. Replies often take a few weeks, so a quiet start is normal.</p>'
    numbers = "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in (
        ("Sent", view["sent"]), ("In progress", view["progress"]), ("Completed", view["completed"]), ("Needs you", len(view["needs"]))))
    confirmed, brokers = view["score"]
    score = (f"{confirmed} of {plural(brokers, 'broker')} for your country {'has' if confirmed == 1 else 'have'} confirmed in the last 12 months that they deleted your data, "
             "hold none or won’t use it for marketing. Brokers you left out count as not confirmed. "
             "This covers only the brokers Shutline lists, not everything about you online.") if brokers else "Add your details to see your removal score."
    heading, text = headline(view)
    return shell("Home", "Home", f'''{title(heading, text)}<div class="home"><div class="area-needs">{needs_list(view)}</div>
<section class="card numbers" aria-label="Your requests in numbers">{charts.ring(confirmed, brokers)}<div class="figures"><dl>{numbers}</dl><p class="small">{score}</p></div></section>
<div class="area-chart">{over_time}</div><div class="area-side"><div class="area-sending">{sending_card(view)}</div>
<section class="card area-outcomes"><h2>Outcomes so far</h2>{breakdown}</section></div></div>{activity(rows, existing)}''', query, version)


# Brokers

TAGS = {
    "needs": ("you", "warn", "Needs you"), "approve": ("send", "warn", "Needs your approval"), "waiting": ("clock", "", "Waiting to send"),
    "progress": ("clock", "", "In progress"), "completed": ("ok", "good", "Completed"), "refused": ("x", "", "Refused"), "closed": ("x", "", "No answer"),
    "skipped": ("x", "", "Left out"), "draft": ("form", "", "Not sent"),
}
ORDER = list(TAGS)


def tag(group, status=""):
    symbol, tone, label = TAGS[group]
    if group == "completed":
        label = {"Deleted": "Data deleted", "Suppressed": "Marketing stopped", "No data held": "No data held"}[status]
    return f'<span class="tag {tone}">{icon(symbol, 15)}{label}</span>'


def broker_entries(cases, profile, pending):
    """One line per broker or added organisation, most urgent first."""
    entries, seen = [], set()
    for case in reversed(cases):
        broker = case["broker"]
        if broker:
            if broker["id"] in seen or case["group"] == "draft":
                continue
            seen.add(broker["id"])
        entries.append((case["group"], case["company"], broker["listing_type"] if broker else "Added by you", case_url(case), case["status"]))
    ready = {broker["id"] for broker in pending}
    for broker in directory.for_region(profile.get("region")):
        if broker["id"] not in seen:
            entries.append(("approve" if broker["id"] in ready else "skipped", broker["name"], broker["listing_type"], f"./broker?id={quote(broker['id'])}", ""))
    return sorted(entries, key=lambda entry: (ORDER.index(entry[0]), entry[1].lower()))


def brokers_page(entries, profile, query):
    search = query.get("q", [""])[0].strip()[:80]
    shown = [entry for entry in entries if search.lower() in f"{entry[1]} {entry[2]}".lower()]
    items = "".join(f'''<li data-search="{e((name + " " + kind).lower())}"><a href="{url}"><span class="grow"><strong>{e(name)}</strong><small>{e(kind)}</small></span>
{tag(group, status)}{icon("go")}</a></li>''' for group, name, kind, url, status in shown)
    place = e(directory.country(profile.get("region")))
    if not entries:
        return shell("Brokers", "Brokers", title("Brokers", f"For {place}") + f'''<section class="card"><h2>No checked brokers yet for {place}</h2>
<p>We only list a broker after checking its official removal route. New ones arrive with app updates.</p>
<p>You can still <a href="./advanced#manual">add an organisation yourself</a>.</p></section>''', query)
    return shell("Brokers", "Brokers", title("Brokers", f"Companies that handle data about people. Shown for: {place}. Being listed doesn’t mean they hold yours.") + f'''
<form class="search" role="search"><label class="hidden" for="q">Search brokers</label><input id="q" name="q" type="search" placeholder="Search brokers" value="{e(search)}" autocomplete="off"></form>
<ul class="card rows links" id="broker-list">{items}</ul><p class="soft" id="no-match" role="status"{" hidden" if shown else ""}>No brokers match that search.</p>''', query)


def outcome_choices(case, legend):
    options = "".join(
        f'<button name="outcome" value="{key}">{e(label)}</button>'
        for key, label in ((key, OUTCOMES[key][0]) for key in ("deleted", "suppressed", "no_data", "refused", "action_needed", "acknowledged")))
    return form(f'<input type="hidden" name="case" value="{case["id"]}"><fieldset class="stack"><legend>{legend}</legend>{options}</fieldset>')


def follow_up_card(case):
    """Details added after the request was sent."""
    if any(item["state"] == "queued" for item in case["additions"]):
        return f'''<section class="card focus"><h2>More details waiting to send</h2><p>Your approved follow-up goes out in the background.</p>
{form(f'<input type="hidden" name="case" value="{case["id"]}">' + button("Don’t send this", "step", "cancel_addition", ""))}</section>'''
    if case["addition"]:
        return '<section class="card focus"><h2>Share your new details?</h2><p>You added details after this request was sent.</p><a class="button primary" href="./more">Review</a></section>'
    return ""


def answer_card(case):
    """Let the user pick which saved details to send when a broker asks. The card is the message, so nothing is hidden."""
    if not case["answer"] or case["status"] == "No data held" and not case["applied"]:
        return ""
    sender, recipient, subject, lines = case["answer"]
    before, after = case["answer_text"]
    private = form(f'<input type="hidden" name="case" value="{case["id"]}">' + button("Don’t send any", "step", "keep_private", "")) if case["offer"] else ""
    if not lines:
        inside = '<p>This broker already has every detail you’ve saved. Add more in Settings and they’ll appear here.</p><a class="button" href="./settings#details">Add details</a>'
    else:
        ticks = "".join(f'<li><label class="tick"><input type="checkbox" name="detail" value="{e(line)}"><span>{e(line)}</span></label></li>' for line in lines)
        inside = f'''<p>{"They found nothing with what you’ve sent, but offered to look again. " if case["offer"] else ""}Tick only what {"you’re happy to share" if case["offer"] else "they asked for"}. Nothing is sent until you press the button.</p>{form(f'''<input type="hidden" name="case" value="{case["id"]}"><input type="hidden" name="signature" value="{case["answer_key"]}">
<dl class="envelope"><div><dt>From</dt><dd>{e(sender)}</dd></div><div><dt>To</dt><dd>{e(recipient)}</dd></div><div><dt>Subject</dt><dd>{e(subject)}</dd></div></dl>
<div class="message"><p>{e(before)}</p><fieldset><legend class="hidden">Details to send</legend><ul class="picklist">{ticks}</ul></fieldset><p>{e(after)}</p></div>{button("Send these details", "do", "answer", "")}''')}{private}'''
    body = f'''{inside}<p class="small">Shutline can’t send ID, such as a passport. If they want that, reply from your inbox and share as little as possible.</p>'''
    if case["offer"] or case["status"] == "Action needed":
        return f'''<section class="card{" focus" if case["offer"] else ""}"><h2>{"They can look again" if case["offer"] else "Send them more details"}</h2>{body}</section>'''
    return f'''<details class="card"><summary><h2>Send them more details</h2></summary>{body}</details>'''


def reply_details(reply):
    """Which email Shutline matched, so that the user can find it."""
    if not reply["sender"]:
        return '<p class="small">Shutline hasn’t recorded who sent this. Select “Check for replies” in Settings. If this doesn’t change, the email may have been moved or deleted.</p>'
    rows = [("From", reply["sender"]), ("Subject", reply["subject"] or "No subject")]
    if reply["received"]:
        rows.append(("Sent", when(reply["received"])))
    bounced = "<p><strong>This may be a delivery failure, not a reply.</strong> If the email says your message couldn’t be delivered, use their official page instead.</p>" if automation.BOUNCE.search(
        reply["sender"]) else ""
    return '<dl class="envelope">' + "".join(f"<div><dt>{key}</dt><dd>{e(value)}</dd></div>" for key, value in rows) + "</dl>" + bounced


def copy_card(case, profile):
    """The user's own details next to a form, so that they only need to paste."""
    if case["status"] != "Action needed" or not profile or any(item["state"] == "queued" for item in case["additions"]):
        return ""
    first, last = profile["first_name"], profile["last_name"]
    details = [("First name", first), ("Last name", last), ("Full name", f"{first} {last}"), ("Email", profile["email"]),
               ("Country", directory.country(profile["region"])), *(line.split(": ", 1) for line in directory.extra_lines(profile, everything=True))]
    items = "".join(f'''<li><span class="grow"><small>{e(label)}</small><strong>{e(value)}</strong></span>
<button type="button" class="small-button" data-copy="{e(value)}" hidden><span data-label>Copy</span><span class="hidden"> {e(label.lower())}: {e(value)}</span></button></li>''' for label, value in details)
    return f'''<section class="card"><h2>Your details to paste</h2><p class="small">Share only what the form asks for.</p><ul class="rows copy">{items}</ul></section>'''


def applied_card(case):
    """An outcome that Shutline recorded by itself, with its reason."""
    reply = case["applied"]
    if not reply:
        return ""
    more = ("<p>They offered to search again if you send other details, such as another email address or a link to your profile. "
            "That’s up to you.</p>") if reply["suggestion"]["outcome"] == "no_data" and reply["suggestion"].get("asks_details") else ""
    return f'''<section class="card"><h2>What Shutline understood</h2><p>{e(OUTCOMES[reply["suggestion"]["outcome"]][0])}.</p>
<blockquote class="message">“{e(reply["suggestion"]["quote"])}”</blockquote>{more}{reply_details(reply)}
<p class="small">Simple rules on this device matched this sentence. If that’s wrong, undo it and tell us what they said.</p>{form(button("Undo", "undo", reply["id"], ""))}</section>'''


def task_card(case):
    """The next step for this request, with one main action."""
    status, broker, name = case["status"], case["broker"] or {}, e(case["company"])
    route = case["url"] or broker.get("route")

    def step(value, label, style="primary"):
        return form(f'<input type="hidden" name="case" value="{case["id"]}">' + button(label, "step", value, style))

    if status == "Delivery needs review":
        return f'''<section class="card focus"><h2>Did this email go?</h2><p>Your email provider stopped responding while Shutline was sending.
Look for “{directory.SUBJECT}” in your Sent folder.</p>{step("was_sent", "Yes, it was sent")}{step("not_sent", "No, it isn’t there", "")}
<p class="small">Shutline won’t send it again, so {name} never gets it twice.</p></section>'''
    if case["replies"]:
        latest = case["replies"][0]
        found = reply_details(latest)
        if latest["state"] != "pending":
            return f'''<section class="card focus"><h2>{name} replied</h2>{found}<p>Read the email in your inbox. Then choose what it said.</p>{outcome_choices(case, "What did they say?")}</section>'''
        suggestion = latest["suggestion"]
        label, target = OUTCOMES[suggestion["outcome"]]
        accept = {"Deleted": "Yes, mark as deleted", "Suppressed": "Yes, marketing is stopped", "No data held": "Yes, no data held",
                  "Refused": "Yes, they refused", "Action needed": "Yes, show me what to do"}.get(target, "Yes, keep waiting")
        asks = "<p><strong>This reply mentions providing details.</strong> Shutline hasn’t sent any. You can choose what to send below.</p>" if suggestion["asks_details"] else ""
        return f'''<section class="card focus"><div><p class="small">Suggested outcome</p><h2>{e(label)}</h2></div>{found}
<blockquote class="message">“{e(suggestion["quote"])}”</blockquote>{asks}<p class="small">Simple rules on this device matched this sentence. Read the full email in your inbox if you’re unsure.</p>
{form(button(accept, "triage_accept", latest["id"]))}{form(button("No, that’s not right", "triage_dismiss", latest["id"], ""))}</section>'''
    if status == "Awaiting email confirmation":
        return f'''<section class="card focus"><h2>Confirm your request</h2><p>{name} sends you an email with a link. Click it to finish your request.</p>
{step("confirmed", "I’ve clicked the link")}{step("link_failed", "The link didn’t work", "")}</section>'''
    if status == "Confirmation link failed":
        contact = link_out(broker["contact"], f"Contact {case['company']}", "button primary") if broker and broker.get("contact") else link_out(route, "Open the official page", "button primary") if route else ""
        return f'''<section class="card focus"><h2>Ask for a new link</h2><p>Contact {name} and ask them to send a new link or confirm your request by hand.</p>{contact}{step("confirmed", "It’s confirmed now", "")}</section>'''
    if status == "Action needed":
        opening = link_out(route, "Open the official page", "button primary") if route else ""
        if not case["email"] or case["delivery"] == "rejected":
            asks = f'<p>{form_asks(broker, "It asks for:")}</p>' if broker and not broker.get("email") else ""
            search = ""
            if broker.get("search") and not case["email"]:
                search = f'''<h3>Not sure you’re listed?</h3><p>Search for your name on their site first. They can see what you type.</p>{link_out(broker["search"], "Check for yourself", "button")}{step("not_listed", "I’m not listed", "")}'''
            why = "Your email couldn’t be delivered, so use their official page." if case["delivery"] == "rejected" else e((broker or {}).get("guidance", "Fill in the form on their official page."))
            return f'''<section class="card focus"><h2>Fill in their form</h2><p>{why}</p>{asks}{opening}{step("form_sent", "I’ve sent the form", "")}{search}
<p class="small">Only give details you’re happy to share. Shutline never fills in forms for you.</p></section>'''
        if any(item["state"] == "queued" for item in case["additions"]):
            return ""
        guidance = f"<p>{e(broker['guidance'])}</p>" if broker and not broker.get("email") else ""
        return f'''<section class="card focus"><h2>They need something from you</h2><p>Read their email in your inbox. {"If they want more details to find you, you can send them below. Otherwise, reply" if case["answer"] else "Reply"} there or use their official page.</p>{guidance}{opening}{step("replied", "I’ve dealt with it", "")}
<p class="small">Shutline never answers this by itself. Share only what’s needed.</p></section>'''
    if case["late"] == "remind":
        return f'''<section class="card focus"><h2>No answer yet</h2><p>{late_text(case)} Look in your inbox and spam folder first. If there’s nothing, send a reminder.</p>
{form(f'<input type="hidden" name="remind" value="{reminder_key(case)}">' + message_box(*case["proposal"]) + button("Send this reminder", "do", "remind"), "./reminders")}
{step("wait", "Give them two more weeks", "")}</section>{answered(case)}'''
    if case["late"]:
        opening = link_out(route, "Open the official page", "button primary") if route else ""
        why = "Shutline can’t see replies to a form, so look in your inbox and spam folder." if not case["delivery"] else "Shutline sends only one reminder, so this is your decision." if case["reminder"] else "Look in your inbox and spam folder first."
        return f'''<section class="card focus"><h2>No answer yet</h2><p>{late_text(case)} {why}</p>{opening}
{step("wait", "Give them two more weeks", "")}{step("stop_waiting", "Stop waiting", "")}
<p class="small">You can also complain to your country’s data protection regulator, if it has one. If they answer after you stop waiting, Shutline still tells you about replies it finds.</p></section>{answered(case)}'''
    if case["reminder"] and case["reminder"]["state"] == "queued" and status == "Sent":
        return f'''<section class="card focus"><h2>Reminder waiting to send</h2><p>Your approved reminder goes out in the background.</p>{step("cancel_reminder", "Don’t send this", "")}</section>'''
    if status == "Queued":
        return f'''<section class="card focus"><h2>Waiting to send</h2><p>Your approved email goes out in the background.</p>{form(button("Don’t send this", "cancel_queued", case["id"], ""))}</section>'''
    if status in ("Sent", "No reply"):
        undated = "" if case["since"] or status != "Sent" else '<p class="small">Shutline doesn’t know when this was sent, so it can’t tell you if the answer is late.</p>'
        return undated + answered(case)
    return ""


def repeat_card(case):
    """What happens next with a finished request."""
    if case["status"] not in automation.REPEAT or not case["broker"]:
        return ""
    def step(value, label):
        return form(f'<input type="hidden" name="case" value="{case["id"]}">' + button(label, "step", value, ""))
    cards = ""
    if case["broker"].get("search"):
        cards += f'''<section class="card"><h2>Check for yourself</h2><p>Search for your name on their site. They can see what you type.</p>
{link_out(case["broker"]["search"], "Search their site", "button")}{step("listed_again", "I’m listed again")}</section>'''
    if case["category_off"]:
        cards += '<section class="card"><h2>Shutline won’t ask them again</h2><p>You turned off advertising companies. You can turn them on again in <a href="./settings#automation">Settings</a>.</p></section>'
    elif case["repeat_off"]:
        cards += f'''<section class="card"><h2>Shutline won’t ask them again</h2><p>Brokers can collect your data again later.</p>{step("repeat_on", "Ask again when it’s time")}</section>'''
    elif case["repeat"]:
        day = case["repeat"].astimezone()
        when_due = f"around {day:%B %Y}" if day > datetime.now().astimezone() else "soon"
        cards += f'''<section class="card"><h2>Asking again</h2><p>Brokers can collect your data again, so the next request is {when_due}.</p>{step("repeat_off", "Don’t ask them again")}</section>'''
    return cards


def answered(case):
    """Replies in a new email thread, or to a form, cannot be matched. The user can always record them."""
    return f'''<details class="card"><summary><h2>Have they answered?</h2></summary>{outcome_choices(case, "What did they say?")}</details>'''


def late_text(case):
    days = (date.today() - datetime.fromisoformat(case["since"]).astimezone().date()).days
    return f"It’s been {plural(days, 'day')} since your request."


def reminder_key(case):
    return f"{case['id']}:{automation.fingerprint(f'reminder-{case['id']}', *case['proposal'])}"


def addition_key(case):
    return f"{case['id']}:{automation.fingerprint(f'addition-{case['id']}', *case['addition'])}"


def more_page(cases, query):
    """Offer details added in Settings to brokers that already have a request."""
    back = f'<a class="back" href="./">{icon("back", 18)}Home</a>'
    if not cases:
        return shell("Home", "New details", back + title("Nothing new to share") + '<a class="button primary" href="./">Back to Home</a>', query)
    def item(case):
        words = directory.extra_words(case["addition"][3])
        shares = ", ".join(words[:-1]) + " and " + words[-1] if len(words) > 1 else words[0]
        finished = '<p class="small">You’ve stopped waiting for this one. Tick it to send more details and open it again.</p>' if case["status"] == "No reply" else '<p class="small">This request is finished. Tick it to send more details and open it again.</p>' if case["status"] != "Sent" else ""
        return f'''<li><input type="hidden" name="shown" value="{case["id"]}"><input type="checkbox" id="m-{case["id"]}" name="more" value="{addition_key(case)}"{" checked" if case["status"] == "Sent" else ""}>
<div class="grow"><h3><label for="m-{case["id"]}">{e(case["company"])}</label></h3><p class="small ink"><strong>Will also receive:</strong> {e(shares)}</p>{finished}
<details class="more"><summary>Read the exact message</summary>{message_box(*case["addition"])}</details></div></li>'''
    items = "".join(item(case) for case in cases)
    return shell("Home", "New details", back + title("Share your new details?", "They help a broker find more records about you, but they also tell it more. Tick the ones you want to tell.") + form(
        f'''<section><h2 class="hidden">Brokers</h2><ul class="card rows ticks">{items}</ul></section>{button("Save and send", "do", "more")}
<p class="small">Each message goes in the same email thread as your request. The same details are never sent to a broker twice.</p>''', "./more", "narrow"), query)


def reminders_page(cases, query):
    back = f'<a class="back" href="./">{icon("back", 18)}Home</a>'
    if not cases:
        return shell("Home", "Reminders", back + title("No reminders to send") + '<a class="button primary" href="./">Back to Home</a>', query)
    items = "".join(f'''<li><input type="hidden" name="shown" value="{case["id"]}"><input type="checkbox" id="r-{case["id"]}" name="remind" value="{reminder_key(case)}" checked>
<div class="grow"><h3><label for="r-{case["id"]}">{e(case["company"])}</label></h3><p class="small">{late_text(case)}</p>
<details class="more"><summary>Read the exact message</summary>{message_box(*case["proposal"])}</details>
<p class="small"><a href="{case_url(case)}">They did answer</a></p></div></li>''' for case in cases)
    return shell("Home", "Reminders", back + title("Send a reminder?", "Look in your inbox and spam folder first. Untick anyone you want to give two more weeks.") + form(
        f'''<section><h2 class="hidden">Brokers</h2><ul class="card rows ticks">{items}</ul></section>{button("Save and send reminders", "do", "remind")}
<p class="small">Each broker gets one reminder at most. It shares only what you’ve already sent them.</p>''', "./reminders", "narrow"), query)


def timeline(case, events, earlier=()):
    def lines(found):
        return "".join(
            row(symbol := describe(kind, detail)[0], "" if symbol == "ok" else "plain", describe(kind, detail)[2], when(at)) for kind, at, detail in found)
    items = lines(events)
    last = {"needs": ("you", "warn", "Your turn", "Waiting for you"), "waiting": ("clock", "plain", "Next: send the email", "It goes out in the background"),
            "progress": ("clock", "plain", "Next: their reply", "Nothing needed from you")}.get(case["group"])
    return f'<section class="card"><h2>What’s happened</h2><ol class="timeline">{items}{row(*last) if last else ""}</ol>{f'<details class="more"><summary>Earlier requests</summary><ol class="timeline">{lines(earlier)}</ol></details>' if earlier else ""}</section>'


def broker_page(broker, case, events, earlier, approval, pending, profile, options, automatic, adverts, query):
    name = e(broker["name"] if broker else case["company"])
    state = case["group"] if case else "approve" if pending else "skipped"
    head = f'''<div class="title"><a class="back" href="./brokers">{icon("back", 18)}Brokers</a><h1>{name}</h1>
<p>{tag(state, case["status"] if case else "")} {e(broker["listing_type"]) if broker else "Added by you"}</p></div>'''
    main, side = "", ""
    if case:
        main += ("" if automatic and case["status"] == "Sent" and case["addition"] else follow_up_card(case)) + task_card(case) + answer_card(case) + copy_card(case, profile) + applied_card(case) + repeat_card(case)
        if not case["email"] and case["group"] not in ("completed", "refused", "closed") and directory.extra_lines(profile, everything=True):
            main += '<section class="card"><h2>Your other details</h2><p>You’ve added other emails, phone numbers, names or addresses. This form may need a separate request for each one.</p></section>'
        side += timeline(case, events, earlier)
    elif automatic and pending:
        main += '<section class="card focus"><h2>Getting ready</h2><p>Shutline will contact this broker shortly. Nothing needed from you.</p></section>'
    elif pending:
        main += f'<section class="card focus"><h2>{"Approve this message" if broker.get("email") else "Add this form"}</h2><p>Nothing is sent until you approve it.</p><a class="button primary" href="./approve">Review</a></section>'
    elif broker.get("advertising") and not adverts:
        main += '<section class="card focus"><h2>You turned off advertising companies</h2><p>Shutline won’t contact this one unless you turn them on again.</p><a class="button" href="./settings#automation">Open Settings</a></section>'
    else:
        main += f'<section class="card focus"><h2>You left this broker out</h2><p>{"If you add it back, Shutline contacts it for you." if automatic else "Add it back to review the message. Nothing is sent until you approve it."}</p>{form(button("Add it back", "restore", broker["id"]))}</section>'
    if approval:
        sender, recipient, subject, body = approval
        waiting = case and case["status"] == "Queued"
        shared = f'<p class="small ink"><strong>{"Will share" if waiting else "Shared"}:</strong> {e(directory.shared_details(broker, body))}</p>' if broker and broker.get("email") else ""
        main += f'<section class="card"><h2>{"Approved message" if waiting else "Your message"}</h2>{shared}{message_box(sender, recipient, subject, body)}</section>'
    elif case and case["delivery"]:
        main += '<section class="card"><h2>Your message</h2><p class="soft">An older version of Shutline sent this and didn’t save a copy. Look in your Sent folder.</p></section>'
    elif not case and broker.get("email") and profile and store.can_send(options) and directory.in_region(broker, profile["region"]):
        sender, recipient, subject, body, _ = automation.snapshot(broker, profile, options)
        main += f'<section class="card"><h2>The message they would get</h2>{message_box(sender, recipient, subject, body)}</section>'
    if case and case["reminder"]:
        sent = case["reminder"]
        main += f'''<section class="card"><h2>{"Approved" if sent["state"] == "queued" else "Your"} reminder</h2>{message_box(sent["sender"], sent["recipient"], sent["subject"], sent["body"])}</section>'''
    for item in case["additions"] if case else ():
        main += f'''<section class="card"><h2>{"Approved follow-up" if item["state"] == "queued" else "Details you sent"}</h2>{message_box(item["sender"], item["recipient"], item["subject"], item["body"])}</section>'''
    if broker:
        checked = date.fromisoformat(broker["checked"])
        side += f'''<section class="card"><h2>About this broker</h2><p class="small">{e(broker.get("relevance", broker["guidance"]))} Being listed here doesn’t mean it holds your data.</p>
<p>{link_out(broker["route"], "Official removal page")}</p><p>{link_out(broker["source"], "Privacy information")}</p>
<p class="small">Checked {checked.day} {checked:%B %Y}</p></section>'''
    return shell("Brokers", broker["name"] if broker else case["company"], f'{head}<div class="split"><div class="column">{main}</div><div class="column">{side}</div></div>', query)


# Settings

def settings_page(profile, options, mailbox, view, suggest, checked, skipped, query):
    connected = store.can_send(options) and mailbox
    if connected:
        account = f'''<ul class="rows">{row("ok", "", "Connected", e(options.get("smtp_sender", "")))}{row("mail", "plain", "Replies", f"Last checked: {when(checked)}" if checked else "Checked every 15 minutes")}</ul>
<div class="actions">{form(button("Check for replies", "do", "check_replies", "", busy="Checking your inbox."))}{form(button("Test connection", "do", "test_connection", "", busy="Testing your email. This can take up to 30 seconds."))}
<a class="button" href="./email">Change account</a></div>'''
    else:
        account = '<p>Shutline can’t send or check replies until you connect.</p><a class="button primary" href="./email">Connect your email</a>'
    again = f'''<input type="hidden" name="repeat_shown" value="1"><label class="choice"><input type="checkbox" name="repeat" value="yes"{" checked" if view["repeats"] else ""}><span><strong>Ask again every 12 months</strong>
<small>Brokers can collect your data again after they delete it.</small></span></label>'''
    adverts = advertising_choice(view["advertising"], "These use data about people to target adverts. Asking them to stop means sending them your email address, and some may not be able to find you. If you turn them off, unsent requests stop, but they still count in your removal score.")
    toggle = form(mode_choice(view["automatic"], suggest) + again + adverts + button("Save", "do", "suggestions", ""), "./settings", "fields") if mailbox else ""
    changes = "Shutline uses these from now on. Anything new that you send to every broker also goes to those with an open request." if view["automatic"] else "If you change these, unsent messages stop and Shutline asks you to approve them again."
    left_out = f'<p class="small">{plural(skipped, "broker")} left out. <a href="./brokers">See the list</a></p>' if skipped else ""
    return shell("Settings", "Settings", title("Settings") + f'''<div class="settings"><section class="card" id="details"><h2>My details</h2>
<p class="small">{changes}</p>{form(detail_fields(profile) + button("Save my details", "do", "save_details"), "./settings", "fields")}</section>
<section class="card" id="email"><h2>Email connection</h2>{account}</section>
<section class="card" id="automation"><h2>Automation</h2>{sending_card(view, "./settings")}{toggle}{left_out}</section>
{breach_card(view["breach_alerts"], bool(mailbox))}
<a class="card more-link" href="./advanced"><span class="grow"><strong>Advanced</strong><small>Mail servers, reply test and requests you add yourself</small></span>{icon("go")}</a></div>''', query)


def email_page(attempt, options, mailbox, profile, query):
    provider = query.get("provider", [attempt.get("provider", "") if attempt.get("sending") else ""])[0]
    return shell("Settings", "Connect your email", f'<div class="slim"><a class="back" href="./settings">{icon("back", 18)}Settings</a>'
                 + connect_view(provider, attempt, options, mailbox, profile, "./email", "./email?provider=") + "</div>", query)


def advanced_page(options, mailbox, manual, cases, query):
    security = options.get("smtp_security", "tls")
    keep = "Leave blank to keep the saved password"
    sending = form(f'''<label>Sender email<input name="smtp_sender" type="email" required value="{e(options.get("smtp_sender", ""))}"></label>
<label>SMTP username<input name="smtp_username" autocomplete="off" value="{e(options.get("smtp_username", ""))}"></label>
<label>SMTP host<input name="smtp_host" required value="{e(options.get("smtp_host", ""))}"></label>
<div class="pair"><label>Port<input name="smtp_port" type="number" min="1" max="65535" required value="{int(options.get("smtp_port", 465))}"></label>
<label>Security<select name="smtp_security"><option value="tls"{" selected" if security == "tls" else ""}>TLS</option><option value="starttls"{" selected" if security == "starttls" else ""}>STARTTLS</option></select></label></div>
<label>App password<input name="smtp_password" type="password" autocomplete="off" placeholder="{keep if options.get("smtp_password") else ""}"></label>''' + button("Save SMTP settings", "do", "save_smtp"), "./advanced", "fields")
    receiving = form(f'''<label>IMAP host<input name="imap_host" required value="{e(mailbox.get("host", ""))}"></label>
<label>TLS port<input name="imap_port" type="number" min="1" max="65535" required value="{int(mailbox.get("port", 993))}"></label>
<label>Username<input name="imap_username" autocomplete="off" required value="{e(mailbox.get("username", ""))}"></label>
<label>Folder<input name="imap_folder" required maxlength="120" value="{e(mailbox.get("folder", "INBOX"))}"></label>
<label>App password<input name="imap_password" type="password" autocomplete="off" placeholder="{keep if mailbox else ""}"></label>''' + button("Save IMAP settings", "do", "save_imap"), "./advanced", "fields")
    ready = store.can_send(options)
    drafts = "".join(manual_draft(case, ready) for case in manual)
    test = form('''<label>Second email address<input name="recipient" type="email" required maxlength="254"></label>''' + button("Prepare test", "do", "reply_test", ""), "./advanced", "fields") if ready and mailbox else "<p>Connect your email first.</p>"
    choices = "".join(f'<option value="{case_id}">{e(company)} ({e(status)})</option>' for case_id, company, status in cases)
    statuses = "".join(f"<option>{status}</option>" for status in automation.STATUSES if status not in ("Queued", "Delivery needs review"))
    change = form(f'<label>Request<select name="id">{choices}</select></label><label>New status<select name="status">{statuses}</select></label>' + button("Save status", style=""), "./advanced", "fields") if cases else "<p>No requests yet.</p>"
    disconnect = form(button("Disconnect email", "do", "disconnect", "")) if ready or mailbox else ""
    return shell("Settings", "Advanced", f'''<a class="back" href="./settings">{icon("back", 18)}Settings</a>{title("Advanced", "Most people never need these.")}
<div class="settings"><details class="card" id="smtp"><summary><h2>Sending server (SMTP)</h2></summary>{sending}</details>
<details class="card" id="imap"><summary><h2>Reply server (IMAP)</h2></summary><p class="small">Shutline opens the folder read-only and checks the headers of the latest 100 messages and of any that arrived since the last check.</p>{receiving}</details>
<details class="card" id="test"{" open" if any(case["is_test"] for case in manual) else ""}><summary><h2>Test reply matching</h2></summary><p class="small">Use a second address you control. Send the test, reply to it in the same thread, then check for replies.</p>{test}
{form(button("Check for replies", "do", "check_replies", "", busy="Checking your inbox.")) if mailbox else ""}</details>
<details class="card" id="manual"{" open" if drafts else ""}><summary><h2>Requests you add yourself</h2></summary>{drafts}{form('<label>Organisation<input name="company" required maxlength="120"></label><label>Privacy email<input name="email" type="email" required maxlength="254"></label>' + button("Add request", "do", "add_case", ""), "./advanced", "fields")}</details>
<details class="card" id="status"><summary><h2>Change a request’s status</h2></summary><p class="small">Use this if something was recorded wrongly.</p>{change}</details>
<details class="card" id="remove"><summary><h2>Disconnect or delete</h2></summary><p class="small">Deleting your details stops every unsent message. Your request history stays.</p>{disconnect}{form(button("Delete my saved details", "do", "clear_details", ""))}</details></div>''', query)


def manual_draft(case, ready):
    if case["status"] != "Draft":
        text = "Waiting for a reply." if not case["replies"] else f"{plural(case['replies'], 'reply', 'replies')} matched. It works."
        return f'<p><strong>{e(case["company"])}</strong> to {e(case["email"])}. {text if case["status"] == "Sent" else e(case["status"])}</p>'
    subject, body = (TEST_SUBJECT, TEST_BODY) if case["is_test"] else (directory.SUBJECT, REQUEST_BODY)
    mailto = "mailto:" + quote(case["email"], safe="@") + "?" + urlencode({"subject": subject, "body": body.replace("\n", "\r\n")}, quote_via=quote)
    send = button("Send now", "do", "send_case", busy="Sending.") if ready else ""
    return form(f'''<h3>{e(case["company"])}</h3><p class="small">To {e(case["email"])}. Subject: {subject}</p><input type="hidden" name="id" value="{case["id"]}">
<label>Message<textarea name="body" required maxlength="4000" rows="8">{e(body)}</textarea></label>{send}<p class="small"><a href="{e(mailto)}">Open in your email app instead</a></p>''', "./advanced", "fields draft-case")
