import asyncio
import multiprocessing
from dataclasses import replace
from functools import partial

import pytest

from school.application import build_application
from school.errors import AnalysisFailure
from school.execution import JobExecutor, ProcessAnalysisAdapter, QueueFull
from school.reports import make_report
from school.storage import InMemoryJobRepository, SQLiteRepository


class GateAdapter:
    def __init__(self, expected=1):
        self.expected = expected
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.stopped = asyncio.Event()
        self.active = 0
        self.peak = 0
        self.calls = 0

    async def run(self, submission, analyzer_id, context):
        self.active += 1
        self.calls += 1
        self.peak = max(self.peak, self.active)
        if self.active == self.expected:
            self.started.set()
        try:
            await self.release.wait()
            if submission.submission_id == "bad":
                raise AnalysisFailure("Ошибка источника")
            return make_report(submission, context, analyzer_id, "1.0", ())
        finally:
            self.active -= 1
            self.stopped.set()


def run_scenario(scenario):
    asyncio.run(asyncio.wait_for(scenario, timeout=10))


def test_twenty_jobs_limit_three_and_no_lost_results(submission, context):
    async def scenario():
        repository = InMemoryJobRepository()
        repository.add(submission)
        adapter = GateAdapter(expected=3)
        async with JobExecutor(
            repository, build_application().registry, adapter
        ) as executor:
            jobs = [
                executor.submit(submission.submission_id, "length", context, str(i))
                for i in range(20)
            ]
            await adapter.started.wait()
            assert adapter.active == 3
            assert sum(job.status == "running" for job in repository.list_jobs()) == 3
            adapter.release.set()
            await executor.wait()
        assert adapter.peak == 3
        assert adapter.calls == 20
        assert adapter.active == 0
        assert all(repository.get_job(job.job_id).status == "succeeded" for job in jobs)
        assert all(repository.get_report(job.job_id) is not None for job in jobs)
        assert repository.get(submission.submission_id) == submission

    run_scenario(scenario())


def test_queue_overflow_and_pending_cancel_free_capacity(submission, context):
    async def scenario():
        repository = InMemoryJobRepository()
        repository.add(submission)
        adapter = GateAdapter()
        async with JobExecutor(
            repository,
            build_application().registry,
            adapter,
            concurrency_limit=1,
            queue_limit=1,
        ) as executor:
            first = executor.submit(submission.submission_id, "length", context, "1")
            await adapter.started.wait()
            pending = executor.submit(submission.submission_id, "length", context, "2")
            assert (
                executor.submit(submission.submission_id, "length", context, "2")
                == pending
            )
            with pytest.raises(QueueFull):
                executor.submit(submission.submission_id, "length", context, "3")
            assert len(repository.list_jobs()) == 2
            assert repository.get(submission.submission_id) == submission
            executor.cancel(pending.job_id)
            third = executor.submit(submission.submission_id, "length", context, "3")
            adapter.release.set()
            await executor.wait()
        assert repository.get_job(first.job_id).status == "succeeded"
        assert repository.get_job(pending.job_id).status == "cancelled"
        assert repository.get_job(pending.job_id).started_at is None
        assert repository.get_job(third.job_id).status == "succeeded"
        assert adapter.calls == 2

    run_scenario(scenario())


@pytest.mark.parametrize("reason", ["cancel", "timeout", "shutdown"])
def test_running_cancel_timeout_and_shutdown_clean_up(reason, submission, context):
    async def scenario():
        repository = InMemoryJobRepository()
        repository.add(submission)
        adapter = GateAdapter()
        async with JobExecutor(
            repository,
            build_application().registry,
            adapter,
            timeout=0.05 if reason == "timeout" else 5,
        ) as executor:
            job = executor.submit(submission.submission_id, "length", context, "key")
            await adapter.started.wait()
            if reason == "cancel":
                executor.cancel(job.job_id)
            if reason != "shutdown":
                await executor.wait()
        assert adapter.stopped.is_set()
        assert adapter.active == 0
        saved = repository.get_job(job.job_id)
        assert saved.status == ("timed_out" if reason == "timeout" else "cancelled")
        assert saved.error_code == ("timeout" if reason == "timeout" else "cancelled")
        assert repository.get_report(job.job_id) is None
        assert all(
            task.done() or task is asyncio.current_task()
            for task in asyncio.all_tasks()
        )

    run_scenario(scenario())


def test_one_adapter_failure_keeps_other_results(submission, context):
    async def scenario():
        repository = InMemoryJobRepository()
        repository.add(submission)
        repository.add(replace(submission, submission_id="bad"))
        adapter = GateAdapter()
        adapter.release.set()
        async with JobExecutor(
            repository, build_application().registry, adapter
        ) as executor:
            bad = executor.submit("bad", "length", context, "bad")
            good = executor.submit(submission.submission_id, "length", context, "good")
            await executor.wait()
        assert repository.get_job(bad.job_id).status == "failed"
        assert repository.get_job(good.job_id).status == "succeeded"
        assert repository.get_report(good.job_id) is not None

    run_scenario(scenario())


