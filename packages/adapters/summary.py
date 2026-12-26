"""Say in plain words what an adapter will do, before the user lets it do anything."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..core.matching import Criteria
from ..core.profile_schema import BY_KEY, is_job_dependent
from ..core.resolver import Question, Resolver
from ..core.store import Store
from .schema import Json


@dataclass(frozen=True)
class FieldPlan:
    question: str
    kind: str
    required: bool
    value: Any = None         # None: no stored answer
    source: str = ""
    canonical: str | None = None  # profile field to fill in when there is no answer


@dataclass
class AdapterSummary:
    portal: str
    version: int
    search_url: str
    filters: list[str]
    fields: list[FieldPlan] = field(default_factory=list)
    submit: str = ""
    confirmation: list[str] = field(default_factory=list)

    @property
    def unanswered(self) -> list[FieldPlan]:
        return [f for f in self.fields if f.value is None]

    def text(self) -> str:
        answered = [f for f in self.fields if f.value is not None]
        lines = [f"{self.portal}, adapter version {self.version}", "",
                 "SEARCHES", f"  {self.search_url}", "",
                 "KEEPS A JOB ONLY WHEN", *(f"  {rule}" for rule in self.filters), "",
                 "FILLS IN"]
        lines += [f"  {f.question}: {f.value}   (from {f.source})" for f in answered] \
            or ["  nothing yet"]
        lines += ["", "CANNOT ANSWER YET"]
        lines += [f"  {f.question}{_consequence(f)}" for f in self.unanswered] \
            or ["  nothing: every known question has an answer"]
        lines += ["", "TO SEND, IT CLICKS", f"  {self.submit}", "",
                  "COUNTS AS APPLIED ONLY WHEN", *(f"  {rule}" for rule in self.confirmation)]
        return "\n".join(lines)


def _consequence(plan: FieldPlan) -> str:
    if not plan.required:
        return "   (optional, will be left blank)"
    if is_job_dependent(plan.question):
        return "   (the answer depends on the job, so jobs that ask this are skipped)"
    return ""


def describe_target(target: Json) -> str:
    first = target["candidates"][0]
    if first["by"] == "role":
        return f"the {first['role']} \"{first.get('name', '(any)')}\""
    return f"the element with {first['by']} \"{first['value']}\""


def _filters(criteria: Criteria) -> list[str]:
    rules = []
    if criteria.titles:
        rules.append(f"the title matches: {', '.join(criteria.titles)}")
    if criteria.skills:
        rules.append(f"it mentions enough of: {', '.join(criteria.skills)}")
    if criteria.locations:
        rules.append(f"it is remote or in: {', '.join(criteria.locations)}")
    if criteria.remote_preference == "remote":
        rules.append("it is not marked as on-site")
    if criteria.years_experience is not None:
        rules.append(f"it asks for no more than {criteria.years_experience + 1:g} years")
    if criteria.salary_floor and criteria.salary_currency:
        rules.append(f"a stated yearly salary reaches {criteria.salary_floor:g} "
                     f"{criteria.salary_currency}")
    if criteria.exclude_keywords:
        rules.append(f"it does not mention: {', '.join(criteria.exclude_keywords)}")
    return rules or ["(no criteria set: add job titles or skills, or nothing will match)"]


def _plan(item: Json, resolver: Resolver, store: Store) -> FieldPlan:
    """The resolver's order. Options are unknown until the live page, so they are not checked."""
    text = item["question"]
    question = Question(text, item["kind"], [], item.get("canonical"), item["required"])
    if is_job_dependent(text):
        return FieldPlan(text, item["kind"], item["required"])
    stored = store.any_answer_for(text)
    if stored is not None:
        return FieldPlan(text, item["kind"], item["required"], stored, "your answer")
    key = resolver.canonical_for(question)
    if key and key in resolver.profile:
        return FieldPlan(text, item["kind"], item["required"], resolver.profile[key],
                         f"profile: {BY_KEY[key].label}", key)
    return FieldPlan(text, item["kind"], item["required"], canonical=key)


def summarize(adapter: Json, store: Store, criteria: Criteria) -> AdapterSummary:
    resolver = Resolver(store)
    signals = [f"the address matches {s['regex']!r}" if s["type"] == "url"
               else f"{describe_target(s['target'])} shows text matching {s['regex']!r}"
               for s in adapter["verify"]["any_of"]]
    return AdapterSummary(
        portal=adapter["portal"], version=adapter["version"],
        search_url=adapter["search"]["url_template"], filters=_filters(criteria),
        fields=[_plan(item, resolver, store)
                for page in adapter["form"]["pages"] for item in page["fields"]],
        submit=describe_target(adapter["form"]["submit"]), confirmation=signals)
