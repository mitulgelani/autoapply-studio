#!/usr/bin/env python3
"""build.py — render the AutoApply Studio docs into a small static site."""
import pathlib, html, datetime
import markdown

ROOT = pathlib.Path(__file__).parent
SITE = ROOT / "site"
SITE.mkdir(exist_ok=True)

DOCS = [
    ("index", "Overview", "README.md"),
    ("architecture", "Architecture", "ARCHITECTURE.md"),
    ("decisions", "Decisions", "DECISIONS.md"),
    ("roadmap", "Roadmap", "ROADMAP.md"),
    ("brief", "Product brief", "BRIEF.md"),
]

CSS = """
:root{--bg:#0d1117;--card:#161b22;--line:#232b36;--fg:#e6edf3;--dim:#9aa7b4;--acc:#58a6ff;--ok:#3fb950}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.65 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif}
header{border-bottom:1px solid var(--line);padding:18px 24px;display:flex;gap:18px;align-items:center;flex-wrap:wrap;position:sticky;top:0;background:rgba(13,17,23,.94);backdrop-filter:blur(6px)}
header .brand{font-weight:700;letter-spacing:.3px}
header a{color:var(--dim);text-decoration:none;font-size:14px}
header a:hover,header a.on{color:var(--acc)}
main{max-width:900px;margin:0 auto;padding:32px 24px 80px}
h1{font-size:28px;margin:8px 0 18px;letter-spacing:-.2px}
h2{margin-top:34px;font-size:20px;border-bottom:1px solid var(--line);padding-bottom:6px}
h3{font-size:17px;margin-top:24px}
p,li{color:#d6dee7}
a{color:var(--acc)}
code{background:#1f2630;padding:.12em .38em;border-radius:4px;font-size:.9em}
pre{background:#11161d;border:1px solid var(--line);border-radius:8px;padding:14px 16px;overflow:auto}
pre code{background:none;padding:0;font-size:13px;line-height:1.5}
table{border-collapse:collapse;width:100%;margin:16px 0;font-size:14.5px}
th,td{border:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}
th{background:#1b222c}
blockquote{border-left:3px solid var(--acc);margin:16px 0;padding:6px 16px;color:var(--dim);background:#121820}
.badge{display:inline-block;border:1px solid var(--ok);color:var(--ok);border-radius:999px;padding:2px 10px;font-size:12.5px;margin-right:8px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin:22px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px}
.card h3{margin:0 0 6px;font-size:15px}
.card p{margin:0;font-size:14px;color:var(--dim)}
footer{border-top:1px solid var(--line);padding:18px 24px;color:var(--dim);font-size:13px;text-align:center}
"""

NAV = "".join(
    f'<a href="{slug}.html" class="{{on}}">{title}</a>' for slug, title, _ in DOCS
)

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>{title} — AutoApply Studio</title>
<style>{css}</style></head>
<body>
<header><span class="brand">AutoApply Studio</span>{nav}</header>
<main>{body}</main>
<footer>Built {when} · docs from the repo at /opt/data/autoapply-studio</footer>
</body></html>
"""


def convert(md_text: str) -> str:
    return markdown.markdown(
        md_text,
        extensions=["tables", "fenced_code", "sane_lists", "toc"],
    )


def main() -> None:
    when = datetime.date.today().isoformat()
    for slug, title, fname in DOCS:
        src = ROOT / fname
        if not src.exists():
            continue
        body = convert(src.read_text())
        if slug == "index":
            body = body.replace(
                "This repository holds the design and a Python skeleton.",
                "Design, decisions and a tested Python skeleton.",
            )
            cards = """
<div class="cards">
  <div class="card"><h3>One AI call per portal</h3><p>The model reads the live DOM once and emits a JSON adapter. Every later application runs that adapter with no model in the loop.</p></div>
  <div class="card"><h3>Dry run first</h3><p>The first run fills but never submits. You review exactly what would be sent, then approve live mode for that adapter.</p></div>
  <div class="card"><h3>Honest statuses</h3><p>applied only when a confirmation signal is seen. Otherwise unknown — logged, never counted, never retried blindly.</p></div>
</div>
<p><span class="badge">85 passed</span><span class="badge">1 skipped</span> pytest on Linux with Playwright Chromium, against a local fixture portal. No real portal tried yet.</p>
"""
            marker = "<h2>"
            i = body.find(marker)
            body = (body[:i] + cards + body[i:]) if i > 0 else body + cards
        nav = NAV.replace("{on}", "") if False else NAV
        nav_html = NAV
        for s2, _, _ in DOCS:
            nav_html = nav_html.replace(f'href="{s2}.html" class="{{on}}"',
                                        f'href="{s2}.html" class="{"on" if s2 == slug else ""}"')
        out = PAGE.format(title=title, css=CSS, nav=nav_html, body=body, when=when)
        (SITE / f"{slug}.html").write_text(out)
        if slug == "index":
            (SITE / "index.html").write_text(out)
    (SITE / "CNAME").write_text("autoapply-studio.surge.sh\n")
    print("built", len(list(SITE.glob('*.html'))), "pages in", SITE)


if __name__ == "__main__":
    main()
