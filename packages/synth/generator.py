"""Adapter generation (once per portal and user) and selector repair (on failure)."""
from __future__ import annotations

import copy
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, quote_plus

from ..adapters.dom import EXTRACT_CONTROLS_JS
from ..adapters.errors import TargetNotFound
from ..adapters.interpreter import Interpreter
from ..adapters.schema import SCHEMA_VERSION, AdapterInvalid, Json, get_target, validate
from ..adapters.store import AdapterStore
from . import prompts
from .llm import LLMClient, LLMError
from .snapshot import snapshot

STAGES = ("search", "job", "form")
STAGE_BUDGET = {"search": 7000, "job": 5000, "form": 9000}  # characters, 21k in total
REPAIR_BUDGET = 9000


@dataclass
class Capture:
    """One page, captured when the user says 'this is my search results page'."""

    stage: str
    url: str
    snapshot: str
    controls: list[Json] = field(default_factory=list)


def capture(page: Any, stage: str, private: Iterable[str] = ()) -> Capture:
    if stage not in STAGES:
        raise ValueError(f"stage must be one of {STAGES}")
    controls: list[Json] = []
    if stage == "form":
        # The form or dialog with the most controls, so a site-wide search box is not asked about.
        roots = page.locator("form, dialog, [role='dialog']").all()
        found = [root.evaluate(EXTRACT_CONTROLS_JS) for root in roots]
        controls = max(found, key=len, default=[]) \
            or page.locator("body").evaluate(EXTRACT_CONTROLS_JS)
    return Capture(stage, page.url, snapshot(page, STAGE_BUDGET[stage], private), controls)


def derive_url_template(url: str, query: str, location: str = "") -> str:
    """Turn the URL of the user's own search into a template. No model needed."""
    template = url.split("#")[0].replace("{", "%7B").replace("}", "%7D")
    for value, slot in ((query, "{query}"), (location, "{location}")):
        if not value:
            continue
        forms = {quote_plus(value), quote(value), value.replace(" ", "-"), value}
        for form in sorted(forms, key=len, reverse=True):
            replaced, count = re.subn(rf"(?<![A-Za-z0-9]){re.escape(form)}(?![A-Za-z0-9])",
                                      lambda _: slot, template, flags=re.I)
            if count:
                template = replaced
                break
    if "{query}" not in template:
        raise ValueError(f"the search URL does not contain the query {query!r}; "
                         "this portal needs a hand-written url_template")
    return template


class AdapterGenerator:
    def __init__(self, llm: LLMClient, store: AdapterStore, max_rounds: int = 2) -> None:
        self.llm = llm
        self.store = store
        self.max_rounds = max_rounds

    def generate(self, portal: str, hosts: Iterable[str], captures: list[Capture],
                 query: str, location: str = "") -> Json:
        """Ask, validate, send the problems back once, and save the first valid adapter.

        Static validity is all this proves. The dry run is what tests it on the live page.
        """
        by_stage = {c.stage: c for c in captures}
        missing = [s for s in STAGES if s not in by_stage]
        if missing:
            raise ValueError(f"missing captures: {', '.join(missing)}")
        # Known facts are never delegated to the model: portal, hosts and the search URL.
        template = derive_url_template(by_stage["search"].url, query, location)
        request = prompts.adapter_user(portal, {s: by_stage[s].snapshot for s in STAGES})
        user, problems = request, ["no attempt made"]
        for _ in range(self.max_rounds):
            reply = self.llm.complete_json("generate_adapter", prompts.ADAPTER_SYSTEM, user)
            draft = copy.deepcopy(reply)
            draft.update(schema_version=SCHEMA_VERSION, portal=portal, version=1,
                         allowed_hosts=list(hosts))
            search = draft.get("search")
            draft["search"] = {**(search if isinstance(search, dict) else {}),
                               "url_template": template}
            try:
                validate(draft)
            except AdapterInvalid as exc:
                problems = exc.problems
                user = prompts.correction_user(request, reply, problems)
                continue
            return self.store.save(draft, note="generated")
        raise AdapterInvalid(problems)


_MEANING = {
    "session.logged_in": "an element visible only while the user is logged in",
    "listing.card": "each single search result card (this one matches many elements)",
    "job.ready": "an element present on every open job page",
    "job.description": "the container of the job description text",
    "form.root": "the container of the application form",
    "form.submit": "the button that finally sends the application",
}


def _meaning(adapter: Json, path: str) -> str:
    if path in _MEANING:
        return _MEANING[path]
    field_match = re.fullmatch(r"form\.pages\.(\d+)\.fields\.(\d+)\.target", path)
    if field_match:
        page, index = map(int, field_match.groups())
        item = adapter["form"]["pages"][page]["fields"][index]
        return f"the {item['kind']} control for the question {item['question']!r}"
    if path.startswith("apply.steps."):
        return "the control on the job page that opens the application form (not a submit button)"
    return f"the element used as {path}"


class SelectorRepairer:
    """Implements runner.Repairer. The repaired adapter version is the cache."""

    def __init__(self, llm: LLMClient, store: AdapterStore, private: Iterable[str] = ()) -> None:
        self.llm = llm
        self.store = store
        self.private = list(private)

    def repair(self, adapter: Json, path: str, page: Any) -> Json | None:
        if path.startswith("listing.fields."):
            return None  # card-relative; regenerating is safer than guessing here
        old = get_target(adapter, path)
        try:
            reply = self.llm.complete_json(
                "repair_selector", prompts.REPAIR_SYSTEM,
                prompts.repair_user(path, _meaning(adapter, path), old,
                                    snapshot(page, REPAIR_BUDGET, self.private)))
        except LLMError:
            return None  # already logged per call; the caller reports the original failure
        proposed = reply.get("candidates")
        if not isinstance(proposed, list) or not proposed:
            return None
        patched = copy.deepcopy(adapter)
        get_target(patched, path)["candidates"] = proposed[:4]
        try:
            validate(patched)
        except AdapterInvalid:
            return None
        working = [c for c in proposed[:4] if self._works(patched, path, c, page)]
        if not working:
            return None
        get_target(patched, path)["candidates"] = working + [
            c for c in old["candidates"] if c not in working][:4]
        return self.store.save(patched, note=f"repaired {path}")

    @staticmethod
    def _works(adapter: Json, path: str, candidate: Json, page: Any) -> bool:
        """Probe the live page: exactly one match, or at least one for the result card."""
        bot = Interpreter(page, adapter, timeout_s=0)
        target = {"candidates": [candidate]}
        if path == "listing.card":
            return bot.present(target)
        scope = None
        try:
            if ".fields." in path:
                scope = bot.find(adapter["form"]["root"], "form.root")
            bot.find(target, path, scope=scope, visible=".fields." not in path)
        except TargetNotFound:
            return False
        return True
