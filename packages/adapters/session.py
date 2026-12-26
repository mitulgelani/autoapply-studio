"""One persistent browser profile per user and portal, shared by login and automated runs."""
from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any


class BrowserUnavailable(RuntimeError):
    pass


def profile_dir(data_dir: Path, user_id: str, portal: str) -> Path:
    for part in (user_id, portal):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", part):
            raise ValueError(f"unsafe folder name: {part!r}")
    return data_dir / "browser" / user_id / portal


@contextmanager
def open_page(data_dir: Path, user_id: str, portal: str, *, headless: bool = False,
              channel: str | None = None) -> Iterator[Any]:
    """Yield a page in the portal's persistent profile.

    Windows uses the installed Edge, or Playwright's Chromium when Edge is missing. The
    browser locks the profile folder, so login and a run cannot overlap. No user-agent or
    fingerprint is altered: a portal that refuses automation is allowed to refuse it.
    """
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise BrowserUnavailable("Playwright is not installed (pip install playwright)") from exc

    channels = [channel] if channel else ["msedge", None] if sys.platform == "win32" else [None]
    folder = profile_dir(data_dir, user_id, portal)
    folder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        for number, name in enumerate(channels, 1):
            try:
                context = playwright.chromium.launch_persistent_context(
                    str(folder), headless=headless, channel=name,
                    service_workers="block",  # their requests would bypass the dry-run guard
                )
                break
            except Error as exc:
                # Only a missing Edge moves on. A locked profile must not be opened by another.
                if number < len(channels) and "is not found" in str(exc):
                    continue
                raise BrowserUnavailable(
                    f"could not start the browser: {str(exc).splitlines()[0]} "
                    "(is another run or login window using this profile?)") from exc
        try:
            yield context.pages[0] if context.pages else context.new_page()
        finally:
            with suppress(Error):  # the user may have closed the window already
                context.close()
