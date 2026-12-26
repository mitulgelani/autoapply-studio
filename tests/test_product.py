"""The upgraded flow through StudioService, plus packaging and the landing page."""
from __future__ import annotations

import copy
import importlib.util
import json
import re
import sqlite3
import tomllib
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from packages import __version__
from packages.adapters.runner import Runner, RunReport
from packages.adapters.schema import approval_hash, validate
from packages.adapters.signin import SIGNED_IN, SIGNED_OUT, CHALLENGE, signin_state
from packages.core.limits import CapPolicy, RateLimiter
from packages.core.matching import Listing, build_criteria
from packages.core.portals import custom_portal
from packages.core.store import QueueItem, Store
from packages.synth.llm import LLMError
from packages.synth.providers import PROVIDERS
from packages.ui.service import StudioService
from tests.fakes import css, make_adapter

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StudioService]:
    """No API key anywhere, and a network that must not be touched."""
    for provider in PROVIDERS.values():
        monkeypatch.delenv(provider.env_key, raising=False)

    def no_network(*args: Any) -> Any:
        raise AssertionError("no network call is allowed here")

    s = StudioService(tmp_path / "data", transport=no_network, keyring=None)
    for key, value in {"full_name": "Asha Example", "notice_period_days": 30,
                       "target_titles": "Python Developer", "skills": "Python, Django",
                       "target_locations": "Pune", "years_experience": 5}.items():
        s.store.set_profile(key, value)
    yield s
    s.close()


def fake_dry_run(service: StudioService) -> None:
    adapter = service.adapters.load("fixture")
    row = service.store.log_application(
        portal="fixture", job_key="1", title="t", url="u", mode="dry",
        status="skipped_dry_run", adapter_version=adapter["version"])
    service.store.save_preview(row, "fixture", approval_hash(adapter),
                               [{"question": "q", "value": "v", "source": "question"}])


# -- without a key ------------------------------------------------------------------------
def test_app_is_usable_without_a_key(service: StudioService, portal: Any, page: Any) -> None:
    """Hand-written adapter: import, summary, dry run, review, approval and live."""
    @contextmanager
    def same_page(*args: Any, **kwargs: Any) -> Iterator[Any]:
        yield page

    service._page = same_page  # type: ignore[method-assign]
    service.store.set_setting("min_interval_s", 0)
    service.store.set_setting("action_delay_s", 0)
    service.store.set_answer("Do you have experience with Django?", "Yes", ["Yes", "No"])
    assert service.llm() is None
    service.import_adapter(make_adapter(portal.base_url))
    assert service.portal("fixture").hosts == ("127.0.0.1",)

    assert service.run("fixture", "python", live=True).stop_reason == "needs_dry_run_review"
    assert service.run("fixture", "python", limit=1).counts["skipped_dry_run"] == 1
    assert portal.submissions == []
    preview = service.previews("fixture")[0]
    assert preview["company"] in ("Acme", "Globex")
    assert "title 1.00" in preview["reason"]
    service.approve("fixture")
    assert service.run("fixture", "python", live=True, limit=1).counts["applied"] == 1
    assert len(portal.submissions) == 1


def test_only_learning_asks_for_a_key(service: StudioService) -> None:
    with pytest.raises(LLMError, match="hand-written adapter"):
        service.generate("indeed", "python", "", lambda stage, page: None)


# -- approval ---------------------------------------------------------------------------------
def test_any_change_revokes_approval_until_a_new_dry_run(service: StudioService) -> None:
    saved = service.import_adapter(make_adapter())
    with pytest.raises(ValueError, match="no completed dry run"):
        service.approve("fixture")
    fake_dry_run(service)
    service.approve("fixture")
    assert service.approved("fixture")

    # A hand edit of the current file, in a part that is not even about the form.
    path = service.adapters.path("fixture", saved["version"])
    edited = copy.deepcopy(saved)
    edited["listing"]["card"] = css("li.other")
    path.write_text(json.dumps(edited), encoding="utf-8")
    assert not service.approved("fixture")
    with pytest.raises(ValueError, match="no completed dry run"):
        service.approve("fixture")

    # A new version, as a repair would save it.
    service.adapters.save(saved, note="repaired form.submit")
    assert not service.approved("fixture")
    fake_dry_run(service)
    service.approve("fixture")
    assert service.approved("fixture")


