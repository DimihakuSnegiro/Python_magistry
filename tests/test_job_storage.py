from dataclasses import replace

import pytest

from school.errors import AnalysisFailure, SubmissionError
from school.jobs import new_job
from school.reports import make_report
from school.service import SubmissionService
from school.storage import InMemoryJobRepository, SQLiteRepository


@pytest.fixture(params=["memory", "sqlite"])
def repository(request, tmp_path):
    if request.param == "memory":
        yield InMemoryJobRepository()
    else:
        with SQLiteRepository(tmp_path / "school.sqlite3") as storage:
            yield storage


def test_submission_contract(repository, raw_submission):
    service = SubmissionService(repository)
    assert service.accept(raw_submission).status == "accepted"
    original = repository.get("sub-001")
    assert service.accept(raw_submission).status == "duplicate"
    raw_submission["text"] = "Другая версия"
    with pytest.raises(SubmissionError, match="другое содержимое"):
        service.accept(raw_submission)
    assert repository.get("sub-001") == original
    assert len(repository) == 1


def test_job_requires_saved_submission(repository, submission, context):
    job = new_job(submission, "length", context, "missing-submission")
    with pytest.raises(AnalysisFailure, match="Сдача не найдена"):
        repository.create_job(job)
    assert repository.list_jobs() == []
    assert len(repository) == 0


def test_job_idempotency_conflict_and_attempt_history(repository, submission, context):
    repository.add(submission)
    candidate = new_job(submission, "length", context, "request-1")
    first = repository.create_job(candidate)
    assert (
        repository.create_job(new_job(submission, "length", context, "request-1"))
        == first
    )
    for changed in (
        replace(candidate, analyzer_id="template"),
        replace(candidate, config_hash="changed"),
        replace(candidate, submission_hash="changed"),
    ):
        with pytest.raises(SubmissionError) as caught:
            repository.create_job(changed)
        assert caught.value.code == "conflict"
    repository.change_status(first.job_id, "running")
    failed = repository.change_status(
        first.job_id, "failed", "analysis_error", "Ошибка"
    )
    assert repository.create_job(candidate) == failed
    second = repository.create_job(new_job(submission, "length", context, "request-2"))
    assert second.job_id != first.job_id
    assert second.attempt_no == 2
    assert repository.list_jobs() == [failed, second]
    assert failed.started_at is not None
    assert failed.finished_at is not None


def test_success_requires_matching_report_and_is_final(repository, submission, context):
    repository.add(submission)
    job = repository.create_job(new_job(submission, "length", context, "key"))
    with pytest.raises(AnalysisFailure):
        repository.change_status(job.job_id, "succeeded")
    repository.change_status(job.job_id, "running")
    report = make_report(submission, context, "length", "1.0", ())
    with pytest.raises(AnalysisFailure):
        repository.complete(job.job_id, replace(report, submission_hash="other"))
    assert repository.get_report(job.job_id) is None
    assert repository.get_job(job.job_id).status == "running"
    repository.complete(job.job_id, report)
    assert repository.get_job(job.job_id).status == "succeeded"
    assert repository.get_report(job.job_id) == report
    with pytest.raises(AnalysisFailure):
        repository.change_status(job.job_id, "running")
    assert repository.request_cancel(job.job_id).status == "succeeded"
    assert repository.get(submission.submission_id) == submission


def test_sqlite_rolls_back_report_when_job_update_fails(tmp_path, submission, context):
    import sqlite3

    with SQLiteRepository(tmp_path / "rollback.sqlite3") as repository:
        repository.add(submission)
        job = repository.create_job(new_job(submission, "length", context, "key"))
        repository.change_status(job.job_id, "running")
        report = make_report(submission, context, "length", "1.0", ())
        repository.connection.execute("""
            CREATE TRIGGER fail_job_update BEFORE UPDATE ON jobs
            BEGIN SELECT RAISE(ABORT, 'test write failure'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="test write failure"):
            repository.complete(job.job_id, report)
        assert repository.get_job(job.job_id).status == "running"
        assert repository.get_report(job.job_id) is None
        assert repository.get(submission.submission_id) == submission
        repository.connection.execute("DROP TRIGGER fail_job_update")
        repository.complete(job.job_id, report)


def test_sqlite_restart_recovers_interrupted_jobs_and_keeps_history(
    tmp_path, submission, context
):
    path = tmp_path / "restart.sqlite3"
    with SQLiteRepository(path) as repository:
        repository.add(submission)
        pending = repository.create_job(
            new_job(submission, "length", context, "pending")
        )
        running = repository.create_job(
            new_job(submission, "length", context, "running")
        )
        repository.change_status(running.job_id, "running")
        succeeded = repository.create_job(
            new_job(submission, "length", context, "done")
        )
        repository.change_status(succeeded.job_id, "running")
        report = make_report(submission, context, "length", "1.0", ())
        repository.complete(succeeded.job_id, report)
    with SQLiteRepository(path) as repository:
        assert repository.get_report(succeeded.job_id) == report
        assert repository.get(submission.submission_id) == submission
        with repository.execution():
            for job in (pending, running):
                recovered = repository.get_job(job.job_id)
                assert recovered.status == "failed"
                assert recovered.error_code == "interrupted"
            assert repository.get_job(succeeded.job_id).status == "succeeded"
            with SQLiteRepository(path) as other:
                with pytest.raises(AnalysisFailure, match="уже работает"):
                    with other.execution():
                        pytest.fail("Два исполнителя получили одну блокировку")


def test_cancel_blocks_result_commit(repository, submission, context):
    repository.add(submission)
    job = repository.create_job(new_job(submission, "length", context, "cancel"))
    repository.change_status(job.job_id, "running")
    repository.request_cancel(job.job_id)
    with pytest.raises(AnalysisFailure, match="отмена"):
        repository.complete(
            job.job_id, make_report(submission, context, "length", "1.0", ())
        )
    assert repository.get_report(job.job_id) is None
