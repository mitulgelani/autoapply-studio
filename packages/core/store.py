"""SQLite persistence: profile, answers, queue, application log, approvals, audit events.

One Store per thread. Every statement autocommits unless wrapped in `transaction()`.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .profile_schema import coerce, normalize_question, question_key
from .status import APPLIED, FREE_RETRY, RETRYABLE, UNKNOWN, check_status

SCHEMA_VERSION = 2  # 2: queue.company and queue.reason

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
  user_id TEXT NOT NULL, key TEXT NOT NULL, value_json TEXT NOT NULL, updated_at REAL NOT NULL,
  PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS question_answers (
  user_id TEXT NOT NULL, question_key TEXT NOT NULL, question TEXT NOT NULL,
  options_json TEXT NOT NULL DEFAULT '[]',
  value_json TEXT,                       -- NULL: asked by a portal, not answered yet
  portal TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL,
  PRIMARY KEY (user_id, question_key)
);
CREATE TABLE IF NOT EXISTS question_map (
  question_key TEXT PRIMARY KEY, question TEXT NOT NULL,
  canonical_key TEXT,                    -- NULL: classified as "no canonical field"
  source TEXT NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS queue (
  id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, portal TEXT NOT NULL, job_key TEXT NOT NULL,
  title TEXT NOT NULL, url TEXT NOT NULL, score REAL NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('queued','in_progress','deferred','done')),
  attempts INTEGER NOT NULL DEFAULT 0, last_status TEXT, updated_at REAL NOT NULL,
  company TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',  -- why it passed the filter
  UNIQUE (user_id, portal, job_key)
);
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, portal TEXT NOT NULL, job_key TEXT NOT NULL,
  job_title TEXT NOT NULL, job_url TEXT NOT NULL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('dry','live')),
  status TEXT NOT NULL CHECK (
    status IN ('applied','unknown') OR status GLOB 'skipped_?*' OR status GLOB 'failed_?*'),
  detail TEXT NOT NULL DEFAULT '', answers_hash TEXT NOT NULL DEFAULT '',
  adapter_version INTEGER NOT NULL, confirmation TEXT,
  -- COALESCE matters: SQLite treats a NULL check result as a pass.
  CHECK (status <> 'applied' OR (mode = 'live' AND length(COALESCE(confirmation, '')) > 0))
);
-- The double-apply guard: at most one live row per job that was, or may have been, sent.
CREATE UNIQUE INDEX IF NOT EXISTS one_live_application ON applications (user_id, portal, job_key)
  WHERE mode = 'live' AND status IN ('applied','unknown');
CREATE INDEX IF NOT EXISTS applications_time ON applications (user_id, portal, created_at);
CREATE TABLE IF NOT EXISTS dry_run_previews (
  id INTEGER PRIMARY KEY, application_id INTEGER NOT NULL REFERENCES applications(id),
  user_id TEXT NOT NULL, portal TEXT NOT NULL, critical_hash TEXT NOT NULL,
  answers_json TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS live_approvals (
  user_id TEXT NOT NULL, portal TEXT NOT NULL, critical_hash TEXT NOT NULL,
  approved_at REAL NOT NULL, PRIMARY KEY (user_id, portal, critical_hash)
);
CREATE TABLE IF NOT EXISTS portal_state (
  user_id TEXT NOT NULL, portal TEXT NOT NULL, last_action_at REAL NOT NULL DEFAULT 0,
  blocked_until REAL NOT NULL DEFAULT 0, block_reason TEXT NOT NULL DEFAULT '',
  block_count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, portal)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, portal TEXT NOT NULL, kind TEXT NOT NULL,
  detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_calls (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, purpose TEXT NOT NULL, model TEXT NOT NULL,
  ok INTEGER NOT NULL, latency_ms INTEGER NOT NULL, prompt_tokens INTEGER,
  completion_tokens INTEGER, cost_usd REAL, error TEXT NOT NULL DEFAULT ''
);
"""


class DuplicateApplication(Exception):
    """A live application for this job was already sent, or may have been."""


@dataclass(frozen=True)
class QueueItem:
    id: int
    portal: str
    job_key: str
    title: str
    url: str
    score: float
    attempts: int


