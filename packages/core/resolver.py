"""Turn a form question into an answer the user actually gave, or say that we have none."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .profile_schema import is_job_dependent, map_by_rules, mapping_allowed
from .store import Store


@dataclass(frozen=True)
class Question:
    text: str
    kind: str = "text"
    options: list[str] = field(default_factory=list)
    canonical: str | None = None  # proposed by the adapter
    required: bool = True


@dataclass(frozen=True)
class Answer:
    value: Any
    source: str  # "question" or "profile:<key>"


class NeedsAnswer(Exception):
    def __init__(self, question: Question, reason: str) -> None:
        super().__init__(f"{reason}: {question.text!r}")
        self.question = question
        self.reason = reason


class Resolver:
    """Order: exact stored answer, adapter mapping, cached mapping, keyword rule, else ask."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.profile = store.profile()

    def canonical_for(self, question: Question) -> str | None:
        if question.canonical and mapping_allowed(question.text, question.canonical):
            return question.canonical
        ruled = map_by_rules(question.text)
        if ruled:
            return ruled
        _, cached = self.store.cached_mapping(question.text)
        return cached if cached and mapping_allowed(question.text, cached) else None

    def resolve(self, question: Question) -> Answer:
        if not question.text.strip():
            raise NeedsAnswer(question, "unlabelled_field")
        if is_job_dependent(question.text):
            raise NeedsAnswer(question, "depends_on_the_job")
        stored = self.store.answer_for(question.text, question.options)
        if stored is not None:
            return Answer(self._fit(question, stored), "question")
        key = self.canonical_for(question)
        if key is None:
            raise NeedsAnswer(question, "unmapped_question")
        if key not in self.profile:
            raise NeedsAnswer(question, f"profile_missing_{key}")
        return Answer(self._fit(question, self.profile[key]), f"profile:{key}")

    @staticmethod
    def _fit(question: Question, value: Any) -> Any:
        """A choice must match an offered option exactly; the nearest option is a guess."""
        if question.kind == "checkbox":
            if isinstance(value, bool):
                return value
            if str(value).strip().lower() in {"yes", "true"}:
                return True
            if str(value).strip().lower() in {"no", "false"}:
                return False
            raise NeedsAnswer(question, "answer_is_not_yes_or_no")
        if question.kind in {"select", "radio"} or question.options:
            wanted = str(value).strip().lower()
            for option in question.options:
                if option.strip().lower() == wanted:
                    return option
            raise NeedsAnswer(question, "answer_not_among_options")
        return value
