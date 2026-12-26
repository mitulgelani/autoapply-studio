"""Runs an adapter against a Playwright page. Contains no portal-specific code.

The interpreter knows how to do each step. Whether a job may be submitted at all is the
runner's decision; the only code that clicks submit is `click_submit`.
"""
from __future__ import annotations

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote_plus

from ..core.matching import Listing
from ..core.portals import host_allowed
from ..core.resolver import NeedsAnswer, Question, Resolver
from .dom import CONTROL_SELECTOR, EXTRACT_CONTROLS_JS
from .errors import (AlreadyApplied, ChallengeDetected, FillMismatch, FormRejected, JobClosed,
                     LoginExpired, MissingAnswer, NetworkFailed, OffSite, RateLimited,
                     StaleConfirmation, TargetNotFound)
from .schema import Json

try:
    from playwright.sync_api import Error as PlaywrightError
except ImportError:  # the core and the schema stay usable without Playwright

    class PlaywrightError(Exception):  # type: ignore[no-redef]
        pass


# Detection only. Nothing in this project tries to get past any of these.
CHALLENGE_SELECTORS = (
    "iframe[src*='recaptcha'][src*='bframe']",
    "iframe[src*='recaptcha'][src*='size=normal']",
    "iframe[src*='hcaptcha.com'][src*='challenge']",
    "iframe[src*='challenges.cloudflare.com']",
    "#challenge-form",
    "[data-testid='captcha']",
    "input[autocomplete='one-time-code']",
)
CHALLENGE_TITLE = re.compile(
    r"just a moment|attention required|security check|are you (a )?(human|robot)|verify you are",
    re.I)
POLL_S = 0.1


def challenge_on(page: Any) -> str | None:
    """What a CAPTCHA, one-time-code or bot-check page looks like, or None."""
    title = page.title()
    hit = next((s for s in CHALLENGE_SELECTORS
                if any(e.is_visible() for e in page.locator(s).all())), None)
    return hit or (f"page title: {title}" if CHALLENGE_TITLE.search(title) else None)


