"""All explanatory text in the app, without Qt, so that it can be read and tested in one place.

Plain words, short sentences. The order of STEPS and HINTS is the order of the screens.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    title: str
    text: str


# Step n is screen n.
STEPS = (
    Step("Resume", "Import your resume, check every field and save."),
    Step("AI provider", "Paste one API key, test it and save."),
    Step("Connect platform", "Sign in to one job portal yourself, in a browser window."),
    Step("Learn platform", "Open three pages of the portal so the app can learn its form."),
    Step("Your answers", "Answer what the form asks and your resume does not say."),
    Step("Dry run and review", "Let the app fill three forms without sending, check every answer, "
                               "then approve."),
    Step("Live", "Start sending applications, up to your daily cap."),
)

HOW_IT_WORKS = (
    "1. Resume: import your resume file and check each field.",
    "2. AI provider: paste one API key. DeepSeek is recommended.",
    "3. Connect and learn: sign in to one job portal, then open three of its pages.",
    "4. Your answers: fill in what your resume does not say.",
    "5. Dry run: the app fills real forms and sends nothing. You check the answers.",
    "6. Approve, then start the live run.",
)

HINTS = (
    "This step reads your resume. Import it, check each field, click Save profile, then go to "
    "AI provider.",
    "This step sets up the AI that learns a portal. Paste a key, test it, save, then go to "
    "Connect platform.",
    "This step signs you in to a job portal. Choose it above, open the login window, then go to "
    "Learn platform.",
    "This step learns the portal's form, once. Enter a job title above, click Learn, then go to "
    "Your answers.",
    "This step collects what the forms ask and your resume does not say. Answer each one, then go "
    "to Dry run.",
    "This step fills forms without sending them. Check the answers, approve them, then go to Live.",
    "This step sends real applications. Start the run, then check the results in the Activity log.",
    "This screen lists what happened to every job. Check the ones marked 'unknown' on the portal.",
    "This screen sets how many applications are sent and how fast. The defaults are fine to start.",
)

GOOGLE_REFUSED_AGAIN = ("Google refuses sign-in in this window too. Close it and use another way "
                        "to sign in on the portal's page.")
EMAIL_INSTEAD = "Or sign in with email instead, that always works here."
OWN_BROWSER = "Use my own Chrome or Edge"

SIGN_IN_PROBLEMS = "Sign-in problems"
SECTIONS = (
    ("Which key should I use?",
     "We recommend DeepSeek. Paste the key on the AI provider screen. It stays on this machine, "
     "is sent only to the provider you choose, and is never logged."),
    (SIGN_IN_PROBLEMS,
     "Google refuses sign-in in the built-in window. Use your own Chrome or Edge with the button "
     "below. It opens with a separate profile, so your personal one is not touched.\n"
     "If a CAPTCHA or a one-time code appears, finish it yourself in the window. We wait."),
    ("Why does it ask me questions?",
     "Forms ask things a resume does not say. Your answers are stored once and reused."),
    ("What does 'unknown' mean?",
     "The form was filled and sent, but no confirmation was seen. So it is not counted as "
     "applied. Check it on the portal. The app never sends it again."),
    ("How fast, how many?",
     "A few applications a minute. At most 25 a day for each portal, unless you change it in "
     "Settings."),
)

EMPTY_SUMMARY = ("Nothing learned for this platform yet. Connect it first, enter a job title "
                 "above, then click Learn this platform. What the app learned appears here.")
EMPTY_QUESTIONS = ("No open questions. They appear here after you learn a platform or do a dry "
                   "run, when a form asks something your profile does not answer.")
EMPTY_PREVIEW = ("No dry run to review yet. Enter a job title above and start a dry run. Every "
                 "answer the app would send appears here.")
EMPTY_QUEUE = "No jobs yet. A dry run or a live run searches the platform and lists its jobs here."
EMPTY_LOG = "Nothing has happened yet. After your first dry run, every job gets a row here."
