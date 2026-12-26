# Architecture

AutoApply Studio learns a job portal once, saves what it learned as a JSON adapter, and then runs that adapter with ordinary code. The LLM writes data, never code, and is not involved in a normal run.

Reasons for each choice are in [DECISIONS.md](DECISIONS.md); scope is in [ROADMAP.md](ROADMAP.md). Items marked **(planned)** are designed but not in the skeleton.

## 1. Decomposition

| Part | Invariant | Cheapest mechanism that holds it | AI? |
|---|---|---|---|
| Session acquisition | The app never sees a password; an expired session never looks like an empty result | Persistent browser profile; the user logs in by hand; a `logged_in` element must be visible before searching | No |
| Identity | Data of one user or portal never mixes with another's | `user_id` and `portal` in every key and folder name | No |
| Capability discovery | An adapter only names things seen on the live portal | The user opens three pages, each is snapshotted, one model call turns them into an adapter | **Yes** |
| Question extraction | Every required control is noticed, including ones added later | A DOM script reads labels, types and options, at capture time and again on every form | No |
| Question mapping | A stored fact is only used for a question it answers exactly | Anchored keyword rules, then one cached model call; a guard can veto both | **Partly** |
| Answer synthesis | Nothing is invented | Stored answer or profile value, otherwise ask the user | No |
| Adapter synthesis | The output is valid, bounded and cannot execute | JSON schema validation, with problems fed back once | **Yes** |
| Adapter validation | Nothing goes live unreviewed | A dry run on real pages, then approval tied to a hash of the whole adapter version | No |
| Execution | Same page and profile give the same actions | One generic interpreter over the JSON | No |
| Verification | `applied` means the page said so | The signal must be absent before submit and present after; enforced again by a SQL `CHECK` | No |
| Persistence | A crash cannot cause a second application | A row is written *before* the click; partial unique index | No |
| Scheduling | A schedule cannot exceed the caps | Caps are computed from the log, so every trigger shares them; the scheduler itself is **(planned)** | No |
| Human UX | The user sees exactly what will be sent | The review shows values read back from the page | No |
| Failure taxonomy | Every stop has one explicit status | One exception class per cause | No |
| Selector repair | A repair cannot silently change what is sent | Probe on the live page, save as a new version, always review again | **Yes** |
| Privacy and security | Profile answers never reach the model; page text cannot give orders | Input values are not captured, identity is redacted, output is data under an allowlisted host | No |
| Anti-abuse limits | A challenge is never worked around | Detect, stop, block the portal until the user acts | No |

## 2. Components

```
┌────────────────────────── packages/ui ──────────────────────────┐
│  app.py (PySide6, optional)            __main__.py (CLI)        │
│                 └────────► service.py ◄────────┘                │
└───────┬──────────────────────┬───────────────────────┬──────────┘
        │ generate, repair     │ run                   │ profile, log
        ▼                      ▼                       ▼
┌─ packages/synth ─┐   ┌─ packages/adapters ─┐   ┌─ packages/core ──┐
│ snapshot         │   │ runner              │   │ resolver         │
│ prompts          │──►│ interpreter         │──►│ matching (score) │
│ groq ──► HTTPS   │   │ schema (validator)  │   │ limits           │
│ generator/repair │   │ store (v0001.json…) │   │ store ──► SQLite │
│ interview        │   │ session, dom        │   │ profile_schema   │
└──────────────────┘   └─────────┬───────────┘   └──────────────────┘
                                 ▼
                    Playwright ► the user's Chrome or Edge,
                    one persistent profile per user and portal
```

Imports go left to right only. `core` has no browser, network or Qt code. `adapters` never imports `synth`: the runner accepts an optional `repairer`, so a run without a model is the default case.

## 3. The five phases

**1. Login.** `session.open_session` starts the user's own Chrome or Edge on a profile of ours, `browser/<user>/<portal>.chrome` or `.msedge`, with a local debugging port, and attaches with `connect_over_cdp`. If that fails it uses Playwright's Chromium with `browser/<user>/<portal>` and warns that Google may refuse sign-in there. The user logs in and handles any CAPTCHA or code. The browser saves the session, and later runs use the same browser. When Google shows its refusal page, the app offers to reopen the login in the user's own browser. Finishing a login clears a challenge block.

