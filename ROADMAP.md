# Roadmap

## Where it stands

The skeleton covers all five phases against a local fixture portal. **It has not been executed yet, and no real portal has been tried.** See the README for its verification status.

## v1: one portal, done properly

**Portals, in order**

1. **Wellfound.** The existing script already documents its flow, which gives a known-good comparison.
2. **Naukri or Bayt**, whichever the first users need. This is the test of the main claim: a second portal without new code.

**Gate for each portal**

- Its terms have been read and the account risk accepted.
- Ten dry runs match what a person would have entered.
- Ten supervised live submissions are each checked by hand on the portal, with no false `applied`.

**Work left**

- Run the test suite and fix what it finds.
- Capture the page after the first live submission, so the user can confirm the success signal instead of relying on the generated guess.
- An adapter diff in the review screen.
- Code signing, and a test of the 0.3.0 installer on clean Windows 10 and 11 machines.
- A check of the 0.2 batch files on a real Windows PC.

**Manual in v1:** login, CAPTCHA and one-time codes, opening the three pages, unknown questions, dry-run review, checking `unknown` results.

**Not in v1:** external company sites, schedules, iframes, custom dropdowns, cover letters per job.

## v1.5: less manual work

- **Indeed**, after iframe support and multi-page forms have been tested on a real portal.
- Schedules inside the caps, only while the user is logged in to Windows.
- Custom dropdowns and autocomplete fields.
- Several portals running from the window at once.
- Resolving `unknown` from the portal's own "applied jobs" page.
- Export and deletion of all user data.

## v2: breadth

- **Uplers.** It is last because its process may be closer to talent matching than to a search-and-apply form. Check that before building anything.
- Common applicant-tracking systems, so jobs that leave the portal can be handled.
- Shared adapters, signed and reviewed. A shared adapter still needs a local dry run.
- Optional drafts for long answers, written by the model and approved by the user before they are stored.

## Never

CAPTCHA solving, 2FA handling, fingerprint spoofing, proxy rotation, or stored portal passwords.