# -- caps and stop --------------------------------------------------------------------------------
class NoBrowserRunner(Runner):
    """Real run loop, queue, caps and log; only the page work is replaced."""

    def _with_repair(self, action: Any) -> Any:
        return [Listing(str(n), "Python Developer", f"http://x/{n}", summary="Python Django")
                for n in range(6)]

    def _process(self, item: QueueItem, live: bool) -> tuple[str, bool]:
        row = self.store.begin_live(portal=item.portal, job_key=item.job_key, title=item.title,
                                    url=item.url, adapter_version=1, answers={"a": 1})
        self.store.resolve_live(row, "applied", confirmation="text: sent")
        return "applied", False


def live_run(store: Store, clock: Any, cap: int, **kwargs: Any) -> RunReport:
    adapter = make_adapter()
    row = store.log_application(portal="fixture", job_key="dry", title="t", url="u", mode="dry",
                                status="skipped_dry_run", adapter_version=1)
    store.save_preview(row, "fixture", approval_hash(adapter), [])
    store.approve_live("fixture", approval_hash(adapter))
    return NoBrowserRunner(store, adapter, None, build_criteria(store.profile()),
                           RateLimiter(store, CapPolicy(cap)), sleep=clock.sleep,
                           **kwargs).run("python", live=True, limit=10)


def test_daily_cap_holds_within_and_across_runs(store: Store, clock: Any) -> None:
    first = live_run(store, clock, cap=2)
    assert (first.counts, first.stop_reason) == ({"applied": 2}, "daily_cap")
    again = live_run(store, clock, cap=2)  # a restart must not reset the count
    assert (again.counts, again.stop_reason) == ({}, "daily_cap")
    clock.now += 86_401
    assert live_run(store, clock, cap=2).counts == {"applied": 2}


def test_default_cap_is_25() -> None:
    assert CapPolicy().daily_cap == 25


def test_stop_during_the_pause_leaves_the_next_job_queued(store: Store, clock: Any) -> None:
    presses = iter([False, False, False, True])  # pressed while waiting before job 2
    report = live_run(store, clock, cap=25, should_stop=lambda: next(presses))
    assert (report.counts, report.stop_reason) == ({"applied": 1}, "stopped_by_user")
    states = [row["state"] for row in store.queue_rows("fixture")]
    assert states.count("done") == 1 and states.count("queued") == 5


# -- summary and interview ---------------------------------------------------------------------------
def test_summary_and_questions(service: StudioService) -> None:
    adapter = make_adapter()
    fields = adapter["form"]["pages"][0]["fields"]
    fields.append({"question": "Favourite testing tool?", "kind": "text", "required": True,
                   "canonical": None, "target": css("#tool")})
    service.import_adapter(adapter)
    text = service.summary("fixture").text()
    for expected in ("/search?q={query}", "the title matches: Python Developer",
                     "Full name: Asha Example   (from profile: Full name)",
                     "Portfolio   (optional, will be left blank)",
                     'the button "Submit application"', "application was sent"):
        assert expected in text

    waiting = service.pending_questions("fixture")
    assert [(q.prompt, q.canonical) for q in waiting] == [
        ("Favourite testing tool?", None), ("Portfolio or website URL", "portfolio_url")]
    service.answer(waiting[0], "pytest")
    service.answer(waiting[1], "https://asha.example")
    assert service.pending_questions("fixture") == []
    assert service.store.profile()["portfolio_url"] == "https://asha.example"
    assert "Favourite testing tool?: pytest   (from your answer)" \
        in service.summary("fixture").text()


