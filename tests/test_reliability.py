import asyncio
import json
import sqlite3
from dataclasses import replace

import pytest

from school.application import build_application
from school.errors import AnalysisFailure, SubmissionError, TransientAnalysisFailure
from school.jobs import new_job
from school.journal import SQLiteJournal
from school.pipeline import ReliablePipeline
from school.reliability import RetryPolicy
from school.reports import make_report
from school.storage import InMemoryJobRepository


class FailingAdapter:
    def __init__(self, failures, error):
        self.failures = failures
        self.error = error
        self.calls = 0

    async def run(self, submission, analyzer_id, context):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return (
            build_application()
            .registry.create(analyzer_id)
            .analyze(submission, context)
        )


@pytest.mark.parametrize(
    "error,failures,expected,calls,code",
    [
        (
            TransientAnalysisFailure("secret-token"),
            2,
            "succeeded",
            3,
            "dependency_unavailable",
        ),
        (ConnectionError("secret-token"), 10, "failed", 3, "dependency_unavailable"),
        (AnalysisFailure("secret-token"), 10, "failed", 1, "permanent_error"),
        (SyntaxError("secret-token"), 10, "failed", 1, "invalid_code"),
        (TimeoutError("secret-token"), 10, "timed_out", 3, "timeout"),
    ],
)
def test_retry_policy_and_safe_journal(
    tmp_path, submission, context, error, failures, expected, calls, code
):
    with SQLiteJournal(tmp_path / "retry.sqlite3") as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        job = pipeline.submit(
            submission.submission_id,
            "length",
            context,
            "key",
            policy=RetryPolicy(3, 0, 0),
        )
        adapter = FailingAdapter(failures, error)
        asyncio.run(pipeline.run(adapter=adapter))
        assert adapter.calls == calls
        assert repository.get_job(job.job_id).status == expected
        attempts = repository.attempts(job.job_id)
        assert [item.attempt_no for item in attempts] == list(range(1, calls + 1))
        assert attempts[0].error_code == code
        assert (repository.get_report(job.job_id) is not None) == (
            expected == "succeeded"
        )
        diagnostics = repository.diagnostics()
        assert diagnostics["retries"] == calls - 1
        payload = json.dumps(diagnostics)
        assert "secret-token" not in payload
        assert submission.code not in payload
        required = {
            "correlation_id",
            "job_id",
            "attempt_no",
            "status",
            "duration_ms",
            "error_code",
            "analyzer_version",
        }
        assert all(required <= event.keys() for event in repository.events())
        assert repository.decisions(job.job_id) == []
        asyncio.run(pipeline.run(adapter=adapter))
        assert adapter.calls == calls
        assert repository.attempts(job.job_id) == attempts


def test_backoff_jitter_is_seeded_bounded_and_used(
    tmp_path, submission, context, monkeypatch
):
    waits = []

    async def record_wait(delay):
        waits.append(delay)

    monkeypatch.setattr("school.pipeline.asyncio.sleep", record_wait)
    policy = RetryPolicy(3, 0.2, 0.05, 42)
    assert policy.delay(1) == RetryPolicy(3, 0.2, 0.05, 42).delay(1)
    assert 0.2 <= policy.delay(1) <= 0.25
    assert 0.4 <= policy.delay(2) <= 0.45
    assert policy.delay(1) != RetryPolicy(3, 0.2, 0.05, 43).delay(1)
    with SQLiteJournal(tmp_path / "backoff.sqlite3") as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        pipeline.submit(
            submission.submission_id, "length", context, "key", policy=policy
        )
        asyncio.run(pipeline.run(adapter=FailingAdapter(2, ConnectionError())))
    assert waits == [policy.delay(1), policy.delay(2)]


@pytest.mark.parametrize(
    "values",
    [
        (0, 0, 0),
        (21, 0, 0),
        (True, 0, 0),
        (2, -1, 0),
        (2, float("nan"), 0),
        (2, 0, float("inf")),
    ],
)
def test_bad_retry_configuration(values):
    with pytest.raises(ValueError):
        RetryPolicy(*values)


