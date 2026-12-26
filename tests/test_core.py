from __future__ import annotations

import sqlite3

import pytest

from packages.core.limits import DAY_S, CapPolicy, RateLimiter
from packages.core.matching import (Criteria, Listing, build_criteria, contains_term,
                                    required_years, score_listing, yearly_salary_max)
from packages.core.profile_schema import map_by_rules, mapping_allowed
from packages.core.resolver import NeedsAnswer, Question, Resolver
from packages.core.status import check_status
from packages.core.store import DuplicateApplication, answers_hash

JOB = {"portal": "p", "job_key": "1", "title": "t", "url": "http://x/1"}


def listing(title: str, **extra: str) -> Listing:
    return Listing("1", title, "http://x/1", **extra)


# -- question mapping: never answer a narrower question with a broader fact ----------
@pytest.mark.parametrize("question, expected", [
    ("Full name *", "full_name"),
    ("E-mail address", "email"),
    ("Total years of experience", "years_experience"),
    ("How many years of experience do you have?", "years_experience"),
    ("How many years of experience do you have with React?", None),
    ("Relevant experience in years", None),
    ("Notice period (days)", "notice_period_days"),
    ("Notice period in weeks", None),
    ("What is your expected salary?", "salary_expectation"),
    ("Expected salary per month", None),
    ("Expected CTC (LPA)", None),
    ("Current salary", None),
    ("Are you authorized to work in the US?", None),
    ("Resume/CV", "resume_path"),
])
def test_rule_mapping(question: str, expected: str | None) -> None:
    assert map_by_rules(question) == expected


def test_guard_rejects_an_overreaching_mapping() -> None:
    assert not mapping_allowed("Years of React experience", "years_experience")
    assert not mapping_allowed("Anything", "exclude_keywords")


def test_resolver_uses_profile_and_stored_answers(store) -> None:
    resolver = Resolver(store)
    assert resolver.resolve(Question("Notice period (days)")).value == 30
    django = Question("Do you have experience with Django?", "radio", ["Yes", "No"])
    assert resolver.resolve(django).value == "Yes"


@pytest.mark.parametrize("question, reason", [
    (Question("What is your blood type?"), "unmapped_question"),
    (Question("LinkedIn"), "profile_missing_linkedin_url"),
    (Question("Notice period (days)", "select", ["15", "60"]), "answer_not_among_options"),
    (Question("Are you authorized to work in the country where this job is based?"),
     "depends_on_the_job"),
    (Question(""), "unlabelled_field"),
])
def test_resolver_asks_instead_of_guessing(store, question: Question, reason: str) -> None:
    with pytest.raises(NeedsAnswer) as caught:
        Resolver(store).resolve(question)
    assert caught.value.reason == reason


# -- scoring ------------------------------------------------------------------------
CRITERIA = Criteria(titles=("Python Developer",), skills=("Python", "Django"),
                    locations=("Pune",), years_experience=5, salary_floor=100_000,
                    salary_currency="USD", exclude_keywords=("unpaid",))


@pytest.mark.parametrize("job, reason", [
    (listing("Registered Nurse", location="Pune"), "title"),
    (listing("Python Developer", summary="Unpaid trial"), "excluded_keyword"),
    (listing("Python Developer", summary="12+ years of experience"), "experience"),
    (listing("Python Developer", location="Berlin"), "location"),
    (listing("Python Developer", salary="USD 40,000 - 60,000 per year"), "salary"),
])
def test_scorer_rejects_irrelevant(job: Listing, reason: str) -> None:
    score = score_listing(job, CRITERIA)
    assert not score.accepted
    assert score.reject_reason == reason


@pytest.mark.parametrize("job", [
    listing("Senior Python Developer", location="Remote", summary="Django. 3-5 years experience"),
    listing("Python Developer", location="Pune"),
    listing("Python Developer", salary="90,000 per month"),  # unclear unit never rejects
])
def test_scorer_accepts_relevant(job: Listing) -> None:
    assert score_listing(job, CRITERIA).accepted


def test_text_helpers() -> None:
    assert not contains_term("JavaScript developer", "java")
    assert contains_term("Modern C++ and .NET", "c++") and contains_term("the .NET stack", ".net")
    assert required_years("3-5 years of Python experience") == 3
    assert required_years("Founded 20 years ago") is None
    assert yearly_salary_max("USD 90k - 120k per year", "USD") == 120_000
    assert yearly_salary_max("USD 9,000 per month", "USD") is None


