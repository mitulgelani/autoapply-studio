"""Canned adapter and a fake LLM client. No test touches the network beyond localhost."""
from __future__ import annotations

import copy
from typing import Any


def css(value: str) -> dict[str, Any]:
    return {"candidates": [{"by": "css", "value": value}]}


def role(kind: str, name: str) -> dict[str, Any]:
    return {"candidates": [{"by": "role", "role": kind, "name": name}]}


# What the LLM is expected to return: no portal, hosts, version or search URL.
LLM_REPLY: dict[str, Any] = {
    "session": {"logged_in": css("#account-menu"), "logged_out": css("#login-link")},
    "search": {},
    "listing": {
        "card": {"candidates": [{"by": "testid", "value": "job-card"}]},
        "job_key_regex": r"[?&]id=(\d+)",
        "fields": {"title": css("a.title"), "url": css("a.title"), "company": css(".company"),
                   "location": css(".location"), "summary": css(".summary")},
    },
    "job": {"ready": {"candidates": [{"by": "testid", "value": "job-title"}]},
            "description": css("#description")},
    "apply": {"steps": [{"action": "click", "target": role("button", "Apply now")}]},
    "form": {
        "root": role("dialog", "Application"),
        "submit": role("button", "Submit application"),
        "pages": [{"fields": [
            {"question": "Full name", "kind": "text", "required": True,
             "canonical": "full_name", "target": css("[name='fullname']")},
            {"question": "Notice period (days)", "kind": "number", "required": True,
             "canonical": "notice_period_days",
             "target": {"candidates": [{"by": "label", "value": "Notice period"}]}},
            {"question": "Do you have experience with Django?", "kind": "radio",
             "required": True, "canonical": None, "target": css("fieldset")},
            {"question": "Portfolio", "kind": "text", "required": False,
             "canonical": "portfolio_url", "target": css("[name='site']")},
        ]}],
    },
    "verify": {"timeout_ms": 1500, "any_of": [
        {"type": "text", "target": css("[role=status]"), "regex": "application was sent"}]},
}


def make_adapter(base_url: str = "http://127.0.0.1:1") -> dict[str, Any]:
    adapter = copy.deepcopy(LLM_REPLY)
    adapter.update(schema_version=1, portal="fixture", version=1, allowed_hosts=["127.0.0.1"])
    adapter["search"]["url_template"] = base_url + "/search?q={query}&l={location}"
    return adapter


class FakeGroq:
    """Returns queued replies in order and records every prompt it was given."""

    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str, str]] = []

    def complete_json(self, purpose: str, system: str, user: str) -> dict[str, Any]:
        self.calls.append((purpose, system, user))
        if not self.replies:
            raise AssertionError(f"unexpected LLM call: {purpose}")
        return copy.deepcopy(self.replies.pop(0))
