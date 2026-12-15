import json
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Protocol, Self

from .errors import AnalysisFailure, SubmissionError
from .hash import canonical_json
from .jobs import (
    TERMINAL_STATUSES,
    AnalysisJob,
    JobStatus,
    check_result,
    same_request,
    transition,
)
from .models import AnalysisReport, Evidence, Finding, Submission
from .parser import parse_submission
from .repository import InMemorySubmissionRepository, SubmissionRepository


class JobRepository(SubmissionRepository, Protocol):
    def create_job(self, job: AnalysisJob) -> AnalysisJob: ...

    def get_job(self, job_id: str) -> AnalysisJob: ...

    def list_jobs(self) -> list[AnalysisJob]: ...

    def change_status(
        self,
        job_id: str,
        status: JobStatus,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob: ...

    def complete(self, job_id: str, report: AnalysisReport) -> None: ...

    def get_report(self, job_id: str) -> AnalysisReport | None: ...

    def request_cancel(self, job_id: str) -> AnalysisJob: ...


def _existing_job(jobs: list[AnalysisJob], candidate: AnalysisJob) -> AnalysisJob:
    for job in jobs:
        if job.idempotency_key == candidate.idempotency_key:
            if not same_request(job, candidate):
                raise SubmissionError(
                    "conflict", "idempotency_key", "Ключ занят другой нагрузкой"
                )
            return job
    attempt = 1 + sum(same_request(job, candidate) for job in jobs)
    return replace(candidate, attempt_no=attempt)


class InMemoryJobRepository(InMemorySubmissionRepository):
    def __init__(self) -> None:
        super().__init__()
        self._jobs: dict[str, AnalysisJob] = {}
        self._reports: dict[str, AnalysisReport] = {}

    def create_job(self, job: AnalysisJob) -> AnalysisJob:
        if self.get(job.submission_id) is None:
            raise AnalysisFailure("Сдача не найдена")
        saved = _existing_job(self.list_jobs(), job)
        self._jobs[saved.job_id] = saved
        return saved

    def get_job(self, job_id: str) -> AnalysisJob:
        try:
            return self._jobs[job_id]
        except KeyError as exc:
            raise AnalysisFailure("Задание анализа не найдено") from exc

    def list_jobs(self) -> list[AnalysisJob]:
        return list(self._jobs.values())

    def change_status(
        self,
        job_id: str,
        status: JobStatus,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob:
        if status == "succeeded":
            raise AnalysisFailure("Успех сохраняется только вместе с отчётом")
        job = transition(self.get_job(job_id), status, error_code, error_message)
        self._jobs[job_id] = job
        return job

    def complete(self, job_id: str, report: AnalysisReport) -> None:
        job = self.get_job(job_id)
        if job.status == "succeeded" and self.get_report(job_id) == report:
            return
        check_result(job, report)
        if job.cancel_requested:
            raise AnalysisFailure("Для задания запрошена отмена")
        finished = transition(job, "succeeded")
        self._reports[job_id] = report
        self._jobs[job_id] = finished

    def get_report(self, job_id: str) -> AnalysisReport | None:
        self.get_job(job_id)
        return self._reports.get(job_id)

    def request_cancel(self, job_id: str) -> AnalysisJob:
        job = self.get_job(job_id)
        if job.status not in TERMINAL_STATUSES:
            job = replace(job, cancel_requested=True)
            self._jobs[job_id] = job
        return job


def _decode_report(payload: str) -> AnalysisReport:
    data = json.loads(payload)
    data["findings"] = tuple(
        Finding(
            item["kind"],
            item["score"],
            tuple(Evidence(**evidence) for evidence in item["evidence"]),
            item["explanation"],
        )
        for item in data["findings"]
    )
    return AnalysisReport(**data)


class SQLiteRepository:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=5)
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS submissions (
                submission_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                submission_id TEXT NOT NULL REFERENCES submissions(submission_id),
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reports (
                job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
                payload TEXT NOT NULL
            );
        """)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.connection.close()

    def get(self, submission_id: str) -> Submission | None:
        row = self.connection.execute(
            "SELECT payload FROM submissions WHERE submission_id = ?", (submission_id,)
        ).fetchone()
        return parse_submission(json.loads(row[0])) if row else None

    def add(self, submission: Submission) -> None:
        try:
            with self.connection:
                self.connection.execute(
                    "INSERT INTO submissions VALUES (?, ?)",
                    (submission.submission_id, canonical_json(asdict(submission))),
                )
        except sqlite3.IntegrityError as exc:
            raise SubmissionError(
                "conflict", "submission_id", "Сдача уже есть"
            ) from exc

    def __len__(self) -> int:
        return int(
            self.connection.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
        )

    def list_jobs(self) -> list[AnalysisJob]:
        return [
            AnalysisJob(**json.loads(row[0]))
            for row in self.connection.execute(
                "SELECT payload FROM jobs ORDER BY rowid"
            )
        ]

    def get_job(self, job_id: str) -> AnalysisJob:
        row = self.connection.execute(
            "SELECT payload FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            raise AnalysisFailure("Задание анализа не найдено")
        return AnalysisJob(**json.loads(row[0]))

    def _save_job(self, job: AnalysisJob) -> None:
        self.connection.execute(
            "UPDATE jobs SET payload = ? WHERE job_id = ?",
            (canonical_json(asdict(job)), job.job_id),
        )

    def create_job(self, job: AnalysisJob) -> AnalysisJob:
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if self.get(job.submission_id) is None:
                raise AnalysisFailure("Сдача не найдена")
            jobs = self.list_jobs()
            saved = _existing_job(jobs, job)
            if any(item.idempotency_key == job.idempotency_key for item in jobs):
                return saved
            self.connection.execute(
                "INSERT INTO jobs VALUES (?, ?, ?, ?)",
                (
                    saved.job_id,
                    saved.idempotency_key,
                    saved.submission_id,
                    canonical_json(asdict(saved)),
                ),
            )
        return saved

    def change_status(
        self,
        job_id: str,
        status: JobStatus,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob:
        if status == "succeeded":
            raise AnalysisFailure("Успех сохраняется только вместе с отчётом")
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            job = transition(self.get_job(job_id), status, error_code, error_message)
            self._save_job(job)
        return job

    def complete(self, job_id: str, report: AnalysisReport) -> None:
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            job = self.get_job(job_id)
            if job.status == "succeeded" and self.get_report(job_id) == report:
                return
            check_result(job, report)
            if job.cancel_requested:
                raise AnalysisFailure("Для задания запрошена отмена")
            self.connection.execute(
                "INSERT INTO reports VALUES (?, ?)",
                (job_id, canonical_json(asdict(report))),
            )
            self._save_job(transition(job, "succeeded"))

    def get_report(self, job_id: str) -> AnalysisReport | None:
        self.get_job(job_id)
        row = self.connection.execute(
            "SELECT payload FROM reports WHERE job_id = ?", (job_id,)
        ).fetchone()
        return _decode_report(row[0]) if row else None

    def request_cancel(self, job_id: str) -> AnalysisJob:
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            job = self.get_job(job_id)
            if job.status not in TERMINAL_STATUSES:
                job = replace(job, cancel_requested=True)
                self._save_job(job)
        return job

    @contextmanager
    def execution(self, *, recover: bool = True) -> Iterator[None]:
        with self.path.with_suffix(self.path.suffix + ".lock").open("a+b") as handle:
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                if sys.platform == "win32":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise AnalysisFailure("Для этой БД уже работает исполнитель") from exc
            try:
                has_plans = self.connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'plans'"
                ).fetchone()
                planned_ids = (
                    {
                        row[0]
                        for row in self.connection.execute("SELECT job_id FROM plans")
                    }
                    if has_plans
                    else set()
                )
                for job in self.list_jobs() if recover else []:
                    if (
                        job.status not in TERMINAL_STATUSES
                        and job.job_id not in planned_ids
                    ):
                        self.change_status(
                            job.job_id,
                            "failed",
                            "interrupted",
                            "Предыдущий запуск прерван",
                        )
                yield
            finally:
                handle.seek(0)
                if sys.platform == "win32":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
