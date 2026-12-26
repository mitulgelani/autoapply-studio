"""One persistent browser profile per user, portal and browser, shared by login and runs.

Two ways to open it. The user's own Chrome or Edge, which Playwright attaches to, is preferred:
Google refuses sign-in in a browser that automation started. Playwright's own Chromium is the
fallback. No user-agent or fingerprint is altered in either: a portal that refuses automation is
allowed to refuse it.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import system_browser
from .interpreter import PlaywrightError
from .system_browser import BrowserUnavailable, ProfileInUse, SystemBrowser

__all__ = ["BUNDLED", "BrowserUnavailable", "ProfileInUse", "Session", "open_session",
           "profile_dir"]

BUNDLED = "bundled"
BUNDLED_WARNING = ("This is the built-in browser. Google may refuse sign-in here. If it does, use "
                   "your own Chrome or Edge, or sign in with email.")


@dataclass(frozen=True)
class Session:
    page: Any
    browser: str  # "chrome", "msedge" or "bundled"
    name: str
    google_may_refuse: bool = False
    problem: str = ""  # why the user's own browser could not be used, when it was tried

    @property
    def warning(self) -> str:
        if not self.google_may_refuse:
            return ""
        return f"{self.problem}. {BUNDLED_WARNING}" if self.problem else BUNDLED_WARNING


Opened = tuple[Any, Callable[[], None]]  # the page, and how to close its browser


def profile_dir(data_dir: Path, user_id: str, portal: str, browser: str = BUNDLED) -> Path:
    """Browsers do not share a folder: each could damage or fail to read the other's."""
    for part in (user_id, portal):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", part):
            raise ValueError(f"unsafe folder name: {part!r}")
    folder = data_dir / "browser" / user_id / portal
    return folder if browser == BUNDLED else folder.with_name(f"{portal}.{browser}")


def _open_system(playwright: Any, system: SystemBrowser, folder: Path, headless: bool) -> Opened:
    process, endpoint = system_browser.start(system, folder, headless=headless)
    browser: Any = None

    def close() -> None:
        # Closing the connection would leave the window open and the profile locked.
        if browser is not None:
            with suppress(PlaywrightError):  # the user may have closed the window already
                browser.new_browser_cdp_session().send("Browser.close")
            with suppress(PlaywrightError):
                browser.close()
        system_browser.stop(process, wait_s=0 if browser is None else 10)

    try:
        browser = playwright.chromium.connect_over_cdp(endpoint)
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else context.new_page()
        # The dry-run guard cannot see requests that a service worker makes for this page.
        cdp = context.new_cdp_session(page)
        cdp.send("Network.enable")
        cdp.send("Network.setBypassServiceWorker", {"bypass": True})
    except (PlaywrightError, IndexError) as exc:
        close()
        raise BrowserUnavailable(f"could not connect to {system.name}: "
                                 f"{str(exc).splitlines()[0]}") from exc
    except BaseException:
        close()
        raise
    return page, close


def _open_bundled(playwright: Any, folder: Path, headless: bool, channel: str | None) -> Opened:
    folder.mkdir(parents=True, exist_ok=True)
    try:
        context = playwright.chromium.launch_persistent_context(
            str(folder), headless=headless, channel=channel,
            service_workers="block",  # their requests would bypass the dry-run guard
        )
    except PlaywrightError as exc:
        raise BrowserUnavailable(
            f"could not start the built-in browser: {str(exc).splitlines()[0]} "
            "(is another run or login window using this profile?)") from exc

    def close() -> None:
        with suppress(PlaywrightError):  # the user may have closed the window already
            context.close()

    return (context.pages[0] if context.pages else context.new_page()), close


@contextmanager
def open_session(data_dir: Path, user_id: str, portal: str, *, headless: bool = False,
                 system: SystemBrowser | None = None, fallback: bool = True,
                 channel: str | None = None) -> Iterator[Session]:
    """Open the portal's profile in `system`, or in Playwright's browser when it is None.

    With `fallback`, a system browser that cannot be started or attached to is replaced by the
    built-in one, and the session says so. A profile that is open elsewhere is an error either
    way. `channel` only applies to the built-in route.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserUnavailable("Playwright is not installed (pip install playwright)") from exc

    folder = profile_dir(data_dir, user_id, portal)
    with sync_playwright() as playwright:
        problem = ""
        opened: Opened | None = None
        if system is not None:
            try:
                opened = _open_system(playwright, system,
                                      profile_dir(data_dir, user_id, portal, system.id), headless)
            except BrowserUnavailable as exc:
                if not fallback or isinstance(exc, ProfileInUse):
                    raise
                problem = str(exc)
        if opened is not None and system is not None:
            page, close = opened
            session = Session(page, system.id, system.name)
        else:
            try:
                page, close = _open_bundled(playwright, folder, headless, channel)
            except BrowserUnavailable as exc:
                raise BrowserUnavailable(f"{problem}; {exc}" if problem else str(exc)) from exc
            session = Session(page, BUNDLED, "the built-in browser", True, problem)
        try:
            yield session
        finally:
            close()
