from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from packages.adapters.schema import (AdapterInvalid, approval_hash, get_target, iter_targets,
                                      stability, validate)
from packages.adapters.store import AdapterStore
from tests.fakes import css, make_adapter, role


def test_canned_adapter_is_valid() -> None:
    adapter = make_adapter()
    assert validate(adapter) is adapter


def _edit(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def apply(adapter: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        node: Any = adapter
        for part in parents:
            node = node[int(part)] if isinstance(node, list) else node[part]
        node[last] = value
    return apply


@pytest.mark.parametrize("change, expected", [
    (_edit("search.url_template", "https://evil.example/?q={query}"), "not in allowed_hosts"),
    (_edit("search.url_template", "http://127.0.0.1/jobs"), "must contain {query}"),
    (_edit("listing.job_key_regex", r"id=\d+"), "capture group"),
    (_edit("listing.job_key_regex", "("), "invalid regex"),
    (_edit("verify.any_of", []), "must not be empty"),
    (_edit("verify.any_of", [{"type": "url", "regex": ".*"}]), "matches the empty string"),
    (_edit("apply.steps", [{"action": "click", "target": role("button", "Submit application")}]),
     "must not click a submit"),
    (_edit("apply.steps", [{"action": "eval", "target": css("a")}]), "must be one of"),
    (_edit("form.pages", [{"fields": [], "next": css("a")}]), "last page"),
    (_edit("script", "alert(1)"), "unknown key 'script'"),
    (_edit("form.submit", {"candidates": []}), "must not be empty"),
])
def test_validator_rejects(change: Callable[[dict[str, Any]], None], expected: str) -> None:
    adapter = make_adapter()
    change(adapter)
    with pytest.raises(AdapterInvalid) as caught:
        validate(adapter)
    assert expected in str(caught.value)


@pytest.mark.parametrize("junk", [None, [], "x", {}, {"form": 3}])
def test_validator_survives_junk(junk: Any) -> None:
    with pytest.raises(AdapterInvalid):
        validate(junk)


def test_target_paths() -> None:
    adapter = make_adapter()
    assert "form.pages.0.fields.0.target" in dict(iter_targets(adapter))
    assert get_target(adapter, "form.submit") is adapter["form"]["submit"]


def test_stability_prefers_durable_selectors() -> None:
    testid = {"by": "testid", "value": "job-card"}
    named = {"by": "role", "role": "button", "name": "Apply"}
    hashed = {"by": "css", "value": ".css-1x2y3z4k"}
    positional = {"by": "xpath", "value": "//div[3]/a[2]"}
    assert stability(testid) > stability(named) > stability(hashed)
    assert stability(named) > stability(positional)


def test_any_change_revokes_approval() -> None:
    base = approval_hash(make_adapter())
    search, form, version, note = (make_adapter() for _ in range(4))
    search["listing"]["card"] = css("li.other")
    form["form"]["submit"] = css("button.other")
    version["version"] = 2
    note["note"] = "only a comment"
    assert len({base, *map(approval_hash, (search, form, version))}) == 4
    assert approval_hash(note) == base


def test_store_versions_ranks_and_rolls_back(tmp_path: Path) -> None:
    adapters = AdapterStore(tmp_path)
    draft = make_adapter()
    draft["form"]["submit"] = {"candidates": [
        {"by": "css", "value": ".btn"}, {"by": "testid", "value": "send"}]}
    first = adapters.save(draft)
    second = adapters.save(first)
    assert first["form"]["submit"]["candidates"][0]["by"] == "testid"
    assert (first["version"], second["version"], second["parent_version"]) == (1, 2, 1)
    assert adapters.load("fixture") == second
    adapters.rollback("fixture", 1)
    assert adapters.load("fixture") == first
    assert adapters.save(first)["version"] == 3


def test_broken_hand_edit_is_reported(tmp_path: Path) -> None:
    adapters = AdapterStore(tmp_path)
    saved = adapters.save(make_adapter())
    path = adapters.path("fixture", 1)
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(AdapterInvalid, match="not valid JSON"):
        adapters.load("fixture")
    path.write_text(json.dumps({**saved, "version": 9}), encoding="utf-8")
    with pytest.raises(AdapterInvalid, match="do not match"):
        adapters.load("fixture")
    with pytest.raises(ValueError):
        adapters.load("../outside")