def test_criteria_from_resume() -> None:
    criteria = build_criteria({"skills": ["Python"]}, "Built things in Python, Docker and React.")
    assert set(criteria.skills) == {"Python", "docker", "react"}


# -- log, idempotency, crash recovery ---------------------------------------------------
def test_status_vocabulary(store) -> None:
    for good in ("applied", "unknown", "skipped_dry_run", "failed_network"):
        assert check_status(good) == good
    for bad in ("success", "skipped", "failed_", "Applied"):
        with pytest.raises(ValueError):
            check_status(bad)
    with pytest.raises(sqlite3.IntegrityError):
        store.db.execute("INSERT INTO applications (user_id,portal,job_key,job_title,job_url,"
                         "created_at,updated_at,mode,status,adapter_version) "
                         "VALUES ('u','p','1','t','u',0,0,'live','success',1)")


def test_applied_requires_confirmation(store) -> None:
    row = store.begin_live(**JOB, adapter_version=1, answers={"a": 1})
    with pytest.raises(ValueError):
        store.resolve_live(row, "applied")
    with pytest.raises(sqlite3.IntegrityError):  # the database refuses it as well
        store.db.execute("UPDATE applications SET status='applied' WHERE id=?", (row,))
    store.resolve_live(row, "applied", confirmation="text: sent")
    saved = store.applications()[0]
    assert (saved["status"], saved["answers_hash"]) == ("applied", answers_hash({"a": 1}))


def test_never_applies_twice(store) -> None:
    store.begin_live(**JOB, adapter_version=1, answers={})  # still 'unknown'
    with pytest.raises(DuplicateApplication):
        store.begin_live(**JOB, adapter_version=2, answers={})
    assert not store.enqueue("p", "1", "t", "u", 1.0)


def test_crash_recovery(store) -> None:
    store.enqueue("p", "1", "t", "u", 0.9)
    store.enqueue("p", "2", "t", "u", 0.8)
    assert store.claim("p").job_key == "1"
    store.begin_live(**JOB, adapter_version=1, answers={})  # crash right after the click
    assert store.claim("p").job_key == "2"                  # crash before the click
    assert store.start_run("p") == 1
    assert store.claim("p").job_key == "2"
    assert store.claim("p") is None


def test_failed_jobs_are_retried_a_limited_number_of_times(store) -> None:
    store.enqueue("p", "1", "t", "u", 1.0)
    for _ in range(store.MAX_ATTEMPTS):
        store.finish(store.claim("p"), "failed_network")
        store.start_run("p")
    assert store.claim("p") is None


# -- limits ----------------------------------------------------------------------------
def test_daily_cap_counts_unknown_and_uses_a_rolling_day(store, clock) -> None:
    limiter = RateLimiter(store, CapPolicy(daily_cap=2))
    for key in ("1", "2"):
        store.begin_live(**{**JOB, "job_key": key}, adapter_version=1, answers={})
    assert limiter.remaining_today("p") == 0
    assert limiter.remaining_today("other") == 2
    clock.now += DAY_S + 1
    assert limiter.remaining_today("p") == 2


def test_pacing_and_blocks(store, clock) -> None:
    limiter = RateLimiter(store, CapPolicy(min_interval_s=8, jitter_s=2, rate_limit_backoff_s=60))
    assert limiter.wait_s("p") == 0
    limiter.touch("p")
    assert 8 <= limiter.wait_s("p") <= 10
    assert (limiter.back_off("p"), limiter.back_off("p")) == (60, 120)
    assert limiter.blocked("p") == "rate_limited"
    clock.now += 121
    assert limiter.blocked("p") is None
    limiter.block_for_human("p", "skipped_challenge")
    clock.now += 365 * DAY_S
    assert limiter.blocked("p") == "skipped_challenge"
    limiter.clear("p")
    assert limiter.blocked("p") is None


def test_live_needs_a_reviewed_dry_run(store) -> None:
    with pytest.raises(ValueError):
        store.approve_live("p", "hash")
    row = store.log_application(**JOB, mode="dry", status="skipped_dry_run", adapter_version=1)
    store.save_preview(row, "p", "hash", [{"question": "q", "value": "v"}])
    store.approve_live("p", "hash")
    assert store.live_approved("p", "hash")
    assert not store.live_approved("p", "other-hash")