def answers_hash(answers: dict[str, Any]) -> str:
    canonical = json.dumps(answers, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Store:
    MAX_ATTEMPTS = 3

    def __init__(self, path: str | Path, user_id: str = "local",
                 clock: Callable[[], float] = time.time) -> None:
        self.user_id = user_id
        self.clock = clock
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), isolation_level=None, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        found = self.db.execute("PRAGMA user_version").fetchone()[0]
        if found > SCHEMA_VERSION:
            self.db.close()
            raise RuntimeError(f"database is from a newer app version (schema {found})")
        self.db.executescript(SCHEMA)
        if found < 2:  # a version 1 file already has the table, without these columns
            with self.transaction():
                present = {r["name"] for r in self.db.execute("PRAGMA table_info(queue)")}
                for column in ("company", "reason"):
                    if column not in present:
                        self.db.execute(
                            f"ALTER TABLE queue ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # -- profile and answers -------------------------------------------------
    def set_profile(self, key: str, value: object) -> None:
        self.db.execute(
            "INSERT INTO profile VALUES (?,?,?,?) ON CONFLICT (user_id, key) DO UPDATE SET "
            "value_json=excluded.value_json, updated_at=excluded.updated_at",
            (self.user_id, key, json.dumps(coerce(key, value)), self.clock()),
        )

    def profile(self) -> dict[str, Any]:
        rows = self.db.execute(
            "SELECT key, value_json FROM profile WHERE user_id=?", (self.user_id,))
        return {r["key"]: json.loads(r["value_json"]) for r in rows}

    def set_answer(self, question: str, value: object, options: list[str] | None = None,
                   portal: str = "") -> None:
        options = options or []
        if options and str(value) not in options:
            raise ValueError(f"answer must be one of {options}")
        self.db.execute(
            "INSERT INTO question_answers VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT (user_id, question_key) DO UPDATE SET "
            "value_json=excluded.value_json, updated_at=excluded.updated_at",
            (self.user_id, question_key(question, options), question, json.dumps(options),
             json.dumps(value), portal, self.clock()),
        )

    def record_open_question(self, question: str, options: list[str], portal: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO question_answers VALUES (?,?,?,?,NULL,?,?)",
            (self.user_id, question_key(question, options), question, json.dumps(options),
             portal, self.clock()),
        )

    def open_questions(self) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT question, options_json, portal FROM question_answers "
            "WHERE user_id=? AND value_json IS NULL ORDER BY updated_at", (self.user_id,))
        return [{"question": r["question"], "options": json.loads(r["options_json"]),
                 "portal": r["portal"]} for r in rows]

    def any_answer_for(self, question: str) -> Any | None:
        """The stored answer whatever the options were. For display only, never for filling."""
        wanted = normalize_question(question)
        rows = self.db.execute(
            "SELECT question, value_json FROM question_answers "
            "WHERE user_id=? AND value_json IS NOT NULL ORDER BY updated_at DESC",
            (self.user_id,))
        return next((json.loads(r["value_json"]) for r in rows
                     if normalize_question(r["question"]) == wanted), None)

    def answer_for(self, question: str, options: list[str]) -> Any | None:
        row = self.db.execute(
            "SELECT value_json FROM question_answers WHERE user_id=? AND question_key=?",
            (self.user_id, question_key(question, options))).fetchone()
        return json.loads(row["value_json"]) if row and row["value_json"] is not None else None

    def cache_mapping(self, question: str, canonical: str | None, source: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO question_map VALUES (?,?,?,?,?)",
            (question_key(question), question, canonical, source, self.clock()))

    def cached_mapping(self, question: str) -> tuple[bool, str | None]:
        row = self.db.execute("SELECT canonical_key FROM question_map WHERE question_key=?",
                              (question_key(question),)).fetchone()
        return (row is not None, row["canonical_key"] if row else None)

    # -- queue ---------------------------------------------------------------
    def already_sent(self, portal: str, job_key: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM applications WHERE user_id=? AND portal=? AND job_key=? "
            "AND mode='live' AND status IN ('applied','unknown')",
            (self.user_id, portal, job_key)).fetchone() is not None

    def enqueue(self, portal: str, job_key: str, title: str, url: str, score: float,
                company: str = "", reason: str = "") -> bool:
        """True when the job is new. Known jobs, in any state, are left alone."""
        if self.already_sent(portal, job_key):
            return False
        cur = self.db.execute(
            "INSERT OR IGNORE INTO queue (user_id,portal,job_key,title,url,score,state,updated_at,"
            "company,reason) VALUES (?,?,?,?,?,?,'queued',?,?,?)",
            (self.user_id, portal, job_key, title, url, score, self.clock(), company, reason))
        return cur.rowcount == 1

    def claim(self, portal: str) -> QueueItem | None:
        with self.transaction():
            row = self.db.execute(
                "SELECT * FROM queue WHERE user_id=? AND portal=? AND state='queued' "
                "ORDER BY score DESC, id LIMIT 1", (self.user_id, portal)).fetchone()
            if row is None:
                return None
            self.db.execute("UPDATE queue SET state='in_progress', updated_at=? WHERE id=?",
                            (self.clock(), row["id"]))
        return QueueItem(row["id"], row["portal"], row["job_key"], row["title"], row["url"],
                         row["score"], row["attempts"])

    def release(self, item: QueueItem) -> None:
        """Put back a claimed job that was never opened."""
        self.db.execute("UPDATE queue SET state='queued', updated_at=? WHERE id=?",
                        (self.clock(), item.id))

    def finish(self, item: QueueItem, status: str) -> None:
        check_status(status)
        attempts = item.attempts + (0 if status in FREE_RETRY else 1)
        retry = status in RETRYABLE and attempts < self.MAX_ATTEMPTS
        self.db.execute(
            "UPDATE queue SET state=?, attempts=?, last_status=?, updated_at=? WHERE id=?",
            ("deferred" if retry else "done", attempts, status, self.clock(), item.id))

    def start_run(self, portal: str) -> int:
        """Crash recovery plus revival of deferred jobs. Returns how many were recovered.

        An in_progress job with a live row may have been sent: it is closed, never retried.
        Only one run per user and portal may be active; the browser profile lock ensures it.
        """
        with self.transaction():
            self.db.execute(
                "UPDATE queue SET state='done', last_status='unknown' WHERE user_id=? AND portal=? "
                "AND state<>'done' AND EXISTS (SELECT 1 FROM applications a "
                "WHERE a.user_id=queue.user_id AND a.portal=queue.portal "
                "AND a.job_key=queue.job_key AND a.mode='live' "
                "AND a.status IN ('applied','unknown'))", (self.user_id, portal))
            recovered = self.db.execute(
                "UPDATE queue SET state='queued' WHERE user_id=? AND portal=? "
                "AND state='in_progress'", (self.user_id, portal)).rowcount
            self.db.execute("UPDATE queue SET state='queued' WHERE user_id=? AND portal=? "
                            "AND state='deferred'", (self.user_id, portal))
        return recovered

    def queue_rows(self, portal: str | None = None) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT portal, job_key, title, company, reason, score, state, attempts, last_status "
            "FROM queue "
            "WHERE user_id=? AND (? IS NULL OR portal=?) ORDER BY id DESC LIMIT 500",
            (self.user_id, portal, portal))
        return [dict(r) for r in rows]

    # -- application log -----------------------------------------------------
    def log_application(self, *, portal: str, job_key: str, title: str, url: str, mode: str,
                        status: str, adapter_version: int, detail: str = "",
                        answers: dict[str, Any] | None = None) -> int:
        """Write a finished, not-sent outcome. Live submits use begin_live/resolve_live."""
        check_status(status)
        if status in (APPLIED, UNKNOWN):
            raise ValueError("applied/unknown are only written through begin_live/resolve_live")
        return self._insert(portal, job_key, title, url, mode, status, adapter_version, detail,
                            answers)

    def begin_live(self, *, portal: str, job_key: str, title: str, url: str,
                   adapter_version: int, answers: dict[str, Any]) -> int:
        """Write-ahead row, committed BEFORE the submit click.

        If the process dies between the click and the confirmation, this row stays 'unknown'
        and the unique index stops the job from ever being sent again.
        """
        try:
            return self._insert(portal, job_key, title, url, "live", UNKNOWN, adapter_version,
                                "submit started, no confirmation yet", answers)
        except sqlite3.IntegrityError as exc:
            raise DuplicateApplication(f"{portal}:{job_key}") from exc

    def resolve_live(self, row_id: int, status: str, *, detail: str = "",
                     confirmation: str | None = None) -> None:
        check_status(status)
        if status == APPLIED and not confirmation:
            raise ValueError("'applied' requires a confirmation signal from the page")
        self.db.execute(
            "UPDATE applications SET status=?, detail=?, confirmation=?, updated_at=? "
            "WHERE id=? AND mode='live' AND status='unknown'",
            (status, detail, confirmation, self.clock(), row_id))

    def _insert(self, portal: str, job_key: str, title: str, url: str, mode: str, status: str,
                version: int, detail: str, answers: dict[str, Any] | None) -> int:
        now = self.clock()
        cur = self.db.execute(
            "INSERT INTO applications (user_id,portal,job_key,job_title,job_url,created_at,"
            "updated_at,mode,status,detail,answers_hash,adapter_version) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.user_id, portal, job_key, title, url, now, now, mode, status, detail[:2000],
             answers_hash(answers) if answers else "", version))
        return int(cur.lastrowid or 0)

    def log_filtered(self, *, portal: str, job_key: str, title: str, url: str, mode: str,
                     reason: str, detail: str, adapter_version: int) -> None:
        """Log a listing the scorer rejected, once rather than on every search."""
        status = check_status(f"skipped_filter_{reason}")
        seen = self.db.execute(
            "SELECT 1 FROM applications WHERE user_id=? AND portal=? AND job_key=? AND status=?",
            (self.user_id, portal, job_key, status)).fetchone()
        if seen is None:
            self._insert(portal, job_key, title, url, mode, status, adapter_version, detail, None)

    def applications(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM applications WHERE user_id=? ORDER BY id DESC LIMIT ?",
                               (self.user_id, limit))
        return [dict(r) for r in rows]

    def live_count_since(self, portal: str, since: float) -> int:
        """Unknown counts towards the cap (it may have gone out) but never as applied."""
        return int(self.db.execute(
            "SELECT COUNT(*) FROM applications WHERE user_id=? AND portal=? AND mode='live' "
            "AND status IN ('applied','unknown') AND created_at>=?",
            (self.user_id, portal, since)).fetchone()[0])

    def ever_applied(self, portal: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM applications WHERE user_id=? AND portal=? AND status='applied'",
            (self.user_id, portal)).fetchone() is not None

    # -- dry-run review gate -------------------------------------------------
    def save_preview(self, application_id: int, portal: str, critical_hash: str,
                     answers: list[dict[str, Any]]) -> None:
        self.db.execute(
            "INSERT INTO dry_run_previews (application_id,user_id,portal,critical_hash,"
            "answers_json,created_at) VALUES (?,?,?,?,?,?)",
            (application_id, self.user_id, portal, critical_hash,
             json.dumps(answers, ensure_ascii=False), self.clock()))

    def previews(self, portal: str, critical_hash: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT p.answers_json, a.job_title, a.job_url, a.adapter_version, "
            "COALESCE(q.company,'') AS company, COALESCE(q.reason,'') AS reason, q.score "
            "FROM dry_run_previews p JOIN applications a ON a.id=p.application_id "
            "LEFT JOIN queue q ON q.user_id=a.user_id AND q.portal=a.portal "
            "AND q.job_key=a.job_key WHERE p.user_id=? AND p.portal=? AND p.critical_hash=? ORDER BY p.id DESC LIMIT 20",
            (self.user_id, portal, critical_hash))
        return [{**dict(r), "answers": json.loads(r["answers_json"])} for r in rows]

    def approve_live(self, portal: str, critical_hash: str) -> None:
        if not self.previews(portal, critical_hash):
            raise ValueError("this adapter version has no completed dry run to review")
        self.db.execute("INSERT OR REPLACE INTO live_approvals VALUES (?,?,?,?)",
                        (self.user_id, portal, critical_hash, self.clock()))

    def live_approved(self, portal: str, critical_hash: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM live_approvals WHERE user_id=? AND portal=? AND critical_hash=?",
            (self.user_id, portal, critical_hash)).fetchone() is not None

    # -- settings, events, LLM accounting --------------------------------------
    def set_setting(self, key: str, value: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))

    def setting(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value_json"]) if row else default

    def event(self, portal: str, kind: str, detail: str = "") -> None:
        self.db.execute("INSERT INTO events (at,portal,kind,detail) VALUES (?,?,?,?)",
                        (self.clock(), portal, kind, detail[:2000]))

    def events(self, limit: int = 200) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))]

    def log_llm_call(self, record: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO llm_calls (at,purpose,model,ok,latency_ms,prompt_tokens,"
            "completion_tokens,cost_usd,error) VALUES (?,?,?,?,?,?,?,?,?)",
            (self.clock(), record["purpose"], record["model"], int(record["ok"]),
             record["latency_ms"], record.get("prompt_tokens"), record.get("completion_tokens"),
             record.get("cost_usd"), record.get("error", "")[:500]))
