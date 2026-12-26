"""Adapter schema: validation, target lookup, candidate ranking and hashing.

An adapter is plain JSON. It can name elements and patterns; it cannot carry code, so a
model misled by text on a hostile page can at worst produce a wrong selector, which the
dry run shows, and never arbitrary behaviour.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any
from urllib.parse import urlparse

from ..core.portals import host_allowed
from ..core.profile_schema import ANSWERABLE

SCHEMA_VERSION = 1
CANDIDATE_KINDS = ("testid", "role", "label", "name", "placeholder", "css", "text", "xpath")
FIELD_KINDS = ("text", "textarea", "number", "select", "radio", "checkbox", "file")
STEP_ACTIONS = ("click", "wait_visible")
_SUBMIT_WORDS = re.compile(r"\b(submit|send)\b", re.I)

Json = dict[str, Any]


class AdapterInvalid(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


# -- ranking ----------------------------------------------------------------
_BASE_SCORE = {"testid": 100, "role": 90, "label": 88, "name": 80, "placeholder": 65,
               "css": 60, "text": 50, "xpath": 20}


def looks_generated(token: str) -> bool:
    """Heuristic for build-time ids and class names such as css-1x2y3z or sc-bdVaJa."""
    return bool(re.search(r"\d{4,}|^(css|sc|jsx|emotion)-|__[A-Za-z0-9]{5,}$|:r\w+:", token)
                or re.search(r"(?=[a-z]*\d)(?=\d*[a-z])[a-z0-9]{8,}", token)
                and len(re.findall(r"\d", token)) >= 3)


def stability(candidate: Json) -> int:
    score = _BASE_SCORE.get(candidate.get("by", ""), 0)
    value = str(candidate.get("value", ""))
    if candidate.get("by") == "role" and not candidate.get("name"):
        score -= 40
    if candidate.get("by") == "css":
        if re.search(r"\[(data-|name=|type=|aria-)", value):
            score += 10
        if "." in re.sub(r"\[[^\]]*\]", "", value):
            score -= 20  # depends on class names
    if re.search(r"nth-|\[\d+\]", value):
        score -= 30
    if any(looks_generated(t) for t in re.findall(r"[\w:-]+", value)):
        score -= 40
    return score


def rank_candidates(adapter: Json) -> Json:
    """Copy of the adapter with every candidate list ordered most stable first."""
    ranked = copy.deepcopy(adapter)
    for _, target in iter_targets(ranked):
        target["candidates"].sort(key=stability, reverse=True)
    return ranked


# -- walking ------------------------------------------------------------------
def iter_targets(node: Any, path: str = "") -> list[tuple[str, Json]]:
    """Every {"candidates": [...]} object, with a dotted path such as form.pages.0.next."""
    found: list[tuple[str, Json]] = []
    if isinstance(node, dict):
        if isinstance(node.get("candidates"), list):
            return [(path, node)]
        children = node.items()
    elif isinstance(node, list):
        children = ((str(i), v) for i, v in enumerate(node))  # type: ignore[assignment]
    else:
        return found
    for key, value in children:
        found += iter_targets(value, f"{path}.{key}" if path else str(key))
    return found


def get_target(adapter: Json, path: str) -> Json:
    for found, target in iter_targets(adapter):
        if found == path:
            return target
    raise KeyError(path)


def approval_hash(adapter: Json) -> str:
    """Identity of one adapter version. Live approval is bound to it.

    Any change, by a repair, a new version or a hand edit of the file, gives another hash and
    so sends the user back to a dry run. Only the free-text note does not count.
    """
    parts = {k: v for k, v in adapter.items() if k != "note"}
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()[:32]


# -- validation -----------------------------------------------------------------
class _Check:
    def __init__(self) -> None:
        self.problems: list[str] = []

    def fail(self, path: str, message: str) -> None:
        self.problems.append(f"{path}: {message}")

    def obj(self, node: Any, path: str, required: set[str], optional: set[str] = frozenset()) -> Json:  # type: ignore[assignment]
        if not isinstance(node, dict):
            self.fail(path, "must be an object")
            return {}
        for key in sorted(required - node.keys()):
            self.fail(path, f"missing key '{key}'")
        for key in sorted(node.keys() - required - optional):
            self.fail(path, f"unknown key '{key}'")
        return node

    def items(self, node: Any, path: str, *, allow_empty: bool = True) -> list[Any]:
        if not isinstance(node, list):
            self.fail(path, "must be a list")
            return []
        if not node and not allow_empty:
            self.fail(path, "must not be empty")
        return node

    def text(self, node: Any, path: str) -> str:
        if not isinstance(node, str) or not node.strip():
            self.fail(path, "must be a non-empty string")
            return ""
        return node

    def regex(self, node: Any, path: str, *, group: bool = False) -> None:
        value = self.text(node, path)
        if not value:
            return
        try:
            compiled = re.compile(value)
        except re.error as exc:
            self.fail(path, f"invalid regex: {exc}")
            return
        if group and compiled.groups < 1:
            self.fail(path, "regex needs one capture group")
        if not group and compiled.search(""):
            self.fail(path, "regex matches the empty string, so it proves nothing")

    def target(self, node: Any, path: str) -> None:
        node = self.obj(node, path, {"candidates"})
        for i, cand in enumerate(self.items(node.get("candidates", []), f"{path}.candidates",
                                            allow_empty=False)):
            here = f"{path}.candidates.{i}"
            if not isinstance(cand, dict) or cand.get("by") not in CANDIDATE_KINDS:
                self.fail(here, f"'by' must be one of {', '.join(CANDIDATE_KINDS)}")
            elif cand["by"] == "role":
                self.obj(cand, here, {"by", "role"}, {"name"})
                self.text(cand.get("role"), f"{here}.role")
                if "name" in cand:
                    self.text(cand["name"], f"{here}.name")
            else:
                self.obj(cand, here, {"by", "value"})
                self.text(cand.get("value"), f"{here}.value")

    def targets(self, node: Any, path: str) -> None:
        for i, target in enumerate(self.items(node, path)):
            self.target(target, f"{path}.{i}")


def validate(adapter: Any) -> Json:
    """Return the adapter unchanged, or raise AdapterInvalid listing every problem."""
    c = _Check()
    root = c.obj(adapter, "adapter", {
        "schema_version", "portal", "version", "allowed_hosts", "session", "search", "listing",
        "job", "apply", "form", "verify"}, {"parent_version", "note"})
    if not root:
        raise AdapterInvalid(c.problems)
    if root.get("schema_version") != SCHEMA_VERSION:
        c.fail("schema_version", f"must be {SCHEMA_VERSION}")
    if not re.fullmatch(r"[a-z0-9_-]{1,40}", str(root.get("portal", ""))):
        c.fail("portal", "must match [a-z0-9_-]{1,40}")
    if type(root.get("version")) is not int or root["version"] < 1:
        c.fail("version", "must be an integer >= 1")
    hosts = c.items(root.get("allowed_hosts"), "allowed_hosts", allow_empty=False)
    for i, host in enumerate(hosts):
        if not isinstance(host, str) or not re.fullmatch(r"[a-z0-9.-]+", host) \
                or ("." not in host and host != "localhost"):
            c.fail(f"allowed_hosts.{i}", "must be a bare lower-case host name")

    session = c.obj(root.get("session"), "session", {"logged_in"}, {"logged_out"})
    c.target(session.get("logged_in"), "session.logged_in")
    if "logged_out" in session:
        c.target(session["logged_out"], "session.logged_out")

    search = c.obj(root.get("search"), "search", {"url_template"},
                   {"no_results", "next_page", "max_pages"})
    url = c.text(search.get("url_template"), "search.url_template")
    if url:
        if "{query}" not in url:
            c.fail("search.url_template", "must contain {query}")
        if set(re.findall(r"\{(.*?)\}", url)) - {"query", "location"}:
            c.fail("search.url_template", "only {query} and {location} are allowed")
        if not host_allowed(url, [h for h in hosts if isinstance(h, str)]):
            c.fail("search.url_template", "host is not in allowed_hosts")
        if "{" in urlparse(url).netloc:
            c.fail("search.url_template", "placeholders are not allowed in the host")
    for key in ("no_results", "next_page"):
        if key in search:
            c.target(search[key], f"search.{key}")
    pages = search.get("max_pages", 1)
    if type(pages) is not int or not 1 <= pages <= 20:
        c.fail("search.max_pages", "must be an integer from 1 to 20")

    listing = c.obj(root.get("listing"), "listing", {"card", "fields", "job_key_regex"})
    c.target(listing.get("card"), "listing.card")
    c.regex(listing.get("job_key_regex"), "listing.job_key_regex", group=True)
    fields = c.obj(listing.get("fields"), "listing.fields", {"title", "url"},
                   {"company", "location", "salary", "summary"})
    for name, spec in fields.items():
        c.target(spec, f"listing.fields.{name}")

    job = c.obj(root.get("job"), "job", {"ready"}, {"description", "closed", "already_applied"})
    c.target(job.get("ready"), "job.ready")
    for key in ("description", "closed", "already_applied"):
        if key in job:
            c.target(job[key], f"job.{key}")

    apply = c.obj(root.get("apply"), "apply", {"steps"}, {"dry_run_allow_requests"})
    for i, step in enumerate(c.items(apply.get("steps"), "apply.steps")):
        here = f"apply.steps.{i}"
        step = c.obj(step, here, {"action", "target"})
        if step.get("action") not in STEP_ACTIONS:
            c.fail(f"{here}.action", f"must be one of {', '.join(STEP_ACTIONS)}")
        c.target(step.get("target"), f"{here}.target")
        if step.get("action") == "click" and _SUBMIT_WORDS.search(json.dumps(step)):
            c.fail(here, "an apply step must not click a submit/send control")
    for i, pattern in enumerate(c.items(apply.get("dry_run_allow_requests", []),
                                        "apply.dry_run_allow_requests")):
        c.regex(pattern, f"apply.dry_run_allow_requests.{i}")

    form = c.obj(root.get("form"), "form", {"root", "pages", "submit"}, {"errors"})
    c.target(form.get("root"), "form.root")
    c.target(form.get("submit"), "form.submit")
    if "errors" in form:
        c.target(form["errors"], "form.errors")
    form_pages = c.items(form.get("pages"), "form.pages", allow_empty=False)
    for p, page in enumerate(form_pages):
        here = f"form.pages.{p}"
        page = c.obj(page, here, {"fields"}, {"next"})
        last = p == len(form_pages) - 1
        if last and "next" in page:
            c.fail(here, "the last page uses form.submit, not 'next'")
        if not last and "next" not in page:
            c.fail(here, "every page but the last needs 'next'")
        if "next" in page:
            c.target(page["next"], f"{here}.next")
            if _SUBMIT_WORDS.search(json.dumps(page["next"])):
                c.fail(f"{here}.next", "must not be a submit/send control")
        for i, item in enumerate(c.items(page.get("fields"), f"{here}.fields")):
            at = f"{here}.fields.{i}"
            item = c.obj(item, at, {"question", "kind", "required", "target"},
                         {"canonical", "always_present"})
            c.text(item.get("question"), f"{at}.question")
            if item.get("kind") not in FIELD_KINDS:
                c.fail(f"{at}.kind", f"must be one of {', '.join(FIELD_KINDS)}")
            for flag in ("required", "always_present"):
                if flag in item and not isinstance(item[flag], bool):
                    c.fail(f"{at}.{flag}", "must be true or false")
            canonical = item.get("canonical")
            if canonical is not None and (
                    not isinstance(canonical, str) or canonical not in ANSWERABLE):
                c.fail(f"{at}.canonical", "is not a canonical profile field")
            c.target(item.get("target"), f"{at}.target")

    verify = c.obj(root.get("verify"), "verify", {"any_of"}, {"timeout_ms"})
    timeout = verify.get("timeout_ms", 10_000)
    if type(timeout) is not int or not 500 <= timeout <= 60_000:
        c.fail("verify.timeout_ms", "must be an integer from 500 to 60000")
    for i, signal in enumerate(c.items(verify.get("any_of"), "verify.any_of", allow_empty=False)):
        here = f"verify.any_of.{i}"
        kind = signal.get("type") if isinstance(signal, dict) else None
        if kind == "url":
            c.obj(signal, here, {"type", "regex"})
        elif kind == "text":
            c.obj(signal, here, {"type", "regex", "target"})
            c.target(signal.get("target"), f"{here}.target")
        else:
            c.fail(f"{here}.type", "must be 'url' or 'text'")
            continue
        c.regex(signal.get("regex"), f"{here}.regex")

    if c.problems:
        raise AdapterInvalid(c.problems)
    return root
