# Brief 3: ship a real Windows installer built in CI (no source zip as the primary download)

The current download is a zip of source plus .bat files. The user wants a real installable
Windows app: download an installer, run it, get a GUI with an aesthetic dashboard.

We build on Linux/arm64 with no root, so a Windows binary cannot be produced here. Use
**GitHub Actions on `windows-latest`**, which we can trigger with the authenticated `gh` CLI.
Write the CI and packaging files; the orchestrator will commit, push and trigger.

## Deliverables (files)

1. `.github/workflows/build-windows.yml`
   - Triggers: `on: workflow_dispatch`, `on: push` to `main` (workflow file changes only).
   - Job on `windows-latest`, steps: checkout; setup-python 3.11 x64; `pip install -e .` plus
     `pyinstaller`, `pyside6`, `playwright`, `pypdf`, `python-docx`, `keyring`;
     run PyInstaller with the spec; install Inno Setup (`choco install innosetup -y` or the
     official installer URL); compile the `.iss`; upload artifacts: the installer `.exe`,
     the portable one-folder build zipped, and `SHA256SUMS.txt`.
   - Cache pip. Fail the job if the installer file is missing or under 20 MB.
   - Print the artifact sizes and sha256 in the log.

2. `packaging/AutoApplyStudio.spec` — PyInstaller spec, `console=False`, windowed GUI app,
   name `AutoApplyStudio`, one-folder (`COLLECT`), datas: `packages/` sample adapters,
   `samples/`, and any templates the UI reads at runtime. Add the hidden imports PySide6 and
   playwright need; if a Qt plugin is missing the app will crash on start, so include
   `--collect-all PySide6` behaviour via `collect_all` in the spec.

3. `packaging/launcher.py` — the PyInstaller entry point: sets up data paths, checks whether
   Playwright's Chromium is installed and, if not, runs
   `python -m playwright install chromium` with a visible progress window/message, then opens
   the GUI. Must not crash if the install fails: show a message with the manual command.

4. `packaging/installer.iss` — Inno Setup: app name, version, publisher, `PrivilegesRequired=lowest`
   (per-user install, no admin), Start Menu shortcut, optional desktop icon, uninstaller,
   `OutputBaseFilename=AutoApplyStudio-Setup`, LZMA compression, and a check that installs
   the VC runtime only if needed. Include the license/README text file as the license page.

5. `packaging/make_dist.py` — keep it, but change the primary artefact wording: build the
   source zip as `AutoApplyStudio-Source.zip` (secondary), and have it write
   `landing/downloads/` entries for whichever artefacts exist.

6. `landing/index.html` — the primary download button must point at
   `downloads/AutoApplyStudio-Setup.exe`, labelled "Download for Windows (.exe installer)",
   with the size filled in when known; keep a secondary smaller link "or get the source zip".
   Update the install steps to: run the installer, open the app, paste your DeepSeek key.
   Keep the honest badge but change "Python 3.11+ needed" to "bundles its own runtime".

7. `README.md` — a "Build a Windows installer" section with the exact commands the CI runs,
   so a user on Windows can reproduce it locally.

## Notes and constraints

- Do not remove the existing tests or break them. Run `pytest` (venv at `.venv`) and paste
  real output at the end. If you cannot run commands, say so and list exactly what you wrote.
- Keep `pyproject.toml` dependency list accurate for a Windows install (pyside6, playwright,
  pypdf, python-docx, keyring) under a `[project.optional-dependencies] gui/windows` group if
  that is cleaner; CI installs them explicitly too.
- The workflow must not need secrets: everything installed is public. Do not put any API key
  or personal data in the repo.
- Version string: 0.2.0 everywhere (pyproject, spec, iss, about box).
