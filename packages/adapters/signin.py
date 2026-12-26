"""Guess, from the page alone, whether the user has finished signing in.

This only drives a label and a button. It is a guess, so the user can always override it, and
an adapter's own `logged_in` element is what a run relies on. Challenges are reported, never
acted on: the person finishes them in the window.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from .interpreter import PlaywrightError, challenge_on

SIGNED_IN, SIGNED_OUT, CHALLENGE, UNSURE = "signed_in", "signed_out", "challenge", "unsure"
GOOGLE_REJECTED = "google_rejected"

MESSAGES = {
    GOOGLE_REJECTED: "Google refuses sign-in in this window. Use your own Chrome or Edge instead.",
    SIGNED_IN: "Signed in. The session is saved on this computer; you can continue.",
    SIGNED_OUT: "Log in in the browser window. This app never sees your password.",
    CHALLENGE: "The site is asking for a CAPTCHA or a one-time code. Finish this yourself in "
               "the window; the app is waiting and will not touch it.",
    UNSURE: "Log in in the browser window. If you already are, click Continue.",
}

_WORDS = ("logout", "log-out", "log_out", "signout", "sign-out", "sign_out")
# A logout control usually sits in a closed menu, so it counts even while hidden.
_LOGOUT = ", ".join(
    [f"{tag}[{attr}*='{word}' i]" for word in _WORDS
     for tag, attr in (("a", "href"), ("form", "action"), ("button", "data-testid"))])
_LOGOUT_TEXT = re.compile(r"^\s*(log|sign)\s?out\s*$", re.I)
_ACCOUNT = ", ".join(f"[{attr}*='{word}' i]" for attr, word in (
    ("aria-label", "account menu"), ("aria-label", "profile menu"), ("aria-label", "user menu"),
    ("data-testid", "user-menu"), ("data-testid", "account-menu"), ("data-testid", "avatar"),
    ("id", "account-menu"), ("id", "user-menu"), ("id", "profile-menu")))
_LOGIN_TEXT = re.compile(r"^\s*(log|sign)\s?in\s*$", re.I)


_GOOGLE = "accounts.google.com"
_GOOGLE_REFUSAL = ("may not be secure", "couldn't sign you in", "browser or app")


def google_rejected(url: str, text: str) -> bool:
    """Google's "This browser or app may not be secure" page."""
    parsed = urlparse(url)
    if parsed.hostname != _GOOGLE:
        return False
    if "/signin/rejected" in parsed.path:  # also recognises the page in other languages
        return True
    text = " ".join(text.replace("\u2019", "'").split()).lower()
    return any(phrase in text for phrase in _GOOGLE_REFUSAL)


def signin_state(page: Any) -> str:
    try:
        # Visible text only: what is typed into a field is not part of it.
        if urlparse(page.url).hostname == _GOOGLE \
                and google_rejected(page.url, page.locator("body").inner_text(timeout=2000)):
            return GOOGLE_REJECTED
        if challenge_on(page):
            return CHALLENGE
        if _visible(page.locator("input[type='password']")):
            return SIGNED_OUT
        if page.locator(_LOGOUT).count() or page.get_by_text(_LOGOUT_TEXT).count():
            return SIGNED_IN
        if any(_visible(page.get_by_role(role, name=_LOGIN_TEXT)) for role in ("link", "button")):
            return SIGNED_OUT
        return SIGNED_IN if _visible(page.locator(_ACCOUNT)) else UNSURE
    except PlaywrightError:  # navigating, or the window was closed
        return UNSURE


def _visible(locator: Any) -> bool:
    return any(locator.nth(i).is_visible() for i in range(min(locator.count(), 10)))
