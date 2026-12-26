# Decisions

Numbered as in the brief. Each entry gives the decision, what was rejected, and why.

## 1. Automation runtime and session

**Decision.** Playwright for Python with one persistent profile per user and portal. Since 0.3 the app starts the installed Chrome or Edge itself, with a local debugging port, and attaches with `connect_over_cdp`. Playwright's Chromium is the fallback. The login window and automated runs open the same profile in the same browser, one at a time. Runs are visible by default.

**Rejected.** Selenium: no equivalent of role and label locators with built-in waiting. CDP only: we would rebuild waiting, frames and input handling, which is where the Wellfound script cost hours.

**Why.** Sharing the profile means no cookies are copied. It is the same browser and profile rather than literally one window that stays open: a profile can only be opened by one process, and that lock also prevents two runs at once. Some portals and sign-in providers refuse automated browsers. We do not disguise the browser; such a portal is unsupported, or the user picks another sign-in method.

**Costs of attaching.** While the window is open, any program on the same computer can control it through the debugging port, which listens on 127.0.0.1 only. Playwright cannot block service workers in an attached browser, so the app tells the page to bypass them; otherwise their requests would escape the dry-run guard. Each browser has its own profile folder, so logins made in 0.2 have to be repeated once.

## 2. DOM to adapter

**Decision.** Send three pruned structural snapshots (21,000 characters at most) and get back a declarative JSON adapter. One generic interpreter runs every adapter.

**Rejected.** Generated Python or JavaScript. Raw HTML in the prompt.

**Why.** JSON can be validated, diffed, hand-edited and repaired one selector at a time, and it cannot run code that a hostile page talked the model into writing. The cost is expressiveness: a portal that needs an action the schema lacks needs an interpreter change, which every portal then gets. The user opens the three pages because having code discover them would be the hardest and least reliable part.

## 3. Selectors and repair

**Decision.** Two to four candidates per element, ranked by a fixed stability score: test id, role plus name, label, name attribute, placeholder, CSS, text, XPath. Generated-looking tokens and positional selectors lose points. A match must be unique.

On a miss, the repairer sends one fresh snapshot, tests the proposals on the live page and saves a new adapter version. That version is the cache.

**Rejected.** Taking the first of several matches. Letting the model repair and continue live.

**Why.** Clicking the wrong element is worse than stopping. Approval is tied to a hash of the whole adapter version, so any repair or edit goes back to a dry run. (Until 0.2 a repaired search selector kept its approval; the simpler rule is easier to explain and to trust.) One attempt per target per run bounds the cost.

## 4. Profile interview

**Decision.** Read questions from the form's labels, legends, ARIA attributes and options. Store answers in one canonical profile, plus exact answers for portal-specific questions. Map a question by keyword rules, then by one batched model call cached per question. A guard can veto either.

**Rejected.** Embeddings. A model call per question at run time.

**Why.** "Years of experience" and "years of experience with React" are close neighbours for an embedding and different facts for an employer. The guard rejects qualified experience questions and unconverted units such as LPA or per month. Choices must match an option exactly. Work-authorisation questions about "this job's country" are always put to the user, because a stored answer could be false for the next job.

## 5. Verification

**Decision.** `applied` needs a URL or text signal that was absent before submit and present after it. The quoted signal is stored. Without one, the status is `unknown`: it counts towards the cap, never as applied, and is never retried.

**Rejected.** Treating "no error" or HTTP 200 as success. Reading confirmation emails in v1.

**Why.** Overcounting misleads the user, and retrying an unknown risks a double application. Reading a mailbox would need far more access than the product otherwise has. An "applied" marker on the listing is honoured to skip jobs, but is not used to resolve an `unknown` yet.

## 6. Filtering

**Decision.** Hard rejects first: excluded words, years required, remote preference, location, salary. Then a score of 0.6 × title match + 0.4 × skill match, with a threshold of 0.5. Resume skills come from a fixed word list and the user edits the result.

**Rejected.** Scoring listings with a model.

**Why.** Every rejection has a reason the user can read and change. Missing or unclear data never rejects a listing. Salary is only compared when currency and yearly period are both explicit. The weights are starting values, not tuned ones.

## 7. Execution and speed

**Decision.** One browser context per portal and one job at a time within it. Different portals may run in parallel processes. By default 8–11 seconds pass between job starts, with a cap of 25 per rolling 24 hours. Each submission is written to the database before the click.

**Rejected.** Several tabs on one portal. An in-memory queue.

**Why.** The default pacing allows about 5–7 jobs a minute if a job takes less time than the interval. That is arithmetic, not a measurement on a real portal. Parallel tabs would mainly trigger rate limits, and the cap is reached within minutes anyway. The write before the click makes a crash safe: the worst case is an `unknown`.

## 8. Desktop stack

**Decision.** PySide6 widgets, with the automation on a worker thread in the same process. No QtWebEngine: login happens in the user's own Chrome or Edge.

**Rejected.** Electron or Tauri with a Python sidecar. QtWebEngine for login.

**Why.** One language and one process, with no local server or protocol between parts. QtWebEngine would add a second Chromium whose session the automation could not use. The trade-off is that the login window is a separate browser window that the app opens, not a panel inside it.

## 9. Packaging

**Status.** GitHub Actions builds the unsigned installer, because no Windows machine is available for development. A zip of the source with batch files is the secondary download.

**Decision.** PyInstaller one-folder build, wrapped by Inno Setup as a per-user installer. Use the installed Chrome or Edge first. The first start also downloads Playwright's Chromium as a fallback, which the user can skip. Data lives outside the install folder, so upgrades do not touch it. A newer database schema is refused rather than damaged.

**Rejected.** PyInstaller one-file: slow to start, and more often flagged by antivirus tools. Bundling Chromium.

**Why.** Using an installed browser keeps the installer small and lets that browser update itself. Code signing is needed to avoid SmartScreen warnings. No adapters ship in v1, since portals differ by region and account.

## 10. Failure taxonomy

**Decision.** One exception class per cause, each with a fixed status. Portal-wide causes stop the run. The table is in [ARCHITECTURE.md](ARCHITECTURE.md#7-failure-taxonomy).

**Rejected.** A general "error" status. Retrying everything.

**Why.** The status decides whether a retry is safe, so it cannot be vague.

## 11. Adapter storage

**Decision.** `adapters/<user>/<portal>/v0001.json` plus a `current` pointer. The app never overwrites a version, and rollback only moves the pointer.

**Rejected.** Storing adapters in SQLite.

**Why.** Files can be opened, compared, copied and edited with ordinary tools.

## 12. Scope

**Decision.** v1 targets one portal to a high standard, then a second to prove the approach generalises. See [ROADMAP.md](ROADMAP.md).

**Rejected.** Launching with five portals.

**Why.** Every portal differs in login, forms and tolerance for automation. None has been tested with this code yet.

## Risk to decide on: portal terms

Many job portals restrict automated use, and an account can be suspended even at low volume. The caps reduce load; they do not make automation permitted. Read each portal's terms before supporting it, and tell users about the risk before their first live run.
