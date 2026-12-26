"""Canonical profile fields and the keyword rules that map a portal question to one.

A wrong mapping sends a false statement to an employer, so the rules are biased towards
returning None ("ask the user") whenever a question is narrower than the stored fact.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class CanonicalField:
    key: str
    label: str
    kind: str  # text | longtext | number | list (commas) | lines (one per line) | file
    patterns: tuple[str, ...] = ()  # keyword rules, matched on the normalised question


FIELDS: tuple[CanonicalField, ...] = (
    CanonicalField("full_name", "Full name", "text", (r"^(your )?(full )?name$",)),
    CanonicalField("first_name", "First name", "text", (r"^(your )?(first|given) name$",)),
    CanonicalField("last_name", "Last name", "text", (r"^(your )?(last|family) name$", r"^surname$")),
    CanonicalField("email", "Email", "text", (r"^(your )?e ?mail( address| id)?$",)),
    CanonicalField(
        "phone", "Phone number", "text",
        (r"^(your )?(phone|mobile|contact|telephone)( phone)?( number| no)?$",),
    ),
    CanonicalField(
        "current_location", "Current location (city)", "text",
        (r"^(your )?(current )?(location|city)$", r"^where are you (currently )?(based|located)$"),
    ),
    CanonicalField(
        "years_experience", "Total years of professional experience", "number",
        (
            r"^(total )?(years of|years) (total |professional |work )*experience$",
            r"^total (work )?experience( in years)?$",
            r"^how many years of (total |professional |work )*experience do you have$",
        ),
    ),
    CanonicalField(
        "notice_period_days", "Notice period (days)", "number",
        (r"\bnotice period\b.*\bdays\b", r"^(what is )?(your )?(current )?notice period$"),
    ),
    CanonicalField(
        "salary_expectation", "Expected salary (yearly, in your salary currency)", "number",
        (
            r"^(what (is|are) )?(your )?(expected|desired) (annual |yearly )?(salary|ctc|compensation)$",
            r"^(what (is|are) )?(your )?(annual |yearly )?(salary|compensation) expectations?$",
        ),
    ),
    CanonicalField("salary_currency", "Salary currency (ISO code)", "text", (r"^salary currency$",)),
    CanonicalField("remote_preference", "Remote preference: remote, hybrid, onsite or any", "text"),
    CanonicalField(
        "linkedin_url", "LinkedIn URL", "text",
        (r"^(your )?linked ?in( profile)?( url| link)?$",),
    ),
    CanonicalField(
        "portfolio_url", "Portfolio or website URL", "text",
        (r"^(your )?(portfolio|website|personal website)( url| link)?$",),
    ),
    CanonicalField("github_url", "GitHub URL", "text", (r"^(your )?github( profile)?( url| link)?$",)),
    CanonicalField(
        "resume_path", "Path to your resume file", "file",
        (r"^(upload |attach )?(your )?(resume|cv|resume cv)$",),
    ),
    CanonicalField(
        "why_interested", "Why are you interested? (reusable paragraph)", "longtext",
        (
            r"^why (are you interested|do you want to work|would you like to work)\b.*",
            r"^what interests you about\b.*",
            r"^cover (letter|note)$",
        ),
    ),
    # Search and filter criteria. Never typed into a form by a keyword rule.
    CanonicalField("target_titles", "Job titles you want", "list"),
    CanonicalField("target_locations", "Locations you accept", "list"),
    CanonicalField("skills", "Your skills", "list"),
    CanonicalField("exclude_keywords", "Never apply when a listing mentions", "list"),
    # Background read from the resume: shown and editable, never typed into a form.
    CanonicalField("past_titles", "Job titles you have held", "lines"),
    CanonicalField("work_history", "Work history (title | company | dates)", "lines"),
    CanonicalField("education", "Education", "lines"),
)

BY_KEY: dict[str, CanonicalField] = {f.key: f for f in FIELDS}

# Fields that may be used to answer a form question.
ANSWERABLE = frozenset(
    f.key for f in FIELDS
    if f.kind not in ("list", "lines")
)

# Units we do not convert. "Expected salary (LPA)" is not the stored yearly number.
_UNIT_QUALIFIER = re.compile(
    r"\b(lpa|lakhs?|lacs?|per (month|hour|day|week)|monthly|hourly|daily|weekly|weeks?|months?"
    r"|thousands?|usd|inr|eur|gbp|aed|sar|in k)\b|[$€£₹]"
)
# A question about *total* experience uses only these words. Any other word ("react",
# "relevant", "managing") narrows it, and the total would then be the wrong answer.
_TOTAL_EXPERIENCE_WORDS = frozenset(
    "how many much what is the number of years year total overall professional work working "
    "experience do you have in your please enter".split())

# The right answer to these depends on the job, so a stored answer must not be reused.
_JOB_DEPENDENT = re.compile(
    r"\b(authori[sz]ed|authori[sz]ation|sponsorship|visa|relocate|commute)\b.*"
    r"\b(this (job|role|position|country|location|office)|where (this|the) )"
)


def normalize_question(text: str) -> str:
    """Lower-case, drop required markers and punctuation. Keeps currency signs."""
    text = re.sub(r"\((required|optional)\)", " ", text.lower())
    text = re.sub(r"[^\w\s$€£₹+#]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def question_key(text: str, options: tuple[str, ...] | list[str] = ()) -> str:
    """Stable id for a question. Options are part of it: other choices, other question."""
    basis = normalize_question(text) + "|" + "|".join(sorted(o.strip().lower() for o in options))
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def is_job_dependent(text: str) -> bool:
    return bool(_JOB_DEPENDENT.search(normalize_question(text)))


def mapping_allowed(text: str, key: str) -> bool:
    """Guard applied to every mapping, including ones an LLM or an adapter proposes."""
    if key not in ANSWERABLE:
        return False
    normalised = normalize_question(text)
    if key == "salary_expectation":
        return not _UNIT_QUALIFIER.search(normalised) and "current" not in normalised.split()
    if key == "notice_period_days":
        return not re.search(r"\b(weeks?|months?)\b", normalised)
    if key == "years_experience":
        return set(normalised.split()) <= _TOTAL_EXPERIENCE_WORDS
    return True


def map_by_rules(text: str) -> str | None:
    normalised = normalize_question(text)
    for spec in FIELDS:
        if any(re.search(p, normalised) for p in spec.patterns) and mapping_allowed(text, spec.key):
            return spec.key
    return None


def coerce(key: str, value: object) -> object:
    """Validate a profile value. Raises ValueError instead of storing something odd."""
    if key not in BY_KEY:
        raise ValueError(f"unknown profile field: {key}")
    kind = BY_KEY[key].kind
    if kind == "number":
        try:
            number = float(str(value).replace(",", ""))
        except ValueError as exc:
            raise ValueError(f"{key} must be a number, got {value!r}") from exc
        if not 0 <= number < 1e12:
            raise ValueError(f"{key} is out of range: {value!r}")
        return int(number) if number == int(number) else number
    if kind in ("list", "lines"):
        separator = "," if kind == "list" else "\n"
        items = value.split(separator) if isinstance(value, str) else value
        if not isinstance(items, (list, tuple)):
            raise ValueError(f"{key} must be a list")
        return [str(i).strip() for i in items if str(i).strip()]
    text = str(value).strip()
    if not text:
        raise ValueError(f"{key} must not be empty")
    if key == "remote_preference" and text not in {"remote", "hybrid", "onsite", "any"}:
        raise ValueError("remote_preference must be remote, hybrid, onsite or any")
    if key == "salary_currency":
        text = text.upper()
    return text