**2. Interview.** The user opens the results page, one job, and its application form. `capture` snapshots each one and lists the form's controls. `build_interview` returns only the questions with no usable answer.

**3. Generate.** The snapshots go to the chosen provider (DeepSeek by default) in one request. Portal id, allowed hosts and the search URL are filled in by code, not by the model. The result is validated and saved as `v0001.json`. In the skeleton one action performs the captures, the question mapping and the generation, and the user answers the questions afterwards.

**4. Dry run.** The runner searches, scores, opens and fills up to three jobs, then stops before submit. Requests other than GET, HEAD and OPTIONS are aborted meanwhile, because on some portals "Apply" itself submits. The values read back from the page are stored for review.

**5. Live.** This is refused unless this exact adapter version was approved. Any change revokes that. For each job:

```
cap left? ─► claim ─► pace ─► open ─► score description ─► fill + read back
  ─► submit button found, no stale confirmation ─► still approved?
  ─► INSERT row 'unknown' ─► CLICK ─► wait for signal
         ├─ signal seen ───────► applied (signal text stored)
         ├─ form error shown ──► failed_form_rejected
         └─ anything else ─────► unknown (never retried)
```

## 4. Adapter schema

The authority is `packages/adapters/schema.py`. Unknown keys are rejected.

A **target** is a list of candidates tried in order:

```json
{"candidates": [
  {"by": "testid", "value": "apply-button"},
  {"by": "role", "role": "button", "name": "Apply"}
]}
```

`by` is one of `testid`, `role`, `label`, `name`, `placeholder`, `css`, `text`, `xpath`. A candidate counts only if it matches exactly one element. The exceptions are `listing.card`, which matches every card, and fields inside a card, which use the first match.

| Section | Keys (`?` = optional) |
|---|---|
| top level | `schema_version`, `portal`, `version`, `allowed_hosts`, `parent_version?`, `note?` |
| `session` | `logged_in`, `logged_out?` |
| `search` | `url_template` with `{query}` and optionally `{location}`; `no_results?`, `next_page?`, `max_pages?` (1–20) |
| `listing` | `card`; `job_key_regex` with one capture group; `fields`: `title`, `url`, `company?`, `location?`, `salary?`, `summary?` |
| `job` | `ready`, `description?`, `closed?`, `already_applied?` |
| `apply` | `steps`: `click` or `wait_visible`, never on a submit control; `dry_run_allow_requests?` |
| `form` | `root`, `submit`, `errors?`, `pages[]` with `fields[]` and `next` on all but the last page |
| form field | `question`, `kind`, `required`, `target`, `canonical?`, `always_present?` (default true) |
| `verify` | `any_of[]`: a `url` regex, or a `text` regex plus `target`; `timeout_ms?` |

### Worked example

This matches the fixture portal, apart from the port. To use it, start the fixture and change the port in `url_template`.

