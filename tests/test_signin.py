"""The user's own browser, the fallback, Google's refusal page and the help texts."""
from __future__ import annotations

import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from packages.adapters import session, system_browser
from packages.adapters.session import BUNDLED, Session, open_session, profile_dir
from packages.adapters.signin import GOOGLE_REJECTED, google_rejected, signin_state
from packages.adapters.system_browser import (BrowserUnavailable, ProfileInUse, SystemBrowser,
                                              find_system_browser)
from packages.ui import help as texts
from packages.ui import service as service_module
from packages.ui.service import StudioService

CHROME = SystemBrowser("chrome", "Google Chrome", Path("/opt/chrome"))
REFUSED = "https://accounts.google.com/v3/signin/rejected?continue=x"


# -- detection ------------------------------------------------------------------------------
@pytest.fixture
def no_browsers(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(system_browser.sys, "platform", "linux")
    monkeypatch.setattr(system_browser, "_registry_paths", lambda exe: [])
    monkeypatch.setattr(system_browser.shutil, "which", lambda command: None)
    return monkeypatch


def program(folder: Path, relative: str) -> Path:
    path = folder / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def test_no_installed_browser_is_none(no_browsers: pytest.MonkeyPatch) -> None:
    assert find_system_browser() is None


def test_browser_is_found_in_each_place(no_browsers: pytest.MonkeyPatch, tmp_path: Path) -> None:
    on_path = program(tmp_path, "bin/msedge")
    no_browsers.setattr(system_browser.shutil, "which",
                        lambda command: str(on_path) if command == "msedge" else None)
    found = find_system_browser()
    assert found is not None and (found.id, found.path) == ("msedge", on_path)
    assert find_system_browser("chrome") is None

    registered = program(tmp_path, "elsewhere/chrome.exe")
    no_browsers.setattr(system_browser, "_registry_paths",
                        lambda exe: [str(registered)] if exe == "chrome.exe" else [])
    found = find_system_browser()
    assert found is not None and (found.id, found.path) == ("chrome", registered)

    standard = program(tmp_path, "pf/Google/Chrome/Application/chrome.exe")
    no_browsers.setenv("ProgramFiles", str(tmp_path / "pf"))
    found = find_system_browser()
    assert found is not None and found.path == standard


def test_stale_registry_entry_and_relative_hit_are_ignored(
        no_browsers: pytest.MonkeyPatch, tmp_path: Path) -> None:
    program(tmp_path, "chrome")
    no_browsers.chdir(tmp_path)
    no_browsers.setattr(system_browser, "_registry_paths", lambda exe: [str(tmp_path / "gone.exe")])
    no_browsers.setattr(system_browser.shutil, "which", lambda command: "chrome")
    assert find_system_browser() is None


# -- starting it ----------------------------------------------------------------------------
class FakeProcess:
    def __init__(self, returncode: int | None) -> None:
        self.returncode = returncode

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float) -> int:
        if self.returncode is None:
            raise subprocess.TimeoutExpired("browser", timeout)
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15

    kill = terminate


