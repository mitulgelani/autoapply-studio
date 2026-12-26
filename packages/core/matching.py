"""Criteria builder and listing scorer. Pure functions, no LLM."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Seed lexicon used to pull skills out of resume text. The user edits the resulting list.
# Words that are also ordinary English ("go", "c", "r") are left out on purpose.
SKILL_LEXICON = (
    "python", "java", "javascript", "typescript", "react", "angular", "vue", "node.js", "django",
    "flask", "fastapi", "spring", "c++", "c#", ".net", "golang", "rust", "ruby", "php", "sql",
    "postgresql", "mysql", "mongodb", "redis", "kafka", "aws", "azure", "gcp", "docker",
    "kubernetes", "terraform", "linux", "graphql", "pandas", "pytorch", "tensorflow",
    "machine learning", "data analysis", "excel", "tableau", "power bi", "figma", "salesforce",
    "seo", "project management", "accounting",
)

_STOPWORDS = {"and", "or", "the", "of", "for", "a", "an", "in", "at", "to", "with", "senior",
              "junior", "lead", "staff", "principal", "sr", "jr"}


@dataclass(frozen=True)
class Listing:
    job_key: str
    title: str
    url: str
    company: str = ""
    location: str = ""
    salary: str = ""
    summary: str = ""

    @property
    def text(self) -> str:
        return " ".join((self.title, self.company, self.location, self.salary, self.summary))


@dataclass(frozen=True)
class Criteria:
    titles: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    remote_preference: str = "any"
    years_experience: float | None = None
    salary_floor: float | None = None
    salary_currency: str | None = None
    exclude_keywords: tuple[str, ...] = ()
    threshold: float = 0.5


@dataclass(frozen=True)
class Score:
    accepted: bool
    value: float
    reject_reason: str = ""
    notes: list[str] = field(default_factory=list)


def contains_term(text: str, term: str) -> bool:
    """Whole-term match that copes with 'C++' and '.NET' and keeps java out of javascript."""
    return re.search(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9+#])",
                     text.lower()) is not None


def skills_from_resume(text: str) -> list[str]:
    return [s for s in SKILL_LEXICON if contains_term(text, s)]


def build_criteria(profile: dict[str, Any], resume_text: str = "") -> Criteria:
    skills = list(profile.get("skills", []))
    known = {s.lower() for s in skills}
    skills += [s for s in skills_from_resume(resume_text) if s not in known]
    return Criteria(
        titles=tuple(profile.get("target_titles", [])),
        skills=tuple(skills),
        locations=tuple(profile.get("target_locations", [])),
        remote_preference=profile.get("remote_preference", "any"),
        years_experience=profile.get("years_experience"),
        salary_floor=profile.get("salary_expectation"),
        salary_currency=profile.get("salary_currency"),
        exclude_keywords=tuple(profile.get("exclude_keywords", [])),
    )


def required_years(text: str) -> int | None:
    """Highest minimum stated next to the word 'experience': '3-5 years' gives 3."""
    found = re.findall(
        r"(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?)?\s*(?:years?|yrs?)[^.\n]{0,40}?experience",
        text.lower())
    return max((int(n) for n in found), default=None)


def yearly_salary_max(text: str, currency: str) -> float | None:
    """Top of a yearly range in the given ISO currency. None when period or currency is unclear."""
    lowered = text.lower()
    if currency.lower() not in lowered or not re.search(r"year|annum|annual|yearly|p\.a", lowered):
        return None
    amounts = [float(n.replace(",", "")) * (1000 if k else 1)
               for n, k in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(k\b)?", lowered)]
    amounts = [a for a in amounts if a >= 1000]
    return max(amounts, default=None)


def _title_overlap(title: str, wanted: str) -> float:
    words = {w for w in re.findall(r"[a-z0-9+#.]+", wanted.lower()) if w not in _STOPWORDS}
    if not words:
        return 0.0
    return sum(contains_term(title, w) for w in words) / len(words)


def score_listing(listing: Listing, criteria: Criteria) -> Score:
    """Hard rejects first, then 0.6 title + 0.4 skills. Missing data never rejects."""
    for word in criteria.exclude_keywords:
        if contains_term(listing.text, word):
            return Score(False, 0.0, "excluded_keyword", [f"mentions {word!r}"])

    years = required_years(listing.text)
    if years is not None and criteria.years_experience is not None \
            and years > criteria.years_experience + 1:
        return Score(False, 0.0, "experience",
                     [f"asks for {years} years, profile has {criteria.years_experience}"])

    is_remote = contains_term(listing.location + " " + listing.title, "remote")
    if criteria.remote_preference == "remote" and listing.location and not is_remote:
        return Score(False, 0.0, "not_remote", [listing.location])
    if criteria.locations and listing.location and not is_remote and not any(
            contains_term(listing.location, place) for place in criteria.locations):
        return Score(False, 0.0, "location", [listing.location])

    if criteria.salary_floor and criteria.salary_currency and listing.salary:
        top = yearly_salary_max(listing.salary, criteria.salary_currency)
        if top is not None and top < criteria.salary_floor:
            return Score(False, 0.0, "salary", [f"tops out at {top:g}"])

    notes: list[str] = []
    title = max((_title_overlap(listing.title, t) for t in criteria.titles), default=0.0)
    hits = [s for s in criteria.skills if contains_term(listing.text, s)]
    skill = min(1.0, len(hits) / 3)  # three matching skills is a full skill score
    notes.append(f"title {title:.2f}, skills {', '.join(hits) or 'none'}")
    if criteria.titles and title == 0.0:
        return Score(False, 0.0, "title", notes)
    value = 0.6 * title + 0.4 * skill if criteria.titles else skill
    if value < criteria.threshold:
        return Score(False, value, "low_score", notes)
    return Score(True, value, "", notes)