def test_saved_plan_idempotency_and_conflict(tmp_path, submission, context):
    with SQLiteJournal(tmp_path / "plan.sqlite3") as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        job = pipeline.submit(submission.submission_id, "length", context, "key")
        assert (
            pipeline.submit(submission.submission_id, "length", context, "key") == job
        )
        for changes in ({"policy": RetryPolicy(2)}, {"timeout": 20}):
            with pytest.raises(SubmissionError):
                pipeline.submit(
                    submission.submission_id, "length", context, "key", **changes
                )
        assert len(repository.planned_jobs()) == 1


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
def test_repeated_result_is_idempotent(kind, tmp_path, submission, context):
    repository = (
        InMemoryJobRepository()
        if kind == "memory"
        else SQLiteJournal(tmp_path / "result.sqlite3")
    )
    try:
        repository.add(submission)
        job = repository.create_job(new_job(submission, "length", context, "key"))
        repository.change_status(job.job_id, "running")
        report = make_report(submission, context, "length", "1.0", ())
        repository.complete(job.job_id, report)
        repository.complete(job.job_id, report)
        with pytest.raises(AnalysisFailure):
            repository.complete(job.job_id, replace(report, report_id="different"))
        assert repository.get_report(job.job_id) == report
    finally:
        if kind == "sqlite":
            repository.connection.close()


def test_commit_failure_rolls_back_and_other_job_succeeds(
    tmp_path, submission, context
):
    with SQLiteJournal(tmp_path / "commit.sqlite3") as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        bad = pipeline.submit(submission.submission_id, "length", context, "bad")
        good = pipeline.submit(submission.submission_id, "length", context, "good")
        repository.connection.execute("""
            CREATE TRIGGER fail_commit BEFORE UPDATE ON jobs
            WHEN NEW.idempotency_key = 'bad'
                AND json_extract(NEW.payload, '$.status') = 'succeeded'
            BEGIN SELECT RAISE(ABORT, 'secret database error'); END
        """)
        asyncio.run(pipeline.run(adapter=FailingAdapter(0, None)))
        assert repository.get_job(bad.job_id).status == "failed"
        assert repository.get_report(bad.job_id) is None
        assert repository.attempts(bad.job_id)[0].status == "failed"
        assert repository.get_job(good.job_id).status == "succeeded"
        assert repository.get_report(good.job_id) is not None
        assert "secret database error" not in json.dumps(repository.diagnostics())


def test_pending_and_interrupted_jobs_resume_from_saved_context(
    tmp_path, submission, context
):
    path = tmp_path / "resume.sqlite3"
    with SQLiteJournal(path) as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        pending = pipeline.submit(
            submission.submission_id,
            "length",
            context,
            "pending",
            policy=RetryPolicy(3, 0, 0),
        )
        running = pipeline.submit(
            submission.submission_id,
            "length",
            context,
            "running",
            policy=RetryPolicy(3, 0, 0),
        )
        repository.start_attempt(running.job_id)
    with SQLiteJournal(path) as repository, repository.execution(recover=False):
        adapter = FailingAdapter(0, None)
        asyncio.run(ReliablePipeline(repository).run(adapter=adapter))
        assert adapter.calls == 2
        assert repository.get_job(pending.job_id).status == "succeeded"
        assert [item.status for item in repository.attempts(running.job_id)] == [
            "interrupted",
            "succeeded",
        ]
        assert repository.get_plan(running.job_id).context == context


def test_no_attempt_after_crash_exhausts_budget(tmp_path, submission, context):
    with SQLiteJournal(tmp_path / "exhausted.sqlite3") as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        job = pipeline.submit(
            submission.submission_id,
            "length",
            context,
            "key",
            policy=RetryPolicy(1, 0, 0),
        )
        repository.start_attempt(job.job_id)
        adapter = FailingAdapter(0, None)
        asyncio.run(pipeline.run(adapter=adapter))
        assert adapter.calls == 0
        assert repository.get_job(job.job_id).error_code == "attempts_exhausted"
        assert repository.attempts(job.job_id)[0].status == "interrupted"