class Interpreter:
    def __init__(self, page: Any, adapter: Json, timeout_s: float = 8.0,
                 action_delay_s: float = 0.0) -> None:
        self.page = page
        self.adapter = adapter
        self.timeout_s = timeout_s
        self.action_delay_s = action_delay_s
        self.blocked_requests: list[str] = []

    # -- locating ------------------------------------------------------------
    @staticmethod
    def _locator(scope: Any, cand: Json) -> Any:
        by, value = cand["by"], cand.get("value", "")
        if by == "role":
            if "name" in cand:
                return scope.get_by_role(cand["role"], name=cand["name"])
            return scope.get_by_role(cand["role"])
        if by == "label":
            return scope.get_by_label(value)
        if by == "text":
            return scope.get_by_text(value)
        if by == "placeholder":
            return scope.get_by_placeholder(value)
        if by == "testid":
            quoted = _css_string(value)
            return scope.locator(f"[data-testid={quoted}], [data-test={quoted}], [data-cy={quoted}]")
        if by == "name":
            return scope.locator(f"[name={_css_string(value)}]")
        if by == "xpath":
            return scope.locator(f"xpath={value}")
        return scope.locator(value)

    def _matches(self, scope: Any, cand: Json, visible: bool) -> list[Any]:
        found = self._locator(scope, cand)
        # 11 is enough to tell "unique" from "ambiguous" without walking a huge list.
        items = [found.nth(i) for i in range(min(found.count(), 11))]
        return [i for i in items if i.is_visible()] if visible else items

    def find(self, target: Json, path: str, *, scope: Any = None, visible: bool = True,
             timeout_s: float | None = None) -> Any:
        """First candidate that matches exactly one element. Ambiguity is a miss, not a guess."""
        scope = self.page if scope is None else scope
        deadline = time.monotonic() + (self.timeout_s if timeout_s is None else timeout_s)
        while True:
            tried = []
            for cand in target["candidates"]:
                try:
                    matches = self._matches(scope, cand, visible)
                except PlaywrightError as exc:  # bad selector, or the page is navigating
                    tried.append(f"{_describe(cand)}: {str(exc).splitlines()[0]}")
                    continue
                if len(matches) == 1:
                    return matches[0]
                tried.append(f"{_describe(cand)}: {len(matches)} matches")
            if time.monotonic() >= deadline:
                raise TargetNotFound(path, tried)
            self.page.wait_for_timeout(POLL_S * 1000)

    def present(self, target: Json | None) -> bool:
        """Is any element of this target visible right now?"""
        if target is None:
            return False
        for cand in target["candidates"]:
            try:
                if self._matches(self.page, cand, True):
                    return True
            except PlaywrightError:
                continue
        return False

    # -- guards ---------------------------------------------------------------
    def check_page(self) -> None:
        """Stop on a challenge or a lost session. Called after every navigation."""
        try:
            challenge = challenge_on(self.page)
        except PlaywrightError as exc:
            raise NetworkFailed(f"page went away: {str(exc).splitlines()[0]}") from exc
        if challenge:
            raise ChallengeDetected(challenge)
        if self.present(self.adapter["session"].get("logged_out")):
            raise LoginExpired("the portal shows its logged-out state")

    def _check_host(self) -> None:
        if not host_allowed(self.page.url, self.adapter["allowed_hosts"]):
            raise OffSite(self.page.url)

    def goto(self, url: str) -> None:
        if not host_allowed(url, self.adapter["allowed_hosts"]):
            raise OffSite(url)
        try:
            response = self.page.goto(url, wait_until="domcontentloaded")
        except PlaywrightError as exc:
            raise NetworkFailed(str(exc).splitlines()[0]) from exc
        self.check_page()  # a challenge page often arrives with status 403 or 503
        status = response.status if response is not None else 200
        if status == 429:
            raise RateLimited(f"HTTP 429 from {url}")
        if status in (404, 410):
            raise JobClosed(f"HTTP {status}")
        if status == 403:
            raise ChallengeDetected(f"HTTP 403 from {url}")
        if status >= 500:
            raise NetworkFailed(f"HTTP {status}")
        self._check_host()

    @contextmanager
    def dry_run_guard(self) -> Iterator[None]:
        """Abort every state-changing request while a dry run is on the job.

        Second line of defence: on some portals the 'Apply' button itself submits. Requests
        needed just to open the form can be allowed in apply.dry_run_allow_requests.
        """
        allowed = [re.compile(p) for p in self.adapter["apply"].get("dry_run_allow_requests", [])]
        self.blocked_requests = []

        def guard(route: Any) -> None:
            request = route.request
            if request.method in ("GET", "HEAD", "OPTIONS") \
                    or any(p.search(request.url) for p in allowed):
                route.continue_()
            else:
                # Third-party calls and beacons are blocked too, but they are analytics and
                # not a reason for a missing form, so they are not reported as one.
                if request.resource_type != "ping" \
                        and host_allowed(request.url, self.adapter["allowed_hosts"]):
                    self.blocked_requests.append(f"{request.method} {request.url}")
                route.abort()

        self.page.route("**/*", guard)
        try:
            yield
        finally:
            self.page.unroute("**/*", guard)

    # -- search ---------------------------------------------------------------
    def search(self, query: str, location: str = "") -> list[Listing]:
        spec = self.adapter["search"]
        self.goto(spec["url_template"].replace("{query}", quote_plus(query))
                  .replace("{location}", quote_plus(location)))
        self.find(self.adapter["session"]["logged_in"], "session.logged_in")
        listings: dict[str, Listing] = {}
        pages = spec.get("max_pages", 1)
        for number in range(1, pages + 1):
            for listing in self._read_cards(first_page=number == 1):
                listings.setdefault(listing.job_key, listing)
            if number == pages or not self.present(spec.get("next_page")):
                break
            before = self.page.url
            self.find(spec["next_page"], "search.next_page").click()
            self._wait_until(lambda: self.page.url != before, 3.0)
            self.page.wait_for_load_state("domcontentloaded")
            self.check_page()
            self._check_host()
        return list(listings.values())

    def _read_cards(self, first_page: bool) -> list[Listing]:
        spec = self.adapter["listing"]
        deadline = time.monotonic() + self.timeout_s
        cards: Any = None
        while cards is None:
            for cand in spec["card"]["candidates"]:
                try:
                    locator = self._locator(self.page, cand)
                    if locator.count() > 0:
                        cards = locator
                        break
                except PlaywrightError:
                    continue
            if cards is None:
                if self.present(self.adapter["search"].get("no_results")):
                    return []
                if time.monotonic() >= deadline:
                    if not first_page:
                        return []
                    raise TargetNotFound("listing.card",
                                         [_describe(c) for c in spec["card"]["candidates"]])
                self.page.wait_for_timeout(POLL_S * 1000)

        found: list[Listing] = []
        misses = {"title": 0, "url": 0}
        total = cards.count()
        for i in range(total):
            values = {name: self._card_value(cards.nth(i), target, name)
                      for name, target in spec["fields"].items()}
            for name in misses:
                misses[name] += not values[name]
            match = re.search(spec["job_key_regex"], values["url"])
            if values["title"] and match and match.group(1):
                found.append(Listing(job_key=match.group(1), **values))
        for name, count in misses.items():
            if count == total:
                raise TargetNotFound(f"listing.fields.{name}", [f"empty in all {total} cards"])
        if not found:
            raise TargetNotFound("listing.fields.url", ["job_key_regex matched no listing URL"])
        return found

    def _card_value(self, card: Any, target: Json, name: str) -> str:
        for cand in target["candidates"]:
            try:
                locator = self._locator(card, cand)
                if locator.count() == 0:
                    continue
                if name == "url":
                    value = locator.first.evaluate("e => e.href || ''")
                else:
                    value = locator.first.inner_text()
            except PlaywrightError:
                continue
            value = re.sub(r"\s+", " ", value).strip()
            if value:
                return value
        return ""

    # -- job and form ------------------------------------------------------------
    def open_job(self, url: str) -> str:
        """Open the job page and return its description text, for a second scoring pass."""
        self.goto(url)
        spec = self.adapter["job"]
        if self.present(spec.get("closed")):
            raise JobClosed("the portal says the job is closed")
        if self.present(spec.get("already_applied")):
            raise AlreadyApplied("the portal says you already applied")
        self.find(spec["ready"], "job.ready")
        if "description" not in spec:
            return ""
        return str(self.find(spec["description"], "job.description").inner_text())

    def open_form(self) -> Any:
        before = set(self.page.context.pages)
        for i, step in enumerate(self.adapter["apply"]["steps"]):
            element = self.find(step["target"], f"apply.steps.{i}.target")
            if step["action"] == "click":
                self._pause()
                element.click()
        try:
            return self._form_root()
        except TargetNotFound as exc:
            opened = [p for p in self.page.context.pages if p not in before]
            if not opened:
                raise
            url = opened[0].url
            for tab in opened:
                tab.close()
            raise OffSite(f"Apply opened a new tab, which v1 does not follow: {url}") from exc

    def _form_root(self) -> Any:
        try:
            root = self.find(self.adapter["form"]["root"], "form.root")
        except TargetNotFound:
            # Explain the miss when there is a better reason than "the DOM changed".
            self.check_page()
            self._check_host()
            raise
        self.check_page()
        self._check_host()  # never type personal data into another site
        return root

    def fill(self, resolver: Resolver) -> list[Json]:
        """Fill every page of the form; return what the DOM now holds, not what we intended."""
        sent: list[Json] = []
        pages = self.adapter["form"]["pages"]
        for p, page in enumerate(pages):
            root = self._form_root()
            for i, item in enumerate(page["fields"]):
                self._fill_known(root, item, f"form.pages.{p}.fields.{i}.target", resolver, sent)
            self._fill_discovered(root, resolver, sent)
            if "next" in page:
                self.find(page["next"], f"form.pages.{p}.next").click()
                self._wait_for_next_page(p)
        return sent

    def _wait_for_next_page(self, p: int) -> None:
        """Wait for a landmark of the following page, so page p is not read twice."""
        upcoming = self.adapter["form"]["pages"][p + 1]
        landmark = next(((f["target"], f"form.pages.{p + 1}.fields.{i}.target")
                         for i, f in enumerate(upcoming["fields"])
                         if f.get("always_present", True)), None)
        target, path = landmark or (
            (upcoming["next"], f"form.pages.{p + 1}.next") if "next" in upcoming
            else (self.adapter["form"]["submit"], "form.submit"))
        self.find(target, path, visible=False)

    def _fill_known(self, root: Any, item: Json, path: str, resolver: Resolver,
                    sent: list[Json]) -> None:
        # Custom-styled radios, checkboxes and file inputs are legitimately invisible.
        visible = item["kind"] not in ("radio", "checkbox", "file")
        always = item.get("always_present", True)
        try:
            element = self.find(item["target"], path, scope=root, visible=visible,
                                timeout_s=None if always else 0)
        except TargetNotFound:
            if always:
                raise
            return
        options = self._options(element, item["kind"])
        question = Question(item["question"], item["kind"], options, item.get("canonical"),
                            item["required"])
        try:
            answer = resolver.resolve(question)
        except NeedsAnswer as exc:
            if item["required"]:
                raise MissingAnswer(exc.question, exc.reason) from exc
            return  # optional and unknown: leave it blank rather than invent something
        self._set(element, item["kind"], answer.value, question.text)
        sent.append(self._record(question, answer.source, element, answer.value))

    def _fill_discovered(self, root: Any, resolver: Resolver, sent: list[Json]) -> None:
        """Required controls the adapter does not know, such as per-employer questions."""
        controls = root.locator(CONTROL_SELECTOR)
        for control in root.evaluate(EXTRACT_CONTROLS_JS):
            if not control["required"] or control["filled"]:
                continue
            question = Question(control["label"], control["kind"], control["options"])
            try:
                answer = resolver.resolve(question)
            except NeedsAnswer as exc:
                raise MissingAnswer(exc.question, exc.reason) from exc
            is_radio = control["kind"] == "radio"
            position = control["options"].index(answer.value) if is_radio else 0
            element = controls.nth(control["indices"][position])
            if (element.get_attribute("name") or "") != control["name"]:
                raise FillMismatch(f"{question.text!r}: the form changed while it was being filled")
            if is_radio:
                element.check(force=not element.is_visible())
                if not element.is_checked():
                    raise FillMismatch(f"{question.text!r}: option did not stay selected")
            else:
                self._set(element, control["kind"], answer.value, question.text)
            sent.append(self._record(question, answer.source, element, answer.value))

    @staticmethod
    def _options(element: Any, kind: str) -> list[str]:
        if kind == "select":
            return list(element.evaluate(
                "e => Array.from(e.options).filter(o => o.value !== '' && !o.disabled)"
                ".map(o => o.textContent.replace(/\\s+/g, ' ').trim())"))
        if kind == "radio":  # the target is the group, not one button
            groups = element.evaluate(EXTRACT_CONTROLS_JS)
            return list(groups[0]["options"]) if groups else []
        return []

    def _set(self, element: Any, kind: str, value: Any, label: str) -> None:
        """Write a value, then read it back. A mismatch is a failure, never a warning."""
        self._pause()
        try:
            if kind == "select":
                element.select_option(label=str(value))
                actual: Any = element.evaluate(
                    "e => e.selectedOptions[0].textContent.replace(/\\s+/g, ' ').trim()")
            elif kind == "radio":
                option = element.get_by_label(str(value), exact=True)
                option.check(force=not option.is_visible())
                actual = value if option.is_checked() else "(not selected)"
            elif kind == "checkbox":
                element.set_checked(bool(value), force=not element.is_visible())
                actual = element.is_checked()
            elif kind == "file":
                element.set_input_files(str(value))
                actual = value if element.evaluate("e => e.files.length") == 1 else "(no file)"
            else:
                element.fill(str(value))
                actual = element.input_value()
        except (PlaywrightError, OSError) as exc:
            raise FillMismatch(f"{label!r}: {str(exc).splitlines()[0]}") from exc
        same = actual == value if kind == "checkbox" else _squash(actual) == _squash(value)
        if not same:
            raise FillMismatch(f"{label!r}: wrote {value!r}, the page holds {actual!r}")

    @staticmethod
    def _record(question: Question, source: str, element: Any, value: Any) -> Json:
        shown = element.input_value() if question.kind in ("text", "textarea", "number") else value
        return {"question": question.text, "kind": question.kind, "value": shown,
                "source": source}

    # -- submit and verify --------------------------------------------------------
    def prepare_submit(self) -> Any:
        """Everything that can still fail safely. Returns the resolved submit button."""
        button = self.find(self.adapter["form"]["submit"], "form.submit")
        self._check_host()
        stale = self.confirmation()
        if stale:
            raise StaleConfirmation(f"already visible before submit: {stale}")
        if not button.is_enabled():
            raise FormRejected("the submit button is disabled after filling")
        return button

    @staticmethod
    def click_submit(button: Any) -> None:
        # no_wait_after: a slow navigation must not look like a failed click.
        button.click(no_wait_after=True)

    def confirmation(self) -> str | None:
        """The confirmation signal visible right now, quoted from the page."""
        for signal in self.adapter["verify"]["any_of"]:
            if signal["type"] == "url":
                if re.search(signal["regex"], self.page.url):
                    return f"url: {self.page.url}"
                continue
            for cand in signal["target"]["candidates"]:
                try:
                    texts = [e.inner_text() for e in self._matches(self.page, cand, True)]
                except PlaywrightError:
                    continue
                for text in texts:
                    if re.search(signal["regex"], text):
                        return f"text: {_squash(text)[:300]}"
        return None

    def verify(self) -> str | None:
        """Wait for a confirmation. None means nobody knows whether it went out."""
        deadline = time.monotonic() + self.adapter["verify"].get("timeout_ms", 10_000) / 1000
        while True:
            signal = self.confirmation()
            if signal:
                return signal
            try:
                self.check_page()
            except NetworkFailed:
                pass  # mid-navigation; the deadline below decides, and it yields "unknown"
            if self.present(self.adapter["form"].get("errors")):
                raise FormRejected("the portal shows a form error after submit")
            if time.monotonic() >= deadline:
                return None
            self.page.wait_for_timeout(POLL_S * 1000)

    def _pause(self) -> None:
        if self.action_delay_s > 0:
            self.page.wait_for_timeout(self.action_delay_s * 1000)

    def _wait_until(self, condition: Any, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while not condition() and time.monotonic() < deadline:
            self.page.wait_for_timeout(POLL_S * 1000)


def _css_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _squash(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()


def _describe(cand: Json) -> str:
    if cand["by"] == "role":
        return f"role={cand['role']}[{cand.get('name', '')}]"
    return f"{cand['by']}={cand['value']}"