```json
{
  "schema_version": 1,
  "portal": "fixture",
  "version": 1,
  "allowed_hosts": ["127.0.0.1"],
  "session": {
    "logged_in": {"candidates": [{"by": "css", "value": "#account-menu"}]},
    "logged_out": {"candidates": [{"by": "css", "value": "#login-link"}]}
  },
  "search": {"url_template": "http://127.0.0.1:8000/search?q={query}&l={location}"},
  "listing": {
    "card": {"candidates": [{"by": "testid", "value": "job-card"}]},
    "job_key_regex": "[?&]id=(\\d+)",
    "fields": {
      "title": {"candidates": [{"by": "css", "value": "a.title"}]},
      "url": {"candidates": [{"by": "css", "value": "a.title"}]},
      "location": {"candidates": [{"by": "css", "value": ".location"}]},
      "summary": {"candidates": [{"by": "css", "value": ".summary"}]}
    }
  },
  "job": {
    "ready": {"candidates": [{"by": "testid", "value": "job-title"}]},
    "description": {"candidates": [{"by": "css", "value": "#description"}]}
  },
  "apply": {"steps": [
    {"action": "click",
     "target": {"candidates": [{"by": "role", "role": "button", "name": "Apply now"}]}}
  ]},
  "form": {
    "root": {"candidates": [{"by": "role", "role": "dialog", "name": "Application"}]},
    "submit": {"candidates": [{"by": "role", "role": "button", "name": "Submit application"}]},
    "pages": [{"fields": [
      {"question": "Full name", "kind": "text", "required": true, "canonical": "full_name",
       "target": {"candidates": [{"by": "name", "value": "fullname"}]}},
      {"question": "Notice period (days)", "kind": "number", "required": true,
       "canonical": "notice_period_days",
       "target": {"candidates": [{"by": "label", "value": "Notice period"}]}},
      {"question": "Do you have experience with Django?", "kind": "radio", "required": true,
       "canonical": null,
       "target": {"candidates": [{"by": "css", "value": "fieldset"}]}}
    ]}]
  },
  "verify": {"any_of": [
    {"type": "text", "regex": "application was sent",
     "target": {"candidates": [{"by": "css", "value": "[role=status]"}]}}
  ]}
}
```

## 5. SQLite schema

One file, `studio.db`, in WAL mode. The DDL is in `packages/core/store.py`.

| Table | Purpose | Key |
|---|---|---|
| `profile` | Canonical answers | user, field |
| `question_answers` | Answers to portal-specific questions; NULL means waiting for the user | user, question hash |
| `question_map` | Cached question → field mapping, including "no field" | question hash |
| `queue` | `queued`, `in_progress`, `deferred`, `done`; score and attempts | user, portal, job |
| `applications` | The audit log | id |
| `dry_run_previews` | What each dry run would have sent | id |
| `live_approvals` | Hashes of reviewed adapter versions | user, portal, hash |
| `portal_state` | Pacing, back-off and blocks | user, portal |
| `settings`, `events`, `llm_calls` | Settings; run events; model, latency, tokens, cost | – |

The parts of `applications` that carry the guarantees:

```sql
mode   TEXT NOT NULL CHECK (mode IN ('dry','live')),
status TEXT NOT NULL CHECK (status IN ('applied','unknown')
         OR status GLOB 'skipped_?*' OR status GLOB 'failed_?*'),
CHECK (status <> 'applied' OR (mode = 'live' AND length(COALESCE(confirmation, '')) > 0))

CREATE UNIQUE INDEX one_live_application ON applications (user_id, portal, job_key)
  WHERE mode = 'live' AND status IN ('applied','unknown');
```

A live row starts as `unknown` and is updated once with the outcome, so it is not an append-only log. A successful dry run is logged as `skipped_dry_run`. The database is not encrypted; it relies on the Windows account.

## 6. Prompt contract

All calls use JSON mode at temperature 0 and are logged in `llm_calls`.

| Call | When | Sent | Budget (characters) |
|---|---|---|---|
| `generate_adapter` | Once per portal, plus one repair round | Instructions and three snapshots | 7,000 search + 5,000 job + 9,000 form, plus about 4,000 of instructions |
| `classify_questions` | Once per new set of questions | Question texts and the field list | 300 per question |
| `repair_selector` | When a target is missing; once per target per run | Path, meaning, old candidates, one snapshot | 9,000 plus instructions |

The client refuses any prompt over 40,000 characters. A generation request is about 25,000 characters, very roughly 6,000–8,000 tokens; a correction round adds up to 8,000 characters of the previous answer. Check this against the per-minute token limit of your provider plan.

`resume_gaps` is a fourth, optional call. It runs only when the user clicks for it, sends up to 15,000 characters of resume text, and returns suggestions that must be confirmed. Values whose words do not appear in the resume are dropped. `test_connection` sends one short fixed message.

**In a snapshot:** tag, visible text (80 characters, less if space is tight), select options, and the attributes `id`, `name`, `type`, `role`, `aria-label`, `aria-required`, `required`, `placeholder`, `data-testid`, `data-test`, `data-cy`, `for`, `href`. Repeated siblings are folded to "(+17 similar)"; form controls never are.