def test_teacher_decisions_are_separate_and_append_only(tmp_path, submission, context):
    with SQLiteJournal(tmp_path / "decisions.sqlite3") as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        job = pipeline.submit(submission.submission_id, "length", context, "key")
        with pytest.raises(AnalysisFailure):
            repository.decide(job.job_id, "teacher", "no_issue", "")
        asyncio.run(pipeline.run(adapter=FailingAdapter(0, None)))
        report = repository.get_report(job.job_id)
        assert repository.decisions(job.job_id) == []
        for teacher, outcome, rationale in (
            ("teacher", "policy_violation", "  "),
            ("", "no_issue", ""),
            ("teacher", "automatic", ""),
        ):
            with pytest.raises(AnalysisFailure):
                repository.decide(job.job_id, teacher, outcome, rationale)
        first = repository.decide(
            job.job_id, "teacher-1", "needs_clarification", "Объясните решение"
        )
        second = repository.decide(
            job.job_id, "teacher-2", "no_issue", "Пояснение получено"
        )
        assert first.report_id == second.report_id == report.report_id
        assert first.decision_id != second.decision_id
        assert repository.decisions(job.job_id) == [first, second]
        assert repository.get_report(job.job_id) == report


def test_unavailable_database_does_not_create_false_success(
    tmp_path, submission, context
):
    with SQLiteJournal(tmp_path / "offline.sqlite3") as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        job = pipeline.submit(submission.submission_id, "length", context, "key")
        repository.connection.close()
        with pytest.raises(sqlite3.Error):
            asyncio.run(pipeline.run())
    with SQLiteJournal(tmp_path / "offline.sqlite3") as repository:
        assert repository.get_job(job.job_id).status == "pending"
        assert repository.get_report(job.job_id) is None


@pytest.mark.parametrize("change", ["submission_hash", "analyzer_version", "config_hash"])
def test_invalid_report_is_permanent(tmp_path, submission, context, change):
    class WrongAdapter:
        calls = 0

        async def run(self, submission, analyzer_id, context):
            self.calls += 1
            report = make_report(submission, context, analyzer_id, "1.0", ())
            return replace(report, **{change: "wrong"})

    with SQLiteJournal(tmp_path / "wrong.sqlite3") as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        job = pipeline.submit(submission.submission_id, "length", context, "key")
        adapter = WrongAdapter()
        asyncio.run(pipeline.run(adapter=adapter))
        assert adapter.calls == 1
        assert repository.get_job(job.job_id).error_code == "invalid_report"
        assert repository.get_report(job.job_id) is None


def test_legacy_executor_does_not_fail_planned_jobs(tmp_path, submission, context):
    path = tmp_path / "mixed.sqlite3"
    with SQLiteJournal(path) as repository:
        repository.add(submission)
        job = ReliablePipeline(repository).submit(submission.submission_id, "length", context, "key")
    from school.storage import SQLiteRepository

    with SQLiteRepository(path) as repository, repository.execution():
        assert repository.get_job(job.job_id).status == "pending"


def test_cancelled_pending_job_is_not_executed(tmp_path, submission, context):
    with SQLiteJournal(tmp_path / "cancelled.sqlite3") as repository:
        repository.add(submission)
        pipeline = ReliablePipeline(repository)
        job = pipeline.submit(submission.submission_id, "length", context, "key")
        repository.request_cancel(job.job_id)
        adapter = FailingAdapter(0, None)
        asyncio.run(pipeline.run(adapter=adapter))
        assert adapter.calls == 0
        assert repository.get_job(job.job_id).status == "cancelled"
        assert repository.attempts(job.job_id) == []
