# Shutline for Home Assistant

Shutline asks data brokers to remove your personal data. Enter your details once, connect your email and approve the messages. Shutline sends them from your own address, watches for replies and tells you when something needs you.

Your data stays in the app's private folder on your Home Assistant device. Shutline contacts only your email provider. It has no account, analytics or outside assets.

## Install on Home Assistant OS

[Add the Shutline repository to Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F3LivesLeft%2Fshutline).

You can also open **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/3LivesLeft/shutline`. Find **Shutline** in the app store, select **Install**, then **Start** and **Open Web UI**. The Marketplace's GitHub import does not install Supervisor apps.

## Local development install

Copy the inner `shutline` directory to your local Home Assistant apps directory (`/addons`). Refresh the app store, install Shutline from Local apps, start it, and open its web UI. The admin-only panel uses Supervisor Ingress. No host port is published.

## Set up

Open Shutline and follow the three steps. You can stop and carry on later.

1. **Your details:** name, email and country. You can also add other email addresses, phone numbers, names and postal addresses.
2. **Connect your email:** choose Gmail, iCloud Mail, Yahoo Mail, Fastmail or another provider, then paste an app password. Shutline sends a test to your own inbox and checks that it can look for replies. Outlook.com and Hotmail need a sign-in method that Shutline doesn't support.
3. **Review and start:** see each broker, why it is listed and what it will receive. Read the exact message or untick anyone, then choose **Start removing my data**.

## What it does for you

- **Sends only what you approved.** The sender, recipient, subject and text are saved when you approve and checked again before sending. If your details, the wording, the recipient or your sending address changes, the message stops and Shutline asks again. New brokers also need your approval.
- **Never sends twice.** If your provider stops responding halfway through, Shutline asks you to check your Sent folder. It does not try again.
- **Waits when it should.** **Pause** holds every unsent email. If your provider rejects the password, emails wait until you reconnect.
- **Checks for replies every 15 minutes.** The mailbox is opened read-only. Replies are matched to the requests Shutline sent.
- **Handles details you add later.** Add them in **Settings → My details**. Shutline offers to send them to brokers you've already emailed, in the same thread. You approve each message, and the same detail is never sent to a broker twice.
- **Notices late answers.** After 30 days without an answer, Shutline suggests a reminder in the same email thread. You see the exact text and approve it. Each request gets one reminder at most. Two weeks later you can keep waiting, use the official page or stop waiting.
- **Leaves personal steps to you.** Forms, ID checks and confirmation links appear under **Needs you** with the official link.

Being in the directory doesn't mean a broker holds your data.

### Suggested outcomes

You choose this during setup and can change it in **Settings**. Shutline reads the text of matched replies to open requests, then suggests an outcome with a short quote. Nothing changes until you confirm.

- Fixed rules run on your device. There is no AI model, and no reply leaves the device.
- Attachments and unmatched messages are not read.
- The message text is not stored. The quote is removed when you confirm or dismiss the suggestion.
- If the wording is unclear, Shutline says so and asks you what the reply said.

Suggestions can be wrong, so read the reply if you're unsure. [How the rules and two small models compared](docs/reply-triage.md).

## Countries

You can choose any country, but Shutline shows only brokers whose official removal route has been checked. Nine companies with worldwide routes appear for every country. There are extra routes for the United Kingdom, United States, Canada, Argentina, Belgium, Brazil, France, Germany, Italy, the Netherlands, Norway, Spain and Sweden. You can add any other company under **Settings → Advanced → Requests you add yourself**.

A listed route is a way to ask. What a company must do depends on the law where you live.

Brokers are listed in `shutline/brokers.json`. `regions` takes two-letter country codes, or `"*"` for a route that is open to everyone. Every entry needs its official `route`, a `source` page and the date it was `checked`.

## Advanced

**Settings → Advanced** has manual mail server settings, a reply-matching test between two of your own addresses, requests you add yourself, manual status changes, and the buttons to disconnect your email or delete your details.

## Upgrading from 0.8.0

Your details, requests, mail settings, waiting emails and replies are kept. Emails that you had already approved are still sent. Version 0.8.0 didn't record dates, so older requests show "Date not recorded" and are left out of the chart. The app now starts with Home Assistant on new installs. For an existing install, turn on **Start on boot** on the app's page.

## VPN setup

Install or reuse the [community Tailscale app](https://github.com/hassio-addons/app-tailscale). Enable `advertise_exit_node`, approve the advertised exit node in the Tailscale admin console, and select it in Tailscale on the phone, tablet or computer whose public internet traffic you want to route. The home connection becomes the point where that device's traffic exits to the internet.

## How the code is organised

| File | Purpose |
| --- | --- |
| `server.py` | Web requests and security checks |
| `pages.py`, `charts.py`, `app.css`, `app.js` | Screens and charts |
| `automation.py` | Approval, sending, tasks and outcomes |
| `mail.py`, `triage.py` | Sending, reply matching and suggestions |
| `store.py` | Database, event history and upgrades |
| `directory.py`, `brokers.json`, `countries.json` | Brokers and messages |

## Run the tests

`python3 -m unittest discover -s tests` needs only the Python standard library and sends no email.