```
ul [.results]
 li [data-testid="job-card"]
  a [href="/job?id=…" .title] "Senior Python Developer"
```

**Left out:** input values, scripts, styles, query-string values, generated-looking ids and classes. Emails, phone-like numbers in text and the user's name, phone and profile links are replaced. Other text on the page is sent, so a snapshot should not be thought of as anonymous.

**Answers expected:**

```
generate_adapter    {session, search, listing, job, apply, form, verify}   as in section 4
classify_questions  {"mapping": {"0": "current_location", "1": null}}
repair_selector     {"candidates": [ ...section 4 candidates... ]}         [] = not on this page
```

**Hostile pages.** Page text is delimited and declared to be data, but the protection does not depend on the model obeying. An adapter cannot contain code, cannot leave the allowed hosts, cannot use a submit-like control as an apply step, and cannot go live before review.

## 7. Failure taxonomy

| Failure | Detected by | Status | What happens |
|---|---|---|---|
| Login expired | `logged_out` visible | `skipped_login_expired` | Portal blocked until the user logs in |
| CAPTCHA, 2FA, bot check | Known frames, page title, one-time-code input, HTTP 403 | `skipped_challenge` | Portal blocked until the user acts |
| DOM changed | No candidate matches one element | `failed_dom_changed` | One repair attempt, else retried in later runs, 3 attempts in total |
| New required question | Required control still empty after filling | `skipped_needs_answer` | Question shown to the user; job retried once answered |
| Daily cap reached | Count of live rows in 24 h | none; run ends `daily_cap` | Jobs stay queued |
| Portal rate limit | HTTP 429 | `skipped_rate_limited` | Back off 30 min, doubling up to 24 h |
| Network drop before submit | Navigation error or HTTP 5xx | `failed_network` | 3 attempts in total |
| Network drop after submit | No signal | `unknown` | Never retried |
| Duplicate application | Unique index, or the portal's own marker | `skipped_duplicate`, `skipped_already_applied` | Closed |
| Job closed mid-run | `closed` marker, HTTP 404 or 410 | `skipped_job_closed` | Closed |
| Apply leads to another site | Host not allowed, or a new tab | `skipped_external_site` | Nothing is typed there |
| Page rejects or alters a value | Read-back differs | `failed_fill_mismatch` | Not submitted |
| Portal shows a form error | `form.errors` after submit | `failed_form_rejected` | Closed, shown in the log |
| Confirmation visible before submit | Pre-submit check | `failed_verify_ambiguous` | Not submitted; the `verify` rule needs fixing |
| No confirmation after submit | Timeout | `unknown` | Run stops: after 1 if the portal never confirmed before, else after 2 in a row |
| Form needs a request the dry run blocked | Form missing and a request was aborted | `failed_dry_run_blocked` | User may allow that URL in the adapter |
| Browser error | Playwright exception | `failed_browser` | Closed |
| Unusable JSON from the model | Parse or validation error | none; `llm_calls` row | Retried, then reported; nothing saved |
| Adapter invalid | Validator | none | Every problem listed; adapter not used |

## 8. Files on disk

```
%LOCALAPPDATA%\AutoApplyStudio\        (Linux: ~/.local/share/autoapply-studio)
  studio.db
  adapters\<user>\<portal>\v0001.json, v0002.json, current
  browser\<user>\<portal>\             login session: treat it like a password
```

Adapters contain no answers, so they can be shared. To edit one, copy it, change it and run `import-adapter`, which saves it as a new version. Editing in place works too. Either way it is validated on load, and any change needs a new dry run and approval.

API keys are not in this list on purpose: they go to the system keyring, or to `keys.json` (mode 0600) in the same folder when there is none. They are never written to `studio.db`.

## 9. Known limits

- Forms inside an iframe and custom JavaScript dropdowns are not supported.
- The dry-run guard blocks HTTP requests that change state. It does not cover WebSockets or a portal that submits through a GET request.
- The confirmation page cannot be seen before the first real submission, so generated `verify` rules are a guess until then. That is why one early `unknown` stops the run.
