# Shutline for Home Assistant

[![Version](https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2F3LivesLeft%2Fshutline%2Fmain%2Fshutline%2Fconfig.yaml&query=%24.version&label=version&color=0b7363)](https://github.com/3LivesLeft/shutline/blob/main/shutline/config.yaml)
[![Stage: experimental](https://img.shields.io/badge/stage-experimental-orange)](https://github.com/3LivesLeft/shutline/blob/main/shutline/config.yaml)
[![Home Assistant app](https://img.shields.io/badge/Home%20Assistant-app-18BCF2?logo=homeassistant&logoColor=white)](https://www.home-assistant.io/)
[![Supports aarch64](https://img.shields.io/badge/aarch64-yes-0b7363)](https://github.com/3LivesLeft/shutline/blob/main/shutline/config.yaml)
[![Supports amd64](https://img.shields.io/badge/amd64-yes-0b7363)](https://github.com/3LivesLeft/shutline/blob/main/shutline/config.yaml)

[![GitHub stars](https://img.shields.io/github/stars/3LivesLeft/shutline?style=flat&logo=github)](https://github.com/3LivesLeft/shutline/stargazers)
[![Downloads](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2F3LivesLeft%2Fshutline%2Fbadges%2Fdownloads.json)](https://github.com/3LivesLeft/shutline/pkgs/container/shutline)
[![Open issues](https://img.shields.io/github/issues/3LivesLeft/shutline)](https://github.com/3LivesLeft/shutline/issues)
[![Last commit](https://img.shields.io/github/last-commit/3LivesLeft/shutline/main)](https://github.com/3LivesLeft/shutline/commits/main)
[![MIT licence](https://img.shields.io/github/license/3LivesLeft/shutline?label=licence)](LICENSE)
[![Contributions welcome](https://img.shields.io/badge/contributions-welcome-0b7363)](CONTRIBUTING.md)

Shutline asks data brokers to remove your personal data. Enter your details once, connect your email and press start. Shutline sends the requests from your own address, reads the replies, records the outcomes and follows up. It asks you only for what it can't do.

See screenshots and how it works at **[shutline.net](https://shutline.net/)**.

Shutline is free and open source under the [MIT licence](LICENSE), and [contributions are welcome](CONTRIBUTING.md).

Your data stays in the app's private folder on your Home Assistant device. Shutline contacts only your email provider. It has no account, analytics or outside assets.

## Install on Home Assistant OS

[![Add the Shutline repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F3LivesLeft%2Fshutline)

You can also open **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/3LivesLeft/shutline`. Find **Shutline** in the app store, select **Install**, then **Start** and **Open Web UI**. The Marketplace's GitHub import does not install Supervisor apps.

## Local development install

Copy the inner `shutline` directory to your local Home Assistant apps directory (`/addons`). Delete the `image` line from the copy's `config.yaml`, so that Home Assistant builds your code instead of downloading the published version. Refresh the app store, install Shutline from Local apps, start it, and open its web UI. The admin-only panel uses Supervisor Ingress. No host port is published.

## Set up

Open Shutline and follow the three steps. You can stop and carry on later.

1. **Your details:** name, email and country. You can also add other email addresses, phone numbers, names, postal addresses and social media handles. For each kind, choose whether it goes to every broker or only when a broker asks.
2. **Connect your email:** choose Gmail, iCloud Mail, Yahoo Mail, Fastmail or another provider, then paste an app password. Shutline sends a test to your own inbox and checks that it can look for replies. Outlook.com and Hotmail need a sign-in method that Shutline doesn't support.
3. **Review and start:** see each broker, why it is listed and what it will receive. Read the exact message or untick anyone. You can leave out all advertising companies with one tick. Then choose **Start removing my data**.

## What it does for you

With **Do it all for me** on, which is the default during setup, you only step in for things Shutline can't do.

- **Sends your requests** one at a time from your own address, and contacts new brokers added for your country. Brokers you left out stay left out.
- **Reads replies and records outcomes.** It checks every 15 minutes, and catches up on everything that arrived while it was off. Each recorded outcome shows the sentence it came from, with an **Undo** button.
- **Follows up.** After 30 days without an answer it sends one reminder in the same email thread. Details you mark **Send to every broker** in **Settings → My details**, including ones you add later, also go to brokers with an open request. The same detail is never sent to a broker twice.
- **Asks you before answering questions.** When a broker needs more details to find you, tick which ones to send. Shutline adds only those to the email thread. It never does this by itself, and it can't send ID.
- **Asks again** about 12 months after a request is finished, because brokers can collect your data again. Earlier requests stay in the broker's history. You can turn this off in **Settings → Automation**, or for one broker on its page.
- **Spots delivery failures** and gives you the broker's official page instead.
- **Never sends twice.** If your provider stops responding halfway through, Shutline asks you to check your Sent folder. It does not try again.
- **Waits when it should.** **Pause** holds every unsent email. If your provider rejects the password, emails wait until you reconnect.

Where a broker accepts requests by email, Shutline emails it. For the others, the form task has the official link and **Copy** buttons for your details. Shutline doesn't fill in forms, because many have a check that you're human. For some public listings there is also a **Check for yourself** link, so you can skip the form if you're not listed. Shutline doesn't search for you.

**Removal score** on Home is the share of listed brokers for your country that confirmed in the last 12 months that they deleted your data, hold none or won't use it for marketing. Brokers you left out count as not confirmed. It isn't a measure of everything about you online, because Shutline doesn't search for you.

**Advertising companies** use data about people to target adverts. They are included unless you untick **Include advertising companies** during setup or under **Settings → Automation**. Turning them off stops unsent requests and removes forms you haven't started. Requests already sent carry on.

**Needs you** lists the rest: forms, ID checks, confirmation links, replies it can't understand and brokers that still haven't answered two weeks after a reminder.

If you'd rather decide each step, choose **Ask me first** under **Settings → Automation**. Shutline then shows every message for approval and only suggests outcomes. If your details, the wording, the recipient or your sending address changes, it asks again.

Being in the directory doesn't mean a broker holds your data.

### How replies are read

- The mailbox is opened read-only. Only replies matched to Shutline's own open requests are read. Attachments are not. [Breach alerts](#breach-alerts) are the one optional extra.
- A reply normally refers to the email it answers. Some help desks leave that out. Shutline then matches it only if it comes from the broker's own domain or a reply address listed for it (mail from a shared privacy service must also have the broker's own reply-to address), has the request's subject or one about a privacy request, arrived after the request and fits just one open request.
- Fixed rules run on your device. There is no AI model, and no reply leaves the device.
- The message text is not stored. Shutline keeps the sender, subject, date and, for an outcome it recorded, one short quote.
- If the wording is unclear, Shutline asks you what the reply said.
- After a request is finished, later replies are listed in its history but not read.

The rules can be wrong, so check the quote if an outcome surprises you. To stop replies being read, choose **Don't read my replies** in Settings. [How the rules and two small models compared](docs/reply-triage.md).

### Breach alerts

[Have I Been Pwned](https://haveibeenpwned.com/) is a free, separate service that emails you if your address appears in a new data breach. **Settings → Data breaches** has the link to sign up. Shutline sends it nothing.

If you turn on **Look for breach alerts**, Shutline also checks your inbox for emails from `noreply@haveibeenpwned.com` and shows new alerts on Home. This is off by default. It requests only the headers, never the message, and keeps the breach name and date. An alert is shown only if your email provider reports that the sender passed its checks (DMARC), because fake breach emails are common. Providers that don't report this won't show alerts. Alerts sent to other inboxes, or that arrived before you turned this on, are not found.

## Countries

You can choose any country, but Shutline shows only brokers whose official removal route has been checked. Twenty-seven companies with worldwide routes appear for every country. There are extra routes for the United States, Canada, Argentina, Brazil, the United Kingdom and most other European countries. You can add any other company under **Settings → Advanced → Requests you add yourself**.

A listed route is a way to ask. What a company must do depends on the law where you live.

Brokers are listed in `shutline/brokers.json`. `regions` takes two-letter country codes, or `"*"` for a route that is open to everyone. Every entry needs its official `route`, a `source` page and the date it was `checked`. Set `email_only` to `true` if the company matches only on email addresses, so that it gets no name or phone number. Set `advertising` to `true` if the company mainly uses data to target adverts.

## Advanced

**Settings → Advanced** has manual mail server settings, a reply-matching test between two of your own addresses, requests you add yourself, manual status changes, and the buttons to disconnect your email or delete your details.

## Upgrading

From 0.14 or earlier, details you already saved keep going to every broker. To change that, untick **Send to every broker** under **Settings → My details → Other details**.

From 0.10 or earlier, Shutline keeps asking about each step until you choose **Do it all for me**. It asks once on Home.

### From 0.8.0

Your details, requests, mail settings, waiting emails and replies are kept. Emails that you had already approved are still sent. Version 0.8.0 didn't record dates, so older requests show "Date not recorded" and are left out of the chart. The app now starts with Home Assistant on new installs. For an existing install, turn on **Start on boot** on the app's page.

## How the code is organised

| File | Purpose |
| --- | --- |
| `server.py` | Web requests and security checks |
| `pages.py`, `charts.py`, `app.css`, `app.js` | Screens and charts |
| `automation.py` | Approval, sending, tasks and outcomes |
| `mail.py`, `triage.py` | Sending, reply matching and suggestions |
| `store.py` | Database, event history and upgrades |
| `directory.py`, `brokers.json`, `countries.json` | Brokers and messages |

## Website

`site/` is the one-page website for [shutline.net](https://shutline.net/). It is plain HTML and CSS with no build step. To preview it, run `python3 -m http.server -d site`. When `brokers.json` changes, update the broker list in `site/index.html` too.

- **Cloudflare Workers:** connect this repository, leave the build command empty and keep the deploy command `npx wrangler deploy`. `wrangler.jsonc` points it at `site`.
- **Cloudflare Pages:** connect this repository, leave the build command empty and set the output directory to `site`.
- **GitHub Pages:** choose **GitHub Actions** under **Settings → Pages**, then run the **Website** workflow.

## Contributing

Contributions are welcome, and many don't need code: suggest a broker, report a reply that Shutline misread, or improve the wording. [How to contribute](CONTRIBUTING.md).

## Releases

Home Assistant downloads a ready-made image from `ghcr.io/3livesleft/shutline`. To release a change, raise `version` in `shutline/config.yaml` and merge to `main`. The **Image** workflow then runs the tests and publishes that version for aarch64 and amd64. Changes to the app reach nobody until the version is raised. If the workflow fails, fix it promptly, because Home Assistant already offers the new version.

The downloads badge is updated once a day from GitHub's own count. It counts image downloads, including updates and reinstalls, so it isn't a number of users.

## Run the tests

`python3 -m unittest discover -s tests` needs only the Python standard library and sends no email.

## Licence

[MIT](LICENSE). The website's fonts, Funnel Display and Funnel Sans, have [their own open licence](site/assets/fonts-license.txt).
