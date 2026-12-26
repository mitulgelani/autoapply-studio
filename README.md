# AutoApply Studio

A Windows desktop app that learns a job portal's application form once with an AI model, saves it as a JSON adapter, and then applies with ordinary code. Every new or changed adapter needs a dry run and your approval before it can send anything.

> **Verification status of 0.3:** the code and tests for this version were written in a session that was not allowed to run Python, so **they have not been executed yet**. Run `pytest` before relying on it. Signing in with Google through your own Chrome or Edge has not been tried on a real account, and no real portal has been tried.

[ARCHITECTURE.md](ARCHITECTURE.md) explains the design, [DECISIONS.md](DECISIONS.md) the reasons, [ROADMAP.md](ROADMAP.md) the scope.

## Run on Windows

Needs 64-bit Windows 10 (1809 or newer) or 11. No Python and no administrator rights.

1. Run `AutoApplyStudio-Setup.exe`. It is not code-signed, so SmartScreen may warn: "More info", then "Run anyway".
2. Open AutoApply Studio from the Start menu. The first start downloads Chromium, which you can skip if you have Microsoft Edge.
3. Paste your DeepSeek key on the AI provider screen.

Uninstalling keeps your data; see [What leaves your computer](#what-leaves-your-computer) for its folder.

### From the source zip

This way needs Python 3.11 or newer, with "Add python.exe to PATH" ticked.

1. Unzip `AutoApplyStudio-Source.zip`.
2. Double-click `packaging\install_windows.bat`, once.
3. Double-click `packaging\run_windows.bat`.

## Run from source on Linux or a Mac

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[gui,keyring,dev]'
playwright install chromium        # Linux may also need: playwright install-deps
python -m packages.ui              # opens the window
```

## Use it

The screens run from top to bottom: resume, AI provider, connect, learn, your answers, dry run and review, live. The same steps work as commands:

```bash
python -m packages.ui import-resume cv.pdf        # add --ai to look for missing fields
python -m packages.ui set target_titles "Python Developer, Backend Developer"
python -m packages.ui provider deepseek --key     # asks for the key without showing it
python -m packages.ui test-connection
python -m packages.ui login wellfound
python -m packages.ui generate wellfound --query "python developer"
python -m packages.ui questions --portal wellfound   # then: answer 1 "..." --portal wellfound
python -m packages.ui run wellfound --query "python developer"          # dry run
python -m packages.ui review wellfound            # exactly what would be sent
python -m packages.ui approve wellfound
python -m packages.ui run wellfound --query "python developer" --live --limit 1
```

Read the portal's terms first: many restrict automation, and your account is at risk. Check the first live application on the portal itself. `unknown` means no confirmation was recognised, so fix the adapter's `verify` section before you continue.

## Signing in

The app opens your installed Chrome, or Edge if there is no Chrome, with a separate profile for each portal. Your personal profile is not touched. You type your password in that window, and the app keeps only the profile folder. If you used 0.2, sign in to each portal once more.

If neither browser can be started, the app uses its built-in Chromium and says so. Google often refuses sign-in there ("This browser or app may not be secure"). The app recognises that page and offers a button that reopens the login in your own browser. Signing in with email on the portal is the other way.

## Where the key goes

| Situation | Storage |
|---|---|
| A system keyring works (Windows Credential Manager, macOS Keychain, Secret Service) | The keyring |
| No keyring | `keys.json` in the data folder, mode 0600, and the app shows a warning. On Windows it relies on your account's folder permissions |
| `DEEPSEEK_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY` or `AUTOAPPLY_LLM_KEY` is set | Read from the environment, not stored |

The key is never written to the repository, the database or the log, and is shown as `••••` plus its last four characters. It is saved for one provider and host, so a changed base URL needs the key again.

Without a key, everything except learning and repair works: write an adapter by hand and import it. `samples/sample_adapter.json` shows the format.

The default models are `deepseek-chat`, `gemini-flash-latest` and `llama-3.3-70b-versatile`. They could not be checked against the providers' current lists. If "Test connection" says the model does not exist, type the current name.

## What leaves your computer

- **Learning and repair:** page structure and visible text, without form values. Your name, email, phone and profile links are removed.
- **"Suggest missing fields":** the text of your resume, only after you confirm.
- **Applications:** what you approved, to the portal.

Data is stored in `%LOCALAPPDATA%\AutoApplyStudio`, or `~/.local/share/autoapply-studio`. Change it with `--data` or `AUTOAPPLY_DATA`. The `browser` folder there holds your login sessions: treat it like a password. `AUTOAPPLY_BROWSER_CHANNEL`, for example `msedge`, makes Playwright start that browser instead of attaching to yours; Google may refuse sign-in there.

## Tests

```bash
AUTOAPPLY_REQUIRE_BROWSER=1 pytest   # fails, rather than skips, when Chromium is missing
```

No test needs a key or internet access. Without PySide6, pypdf or python-docx, the window, PDF and DOCX tests are skipped.

## Build a Windows installer

GitHub Actions does this on `windows-latest` with [build-windows.yml](.github/workflows/build-windows.yml). It needs no secrets. Start it and fetch the result with:

```bash
gh workflow run build-windows.yml
gh run watch                                          # pick the run
gh run download --name AutoApplyStudio-Setup --dir dist
```

To build it on your own Windows PC, run the same commands in PowerShell from the project folder, with 64-bit Python 3.11. The `choco` line needs [Chocolatey](https://chocolatey.org/install) and an administrator window; you can install [Inno Setup](https://jrsoftware.org/isdl.php) 6.3 or newer by hand instead.

```powershell
python -m pip install -e .
python -m pip install pyinstaller pyside6 playwright pypdf python-docx keyring
python -m PyInstaller --noconfirm --clean packaging/AutoApplyStudio.spec
choco install innosetup -y --no-progress
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" packaging\installer.iss
Compress-Archive -Path dist\AutoApplyStudio -DestinationPath dist\AutoApplyStudio-Portable.zip -Force
Get-FileHash dist\AutoApplyStudio-Setup.exe, dist\AutoApplyStudio-Portable.zip -Algorithm SHA256
```

| Result in `dist\` | What it is |
|---|---|
| `AutoApplyStudio-Setup.exe` | The installer |
| `AutoApplyStudio\` | The app folder; `AutoApplyStudio.exe` in it runs without installing |
| `AutoApplyStudio-Portable.zip` | The same folder, zipped |

CI also starts the built app once with `AutoApplyStudio.exe --self-test report.txt`, which opens the window and checks the keyring and Playwright. It fails if the installer is missing or under 20 MB.

## Fill the landing page

```bash
python packaging/make_dist.py
```

This builds `dist/AutoApplyStudio-Source.zip`, copies it and any installer or portable zip in `dist/` to `landing/downloads/`, writes `SHA256SUMS.txt` there and puts the file sizes in the page. Get the installer into `dist/` first, or the main download button is dead. Then upload the `landing/` folder to a static host that accepts files of that size. One test fails until this has been run.

## Not done

- **Real portals:** none tested, and no adapter for one is included.
- **Windows:** the installer, the batch files and the window have not been tried on a real PC. Nothing is code-signed.
- **Resume parsing:** made for English headings and one-column layouts. Scanned PDFs cannot be read.
- **Sign-in detection:** a guess. "Continue" overrides it.
- **Forms:** no iframes, custom dropdowns or external application sites.
- **Schedules** and a rollback button.
