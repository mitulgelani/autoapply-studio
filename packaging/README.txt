AutoApply Studio 0.2.0, source download
=======================================

Most people should use the installer, AutoApplyStudio-Setup.exe, which needs no Python. This
zip is the source code, for running or building the app yourself.

Needs Windows 10 or 11 and Python 3.11 or newer (https://www.python.org/downloads/).
Tick "Add python.exe to PATH" when you install Python. No administrator rights needed.

1. Unzip this folder somewhere you can write to, for example Documents.
2. Double-click packaging\install_windows.bat (once).
3. Double-click packaging\run_windows.bat (every time).

What to do in the app: import your resume, connect a platform, let the app learn it, answer
its questions, do a dry run, check every answer, approve, then go live.

An API key (DeepSeek recommended) is needed only to learn a platform and to repair an adapter.
Without one, import a hand-written adapter. samples\sample_adapter.json shows the format; it
describes the project's test portal, not a real site.

Your data stays in %LOCALAPPDATA%\AutoApplyStudio. Delete that folder to remove everything.
The "browser" folder in it holds your login sessions: treat it like a password.

Many job portals restrict automated use and may suspend accounts. Read their terms first.

packaging\build_exe.bat builds the app folder on your own computer. README.md explains how to
turn it into an installer. Neither is code-signed.
