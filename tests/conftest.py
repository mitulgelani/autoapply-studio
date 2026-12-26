from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from packages.core.store import Store
from tests.portal_server import FixturePortal


class Clock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> Iterator[Store]:
    s = Store(tmp_path / "studio.db", clock=clock)
    for key, value in {
        "full_name": "Asha Example", "email": "asha@example.com", "notice_period_days": 30,
        "years_experience": 5, "target_titles": ["Python Developer"],
        "target_locations": ["Pune"], "skills": ["Python", "Django"],
        "exclude_keywords": ["unpaid"],
    }.items():
        s.set_profile(key, value)
    s.set_answer("Do you have experience with Django?", "Yes", ["Yes", "No"])
    yield s
    s.close()


@pytest.fixture
def portal() -> Iterator[FixturePortal]:
    fixture = FixturePortal()
    server = fixture.start()
    yield fixture
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def browser() -> Iterator[Any]:
    """Chromium. Skips with the reason when absent; AUTOAPPLY_REQUIRE_BROWSER=1 fails instead."""
    def unavailable(reason: str) -> None:
        if os.environ.get("AUTOAPPLY_REQUIRE_BROWSER") == "1":
            pytest.fail(reason)
        pytest.skip(reason)

    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        unavailable(f"Playwright is not installed: {exc}")
    with sync_playwright() as playwright:
        try:
            chromium = playwright.chromium.launch()
        except Error as exc:
            unavailable(f"Chromium did not start: {str(exc).splitlines()[0]}")
        yield chromium
        chromium.close()


@pytest.fixture
def page(browser: Any) -> Iterator[Any]:
    context = browser.new_context(service_workers="block")
    yield context.new_page()
    context.close()