def test_start_uses_our_profile_and_a_local_port(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def popen(command: list[str], **kwargs: Any) -> FakeProcess:
        commands.append(command)
        return FakeProcess(None)

    monkeypatch.setattr(system_browser.subprocess, "Popen", popen)
    monkeypatch.setattr(system_browser, "_endpoint", lambda port: f"ws://127.0.0.1:{port}/x")
    _, endpoint = system_browser.start(CHROME, tmp_path / "profile")
    port = endpoint.split(":")[2].split("/")[0]
    assert f"--remote-debugging-port={port}" in commands[0]
    assert f"--user-data-dir={(tmp_path / 'profile').resolve()}" in commands[0]


@pytest.mark.parametrize(("code", "error"), [
    (0, ProfileInUse), (1, BrowserUnavailable), (None, BrowserUnavailable)])
def test_start_reports_why_it_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                     code: int | None, error: type[Exception]) -> None:
    process = FakeProcess(code)
    monkeypatch.setattr(system_browser.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(system_browser, "_endpoint", lambda port: None)
    with pytest.raises(error) as caught:
        system_browser.start(CHROME, tmp_path, timeout_s=0.05)
    assert type(caught.value) is error
    assert process.returncode is not None  # nothing is left running


# -- sessions ---------------------------------------------------------------------------------
class FakeContext:
    pages = ["bundled page"]

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakePlaywright:
    """Stands in for both `playwright` and `playwright.chromium`."""

    def __init__(self) -> None:
        self.chromium = self
        self.context = FakeContext()
        self.folders: list[str] = []

    def launch_persistent_context(self, folder: str, **kwargs: Any) -> FakeContext:
        assert kwargs["service_workers"] == "block"
        self.folders.append(folder)
        return self.context


@pytest.fixture
def fake_playwright(monkeypatch: pytest.MonkeyPatch) -> FakePlaywright:
    api = pytest.importorskip("playwright.sync_api")
    fake = FakePlaywright()

    @contextmanager
    def sync_playwright() -> Iterator[FakePlaywright]:
        yield fake

    monkeypatch.setattr(api, "sync_playwright", sync_playwright)
    return fake


def failing_start(error: Exception) -> Any:
    def start(*args: Any, **kwargs: Any) -> Any:
        raise error
    return start


def test_a_failed_system_browser_falls_back_with_a_warning(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_playwright: FakePlaywright) -> None:
    monkeypatch.setattr(session.system_browser, "start",
                        failing_start(BrowserUnavailable("Google Chrome closed")))
    with open_session(tmp_path, "local", "indeed", system=CHROME) as opened:
        assert opened.page == "bundled page"
        assert opened.browser == BUNDLED
        assert opened.google_may_refuse
        assert "Google Chrome closed" in opened.warning
        assert "Google may refuse sign-in" in opened.warning
    assert fake_playwright.context.closed
    assert fake_playwright.folders == [str(profile_dir(tmp_path, "local", "indeed"))]


@pytest.mark.parametrize(("error", "fallback"), [
    (BrowserUnavailable("no"), False), (ProfileInUse("open elsewhere"), True)])
def test_no_fallback_when_it_would_not_help(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_playwright: FakePlaywright,
        error: Exception, fallback: bool) -> None:
    monkeypatch.setattr(session.system_browser, "start", failing_start(error))
    with pytest.raises(type(error)), \
            open_session(tmp_path, "local", "indeed", system=CHROME, fallback=fallback):
        pass
    assert fake_playwright.folders == []


def test_each_browser_has_its_own_profile(tmp_path: Path) -> None:
    folders = {profile_dir(tmp_path, "local", "indeed", b) for b in (BUNDLED, "chrome", "msedge")}
    assert len(folders) == 3
    with pytest.raises(ValueError):
        profile_dir(tmp_path, "local", "../x", "chrome")


# -- which browser the service asks for -----------------------------------------------------------
@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Records every open_session call and pretends that it worked."""
    calls: list[dict[str, Any]] = []

    @contextmanager
    def fake_open(*args: Any, **kwargs: Any) -> Iterator[Session]:
        calls.append(kwargs)
        used = kwargs["system"]
        yield Session("page", used.id if used else BUNDLED, "x", used is None)

    monkeypatch.delenv("AUTOAPPLY_BROWSER_CHANNEL", raising=False)
    monkeypatch.setattr(service_module, "open_session", fake_open)
    monkeypatch.setattr(service_module, "find_system_browser",
                        lambda only=None: CHROME if only in (None, "chrome") else None)
    return calls


@pytest.fixture
def studio(tmp_path: Path) -> Iterator[StudioService]:
    service = StudioService(tmp_path / "data", keyring=None)
    yield service
    service.close()


def test_runs_use_the_browser_of_the_login(
        studio: StudioService, requests: list[dict[str, Any]]) -> None:
    with studio._page("indeed", headless=False, login=True):
        pass
    assert requests[-1]["system"] == CHROME and requests[-1]["fallback"]
    studio._signed_in("indeed", True)
    assert studio.connected("indeed")
    with studio._page("indeed", headless=False):
        pass
    # Another browser is not signed in, so a run must not quietly change to it.
    assert requests[-1]["system"] == CHROME and not requests[-1]["fallback"]

    studio.store.set_setting("session_browser:local:indeed", "msedge")  # since uninstalled
    with pytest.raises(BrowserUnavailable, match="Open the login window again"), \
            studio._page("indeed", headless=False):
        pass

    studio.store.set_setting("session_browser:local:indeed", BUNDLED)
    with studio._page("indeed", headless=False):
        pass
    assert requests[-1]["system"] is None


def test_the_one_click_switch_never_ends_in_the_built_in_browser(
        studio: StudioService, requests: list[dict[str, Any]],
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOAPPLY_BROWSER_CHANNEL", "msedge")
    with studio._page("indeed", headless=False, login=True, own_browser_only=True):
        pass
    assert requests[-1]["system"] == CHROME and not requests[-1]["fallback"]

    monkeypatch.setattr(service_module, "find_system_browser", lambda only=None: None)
    with pytest.raises(BrowserUnavailable, match="was not found"), \
            studio._page("indeed", headless=False, login=True, own_browser_only=True):
        pass


def test_a_login_from_before_0_3_has_to_be_repeated(studio: StudioService) -> None:
    studio.store.set_setting("connected:local:indeed", True)
    assert not studio.connected("indeed")


# -- Google's refusal --------------------------------------------------------------------------------
@pytest.mark.parametrize(("url", "text", "expected"), [
    ("https://accounts.google.com/x", "This browser or app may not be secure.", True),
    ("https://accounts.google.com/x", "Couldn\u2019t sign you in", True),
    ("https://accounts.google.com/x", "Couldn't\n sign you in", True),
    (REFUSED, "Diese Seite ist auf Deutsch", True),
    ("https://accounts.google.com/x", "Sign in. Use your Google Account", False),
    ("https://jobs.example.com/?next=accounts.google.com", "may not be secure", False),
])
def test_google_refusal_detector(url: str, text: str, expected: bool) -> None:
    assert google_rejected(url, text) is expected


def test_signin_state_reports_the_refusal() -> None:
    class Page:
        url = REFUSED

        def locator(self, selector: str) -> Any:
            assert selector == "body"  # and nothing else, such as a password field
            return self

        def inner_text(self, timeout: int) -> str:
            return "Couldn't sign you in"

    assert signin_state(Page()) == GOOGLE_REJECTED


# -- help ----------------------------------------------------------------------------------------------
def test_help_has_seven_steps_in_screen_order() -> None:
    from packages.ui.app import SCREENS
    assert len(texts.STEPS) == 7
    assert [f"{n}  {step.title}" for n, step in enumerate(texts.STEPS, 1)] == list(SCREENS[:7])
    assert all(step.text.endswith(".") for step in texts.STEPS)
    assert len(texts.HOW_IT_WORKS) <= 6
    assert len(texts.HINTS) == len(SCREENS)
    assert [title for title, _ in texts.SECTIONS] == [
        "Which key should I use?", "Sign-in problems", "Why does it ask me questions?",
        "What does 'unknown' mean?", "How fast, how many?"]


@pytest.fixture
def window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from packages.ui import app as gui
    qt = widgets.QApplication.instance() or widgets.QApplication([])
    built = gui._build_window(tmp_path / "data")
    yield built
    built.close()
    qt.processEvents()


def test_help_panel_and_first_run_panel(window: Any) -> None:
    assert not window.intro.isHidden()
    window._dismiss_intro()
    assert window.intro.isHidden()
    assert window.service.store.setting("seen_how_it_works") is True

    window.help_button.click()
    assert window.help.isVisible()
    assert len(window.help_steps) == 7
    for row, link in enumerate(window.help_steps):
        link.click()
        assert window.stack.currentIndex() == row


def test_refusal_panel_offers_the_switch_and_email(
        window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    window._load_portals("indeed")
    window._on_opened((BUNDLED, "Google may refuse"))
    window._on_signin(GOOGLE_REJECTED)
    assert not window.browser_warning.isHidden()
    assert not window.google_panel.isHidden()
    assert not window.own_browser.isHidden() and not window.email_text.isHidden()

    logins: list[tuple[str, bool]] = []
    monkeypatch.setattr(window.service, "system_browser", lambda: CHROME)
    monkeypatch.setattr(window, "_login", lambda portal, own_browser_only=False:
                        logins.append((portal, own_browser_only)))
    window.own_browser.click()
    assert logins == [("indeed", True)]

    window._on_opened(("chrome", ""))  # refused there too: the same button would not help
    window._on_signin(GOOGLE_REJECTED)
    assert window.own_browser.isHidden() and not window.google_panel.isHidden()


def test_switch_during_a_login_waits_for_the_old_window(
        window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    class Busy:
        def __init__(self) -> None:
            self.stop = self
            self.stopped = False

        def set(self) -> None:
            self.stopped = True

        def wait(self, *args: Any) -> None:
            pass

    logins: list[tuple[str, bool]] = []
    monkeypatch.setattr(window.service, "system_browser", lambda: CHROME)
    monkeypatch.setattr(window, "_login", lambda portal, own_browser_only=False:
                        logins.append((portal, own_browser_only)))
    busy = window.worker = Busy()
    window.login_portal = "naukri"
    window._use_own_browser()
    assert busy.stopped and logins == []
    window._on_finished()
    assert logins == [("naukri", True)]
