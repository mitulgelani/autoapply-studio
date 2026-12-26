"""Turn the controls of a real application form into the questions the user must answer."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..adapters.schema import Json
from ..core.profile_schema import (BY_KEY, is_job_dependent, map_by_rules, mapping_allowed)
from ..core.resolver import NeedsAnswer, Question, Resolver
from ..core.store import Store
from . import prompts
from .llm import LLMClient, LLMError


@dataclass(frozen=True)
class InterviewItem:
    prompt: str                      # what to show the user
    canonical: str | None            # stored in the profile, or None for a portal question
    question: str
    kind: str
    options: list[str] = field(default_factory=list)


def classify_questions(store: Store, questions: list[str], llm: LLMClient | None) -> None:
    """Rules, then cache, then one batched model call. Results are cached, including 'none'."""
    unknown = []
    for text in dict.fromkeys(q for q in questions if q.strip()):
        if map_by_rules(text) or is_job_dependent(text) or store.cached_mapping(text)[0]:
            continue
        unknown.append(text)
    if not unknown or llm is None:
        return  # unmapped questions are simply put to the user
    try:
        reply = llm.complete_json("classify_questions", prompts.CLASSIFY_SYSTEM,
                                  prompts.classify_user(unknown))
    except LLMError as exc:
        store.event("", "classify_failed", str(exc))
        return
    mapping = reply.get("mapping")
    if not isinstance(mapping, dict):
        store.event("", "classify_failed", "reply has no mapping object")
        return
    for i, text in enumerate(unknown):
        if str(i) not in mapping:
            continue
        key = mapping[str(i)]
        # The same guard as at runtime: the model cannot widen what a field may answer.
        accepted = key if isinstance(key, str) and mapping_allowed(text, key) else None
        store.cache_mapping(text, accepted, "llm")


def build_interview(store: Store, portal: str, controls: list[Json],
                    llm: LLMClient | None = None) -> list[InterviewItem]:
    """Questions on this form that have no usable answer yet, and nothing else."""
    classify_questions(store, [c["label"] for c in controls], llm)
    resolver = Resolver(store)
    items: dict[str, InterviewItem] = {}
    for control in controls:
        question = Question(control["label"], control["kind"], control["options"],
                            required=control["required"])
        if not question.text.strip() or is_job_dependent(question.text):
            continue
        try:
            resolver.resolve(question)
            continue
        except NeedsAnswer as need:
            reason = need.reason
        key = resolver.canonical_for(question)
        if key and reason == f"profile_missing_{key}":
            item = InterviewItem(BY_KEY[key].label, key, question.text, BY_KEY[key].kind)
        else:  # no canonical field, or the stored value is not one of the options
            item = InterviewItem(question.text, None, question.text, question.kind,
                                 question.options)
            store.record_open_question(question.text, question.options, portal)
        items.setdefault(key if item.canonical else question.text, item)  # type: ignore[arg-type]
    return list(items.values())
