"""The only application statuses that exist."""
from __future__ import annotations

import re

APPLIED = "applied"
UNKNOWN = "unknown"

_VALID = re.compile(r"^(applied|unknown|(skipped|failed)_[a-z0-9_]+)$")

# The job was not dealt with; a later run may try it again.
RETRYABLE = frozenset({
    "skipped_dry_run",
    "skipped_needs_answer",
    "skipped_login_expired",
    "skipped_challenge",
    "skipped_rate_limited",
    "failed_network",
    "failed_dom_changed",
    "failed_dry_run_blocked",
})

# Outcomes that say nothing about the job itself, so they do not use up a retry.
FREE_RETRY = frozenset({
    "skipped_dry_run",
    "skipped_needs_answer",
    "skipped_login_expired",
    "skipped_challenge",
    "skipped_rate_limited",
})


def check_status(status: str) -> str:
    if not _VALID.match(status):
        raise ValueError(f"invalid application status: {status!r}")
    return status
