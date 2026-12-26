"""Volume caps, pacing and portal-level blocks. Derived from SQLite, so a restart resets nothing."""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from .store import Store

DAY_S = 86_400.0
FOREVER = 9e12  # blocked until the user acts


@dataclass(frozen=True)
class CapPolicy:
    daily_cap: int = 25          # live submissions per rolling 24 h, per portal
    min_interval_s: float = 8.0  # between two job pages on one portal
    jitter_s: float = 3.0
    rate_limit_backoff_s: float = 1800.0  # doubles on each consecutive hit

    def __post_init__(self) -> None:
        if self.daily_cap < 0 or self.min_interval_s < 0 or self.jitter_s < 0:
            raise ValueError("caps and intervals must not be negative")


@dataclass
class RateLimiter:
    store: Store
    policy: CapPolicy = field(default_factory=CapPolicy)
    rng: random.Random = field(default_factory=random.Random)

    def _row(self, portal: str) -> dict[str, object]:
        db, user = self.store.db, self.store.user_id
        db.execute("INSERT OR IGNORE INTO portal_state (user_id, portal) VALUES (?,?)",
                   (user, portal))
        return dict(db.execute("SELECT * FROM portal_state WHERE user_id=? AND portal=?",
                               (user, portal)).fetchone())

    def remaining_today(self, portal: str) -> int:
        used = self.store.live_count_since(portal, self.store.clock() - DAY_S)
        return max(0, self.policy.daily_cap - used)

    def blocked(self, portal: str) -> str | None:
        row = self._row(portal)
        return str(row["block_reason"]) if row["blocked_until"] > self.store.clock() else None

    def wait_s(self, portal: str) -> float:
        elapsed = self.store.clock() - float(self._row(portal)["last_action_at"])  # type: ignore[arg-type]
        if elapsed >= self.policy.min_interval_s + self.policy.jitter_s:
            return 0.0
        return max(0.0, self.policy.min_interval_s
                   + self.rng.uniform(0, self.policy.jitter_s) - elapsed)

    def touch(self, portal: str) -> None:
        self._row(portal)
        self.store.db.execute(
            "UPDATE portal_state SET last_action_at=? WHERE user_id=? AND portal=?",
            (self.store.clock(), self.store.user_id, portal))

    def block_for_human(self, portal: str, reason: str) -> None:
        """Challenge or expired login: nothing runs until clear() is called by the user."""
        self._block(portal, FOREVER, reason, 0)

    def back_off(self, portal: str, reason: str = "rate_limited") -> float:
        count = int(self._row(portal)["block_count"]) + 1  # type: ignore[call-overload]
        delay = min(self.policy.rate_limit_backoff_s * 2 ** (count - 1), DAY_S)
        self._block(portal, self.store.clock() + delay, reason, count)
        return delay

    def clear(self, portal: str) -> None:
        self._block(portal, 0, "", 0)

    def _block(self, portal: str, until: float, reason: str, count: int) -> None:
        self._row(portal)
        self.store.db.execute(
            "UPDATE portal_state SET blocked_until=?, block_reason=?, block_count=? "
            "WHERE user_id=? AND portal=?", (until, reason, count, self.store.user_id, portal))
