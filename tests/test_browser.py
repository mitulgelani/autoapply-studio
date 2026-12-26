"""End to end against the local fixture portal in a real Chromium."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from packages.adapters.interpreter import Interpreter
from packages.adapters.runner import Runner, RunReport
from packages.adapters.schema import approval_hash
from packages.adapters.store import AdapterStore
from packages.core.limits import CapPolicy, RateLimiter
from packages.core.matching import build_criteria
from packages.synth.generator import AdapterGenerator, SelectorRepairer, capture
from packages.synth.interview import build_interview
from tests.fakes import LLM_REPLY, FakeGroq, make_adapter


@pytest.fixture
def go(store, clock, page, portal):
    """Run the fixture portal; returns the report."""
    def run(adapter: dict[str, Any] | None = None, *, live: bool = False, limit: int = 5,
            cap: int = 25, **kwargs: Any) -> RunReport:
        runner = Runner(store, adapter or make_adapter(portal.base_url), page,
                        build_criteria(store.profile()), RateLimiter(store, CapPolicy(cap)),
                        timeout_s=2.0, sleep=clock.sleep, **kwargs)
        return runner.run("python developer", live=live, limit=limit)
    return run


def approve(store, adapter: dict[str, Any]) -> None:
    store.approve_live("fixture", approval_hash(adapter))


def statuses(store) -> dict[str, str]:
    """Latest status per job."""
    return {r["job_key"]: r["status"] for r in reversed(store.applications())}


def test_dry_run_fills_filters_and_never_submits(store, portal, go) -> None:
    report = go()
    assert portal.submissions == []
    assert report.counts["skipped_dry_run"] == 2
    assert statuses(store) == {
        "101": "skipped_dry_run", "102": "skipped_dry_run", "103": "skipped_filter_title",
        "104": "skipped_filter_experience", "105": "skipped_filter_excluded_keyword"}
    preview = store.previews("fixture", approval_hash(make_adapter(portal.base_url)))[0]
    assert {a["question"]: a["value"] for a in preview["answers"]} == {
        "Full name": "Asha Example", "Notice period (days)": "30",
        "Do you have experience with Django?": "Yes"}


def test_dry_run_guard_blocks_an_apply_button_that_submits(portal, page) -> None:
    bot = Interpreter(page, make_adapter(portal.base_url), 2.0)
    bot.open_job(portal.base_url + "/job?id=101")
    with bot.dry_run_guard():
        failed = page.evaluate(
            "() => fetch('/submit?id=101', {method: 'POST'}).then(() => false, () => true)")
    assert failed and portal.submissions == []
    assert len(bot.blocked_requests) == 1


def test_live_is_refused_until_the_dry_run_is_approved(portal, go) -> None:
    assert go(live=True).stop_reason == "needs_dry_run_review"
    assert portal.submissions == []


def test_live_submits_once_and_records_the_confirmation(store, portal, go) -> None:
    go()
    approve(store, make_adapter(portal.base_url))
    assert go(live=True).counts["applied"] == 2
    assert sorted(s["id"][0] for s in portal.submissions) == ["101", "102"]
    first = portal.submissions[0]
    assert (first["fullname"], first["notice"], first["django"]) == (
        ["Asha Example"], ["30"], ["y"])
    row = store.applications()[0]
    assert "application was sent" in row["confirmation"]

    assert "applied" not in go(live=True).counts  # a second run finds nothing left to do
    assert len(portal.submissions) == 2


def test_no_confirmation_is_unknown_and_never_retried(store, portal, go) -> None:
    go()
    approve(store, make_adapter(portal.base_url))
    portal.confirm = False
    report = go(live=True)
    assert report.counts["unknown"] == 1
    assert report.stop_reason == "confirmation_not_detected"
    go(live=True, limit=1)
    sent = [s["id"][0] for s in portal.submissions]
    assert len(sent) == len(set(sent))


def test_daily_cap_stops_the_run(store, portal, go) -> None:
    go()
    approve(store, make_adapter(portal.base_url))
    assert go(live=True, cap=1).stop_reason == "daily_cap"
    assert len(portal.submissions) == 1


def test_new_required_question_is_put_to_the_user(store, portal, go) -> None:
    portal.extra_question = True
    assert go().counts["skipped_needs_answer"] == 2
    question = store.open_questions()[0]["question"]
    assert question == "What is your favourite testing tool?"
    store.set_answer(question, "pytest")
    assert go().counts["skipped_dry_run"] == 2  # answered without touching the adapter


def test_challenge_stops_and_blocks_the_portal(store, portal, go) -> None:
    portal.captcha = True
    assert go().stop_reason == "skipped_challenge"
    portal.captcha = False
    assert go().stop_reason == "portal_blocked:skipped_challenge"


def test_expired_login_stops_before_any_job(portal, go) -> None:
    portal.logged_in = False
    assert go().stop_reason == "search:skipped_login_expired"


def test_changed_button_is_repaired_and_needs_a_new_review(
        store, portal, go, tmp_path: Path) -> None:
    adapters = AdapterStore(tmp_path / "adapters")
    adapter = adapters.save(make_adapter(portal.base_url))
    go(adapter)
    approve(store, adapter)
    portal.submit_label = "Complete"
    llm = FakeGroq({"candidates": [{"by": "role", "role": "button", "name": "Complete"}]})
    report = go(adapter, live=True, repairer=SelectorRepairer(llm, adapters))
    assert report.stop_reason == "needs_dry_run_review"
    assert portal.submissions == []  # a repaired submit button is never clicked unreviewed
    repaired = adapters.load("fixture")
    assert repaired["version"] == 2 and "Asha" not in llm.calls[0][2]
    approve(store, repaired)
    assert go(repaired, live=True).counts["applied"] == 2


def test_bad_repair_is_not_saved(store, portal, go, tmp_path: Path) -> None:
    adapters = AdapterStore(tmp_path / "adapters")
    adapter = adapters.save(make_adapter(portal.base_url))
    portal.submit_label = "Complete"
    llm = FakeGroq({"candidates": [{"by": "css", "value": "#not-there"}]})
    report = go(adapter, repairer=SelectorRepairer(llm, adapters))
    assert report.counts["failed_dom_changed"] == 2
    assert len(llm.calls) == 1  # one attempt per broken target per run
    assert adapters.current_version("fixture") == 1


def test_capture_generate_and_dry_run(store, portal, page, go, tmp_path: Path) -> None:
    """The full path: three captures, interview, one canned model reply, then a dry run."""
    captures = []
    page.goto(portal.base_url + "/search?q=python+developer")
    captures.append(capture(page, "search"))
    page.goto(portal.base_url + "/job?id=101")
    captures.append(capture(page, "job"))
    page.get_by_role("button", name="Apply now").click()
    page.get_by_role("dialog").wait_for()
    captures.append(capture(page, "form"))

    controls = captures[-1].controls
    assert [(c["label"], c["kind"], c["required"]) for c in controls] == [
        ("Full name", "text", True), ("Notice period (days)", "number", True),
        ("Do you have experience with Django?", "radio", True), ("Portfolio", "text", False)]
    assert [i.canonical for i in build_interview(store, "fixture", controls)] == ["portfolio_url"]
    assert 'data-testid="job-card"' in captures[0].snapshot
    assert "css-9x81k2zz" not in captures[0].snapshot

    adapter = AdapterGenerator(FakeGroq(LLM_REPLY), AdapterStore(tmp_path / "adapters")).generate(
        "fixture", ["127.0.0.1"], captures, "python developer")
    assert go(adapter).counts["skipped_dry_run"] == 2
    assert portal.submissions == []