def hang_process(started, connection, submission, analyzer_id, context):
    started.set()
    multiprocessing.Event().wait()


@pytest.mark.parametrize("reason", ["cancel", "timeout"])
def test_hanging_sync_process_is_terminated(reason, monkeypatch, submission, context):
    started = multiprocessing.get_context("spawn").Event()
    monkeypatch.setattr(
        "school.execution._analyze_process", partial(hang_process, started)
    )
    before = {child.pid for child in multiprocessing.active_children()}

    async def scenario():
        repository = InMemoryJobRepository()
        repository.add(submission)
        async with JobExecutor(
            repository,
            build_application().registry,
            ProcessAnalysisAdapter(),
            timeout=1,
        ) as executor:
            job = executor.submit(submission.submission_id, "length", context, "key")
            assert await asyncio.to_thread(started.wait, 5)
            if reason == "cancel":
                executor.cancel(job.job_id)
            await executor.wait()
        assert repository.get_job(job.job_id).status == (
            "cancelled" if reason == "cancel" else "timed_out"
        )

    run_scenario(scenario())
    assert {child.pid for child in multiprocessing.active_children()} <= before


def test_remote_cancel_is_observed(submission, context):
    async def scenario():
        repository = InMemoryJobRepository()
        repository.add(submission)
        adapter = GateAdapter()
        async with JobExecutor(
            repository, build_application().registry, adapter
        ) as executor:
            job = executor.submit(submission.submission_id, "length", context, "key")
            await adapter.started.wait()
            repository.request_cancel(job.job_id)
            await executor.wait()
        assert repository.get_job(job.job_id).status == "cancelled"

    run_scenario(scenario())


def test_sqlite_cancel_from_another_connection(tmp_path, submission, context):
    async def scenario():
        path = tmp_path / "cancel.sqlite3"
        with SQLiteRepository(path) as repository, repository.execution():
            repository.add(submission)
            adapter = GateAdapter()
            async with JobExecutor(
                repository, build_application().registry, adapter
            ) as executor:
                job = executor.submit(
                    submission.submission_id, "length", context, "key"
                )
                await adapter.started.wait()
                with SQLiteRepository(path) as other:
                    other.request_cancel(job.job_id)
                await executor.wait()
            assert repository.get_job(job.job_id).status == "cancelled"
            assert repository.get_report(job.job_id) is None

    run_scenario(scenario())


def test_parent_cancellation_is_propagated_and_closes_all_jobs(submission, context):
    async def scenario():
        repository = InMemoryJobRepository()
        repository.add(submission)
        adapter = GateAdapter(expected=3)

        async def batch():
            async with JobExecutor(
                repository, build_application().registry, adapter
            ) as executor:
                for index in range(20):
                    executor.submit(
                        submission.submission_id, "length", context, str(index)
                    )
                await executor.wait()

        task = asyncio.create_task(batch())
        await adapter.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert adapter.active == 0
        assert all(job.status == "cancelled" for job in repository.list_jobs())
        assert all(
            repository.get_report(job.job_id) is None for job in repository.list_jobs()
        )

    run_scenario(scenario())


def test_invalid_adapter_report_is_not_saved(submission, context):
    class WrongReportAdapter:
        async def run(self, submission, analyzer_id, context):
            return replace(
                make_report(submission, context, analyzer_id, "1.0", ()),
                submission_hash="wrong",
            )

    async def scenario():
        repository = InMemoryJobRepository()
        repository.add(submission)
        async with JobExecutor(
            repository, build_application().registry, WrongReportAdapter()
        ) as executor:
            job = executor.submit(submission.submission_id, "length", context, "key")
            await executor.wait()
        assert repository.get_job(job.job_id).status == "failed"
        assert repository.get_report(job.job_id) is None

    run_scenario(scenario())


def test_save_failure_rolls_back_report_and_keeps_other_jobs(
    tmp_path, submission, context
):
    async def scenario():
        with SQLiteRepository(tmp_path / "save-error.sqlite3") as repository:
            repository.add(submission)
            repository.connection.execute("""
                CREATE TRIGGER fail_success BEFORE UPDATE ON jobs
                WHEN NEW.idempotency_key = 'bad'
                    AND json_extract(NEW.payload, '$.status') = 'succeeded'
                BEGIN SELECT RAISE(ABORT, 'test write failure'); END
            """)
            adapter = GateAdapter()
            adapter.release.set()
            async with JobExecutor(
                repository, build_application().registry, adapter
            ) as executor:
                bad = executor.submit(
                    submission.submission_id, "length", context, "bad"
                )
                good = executor.submit(
                    submission.submission_id, "length", context, "good"
                )
                await executor.wait()
            assert repository.get_job(bad.job_id).status == "failed"
            assert repository.get_report(bad.job_id) is None
            assert repository.get_job(good.job_id).status == "succeeded"
            assert repository.get_report(good.job_id) is not None
            assert repository.get(submission.submission_id) == submission
            assert adapter.active == 0

    run_scenario(scenario())
