# Brief 4 (v0.3.0): fix Google sign-in rejection + teach the user inside the app

Two real problems reported from a Windows install:

1. Portals that offer "Continue with Google" reject the sign-in inside our window. Google
   answers "This browser or app may not be secure" / signin/rejected because it is an
   automation-controlled Chromium. The user is then stuck at the login step.
2. The app does not explain itself. A new user does not know the order: upload resume →
   answer questions → paste key → connect portal → learn → dry run → approve → run.

## Fix 1 — sign in with the user's own browser (the honest route)

Do NOT try to hide automation or spoof fingerprints. Instead let the human use a real,
installed browser and attach to it.

- Add a session mode "system browser": find an installed Chrome or Edge on Windows
  (standard install paths and the `App Paths` registry keys; also PATH `chrome`/`msedge`),
  launch it with `--remote-debugging-port=<free port>` and
  `--user-data-dir=<our per-portal profile dir>` (so the user's own profile is not touched),
  then attach with Playwright `connect_over_cdp` and reuse that context for the login window
  AND for the automation runs. This is a genuine browser, so Google accepts it.
- Default preference: use the system browser when one is found, fall back to Playwright's
  bundled Chromium with a visible warning that Google sign-in may be refused there.
- Detect the rejection: if the page URL contains `accounts.google.com` and the text contains
  "may not be secure", "couldn't sign you in", or "browser or app", show a dedicated panel:
  "Google refuses sign-in in this window. Use your own Chrome or Edge instead." with a
  one-click button that restarts the session in system-browser mode and reopens the login.
- Also offer the alternative: many portals (Wellfound, Indeed, Naukri) have an email
  password or email-code route. When the portal offers one, say "or sign in with email
  instead, that always works here".
- Never type the user's password, never read a password field, never touch cookie databases
  of their personal profile. The user logs in; we keep the session directory.

## Fix 2 — teach the user inside the app

- First run: a short "How it works" panel, skippable, max 6 short lines, with the exact order
  of the flow and what each step needs (resume, one API key, one portal login).
- A permanent **Help** button in the header that opens a panel with:
  - the 7 steps in order, one sentence each, with a "Go to step" link;
  - "Which key should I use?" — DeepSeek recommended, where to paste it, that the key stays
    on this machine and is never logged;
  - "Sign-in problems" — Google refuses in the built-in window: use your own Chrome/Edge
    button; CAPTCHA or 2FA: finish it yourself in the window, we wait;
  - "Why does it ask me questions?" — answers are stored once and reused;
  - "What does 'unknown' mean?" — the form was filled but no confirmation was seen, so it is
    not counted as applied;
  - "How fast, how many?" — a few applications a minute; 25/day cap by default.
- Per-screen inline hints: one line at the top of each screen saying what this step does and
  what to do next. Empty states should explain, not just say "no data".
- Keep all copy plain: short sentences, no jargon, no emoji icons.

## Also

- Bump version to 0.3.0 (pyproject, spec, installer.iss, about box, landing page copy).
- Keep every existing test green; add tests for: system-browser detection returning a path or
  None (monkeypatched), the Google-rejection detector (feed it a fake URL/text and assert it
  fires), the help panel existing with the seven steps, and that a system-browser session
  failure falls back to bundled Chromium with the warning flag set.
- Run `pytest` in `.venv` and paste real output. You may not run shell commands; say so if
  that is the case and list what you wrote.
