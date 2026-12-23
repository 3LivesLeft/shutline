# Shutline for Home Assistant

Shutline is an experimental Home Assistant app for drafting and tracking personal data removal requests. Cases are stored in SQLite under the app's private data directory. Open a draft in your usual email client, review it and send it yourself. Record replies and outcomes in the dashboard. The starter directory lists verified UK request routes. Filter by two-letter country code, or add an organisation manually from any country.

## Try the starter on Home Assistant OS

Copy the inner `shutline` directory to your local Home Assistant apps directory (`/addons`). Refresh the app store, install Shutline from Local apps, start it, and open its web UI. The admin-only panel uses Supervisor Ingress. No host port is published.

## VPN setup

Install or reuse the [community Tailscale app](https://github.com/hassio-addons/app-tailscale). Enable `advertise_exit_node`, approve the advertised exit node in the Tailscale admin console, and select it in Tailscale on the phone, tablet or computer whose public internet traffic you want to route. The home connection becomes the point where that device's traffic exits to the internet.

## Next slice

Expand the verified directory as official routes are checked. Add optional bring-your-own SMTP with explicit review, test send, queue and duplicate protection. Public listing checks and reply matching can follow once the manual workflow has been exercised.
