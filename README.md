# Shutline for Home Assistant

Shutline is an experimental Home Assistant app for drafting and tracking personal data removal requests. Cases are stored in SQLite under the app's private data directory. Open a draft in your usual email client, review it and send it yourself. Record replies and outcomes in the dashboard. The starter directory lists verified UK request routes. Filter by two-letter country code, or add an organisation manually from any country.

## Install on Home Assistant OS

[Add the Shutline repository to Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F3LivesLeft%2Fshutline).

You can also open **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/3LivesLeft/shutline`. Find **Shutline** in the app store, select **Install**, then **Start** and **Open Web UI**. The Marketplace's GitHub import does not install Supervisor apps.

## Local development install

Copy the inner `shutline` directory to your local Home Assistant apps directory (`/addons`). Refresh the app store, install Shutline from Local apps, start it, and open its web UI. The admin-only panel uses Supervisor Ingress. No host port is published.

## Send through your own email provider

Open **Settings → Connect a mail account** and choose Gmail, iCloud Mail, Yahoo Mail, or Fastmail. Follow the provider’s app-password instructions, then enter the mailbox address and app password. Shutline saves both SMTP and IMAP settings. Use **SMTP settings** and **IMAP settings** to test each connection or enter a custom provider’s settings manually. Outlook.com requires OAuth2, which Shutline does not implement.

For a manually added email case, open **Review and send by SMTP**, check the sender and recipient, and edit the message before choosing **Send this request**. A case moves to **Sent** when your SMTP provider accepts the message. A delivery whose result is uncertain is flagged for review to prevent repeated sends. Web forms and email confirmation links remain manual.

## Approve and send a batch

Open **Broker directory → Preview requests for your country**. Review the recipient and message for each email and select the ones you want to send. **Approve and queue selected emails** saves the approved message and sends one queued request at a time through your SMTP provider. Queued requests survive an app restart and can be cancelled until the worker claims them. Any uncertain delivery needs manual review. Forms stay manual.

## Match replies

In **Settings → Reply matching**, enter the IMAP TLS settings for a dedicated mailbox or folder. Shutline checks up to the latest 100 message headers every 15 minutes. **Check for replies** runs the same check on demand. The mailbox is opened read-only. Shutline matches reply headers to the Message-ID it added to an outgoing SMTP request and records the subject. You still confirm the outcome manually.

This applies to SMTP requests sent from 0.5.0 onwards. To test without contacting a broker, add a manual case addressed to a second mailbox you control, send it via Shutline, and reply to the original thread.

## VPN setup

Install or reuse the [community Tailscale app](https://github.com/hassio-addons/app-tailscale). Enable `advertise_exit_node`, approve the advertised exit node in the Tailscale admin console, and select it in Tailscale on the phone, tablet or computer whose public internet traffic you want to route. The home connection becomes the point where that device's traffic exits to the internet.

## Next slice

Expand the verified directory as official routes are checked. Outcome recognition and public listing checks can follow after the SMTP workflow has been tested with real providers.
