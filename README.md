# Shutline for Home Assistant

Shutline is an experimental Home Assistant app for drafting and tracking personal data removal requests. Cases are stored in SQLite under the app's private data directory. Open a draft in your usual email client, review it and send it yourself. Record replies and outcomes in the dashboard. The starter directory lists verified UK request routes. Filter by two-letter country code, or add an organisation manually from any country.

## Install on Home Assistant OS

[Add the Shutline repository to Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F3LivesLeft%2Fshutline).

You can also open **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/3LivesLeft/shutline`. Find **Shutline** in the app store, select **Install**, then **Start** and **Open Web UI**. The Marketplace's GitHub import does not install Supervisor apps.

## Local development install

Copy the inner `shutline` directory to your local Home Assistant apps directory (`/addons`). Refresh the app store, install Shutline from Local apps, start it, and open its web UI. The admin-only panel uses Supervisor Ingress. No host port is published.

## VPN setup

Install or reuse the [community Tailscale app](https://github.com/hassio-addons/app-tailscale). Enable `advertise_exit_node`, approve the advertised exit node in the Tailscale admin console, and select it in Tailscale on the phone, tablet or computer whose public internet traffic you want to route. The home connection becomes the point where that device's traffic exits to the internet.

## Next slice

Expand the verified directory as official routes are checked. Add optional bring-your-own SMTP with explicit review, test send, queue and duplicate protection. Public listing checks and reply matching can follow once the manual workflow has been exercised.
