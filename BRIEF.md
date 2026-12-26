# Brief: AutoApply Studio — Windows desktop app that generates a job-portal applier

You are designing and scaffolding a Windows desktop product. Read this whole brief, then
produce the deliverables listed at the end. Be concrete and opinionated; this is an
architecture + working skeleton task, not a brainstorm.

## What the product is

A Windows desktop app a normal person can run. They:

1. Open the app, pick a portal (Indeed, Wellfound, Uplers, Bayt, Naukri, ...).
2. Log in to that portal once, inside the app's own browser window. The app keeps the
   session; it never asks for the password.
3. The app shows a profile interview (salary expectation, notice period, work
   authorisation, years of experience, location, remote preference, ... ) whose questions are
   generated per portal from the portal's own application form.
4. The app then GENERATES a deterministic automation script for that portal, using the
   portal's live DOM as the source of truth, and saves it as a reusable "adapter" for that
   portal + user.
5. Every later run executes that generated script with NO model calls: search the portal,
   filter listings against the user's profile and resume, fill answers, submit, verify,
   log.

Target throughput: 5-10 applications per minute. That is only possible because nothing
except adapter generation and repair touches an LLM.

## Hard constraints

- Windows 10/11 desktop, single installer, no server. Personal data stays on the machine.
- Runtime automation must be deterministic code, NOT an LLM loop. The LLM is used:
  (a) once per portal to generate the adapter, (b) once per portal to derive the profile
  questions, (c) on failure, to repair a broken selector, with the repair cached.
- LLM provider is Groq (OpenAI-compatible HTTP API, key from env GROQ_API_KEY, model name
  configurable, default a Llama-class model). So the prompt payloads must be compact and
  JSON-output shaped; no giant HTML dumps.
- Human-in-the-loop: the first generated adapter run is always a DRY RUN that fills but does
  not submit; the user reviews the diff of what would be sent, then enables live submits.
- Never bypass CAPTCHA, 2FA, identity checks, or rate limits. Detect them, stop, tell the user.
- No credential storage beyond the browser profile. Any OTP/CAPTCHA is the human's action.
- Volume caps and per-domain rate limits are first-class settings (default 25/day per portal).
- Fully auditable: every application writes a row (portal, job, timestamp, status, answers
  hash, adapter version, dry/live) to a local SQLite DB; statuses are only
  applied/unknown/skipped_<reason>/failed_<reason>, and only "applied" requires a
  confirmation signal captured from the page.

## What we already have (prior art you should generalise, not copy verbatim)

A hand-built Wellfound pipeline exists: a Node CDP script (`wellfound_auto.js`) that searches,
filters by regex on the job slug, clicks Apply, polls for the modal, answers the question box
from three stored paragraphs, submits, verifies a banner, and appends to a JSON log; plus a
generic `profile.json` filler; plus a login relay (a phone-viewport browser with a public
tunnel) so the human can sign in from their phone. It works and it is fast, but every new
portal needed hours of hand-debugging. This product's whole point is to remove that
hand-debugging by generating the adapter once per portal from the live DOM.

## First-principles decomposition (do this before proposing anything)

Break the problem into: session acquisition; identity (which user, which portal); capability
discovery (what can this portal do: search shape, filters, application form, confirmation
signal); question extraction; answer synthesis; adapter synthesis; adapter validation;
execution; verification; persistence; scheduling; UX for the human; failure taxonomy;
privacy/security; anti-abuse limits. For each, state the invariant that must hold and the
cheapest mechanism that holds it. Call out which parts are genuinely AI-shaped and which
are not.

## Key technical questions you must answer with a decision and a reason

1. Automation runtime: Playwright (Python) vs Selenium vs CDP-only. How do we keep the
   logged-in session (persistent context per user+portal)? How does the same browser window
   serve both the human login and the headless runs?
2. DOM → adapter synthesis: what exactly do we send to the LLM? (e.g. a pruned,
   role/structure-only accessibility-tree snapshot with stable attributes, sampled forms, not
   raw HTML). How big, how deduped? How do we make the generated code data-driven rather than
   a pile of brittle selectors — e.g. a declarative JSON adapter (CSS/XPath candidates with
   fallbacks, regexes, step list) plus a tiny generic interpreter, instead of free-form code?
   Argue the trade-off, then pick.
3. Selector strategy: cascade of candidates, role/text-based locators over class names,
   stability scoring, and how a failed selector triggers a repair loop with the LLM instead
   of a crash. How are repairs cached and versioned per portal?
