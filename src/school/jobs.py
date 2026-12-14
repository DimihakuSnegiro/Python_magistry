from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from .errors import AnalysisFailure
from .hash import stable_hash, submission_hash
from .models import AnalysisContext, AnalysisReport, Submission

JobStatus = Literal[
    "pending", "running", "succeeded", "failed", "cancelled", "timed_out"
]
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled", "timed_out"})


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class AnalysisJob:
    job_id: str
    idempotency_key: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str
    status: JobStatus
    attempt_no: int
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    cancel_requested: bool = False


def new_job(
    submission: Submission,
    analyzer_id: str,
    context: AnalysisContext,
    idempotency_key: str,
) -> AnalysisJob:
    if not idempotency_key.strip():
        raise AnalysisFailure("idempotency_key должен быть непустым")
    if submission.assignment_id != context.assignment.assignment_id:
        raise AnalysisFailure("Контекст относится к другому заданию")
    return AnalysisJob(
        str(uuid4()),
        idempotency_key,
        submission.submission_id,
        submission_hash(submission),
        analyzer_id,
        stable_hash(context.config_payload()),
        "pending",
        1,
        now(),
    )


def same_request(left: AnalysisJob, right: AnalysisJob) -> bool:
    return (left.submission_hash, left.analyzer_id, left.config_hash) == (
        right.submission_hash,
        right.analyzer_id,
        right.config_hash,
    )


def transition(
    job: AnalysisJob,
    status: JobStatus,
    error_code: str | None = None,
    error_message: str | None = None,
) -> AnalysisJob:
    if job.status == "pending":
        allowed = frozenset({"running", "cancelled", "failed"})
    elif job.status == "running":
        allowed = TERMINAL_STATUSES
    else:
        allowed = frozenset()
    if status not in allowed:
        raise AnalysisFailure(f"Недопустимый переход: {job.status} -> {status}")
    return replace(
        job,
        status=status,
        started_at=now() if status == "running" else job.started_at,
        finished_at=now() if status in TERMINAL_STATUSES else None,
        error_code=error_code,
        error_message=error_message,
    )


def check_result(job: AnalysisJob, report: AnalysisReport) -> None:
    if job.status != "running" or (
        job.submission_id,
        job.submission_hash,
        job.analyzer_id,
        job.config_hash,
    ) != (
        report.submission_id,
        report.submission_hash,
        report.analyzer_id,
        report.config_hash,
    ):
        raise AnalysisFailure("Результат не соответствует выполняемому заданию")
