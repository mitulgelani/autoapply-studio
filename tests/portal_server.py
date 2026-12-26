"""Local HTTP server imitating a job portal. It records what actually reaches it."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PAGES = Path(__file__).parent / "fixture_portal"

EXTRA_QUESTION = ('<p><label for="extra">What is your favourite testing tool? *</label>'
                  '<input id="extra" name="extra" required></p>')


@dataclass
class FixturePortal:
    # Switches that imitate the ways a real portal misbehaves.
    logged_in: bool = True
    submit_label: str = "Submit application"
    extra_question: bool = False
    captcha: bool = False
    confirm: bool = True
    submissions: list[dict[str, list[str]]] = field(default_factory=list)
    base_url: str = ""

    def render(self, name: str, job_id: str = "") -> str:
        account = '<nav id="account-menu">My account</nav>' if self.logged_in \
            else '<a id="login-link" href="/login">Log in</a>'
        values = {
            "account": account, "id": job_id, "submit_label": self.submit_label,
            "extra": EXTRA_QUESTION if self.extra_question else "",
            "captcha": '<div data-testid="captcha">Prove you are human</div>'
            if self.captcha else "",
            "banner": '<div role="status">Your application was sent to the employer</div>'
            if self.confirm else "<p>Welcome back</p>",
        }
        html = (PAGES / name).read_text(encoding="utf-8")
        for key, value in values.items():
            html = html.replace("{{" + key + "}}", value)
        return html

    def start(self) -> ThreadingHTTPServer:
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, html: str, status: int = 200) -> None:
                body = html.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                url = urlparse(self.path)
                job_id = parse_qs(url.query).get("id", [""])[0]
                pages = {"/search": "search.html", "/job": "job.html", "/done": "done.html"}
                if url.path in pages:
                    self._send(portal.render(pages[url.path], job_id))
                else:
                    self._send("not found", 404)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                form = parse_qs(self.rfile.read(length).decode("utf-8"))
                form["id"] = parse_qs(urlparse(self.path).query).get("id", [""])
                portal.submissions.append(form)
                self.send_response(303)
                self.send_header("Location", "/done")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
