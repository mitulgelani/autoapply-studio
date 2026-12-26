"""Runs one portal: search, score, queue, then dry-fill or submit each job. No model calls,
except through the optional `repairer`, which is only consulted after a selector failed."""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..core.limits import RateLimiter
from ..core.matching import Criteria, Listing, score_listing
from ..core.resolver import Resolver
from ..core.status import APPLIED, UNKNOWN
from ..core.store import DuplicateApplication, QueueItem, Store
from .errors import (ChallengeDetected, DryRunBlocked, FormRejected, LoginExpired, MissingAnswer,
                     RateLimited, Stop, TargetNotFound)
from .interpreter import Interpreter, PlaywrightError
from .schema import Json, approval_hash


class Repairer(Protocol):
    def repair(self, adapter: Json, path: str, page: Any) -> Json | None:
        """Return a saved, newer adapter with `path` fixed, or None."""


@dataclass
class RunReport:
    mode: str
    counts: dict[str, int] = field(default_factory=dict)
    stop_reason: str = "queue_empty"
    adapter_version: int = 0

    def add(self, status: str) -> None:
        self.counts[status] = self.counts.get(status, 0) + 1


class Runner:
    def __init__(self, store: Store, adapter: Json, page: Any, criteria: Criteria,
                 limiter: RateLimiter, *, repairer: Repairer | None = None,
                 timeout_s: float = 8.0, action_delay_s: float = 0.0,
                 sleep: Callable[[float], None] = time.sleep,
                 should_stop: Callable[[], bool] = lambda: False) -> None:
        self.store = store
        self.adapter = adapter
        self.page = page
        self.criteria = criteria
        self.limiter = limiter
        self.repairer = repairer
        self.timeout_s = timeout_s
        self.action_delay_s = action_delay_s
        self.sleep = sleep
        self.should_stop = should_stop
        self.portal: str = adapter["portal"]
        self._repair_tried: set[str] = set()

    def run(self, query: str, location: str = "", *, live: bool = False,
            limit: int = 3) -> RunReport:
        """Process up to `limit` jobs. `live` needs a reviewed dry run of this exact adapter."""
        report = RunReport("live" if live else "dry", adapter_version=self.adapter["version"])
        reason = self._run(query, location, live, limit, report)
        report.stop_reason = reason
        report.adapter_version = self.adapter["version"]
        self.store.event(self.portal, "run_finished", f"{report.mode} {reason} {report.counts}")
        return report

    def _run(self, query: str, location: str, live: bool, limit: int, report: RunReport) -> str:
        blocked = self.limiter.blocked(self.portal)
        if blocked:
            return f"portal_blocked:{blocked}"
        if live and not self._approved():
            return "needs_dry_run_review"
        recovered = self.store.start_run(self.portal)
        if recovered:
            self.store.event(self.portal, "recovered", f"{recovered} interrupted jobs requeued")

        try:
            listings = self._with_repair(lambda bot: bot.search(query, location))
        except Stop as stop:
            self._portal_stop(stop)
            self.store.event(self.portal, stop.status, f"during search: {stop}")
            return f"search:{stop.status}"
        except PlaywrightError as exc:
            self.store.event(self.portal, "failed_browser", f"during search: {exc}")
            return "search:failed_browser"
        self._enqueue(listings, report)

        unknown_streak = 0
        for _ in range(limit):
            if self.should_stop():
                return "stopped_by_user"
            if live and not self._approved():  # a repair changed what would be sent
                return "needs_dry_run_review"
            if live and self.limiter.remaining_today(self.portal) == 0:
                return "daily_cap"
            item = self.store.claim(self.portal)
            if item is None:
                return "queue_empty"
            self.sleep(self.limiter.wait_s(self.portal))
            if self.should_stop():  # pressed during the pause: this job was never opened
                self.store.release(item)
                return "stopped_by_user"
            self.limiter.touch(self.portal)

            status, portal_wide = self._process(item, live)
            self.store.finish(item, status)
            report.add(status)
            if portal_wide:
                return status
            unknown_streak = unknown_streak + 1 if status == UNKNOWN else 0
            # With no confirmed application yet, one unknown is enough to doubt the signal.
            if unknown_streak >= (2 if self.store.ever_applied(self.portal) else 1):
                return "confirmation_not_detected"
        return "limit_reached"

    # -- helpers -------------------------------------------------------------
    def _bot(self) -> Interpreter:
        return Interpreter(self.page, self.adapter, self.timeout_s, self.action_delay_s)

    def _approved(self) -> bool:
        return self.store.live_approved(self.portal, approval_hash(self.adapter))

    def _enqueue(self, listings: list[Listing], report: RunReport) -> None:
        for listing in listings:
            score = score_listing(listing, self.criteria)
            if score.accepted:
                self.store.enqueue(self.portal, listing.job_key, listing.title, listing.url,
                                   score.value, listing.company, "; ".join(score.notes))
            else:
                self.store.log_filtered(
                    portal=self.portal, job_key=listing.job_key, title=listing.title,
                    url=listing.url, mode=report.mode, reason=score.reject_reason,
                    detail="; ".join(score.notes), adapter_version=self.adapter["version"])
                report.add(f"skipped_filter_{score.reject_reason}")

    def _with_repair(self, action: Callable[[Interpreter], Any]) -> Any:
        """Run an action; on a missing target, repair it and run the action once more.

        Only for actions that are safe to repeat, so never for the submit click.
        Each path is repaired at most once per run, which bounds the number of model calls.
        """
        while True:
            bot = self._bot()
            try:
                return action(bot)
            except TargetNotFound as miss:
                if bot.blocked_requests and miss.path.startswith("form."):
                    raise DryRunBlocked(
                        f"{miss.path} never appeared after the dry run blocked "
                        f"{', '.join(bot.blocked_requests[:3])}") from miss
                if self.repairer is None or miss.path in self._repair_tried:
                    raise
                self._repair_tried.add(miss.path)
                fixed = self.repairer.repair(self.adapter, miss.path, self.page)
                if fixed is None:
                    self.store.event(self.portal, "repair_failed", str(miss))
                    raise
                self.store.event(self.portal, "repaired", f"{miss.path} -> v{fixed['version']}")
                self.adapter = fixed

    def _portal_stop(self, stop: Stop) -> None:
        if isinstance(stop, (ChallengeDetected, LoginExpired)):
            self.limiter.block_for_human(self.portal, stop.status)
        elif isinstance(stop, RateLimited):
            self.limiter.back_off(self.portal, stop.status)

    # -- one job -------------------------------------------------------------
    def _process(self, item: QueueItem, live: bool) -> tuple[str, bool]:
        sent: list[Json] = []
        started: list[int] = []  # id of the write-ahead row, once it exists
        job = {"portal": self.portal, "job_key": item.job_key, "title": item.title,
               "url": item.url}

        def attempt(bot: Interpreter) -> tuple[str, str]:
            sent.clear()
            description = bot.open_job(item.url)
            score = score_listing(Listing(item.job_key, item.title, item.url,
                                          summary=description), self.criteria)
            # The page can add a hard reject; a low score was already judged on the card.
            if score.reject_reason in ("excluded_keyword", "experience"):
                return f"skipped_filter_{score.reject_reason}", "; ".join(score.notes)
            bot.open_form()
            sent.extend(bot.fill(Resolver(self.store)))
            button = bot.prepare_submit()
            if not live:
                return "skipped_dry_run", "filled, not submitted"
            if not self._approved():
                # A repair during this very job changed the form: do not send it.
                return "skipped_dry_run", "adapter changed during the run; review it first"
            started.append(self.store.begin_live(
                **job, adapter_version=self.adapter["version"], answers=_answers(sent)))
            bot.click_submit(button)
            confirmation = bot.verify()
            if confirmation is None:
                return UNKNOWN, "no confirmation signal appeared"
            self.store.resolve_live(started[0], APPLIED, confirmation=confirmation)
            return APPLIED, ""

        def guarded(bot: Interpreter) -> tuple[str, str]:
            if live:
                return attempt(bot)
            with bot.dry_run_guard():
                return attempt(bot)

        portal_wide = False
        try:
            status, detail = self._with_repair(guarded)
        except DuplicateApplication:
            status, detail = "skipped_duplicate", "a live application already exists"
        except Stop as stop:
            status, detail, portal_wide = stop.status, str(stop), stop.portal_wide
            self._portal_stop(stop)
            if isinstance(stop, MissingAnswer) and stop.question.text.strip():
                self.store.record_open_question(stop.question.text, stop.question.options,
                                                self.portal)
            if started and not isinstance(stop, FormRejected):
                status = UNKNOWN  # we clicked submit; only a visible form error disproves it
        except PlaywrightError as exc:
            detail = f"browser error: {str(exc).splitlines()[0]}"
            status = UNKNOWN if started else "failed_browser"

        if started:
            if status != APPLIED:
                self.store.resolve_live(started[0], status, detail=detail)
        else:
            row = self.store.log_application(
                **job, mode="live" if live else "dry", status=status, detail=detail,
                adapter_version=self.adapter["version"], answers=_answers(sent))
            if status == "skipped_dry_run":
                self.store.save_preview(row, self.portal, approval_hash(self.adapter), sent)
        return status, portal_wide


def _answers(sent: list[Json]) -> dict[str, Any]:
    return {entry["question"]: entry["value"] for entry in sent}
