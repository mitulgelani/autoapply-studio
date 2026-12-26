"""Every way a job or a run can stop, each tied to one application status."""
from __future__ import annotations

from ..core.resolver import Question


class Stop(Exception):
    """Base. `status` is logged; `portal_wide` ends the run instead of just this job."""

    status = "failed_internal"
    portal_wide = False


class TargetNotFound(Stop):
    status = "failed_dom_changed"

    def __init__(self, path: str, tried: list[str]) -> None:
        super().__init__(f"{path}: no candidate matched ({'; '.join(tried)})")
        self.path = path


class ChallengeDetected(Stop):
    status = "skipped_challenge"
    portal_wide = True


class LoginExpired(Stop):
    status = "skipped_login_expired"
    portal_wide = True


class RateLimited(Stop):
    status = "skipped_rate_limited"
    portal_wide = True


class NetworkFailed(Stop):
    status = "failed_network"


class JobClosed(Stop):
    status = "skipped_job_closed"


class AlreadyApplied(Stop):
    status = "skipped_already_applied"


class OffSite(Stop):
    status = "skipped_external_site"


class FormRejected(Stop):
    status = "failed_form_rejected"


class FillMismatch(Stop):
    status = "failed_fill_mismatch"


class StaleConfirmation(Stop):
    """A confirmation signal is visible before submitting, so it could not prove anything."""

    status = "failed_verify_ambiguous"


class DryRunBlocked(Stop):
    status = "failed_dry_run_blocked"


class MissingAnswer(Stop):
    status = "skipped_needs_answer"

    def __init__(self, question: Question, reason: str) -> None:
        super().__init__(f"{reason}: {question.text!r}")
        self.question = question
