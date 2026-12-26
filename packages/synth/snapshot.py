"""Compact structural page snapshot for the LLM: roles, names and stable attributes only.

Never included: input values, scripts, styles, query-string values, generated class names.
Emails, long digit runs and known profile values are redacted before rendering.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from ..adapters.schema import looks_generated

SNAPSHOT_JS = r"""
() => {
  const SKIP = new Set(['SCRIPT','STYLE','NOSCRIPT','TEMPLATE','SVG','PATH','LINK','META',
                        'HEAD','IMG','VIDEO','CANVAS','BR','HR','OPTION']);
  const ATTRS = ['id','name','type','role','aria-label','aria-required','required',
                 'placeholder','data-testid','data-test','data-cy','for','href'];
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const shown = el => {
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden';
  };
  let budget = 6000;  // nodes; keeps a huge page from stalling the browser
  const walk = el => {
    if (budget-- <= 0 || SKIP.has(el.tagName.toUpperCase()) || !shown(el)) return null;
    const node = {t: el.tagName.toLowerCase(), a: {}, c: [], x: ''};
    for (const name of ATTRS) if (el.hasAttribute(name)) node.a[name] = el.getAttribute(name);
    node.k = Array.from(el.classList).slice(0, 4);
    if (el.tagName === 'SELECT')
      node.o = Array.from(el.options).slice(0, 12).map(o => clean(o.textContent));
    if (el.tagName !== 'TEXTAREA')  // its text content is a value
      node.x = clean(Array.from(el.childNodes).filter(n => n.nodeType === 3)
        .map(n => n.textContent).join(' ')).slice(0, 200);
    for (const child of el.children) {
      const item = walk(child);
      if (item) node.c.push(item);
    }
    return node;
  };
  return walk(document.body);
}
"""

TRUNCATED = "[snapshot truncated to fit the budget]"
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LONG_DIGITS = re.compile(r"\+?\d[\d\s().-]{7,}\d")
_BORING = {"div", "span", "section", "article", "main", "ul", "ol", "p", "b", "i", "strong", "em"}


def redact(text: str, private: Iterable[str]) -> str:
    text = _EMAIL.sub("<email>", text)
    for value in private:
        if len(value) >= 3:  # whole words only, so a user called Ann keeps "channel" intact
            text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", "<private>", text, flags=re.I)
    return text


def private_values(profile: dict[str, Any]) -> list[str]:
    """Identity strings a logged-in page is likely to show, longest first."""
    keys = ("full_name", "first_name", "last_name", "email", "phone", "linkedin_url",
            "github_url", "portfolio_url")
    values = {str(profile[k]) for k in keys if profile.get(k)}
    values |= set(str(profile.get("full_name", "")).split())
    return sorted((v for v in values if len(v) >= 3), key=len, reverse=True)


def _attrs(node: dict[str, Any]) -> str:
    parts = []
    for key, value in node["a"].items():
        if key == "id" and looks_generated(value):
            continue
        if key == "href":
            value = value.split("#")[0]
            # Keep parameter names (the job id is often one) but not their values.
            value = re.sub(r"=[^&]*", "=…", value)
        elif key in ("aria-label", "placeholder"):
            value = _LONG_DIGITS.sub("<number>", value)
        parts.append(f'{key}="{value[:80]}"' if value else key)
    parts += [f".{c}" for c in node.get("k", []) if not looks_generated(c) and len(c) < 30][:2]
    return f" [{' '.join(parts)}]" if parts else ""


def _signature(node: dict[str, Any]) -> tuple[Any, ...]:
    """Shape of a subtree, ignoring text: repeated cards share one signature."""
    return (node["t"], tuple(node.get("k", [])[:2]), tuple(sorted(node["a"].keys())),
            tuple(c["t"] for c in node["c"]))


def _render(node: dict[str, Any], depth: int, text: int, repeats: int, out: list[str]) -> None:
    # Digits are redacted in text only: ids and names must survive for selectors to work.
    attrs, own = _attrs(node), _LONG_DIGITS.sub("<number>", node["x"])[:text]
    if node["t"] in _BORING and not node["a"] and not own and len(node["c"]) == 1:
        _render(node["c"][0], depth, text, repeats, out)  # collapse layout wrappers
        return
    line = f"{' ' * depth}{node['t']}{attrs}"
    if own:
        line += f' "{own}"'
    if node.get("o"):
        line += " options=" + "|".join(o[:30] for o in node["o"])
    out.append(line)
    seen: dict[tuple[Any, ...], int] = {}
    folded = 0
    for child in node["c"]:
        if not _has_control(child):  # controls are never folded: every question matters
            signature = _signature(child)
            seen[signature] = seen.get(signature, 0) + 1
            if seen[signature] > repeats:
                folded += 1
                continue
        _render(child, depth + 1, text, repeats, out)
    if folded:
        out.append(f"{' ' * (depth + 1)}(+{folded} similar)")


def _has_control(node: dict[str, Any]) -> bool:
    return node["t"] in {"input", "select", "textarea"} or any(map(_has_control, node["c"]))


def render(tree: dict[str, Any] | None, budget: int, private: Iterable[str] = ()) -> str:
    """Render within `budget` characters, giving up text and repeats before structure."""
    if tree is None:
        return "(empty page)"
    private = list(private)
    result = ""
    for text, repeats in ((80, 3), (40, 2), (24, 1)):
        lines: list[str] = []
        _render(tree, 0, text, repeats, lines)
        result = redact("\n".join(lines), private)
        if len(result) <= budget:
            return result
    cut = result[: max(0, budget - len(TRUNCATED) - 1)]
    return cut.rsplit("\n", 1)[0] + "\n" + TRUNCATED


def snapshot(page: Any, budget: int, private: Iterable[str] = ()) -> str:
    return render(page.evaluate(SNAPSHOT_JS), budget, private)