4. Profile interview: how do questions get extracted (labels near required inputs on the
   real application form), how are answers stored once and reused across portals
   (canonical profile schema), and how do we map a portal question to a canonical field
   (embeddings? keyword rules? one small LLM classification call cached per question string?).
   Never invent facts: unknown → ask the user.
5. Verification: how do we know an application actually went out? Confirmation signals to
   detect (URL change, banner text, toast, "applied" state on the listing, email ack). What
   do we do when nothing is detectable (status unknown, never counted)?
6. Filtering: how resume + profile become machine-readable criteria (skills, years, titles,
   locations, work authorisation, salary floor, exclude keywords) and how listings are scored
   without an LLM.
7. Execution model and speed: concurrency, one browser context per portal, polite delays,
   backoff on challenges, resumable queue, idempotency (never apply twice to the same job),
   crash recovery.
8. UX on Windows: pick a stack and justify it — e.g. Python + PySide6/Qt (QtWebEngine for
   the login window, Playwright for automation) vs Electron/Tauri + Python sidecar. Consider
   installer size, QtWebEngine vs Chromium duplication, maintenance, and how the "no server"
   constraint is met. Then define the screens: connect portal, profile interview, generate
   adapter, dry run review, live queue, activity log, settings (caps, schedule, LLM key).
9. Packaging/distribution: PyInstaller/Inno Setup, browser binaries, first-run download,
   versioned adapters shipped or generated, upgrade path.
10. Failure taxonomy with mitigations: login expired, challenge/CAPTCHA, DOM changed,
    form added a required question, quota hit, portal rate-limited, network drop, duplicate
    application, job closed mid-run, LLM returns unusable JSON, adapter validation fails.
11. Where the generated adapters live (folder layout, versioning, portability), and how a
    user can inspect or hand-edit one.
12. What the v1 scope is versus what waits (be honest: which portals first, what is manual).

## Deliverables (write these files in this repo)

- `ARCHITECTURE.md` — the decomposition above, component diagram (ASCII), data flow for the
  five phases (login → interview → generate → dry run → live), the adapter JSON schema with a
  worked example, the SQLite schema, the prompt contract with what is sent to Groq (fields,
  size budget, JSON schema of the answer), the failure taxonomy table.
- `DECISIONS.md` — ADR-style: each technical question above, the decision, the alternative
  rejected, and the reason. Keep each entry tight.
- `ROADMAP.md` — v1 / v1.5 / v2 with the honest scope cut and the order of portals.
- Working skeleton code (Python 3.11+), runnable on Linux for development so it can be
  tested headlessly here, packaged for Windows:
  - `packages/core/` — profile store (SQLite), canonical profile schema, criteria builder,
    listing scorer, application log, resolver of field→answer, cap/rate limiter, queue with
    idempotency.
  - `packages/adapters/` — adapter JSON schema (pydantic or dataclasses), loader, validator,
    and a GENERIC interpreter that executes an adapter with Playwright (search, list, filter,
    open, fill, submit, verify) driven purely by the JSON — no per-portal code.
  - `packages/synth/` — DOM snapshotter (pruned accessibility-tree/structural snapshot with
    size budget), Groq client (OpenAI-compatible, JSON mode, retries, cost/latency logging),
    prompt templates, adapter generator, repair loop that re-snapshots and patches the
    adapter on validation failure.
  - `packages/ui/` — the desktop shell with the screens listed above. Any UI framework is
    fine for the skeleton, but the real target is Windows; if you choose PySide6, make the
    import optional so the core runs headless without Qt installed.
  - `tests/` — a local HTML fixture that imitates a job portal (search results, listing page,
    application form with two required questions, confirmation banner) plus tests proving:
    adapter JSON validates, interpreter fills and verifies against the fixture, scorer
    filters out irrelevant listings, idempotency prevents double-apply, dry-run never
    submits. Use `pytest`. Include a fake Groq client returning a canned adapter for tests so
    no network is needed.
- `README.md` — how to run the skeleton on Linux, how to run tests, how to point it at a real
  portal, what is stubbed.

## Style

- Prefer boring, testable, dependency-light code. Type hints. No framework sprawl.
- Every LLM call must be optional at runtime: if GROQ_API_KEY is missing, the app still runs
  with hand-written adapters.
- Never write code that hides a failure; statuses are explicit and logged.
- Do not claim anything works that you have not executed. Run the tests you write and paste
  the real output in your final message.
