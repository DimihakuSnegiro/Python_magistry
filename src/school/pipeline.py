import asyncio
import math
import os
from time import perf_counter
from uuid import uuid4

from .application import build_application
from .errors import AnalysisFailure, InvalidReportFailure
from .execution import AnalysisAdapter, ProcessAnalysisAdapter
from .jobs import TERMINAL_STATUSES, AnalysisJob, JobStatus, new_job
from .journal import JobPlan, SQLiteJournal
from .models import AnalysisContext
from .plugins import load_plugins
from .reliability import RetryPolicy, classify_error
from .reports import validate_report


class ReliablePipeline:
    """Последовательный возобновляемый конвейер с ограниченными повторами."""

    def __init__(self, repository: SQLiteJournal) -> None:
        self.repository = repository

    def submit(
        self,
        submission_id: str,
        analyzer_id: str,
        context: AnalysisContext,
        key: str,
        *,
        policy: RetryPolicy = RetryPolicy(),
        plugins: tuple[str, ...] = (),
        timeout: float = 10,
        correlation_id: str | None = None,
    ) -> AnalysisJob:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Тайм-аут должен быть конечным положительным числом")
        registry = build_application().registry
        load_plugins(registry, plugins)
        analyzer = registry.create(analyzer_id)
        submission = self.repository.get(submission_id)
        if submission is None:
            raise AnalysisFailure("Сдача не найдена")
        plan = JobPlan(
            context,
            policy,
            plugins,
            analyzer.analyzer_version,
            timeout,
            correlation_id or str(uuid4()),
        )
        return self.repository.plan_job(
            new_job(submission, analyzer_id, context, key), plan
        )

    async def run(
        self,
        *,
        adapter: AnalysisAdapter | None = None,
        crash_at: str | None = None,
    ) -> None:
        self.repository.recover()
        for job in self.repository.planned_jobs():
            if job.status in TERMINAL_STATUSES:
                continue
            plan = self.repository.get_plan(job.job_id)
            if plan is None:
                raise AnalysisFailure("Нет сохранённого плана анализа")
            attempts = self.repository.attempts(job.job_id)
            if job.cancel_requested:
                self.repository.change_status(job.job_id, "cancelled", "cancelled")
                continue
            if len(attempts) >= plan.policy.max_attempts:
                self.repository.change_status(
                    job.job_id, "failed", "attempts_exhausted"
                )
                continue
            if attempts:
                await asyncio.sleep(plan.policy.delay(len(attempts)))
            await self._run_job(job, plan, adapter, crash_at)

    async def _run_job(
        self,
        job: AnalysisJob,
        plan: JobPlan,
        adapter: AnalysisAdapter | None,
        crash_at: str | None,
    ) -> None:
        while True:
            if self.repository.get_job(job.job_id).cancel_requested:
                self.repository.change_status(job.job_id, "cancelled", "cancelled")
                return
            attempt = self.repository.start_attempt(job.job_id)
            started = perf_counter()
            try:
                submission = self.repository.get(job.submission_id)
                if submission is None:
                    raise AnalysisFailure("Сдача не найдена")
                selected = (
                    adapter
                    if adapter is not None
                    else ProcessAnalysisAdapter(plan.plugins)
                )
                async with asyncio.timeout(plan.timeout):
                    report = await selected.run(
                        submission, job.analyzer_id, plan.context
                    )
                try:
                    validate_report(report, submission, plan.context)
                except AnalysisFailure:
                    raise InvalidReportFailure("Неверная структура отчёта") from None
                if (report.analyzer_id, report.analyzer_version) != (
                    job.analyzer_id,
                    plan.analyzer_version,
                ):
                    raise InvalidReportFailure("Изменилась версия анализатора")
                if crash_at == "after-compute":
                    os._exit(86)
                self.repository.complete_attempt(
                    attempt, report, (perf_counter() - started) * 1000
                )
                if crash_at == "after-save":
                    os._exit(87)
                return
            except asyncio.CancelledError:
                self.repository.finish_attempt(
                    attempt,
                    "cancelled",
                    (perf_counter() - started) * 1000,
                    "cancelled",
                    "cancelled",
                )
                raise
            except Exception as error:
                code, retryable = classify_error(error)
                cancelled = self.repository.get_job(job.job_id).cancel_requested
                retry = (
                    retryable
                    and attempt.attempt_no < plan.policy.max_attempts
                    and not cancelled
                )
                status: JobStatus = (
                    "cancelled"
                    if cancelled
                    else "timed_out"
                    if code == "timeout"
                    else "failed"
                )
                self.repository.finish_attempt(
                    attempt,
                    status,
                    (perf_counter() - started) * 1000,
                    "cancelled" if cancelled else code,
                    None if retry else status,
                )
                if not retry:
                    return
            await asyncio.sleep(plan.policy.delay(attempt.attempt_no))
