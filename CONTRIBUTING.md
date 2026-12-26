# Contributing to Shutline

Thank you for helping. You don't need to write code to make a difference.

**Issues and pull requests are public.** Never include your name, email address, phone number, app password or a broker's reply with your details still in it.

## Suggest a broker

[Fill in the broker form](https://github.com/3LivesLeft/shutline/issues/new?template=suggest-a-broker.yml) with:

- the company's name
- the countries its removal route covers
- a link to its official removal page or privacy policy

To add it yourself, copy a similar entry in `shutline/brokers.json`. Every entry needs its official `route`, a `source` page and the date you `checked` it. Only use routes published by the company itself. Update the broker list in `site/index.html` too.

## Report a reply that Shutline misread

[Fill in the reply form](https://github.com/3LivesLeft/shutline/issues/new?template=misread-reply.yml) with the sentence it got wrong, what it recorded and what the reply really meant. Replace personal details with made-up ones. Test cases for replies are in `tests/triage_cases.json`. Leaving a reply unclear is fine. Recording the wrong outcome is not.

## Change the code

1. Fork the repository and create a branch.
2. Make your change. The README explains [how the code is organised](README.md#how-the-code-is-organised).
3. Run `python3 -m unittest discover -s tests`. It needs only Python and sends no email.
4. Say what changes for users in `shutline/CHANGELOG.md`. Home Assistant shows it before an update.
5. Open a pull request that says what changed and why.

For a large change, [open an issue](https://github.com/3LivesLeft/shutline/issues/new?template=improvement.yml) first so we can agree on the approach.

Some things are deliberate: the app uses only the Python standard library, contacts only the user's email provider, and includes no analytics or outside assets. Please keep it that way.

## Licence

By contributing, you agree that your work is shared under the [MIT licence](LICENSE).