# -- platforms and sign-in ------------------------------------------------------------------------------
def test_platforms(service: StudioService) -> None:
    assert {"wellfound", "indeed", "linkedin", "uplers", "bayt", "naukri"} \
        <= service.portals().keys()
    added = service.add_portal("www.jobs.example.com/careers", "Example Jobs")
    assert (added.hosts, added.home_url) == (
        ("jobs.example.com",), "https://www.jobs.example.com/careers")
    assert service.portal(added.id) == added
    assert not service.connected(added.id)
    for bad in ("http://jobs.example.com", "ftp://x.com", "https://user:pw@x.com", "nonsense"):
        with pytest.raises(ValueError):
            custom_portal(bad)


def test_sign_in_is_detected_and_a_captcha_is_only_reported(portal: Any, page: Any) -> None:
    page.goto(portal.base_url + "/search?q=x")
    assert signin_state(page) == SIGNED_IN
    portal.logged_in = False
    page.reload()
    assert signin_state(page) == SIGNED_OUT
    portal.captcha = True
    page.goto(portal.base_url + "/job?id=101")
    assert signin_state(page) == CHALLENGE


# -- database upgrade ---------------------------------------------------------------------------------
def test_a_version_1_database_is_upgraded(tmp_path: Path) -> None:
    path = tmp_path / "studio.db"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE queue (
          id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, portal TEXT NOT NULL,
          job_key TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL, score REAL NOT NULL,
          state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, last_status TEXT,
          updated_at REAL NOT NULL, UNIQUE (user_id, portal, job_key));
        INSERT INTO queue VALUES (1,'local','p','1','Old job','u',1.0,'queued',0,NULL,0);
        PRAGMA user_version=1;""")
    old.close()
    store = Store(path)
    assert store.enqueue("p", "2", "New job", "u", 1.0, "Acme", "title 1.00")
    assert [(r["title"], r["company"]) for r in store.queue_rows("p")] == [
        ("New job", "Acme"), ("Old job", "")]
    store.close()


# -- packaging ------------------------------------------------------------------------------------------
def load_script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / f"packaging/{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_make_dist() -> Any:
    return load_script("make_dist")


def test_version_is_the_same_everywhere() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    assert version == __version__
    for name, text in {
        "packaging/installer.iss": f'#define AppVersion "{version}"',
        "packaging/AutoApplyStudio.spec": f"AutoApply Studio {version}",
        "packaging/INSTALLER_README.txt": f"AutoApply Studio {version}",
        "packaging/README.txt": f"AutoApply Studio {version}",
        "landing/index.html": f"Version {version}",
    }.items():
        assert text in (ROOT / name).read_text(encoding="utf-8"), name


def test_publish_lists_only_what_exists(tmp_path: Path) -> None:
    make_dist = load_make_dist()
    dist, downloads = tmp_path / "dist", tmp_path / "downloads"
    make_dist.build(dist / make_dist.SOURCE)
    assert [p.name for p in make_dist.publish(dist, downloads)] == [make_dist.SOURCE]

    (dist / make_dist.INSTALLER).write_bytes(b"x" * 3 * 1024**2)
    make_dist.publish(dist, downloads)
    sums = (downloads / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines()
    assert [line.split("  ")[1] for line in sums] == [make_dist.INSTALLER, make_dist.SOURCE]

    page = tmp_path / "index.html"
    page.write_text((ROOT / "landing/index.html").read_text(encoding="utf-8"), encoding="utf-8")
    make_dist.stamp_landing(page, downloads)
    assert '<span data-size="installer">3 MB</span>' in page.read_text(encoding="utf-8")


def test_launcher_knows_when_chromium_is_missing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("playwright")
    launcher = load_script("launcher")
    monkeypatch.setenv("AUTOAPPLY_DATA", str(tmp_path))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "browsers"))
    monkeypatch.delenv("AUTOAPPLY_BROWSER_CHANNEL", raising=False)
    assert launcher.needs_chromium()
    assert launcher.install_command()[-2:] == ["install", "chromium"]
    assert "install chromium" in launcher.manual_command()

    launcher.skip_marker().touch()  # a skip counts only while Edge can stand in
    monkeypatch.setattr(launcher, "edge_installed", lambda: False)
    assert launcher.needs_chromium()
    monkeypatch.setattr(launcher, "edge_installed", lambda: True)
    assert not launcher.needs_chromium()
    launcher.skip_marker().unlink()

    launcher.chromium_folder().mkdir(parents=True)
    assert launcher.needs_chromium()  # an unfinished download
    (launcher.chromium_folder() / "INSTALLATION_COMPLETE").touch()
    assert not launcher.needs_chromium()


def test_zip_has_what_windows_needs_and_nothing_private(tmp_path: Path) -> None:
    make_dist = load_make_dist()
    target = make_dist.build(tmp_path / "one.zip")
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
        names = {n.removeprefix("AutoApplyStudio/") for n in archive.namelist()}
        install = archive.read("AutoApplyStudio/packaging/install_windows.bat")
    assert {"README.txt", "packages/ui/__main__.py", "packages/core/resume.py",
            "packaging/install_windows.bat", "packaging/run_windows.bat",
            "packaging/build_exe.bat", "packaging/requirements-windows.txt",
            "packaging/launcher.py", "packaging/AutoApplyStudio.spec", "packaging/installer.iss",
            "packaging/INSTALLER_README.txt", "samples/sample_adapter.json"} <= names
    assert not [n for n in names if re.search(r"\.db|keys\.json|__pycache__|\.venv|tests/", n)]
    assert install.count(b"\n") == install.count(b"\r\n") > 10
    assert make_dist.build(tmp_path / "two.zip").read_bytes() == target.read_bytes()


def test_batch_files_only_point_at_files_that_exist() -> None:
    for bat in (ROOT / "packaging").glob("*.bat"):
        text = bat.read_text(encoding="ascii")
        for name in re.findall(r"packaging\\([\w.-]+\.\w+)", text):
            assert (ROOT / "packaging" / name).is_file(), f"{bat.name}: {name}"
        assert set(re.findall(r"goto (\w+)", text)) <= set(re.findall(r"^:(\w+)", text, re.M))


def test_sample_adapter_is_valid() -> None:
    validate(json.loads((ROOT / "samples/sample_adapter.json").read_text(encoding="utf-8")))


# -- landing page ----------------------------------------------------------------------------------------
def test_landing_page_is_self_contained() -> None:
    landing = ROOT / "landing"
    html = (landing / "index.html").read_text(encoding="utf-8")
    style = (landing / "style.css").read_text(encoding="utf-8")
    assert not re.search(r"<script|<iframe|@import|url\(\s*['\"]?(https?:)?//", html + style)
    assert re.findall(r"<link[^>]*rel=\"stylesheet\"[^>]*href=\"([^\"]+)\"", html) == ["style.css"]
    assert not re.search(r"\bsrc=\"(https?:)?//", html)
    ids = set(re.findall(r"\bid=\"([^\"]+)\"", html))
    assert {a for a in re.findall(r"href=\"#([^\"]+)\"", html)} <= ids
    assert set(re.findall(r"href=\"(downloads/[^\"]+)\"", html)) == {
        "downloads/AutoApplyStudio-Setup.exe", "downloads/AutoApplyStudio-Source.zip"}


def test_landing_download_exists() -> None:
    """Fails until `python packaging/make_dist.py` has been run: the link would be dead."""
    path = ROOT / "landing/downloads/AutoApplyStudio-Source.zip"
    assert path.is_file(), "run: python packaging/make_dist.py"
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None


def test_landing_installer_is_complete() -> None:
    path = ROOT / "landing/downloads/AutoApplyStudio-Setup.exe"
    if not path.is_file():
        pytest.skip("the installer is built by CI and is not here, so the main button is dead")
    assert path.stat().st_size > 20 * 1024**2
