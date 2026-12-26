# Brief 2: make AutoApply Studio a real, runnable Windows product + a landing page

You already built the skeleton in this repo (docs, `packages/core`, `packages/adapters`,
`packages/synth`, `packages/ui`, tests). 85 tests pass. Now make it a product a normal
Windows user can download, install and use, and build the landing page that sells it.

Work only inside this directory. Run the tests at the end and paste real output.

## Part A — the app (keep it honest and working)

### A1. Resume import
- Accept PDF, DOCX and TXT. Extract text (use `pypdf` for PDF, `python-docx` for DOCX; add
  them to dependencies with graceful degradation if missing: "install X to read this format").
- Parse into the canonical profile: name, email, phone, location, links, skills list,
  years of experience, titles, companies with dates, education.
- Parsing must be deterministic regex/section logic first, with the LLM used ONLY to fill
  fields the parser could not find, and every LLM-suggested value shown to the user as
  "suggested — confirm" before it is stored. Never silently accept a guess.
- The import screen shows the extracted profile as editable fields, not a black box.

### A2. Provider setup (this is the LLM the app uses for adapter generation)
- One settings screen with a provider dropdown: **DeepSeek (recommended)**, Gemini, Groq,
  OpenAI-compatible custom (base URL + model).
- Fields: API key (password-style input, show/hide toggle), model, base URL (prefilled),
  "Test connection" button that makes one tiny real call and reports success/failure with
  the provider's own error message.
- Recommended default: DeepSeek, model `deepseek-chat` (openai-compatible base
  `https://api.deepseek.com`), because it is cheap and follows JSON instructions well. Make
  the model name editable so `deepseek-reasoner` or a newer flash model can be typed in.
- Key storage: never in the repo, never in logs. Store in the OS keyring if available
  (`keyring` optional dependency), else a file with mode 0600 and a clear warning. Never echo
  the key back in full anywhere in the UI or the log.

### A3. Platform connect
- Platform list (Wellfound, Indeed, LinkedIn, Uplers, Bayt, Naukri, custom URL) plus a custom
  entry. Choosing one opens a **login window** (Playwright persistent context per
  platform+user, so the session persists). The human logs in; the app detects "signed in"
  heuristically (a logout/profile element) and enables the next step. No password ever typed
  into our own fields.
- If a CAPTCHA/2FA appears: show a clear message "finish this yourself in the window", wait,
  never attempt to bypass.

### A4. Learn the platform (the one AI step)
- Button "Learn this platform". It opens the platform's job search page, snapshots a pruned
  structural view (keep the existing size budget), asks the model for the adapter JSON, and
  validates it against the schema.
- On validation failure: one repair round with the validation errors attached, then stop and
  show the problem. Never retry forever.
- Show the generated adapter to the user in a readable summary: what it searches, how it
  filters, which fields it will fill with which stored answers, which questions it cannot
  answer yet, and what confirmation signal it will look for.
- Any question the adapter found that the canonical profile cannot answer becomes a prompt in
  the interview screen: the user answers, the answer is stored, never invented.

### A5. Dry run, review, live
- First run is always dry (fills, never submits). Review screen shows, per job: title,
  company, why it passed the filter, and the exact text that would be submitted.
- Live requires explicit approval per adapter version. Changing the adapter (repair or
  manual edit) revokes approval until a new dry run is approved.
- Caps: daily cap per platform (default 25), delay between actions, stop button that halts
  after the current job. Every job writes one row with a status
  (`applied|unknown|skipped_*|failed_*`), and only `applied` requires a confirmation match.

### A6. Windows packaging
- `packaging/install_windows.bat`: creates `.venv`, installs deps, installs the Playwright
  browser, prints next steps. Works from a normal cmd window, no admin.
- `packaging/run_windows.bat`: launches the GUI from the venv.
- `packaging/build_exe.bat`: PyInstaller one-folder build so a user who wants a single app can
  produce it locally. Document honestly in the README that the shipped download is the zip +
  bat files (Python 3.11+ needed) because a signed single exe must be built on Windows.
- `packaging/make_dist.py`: builds `dist/AutoApplyStudio-win.zip` containing the code, the
  bat files, a short README.txt and the sample adapter. Run it and confirm the zip exists.

### A7. Tests
Keep the existing suite green and add tests for: resume parsing (a small sample PDF or TXT),
provider config validation (no key in logs), adapter approval revocation on change, cap
enforcement, and that a missing API key leaves the app fully usable with a hand-written
adapter.

## Part B — landing page (`landing/`)

A separate static site, no build step needed, deployed by uploading the folder. It must look
premium, not like a template: dark theme, strong typography, generous spacing, a clear
hero, and real screenshots or faithful mockups of the app UI (draw them in HTML/CSS if you
cannot capture the real app).

Sections, in order:
1. Hero: name, one-line promise ("Upload your resume. Pick a portal. It learns the form
   once, then applies on its own."), two buttons — **Download for Windows** and "See how it
   works" — plus a small honest badge: "Windows 10/11 · Python 3.11+ · your data stays on
   your machine".
2. The problem / the difference: bullet comparison "AI in the loop for every application
   (slow, expensive)" vs "AI once per portal, then deterministic code (fast, free)".
3. How it works: four numbered steps with mockups — Upload resume · Answer once · Learn the
   platform · Apply (dry run → review → live).
4. Bring your own key: DeepSeek recommended (model `deepseek-chat`), also Gemini and Groq.
   Explain that the key is stored locally and that generation costs a fraction of a cent.
5. Safety and honesty: dry run first, per-adapter approval, daily caps, `applied` only when
   confirmed, CAPTCHAs are handed to you, no credential storage.
6. Download section with the Windows zip link (`downloads/AutoApplyStudio-win.zip`), file
   size, what is inside, and the install steps in three lines.
7. FAQ: does it store my password (no), does it work on Mac (run from source), why does it
   need an API key, will I get banned (read the portal's terms; keep caps low), what if the
   portal changes its page (it repairs the adapter and asks for a new approval).
8. Footer with the docs link (https://autoapply-studio.surge.sh) and a plain "built by"
   line.

Copy the zip into `landing/downloads/` so the button works when the folder is deployed.
Keep the page a single `index.html` plus one CSS file and inline SVG only; no external calls,
no trackers, no webfont CDN.

## Deliverables
- Updated app + tests (run them, paste output).
- `packaging/` bat files + `dist/AutoApplyStudio-win.zip` actually produced.
- `landing/` with the finished page and the zip inside `downloads/`.
- README updated: how to run on Windows, how to run from source on Linux/Mac, where the key
  goes, what is not done.
