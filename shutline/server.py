"""Local Home Assistant dashboard for drafting and tracking removal requests."""

import html
import json
import os
import pwd
import secrets
import sqlite3
from contextlib import closing
from email.errors import HeaderParseError
from email.headerregistry import Address
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

DATA = Path("/data/shutline")
INGRESS_PROXY = "172.30.32.2"
TOKEN = secrets.token_urlsafe()
BROKERS = {
    broker["id"]: broker
    for broker in json.loads(Path(__file__).with_name("brokers.json").read_text(encoding="utf-8"))
}
STATUSES = ("Draft", "Sent", "Action needed", "Deleted", "No data held", "Suppressed", "Refused")


def page(content):
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Shutline</title>
<style>
:root {{
    color-scheme: light dark;
    --page: #f8fafc; --text: #172334; --line: #8a97a7;
    --control: #ffffff; --link: #18539a; --action: #e2f5ef;
}}
@media (prefers-color-scheme: dark) {{
    :root {{
        --page: #121820; --text: #eef3fa; --line: #748398;
        --control: #1f2936; --link: #a9caff; --action: #223c36;
    }}
}}
html {{background: var(--page); color: var(--text)}}
body {{font: 1rem/1.5 system-ui; max-width: 46rem; margin: 1.5rem auto; padding: 0 1rem}}
header {{display: flex; align-items: center; gap: .75rem}}
header img {{border-radius: .75rem}}
h1 {{margin: 0}}
label {{display: block; margin: .6rem 0}}
input,select,button {{
    box-sizing: border-box; max-width: 100%; min-height: 2.75rem;
    font: inherit; padding: .35rem .65rem; color: var(--text);
    background: var(--control); border: 1px solid var(--line); border-radius: .45rem;
}}
button {{background: var(--action)}}
:focus-visible {{outline: 2px solid var(--link); outline-offset: 2px}}
article {{border-top: 1px solid var(--line); padding: .8rem 0}}
a {{color: var(--link); overflow-wrap: anywhere}}
</style>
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

    def directory(self):
        escape = html.escape
        region = parse_qs(urlsplit(self.path).query).get("region", ["GB"])[0].upper()
        cards = []
        for broker in BROKERS.values():
            if region not in broker["regions"]:
                continue
            cards.append(f'''<article><strong>{escape(broker["name"])}</strong>
<p>{escape(broker["listing_type"])} · {escape(broker["guidance"])}</p>
<p><a href="{escape(broker["route"])}" target="_blank" rel="noopener noreferrer">Open official request route</a>
 · <a href="{escape(broker["source"])}" target="_blank" rel="noopener noreferrer">Source</a>
 · Checked {escape(broker["checked"])}</p>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<input type="hidden" name="broker" value="{escape(broker["id"])}">
<button>Track this request</button></form></article>''')
        results = "".join(cards) or "<p>No verified entries for this country yet. You can add a case manually below.</p>"
        return f'''<h2>Broker directory</h2>
<form method="get"><label>Country code <input name="region" value="{escape(region)}"
 required pattern="[A-Za-z]{{2}}" maxlength="2" title="Two-letter country code, for example GB"></label>
<button>Show brokers</button></form>{results}'''

    def dashboard(self):
        escape = html.escape
        with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db:
            cases = db.execute("SELECT id, company, email, status, request_url FROM cases ORDER BY id DESC").fetchall()
        items = []
        for case_id, company, email, status, request_url in cases:
            subject = "Personal data removal request"
            body = (
                "Hello,\r\n\r\nPlease confirm whether you hold personal data about me "
                "and erase it where applicable. Please let me know the outcome or what "
                "information you need to identify my records.\r\n\r\nThank you."
            )
            link = "mailto:" + quote(email, safe="@") + "?" + urlencode(
                {"subject": subject, "body": body}, quote_via=quote
            )
            options = "".join(
                f'<option{" selected" if value == status else ""}>{value}</option>' for value in STATUSES
            )
            if request_url:
                action = f'<a href="{escape(request_url)}" target="_blank" rel="noopener noreferrer">Open official request route</a>'
            else:
                action = f'<a href="{escape(link)}">Open email draft</a>'
            items.append(f'''<article><strong>{escape(company)}</strong> {escape(email)}
<p>{action}</p>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<input type="hidden" name="id" value="{case_id}">
<label>Status <select name="status">{options}</select></label>
<button>Save status</button></form></article>''')
        return f'''{self.directory()}<h2>New removal case</h2>
<p>Use the privacy email address published by the organisation. Review the draft in your mail app before sending.</p>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<label>Organisation <input name="company" required maxlength="120"></label>
<label>Privacy email <input name="email" type="email" required maxlength="254"></label>
<button>Save case</button></form>
<h2>Removal cases</h2>{''.join(items) or '<p>No cases yet.</p>'}
<h2>VPN</h2><p>Use the community Tailscale app to advertise an exit node. Approve it in Tailscale and select it on the device you want to route.</p>
<p><a href="https://github.com/hassio-addons/app-tailscale" target="_blank" rel="noopener noreferrer">Tailscale app setup</a></p>'''

    def do_GET(self):
        if not self.authorised():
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

    def do_POST(self):
        if not self.authorised():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError
            fields = parse_qs(self.rfile.read(length).decode(), max_num_fields=5)
            if not secrets.compare_digest(fields["token"][0].encode(), TOKEN.encode()):
                self.send_error(403)
                return
            with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
                if "id" in fields:
                    status = fields["status"][0]
                    if status not in STATUSES:
                        raise ValueError
                    db.execute("UPDATE cases SET status = ? WHERE id = ?", (status, int(fields["id"][0])))
                elif "broker" in fields:
                    broker = BROKERS[fields["broker"][0]]
                    db.execute(
                        "INSERT INTO cases (company, email, status, request_url) VALUES (?, '', ?, ?)",
                        (broker["name"], "Action needed", broker["route"]),
                    )
                else:
                    company = fields["company"][0].strip()
                    email = fields["email"][0].strip()
                    parsed = Address(addr_spec=email)
                    if not company or len(company) > 120 or len(email) > 254 or not parsed.domain:
                        raise ValueError
                    db.execute("INSERT INTO cases (company, email) VALUES (?, ?)", (company, email))
        except (HeaderParseError, KeyError, ValueError):
            self.render('<p>Check the submitted details and return to the dashboard.</p>', 400)
            return
        self.send_response(303)
        self.send_header("Location", "./")
        self.end_headers()


def initialise_database():
    with closing(sqlite3.connect(DATA / "cases.sqlite3")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS cases (
            id INTEGER PRIMARY KEY,
            company TEXT NOT NULL,
            email TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Draft'
        )""")
        columns = {column[1] for column in db.execute("PRAGMA table_info(cases)")}
        if "request_url" not in columns:
            db.execute("ALTER TABLE cases ADD COLUMN request_url TEXT")


def main():
    os.umask(0o077)
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    account = pwd.getpwnam("shutline")
    os.chown(DATA, account.pw_uid, account.pw_gid)
    os.chmod(DATA, 0o700)
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    initialise_database()
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()


if __name__ == "__main__":
    main()
