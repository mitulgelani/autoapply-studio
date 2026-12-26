from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from packages.adapters.schema import AdapterInvalid
from packages.adapters.store import AdapterStore
from packages.synth.generator import AdapterGenerator, Capture, derive_url_template
from packages.synth.groq import GroqClient, LLMError
from packages.synth.interview import build_interview
from packages.synth.snapshot import TRUNCATED, private_values, render
from tests.fakes import LLM_REPLY, FakeGroq


def node(tag: str, text: str = "", children: Any = (), classes: Any = (),
         **attrs: str) -> dict[str, Any]:
    return {"t": tag, "x": text, "c": list(children), "k": list(classes), "a": attrs}


# -- snapshot -----------------------------------------------------------------------
def test_snapshot_folds_repeats_but_never_controls() -> None:
    cards = [node("li", f"Job {i}", classes=["card"]) for i in range(20)]
    inputs = [node("input", name=f"q{i}") for i in range(20)]
    text = render(node("body", children=[node("ul", children=cards),
                                         node("form", children=inputs)]), 5000)
    assert "(+17 similar)" in text
    assert all(f'name="q{i}"' in text for i in range(20))


def test_snapshot_redacts_identity() -> None:
    private = private_values({"full_name": "Ann Example", "email": "ann@example.com"})
    text = render(node("body", children=[
        node("p", "Hi Ann, write to other@mail.org or +91 98765 43210"),
        node("input", name="channel")]), 5000, private)
    assert "Ann" not in text and "other@mail.org" not in text and "98765" not in text
    assert 'name="channel"' in text


def test_snapshot_respects_its_budget() -> None:
    tree = node("body", children=[node("p", "word " * 30, id=f"p{'x' * i}") for i in range(80)]
                + [node("input", name=f"field_{i}") for i in range(200)])
    text = render(tree, 2000)
    assert len(text) <= 2000 and text.endswith(TRUNCATED)


# -- search URL ----------------------------------------------------------------------
def test_url_template_is_derived_without_a_model() -> None:
    assert derive_url_template("https://x.com/jobs?q=Python+Developer&l=Pune&page=1",
                               "python developer", "Pune") \
        == "https://x.com/jobs?q={query}&l={location}&page=1"
    with pytest.raises(ValueError):
        derive_url_template("https://x.com/jobs", "python")


# -- generation ------------------------------------------------------------------------
CAPTURES = [Capture("search", "http://127.0.0.1:1/search?q=python", "SEARCH SNAPSHOT"),
            Capture("job", "http://127.0.0.1:1/job?id=1", "JOB SNAPSHOT"),
            Capture("form", "http://127.0.0.1:1/job?id=1", "FORM SNAPSHOT")]


def test_generator_feeds_problems_back_and_saves(tmp_path: Path) -> None:
    bad = {k: v for k, v in LLM_REPLY.items() if k != "verify"}
    llm = FakeGroq(bad, {**LLM_REPLY, "allowed_hosts": ["evil.example"]})
    adapters = AdapterStore(tmp_path)
    adapter = AdapterGenerator(llm, adapters).generate(
        "fixture", ["127.0.0.1"], CAPTURES, "python")
    assert adapters.load("fixture") == adapter
    assert adapter["allowed_hosts"] == ["127.0.0.1"]  # not the model's decision
    assert adapter["search"]["url_template"] == "http://127.0.0.1:1/search?q={query}"
    assert "missing key 'verify'" in llm.calls[1][2]
    assert len(llm.calls[0][1]) + len(llm.calls[0][2]) < 10_000


def test_generator_gives_up_loudly(tmp_path: Path) -> None:
    adapters = AdapterStore(tmp_path)
    with pytest.raises(AdapterInvalid):
        AdapterGenerator(FakeGroq({}, {}, {}), adapters).generate(
            "fixture", ["127.0.0.1"], CAPTURES, "python")
    assert adapters.current_version("fixture") is None


# -- interview ---------------------------------------------------------------------------
def control(label: str, kind: str = "text", options: Any = ()) -> dict[str, Any]:
    return {"label": label, "kind": kind, "options": list(options), "required": True}


def test_interview_asks_only_what_is_missing_and_caches_mappings(store) -> None:
    controls = [control("Full name"), control("LinkedIn"),
                control("Where do you live right now?"),
                control("Years of React experience")]
    llm = FakeGroq({"mapping": {"0": "current_location", "1": "years_experience"}})
    items = build_interview(store, "fixture", controls, llm)
    assert [(i.prompt, i.canonical) for i in items] == [
        ("LinkedIn URL", "linkedin_url"),
        ("Current location (city)", "current_location"),
        ("Years of React experience", None)]  # the guard overruled the model
    assert [q["question"] for q in store.open_questions()] == ["Years of React experience"]
    build_interview(store, "fixture", controls, llm)  # a second model call would raise
    assert len(llm.calls) == 1


def test_interview_works_without_a_model(store) -> None:
    items = build_interview(store, "fixture", [control("Where do you live right now?")], None)
    assert [i.canonical for i in items] == [None]


# -- Groq client --------------------------------------------------------------------------
def reply(content: str) -> tuple[int, dict[str, str], bytes]:
    return 200, {}, json.dumps({
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}).encode()


def client(responses: list[Any], log: list[Any], sleeps: list[float]) -> GroqClient:
    def transport(url: str, headers: dict[str, str], body: bytes, timeout: float) -> Any:
        assert json.loads(body)["response_format"] == {"type": "json_object"}
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response
    return GroqClient("key", transport=transport, on_call=log.append, sleep=sleeps.append,
                      price_per_mtok=(1.0, 2.0))


def test_groq_retries_and_logs(store) -> None:
    log: list[Any] = []
    sleeps: list[float] = []
    groq = client([(429, {"retry-after": "7"}, b"slow down"), OSError("reset"),
                   reply("not json"), reply('{"ok": 1}')], log, sleeps)
    assert groq.complete_json("test", "s", "u") == {"ok": 1}
    assert sleeps == [7.0, 2.0, 4.0]
    assert [r["ok"] for r in log] == [False, False, False, True]
    assert log[-1]["cost_usd"] == pytest.approx(0.0012)
    store.log_llm_call(log[-1])


def test_groq_does_not_retry_a_bad_key() -> None:
    log: list[Any] = []
    with pytest.raises(LLMError, match="401"):
        client([(401, {}, b"bad key")], log, []).complete_json("test", "s", "u")
    assert len(log) == 1


def test_no_key_means_no_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert GroqClient.from_env() is None
