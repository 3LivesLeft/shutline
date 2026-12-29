# Changelog

## 0.16.1

### Improved

- **Shutline understands many more replies by itself.** It now reads everyday ways of saying "we've deleted your data", "you've been opted out" and "we hold nothing about you", including replies that start politely or use the company's own name.
- A standard confidentiality notice at the end of an email no longer hides a clear answer.
- Replies it couldn't understand before are read again after the update. Shutline still asks you when a reply is unclear.

### Fixed

- "We have deleted your data and will not remove your profile" was recorded as deleted. Shutline now asks you.

## 0.16.0

### New

- **Breach alerts.** Sign up for free alerts from Have I Been Pwned with the link under **Settings → Data breaches**. If you also turn on **Look for breach alerts**, Shutline shows new ones on Home. It's off unless you turn it on.
  - Shutline sends nothing to Have I Been Pwned. It looks only at the sender, subject and date of their emails, and only shows an alert if your email provider confirms that it's genuine.
  - It finds alerts that arrive in your connected inbox after you turn it on.

### Fixed

- Replies that your email provider marks as forged are now always ignored. Before, a long mail header could hide the result.

## 0.15.1

### Fixed

- **More replies are matched.** Some brokers answer with a new subject, or from another address. Shutline now matches those too.
- **More answers are understood**, including the wording used by Fifty, RevOptimal and Pipl.
- **"Please use our privacy centre" now needs you.** If a broker, such as People Data Labs, asks you to make the request on its site, it appears under **Needs you** instead of waiting for an answer.

After the update, Shutline looks again at the emails that arrived since your oldest open request, so earlier replies can be picked up. If it gets one wrong, use **Undo** on the broker's page.

## 0.15.0

### New

- **Social media handles** can be saved under **Settings → My details → Other details**.
- **Choose what goes to every broker.** Each kind of detail can go in every request, or wait until a broker asks. Phone numbers, postal addresses and social media handles wait unless you tick them. Details you had already saved still go to every broker until you change that.
- **Answer a broker that needs more details.** Tick which ones to send and Shutline replies in the same email thread. It never does this by itself, even with **Do it all for me** on.
- **A second look.** If a broker found nothing but offered to check other details, Home tells you.

### Changed

- The advertising companies option explains what asking them involves.
- Release notes now appear in Home Assistant.

### Fixed

- Requests to ID5 and Affinity Answers could include your other names, phone numbers and postal addresses. They now include only email addresses.

## 0.14.0

This release adds many more brokers, a removal score on Home, and a way to leave out advertising companies.

### Before you update

If you use **Do it all for me**, Shutline will start contacting the new brokers for your country soon after you update. That includes advertising companies.

To avoid that, select **Pause** before you update. After updating, leave out any brokers you don't want, or untick **Include advertising companies** under **Settings → Automation**. Then select **Resume**.

If you use another mode, nothing is sent until you approve it.

### New

- **More brokers.** 27 brokers now appear for every country, up from 9.
  - **Every country, by email:** Affinity Answers, Censia, Clay, Crunchbase, Definitive Healthcare, Demyst, Fifty, ID5, People Data Labs (previously US only), Pipl, RevOptimal, Snov.io, UpLead, WINR Data and Yasni.
  - **Every country, by form:** Findem, LiveIntent and SalesIntel.
  - **United States:** Bookyourdata, FourLeaf, M1 Data & Analytics, Melissa and Stirista.
  - **UK and Europe:** Melissa in most countries, and Bookyourdata in the UK, EU, Iceland, Liechtenstein and Norway.
- **Removal score.** Home shows the share of listed brokers for your country that confirmed in the last 12 months that they deleted your data, hold none or won't use it for marketing. It isn't a measure of everything about you online.
- **Advertising companies are optional.** Include or leave out all of them with one tick, during setup or in Settings. Turning them off stops unsent requests. Requests already sent carry on.

### Changed

- Shutline asks brokers again 12 months after a request is finished, instead of 6.
- The completed line on the graph is now green in light and dark mode.

### Fixed

- In a busy inbox, a reply could be missed if the broker had changed the subject line. Shutline now looks at every email that arrived since its last successful check.

### Good to know

- Your removal score may start low, because new brokers count as not confirmed until they reply.
- Some brokers only accept a form. Those appear under **Needs you** with the official link.
- Being listed doesn't mean a broker holds your data.
- If a request bounces or a broker's address is wrong, please [open an issue](https://github.com/3LivesLeft/shutline/issues).
