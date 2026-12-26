AutoApply Studio 0.3.0
======================

Please read this before you install.

WHAT IT DOES
The app learns a job portal's application form once, using an AI provider you choose, and then
fills in applications with ordinary code. The first run is always a dry run that sends nothing.
Live applications start only after you approve the answers.

YOUR RESPONSIBILITY
Many job portals restrict automated use and may suspend accounts, even at low volume. Read the
terms of each portal first. You are responsible for what is sent in your name. Check the first
results on the portal itself.

YOUR DATA
Your profile, answers and portal logins stay on this computer, in
%LOCALAPPDATA%\AutoApplyStudio. The "browser" folder in it holds your login sessions: treat it
like a password. When the app learns or repairs a platform, it sends the structure and visible
text of the pages to your AI provider. It sends your resume text only if you ask for suggestions.

INSTALLATION
The app is installed for your user account only and needs no administrator rights. It brings its
own runtime, so you do not need Python. On first start it downloads the Chromium browser, a few
hundred MB. You can skip that if you have Microsoft Edge.

This installer is not code-signed, so Windows SmartScreen may show a warning.

FIRST STEPS
1. Open the app and import your resume.
2. On the "AI provider" screen, paste your API key (DeepSeek is recommended).
3. Follow the screens from top to bottom. The Help button explains each step.

You sign in to a portal in your own Chrome or Edge, with a separate profile. If you used version
0.2, sign in to each portal once more.

UNINSTALLING
Use Settings > Apps in Windows. Your data is kept. To remove it as well, delete the folder
%LOCALAPPDATA%\AutoApplyStudio.

The software comes without any warranty. It contains third-party components, among them Python,
Qt for Python (PySide6, LGPL) and Playwright, which remain under their own licences.
