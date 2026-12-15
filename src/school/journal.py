import json
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import cast

from .decisions import OUTCOMES, Outcome, TeacherDecision, new_decision
from .errors import AnalysisFailure, SubmissionError
from .hash import canonical_json
from .jobs import (
    TERMINAL_STATUSES,
    AnalysisJob,
    JobStatus,
    check_result,
    now,
    transition,
)
from .models import AnalysisContext, AnalysisReport, Assignment
from .reliability import RetryPolicy
from .storage import SQLiteRepository, _existing_job


@dataclass(frozen=True, slots=True)
class JobPlan:
    context: AnalysisContext
    policy: RetryPolicy
    plugins: tuple[str, ...]
    analyzer_version: str
    timeout: float
    correlation_id: str


@dataclass(frozen=True, slots=True)
class JobAttempt:
    job_id: str
    attempt_no: int
    status: str
    started_at: str
    finished_at: str | None = None
    duration_ms: float = 0
    error_code: str | None = None


class SQLiteJournal(SQLiteRepository):
    """Журнал ЛР 4. Старые таблицы и команды ЛР 3 остаются доступными."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS plans (
                job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attempts (
                job_id TEXT NOT NULL REFERENCES jobs(job_id),
                attempt_no INTEGER NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (job_id, attempt_no)
            );
            CREATE TABLE IF NOT EXISTS events (
                event_id INTEGER PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs(job_id),
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS decisions (
                decision_id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES reports(job_id),
                payload TEXT NOT NULL
            );
        """)

    def plan_job(self, candidate: AnalysisJob, plan: JobPlan) -> AnalysisJob:
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if self.get(candidate.submission_id) is None:
                raise AnalysisFailure("Сдача не найдена")
            jobs = self.list_jobs()
            saved = _existing_job(jobs, candidate)
            if any(job.idempotency_key == candidate.idempotency_key for job in jobs):
                old_plan = self.get_plan(saved.job_id)
                if (
                    old_plan is None
                    or replace(old_plan, correlation_id=plan.correlation_id) != plan
                ):
                    raise SubmissionError(
                        "conflict", "idempotency_key", "Изменены параметры конвейера"
                    )
                return saved
            saved = replace(saved, attempt_no=1)
            self.connection.execute(
                "INSERT INTO jobs VALUES (?, ?, ?, ?)",
                (
                    saved.job_id,
                    saved.idempotency_key,
                    saved.submission_id,
                    canonical_json(asdict(saved)),
                ),
            )
            self.connection.execute(
                "INSERT INTO plans VALUES (?, ?)",
                (saved.job_id, canonical_json(asdict(plan))),
            )
        return saved

    def get_plan(self, job_id: str) -> JobPlan | None:
        row = self.connection.execute(
            "SELECT payload FROM plans WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return None
        data = json.loads(row[0])
        context = data["context"]
        assignment = context.pop("assignment")
        assignment["requirements"] = tuple(assignment["requirements"])
        return JobPlan(
            AnalysisContext(Assignment(**assignment), **context),
            RetryPolicy(**data["policy"]),
            tuple(data["plugins"]),
            data["analyzer_version"],
            data["timeout"],
            data["correlation_id"],
        )

    def planned_jobs(self) -> list[AnalysisJob]:
        return [
            self.get_job(row[0])
            for row in self.connection.execute(
                "SELECT job_id FROM plans ORDER BY rowid"
            )
        ]

    def attempts(self, job_id: str) -> list[JobAttempt]:
        return [
            JobAttempt(**json.loads(row[0]))
            for row in self.connection.execute(
                "SELECT payload FROM attempts WHERE job_id = ? ORDER BY attempt_no",
                (job_id,),
            )
        ]

    def _event(self, attempt: JobAttempt) -> None:
        plan = self.get_plan(attempt.job_id)
        if plan is None:
            raise AnalysisFailure("Нет сохранённого плана анализа")
        payload = {
            "correlation_id": plan.correlation_id,
            "job_id": attempt.job_id,
            "attempt_no": attempt.attempt_no,
            "status": attempt.status,
            "duration_ms": round(attempt.duration_ms, 3),
            "error_code": attempt.error_code,
            "analyzer_version": plan.analyzer_version,
            "analyzer_id": self.get_job(attempt.job_id).analyzer_id,
            "created_at": now(),
        }
        self.connection.execute(
            "INSERT INTO events (job_id, payload) VALUES (?, ?)",
            (attempt.job_id, canonical_json(payload)),
        )

    def _save_attempt(self, attempt: JobAttempt) -> None:
        self.connection.execute(
            "UPDATE attempts SET payload = ? WHERE job_id = ? AND attempt_no = ?",
            (canonical_json(asdict(attempt)), attempt.job_id, attempt.attempt_no),
        )
        self._event(attempt)

    def start_attempt(self, job_id: str) -> JobAttempt:
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            job = self.get_job(job_id)
            plan = self.get_plan(job_id)
            attempts = self.attempts(job_id)
            if (
                plan is None
                or job.status in TERMINAL_STATUSES
                or job.cancel_requested
                or len(attempts) >= plan.policy.max_attempts
                or any(attempt.status == "running" for attempt in attempts)
            ):
                raise AnalysisFailure("Нельзя начать новую попытку")
            if job.status == "pending":
                job = transition(job, "running")
            attempt = JobAttempt(job_id, len(attempts) + 1, "running", now())
            self._save_job(replace(job, attempt_no=attempt.attempt_no))
            self.connection.execute(
                "INSERT INTO attempts VALUES (?, ?, ?)",
                (job_id, attempt.attempt_no, canonical_json(asdict(attempt))),
            )
            self._event(attempt)
        return attempt

    def finish_attempt(
        self,
        attempt: JobAttempt,
        status: str,
        duration_ms: float,
        error_code: str,
        terminal_status: JobStatus | None = None,
    ) -> None:
        finished = replace(
            attempt,
            status=status,
            finished_at=now(),
            duration_ms=duration_ms,
            error_code=error_code,
        )
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self._save_attempt(finished)
            if terminal_status is not None:
                self._save_job(
                    transition(
                        self.get_job(attempt.job_id), terminal_status, error_code
                    )
                )

    def complete_attempt(
        self, attempt: JobAttempt, report: AnalysisReport, duration_ms: float
    ) -> None:
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            job = self.get_job(attempt.job_id)
            if job.status == "succeeded" and self.get_report(job.job_id) == report:
                return
            check_result(job, report)
            if job.cancel_requested:
                raise AnalysisFailure("Для задания запрошена отмена")
            self.connection.execute(
                "INSERT INTO reports VALUES (?, ?)",
                (job.job_id, canonical_json(asdict(report))),
            )
            self._save_job(transition(job, "succeeded"))
            self._save_attempt(
                replace(
                    attempt,
                    status="succeeded",
                    finished_at=now(),
                    duration_ms=duration_ms,
                )
            )

    def recover(self) -> list[str]:
        recovered = []
        for job in self.planned_jobs():
            if job.status in TERMINAL_STATUSES:
                continue
            for attempt in self.attempts(job.job_id):
                if attempt.status == "running":
                    duration = (
                        datetime.fromisoformat(now())
                        - datetime.fromisoformat(attempt.started_at)
                    ).total_seconds() * 1000
                    self.finish_attempt(
                        attempt, "interrupted", max(0, duration), "interrupted"
                    )
                    recovered.append(job.job_id)
        return recovered

    def events(self) -> list[dict[str, object]]:
        return [
            json.loads(row[0])
            for row in self.connection.execute(
                "SELECT payload FROM events ORDER BY event_id"
            )
        ]

    def diagnostics(self) -> dict[str, object]:
        jobs = self.planned_jobs()
        attempts = [attempt for job in jobs for attempt in self.attempts(job.job_id)]
        return {
            "statuses": dict(Counter(job.status for job in jobs)),
            "jobs_total": len(jobs),
            "attempts_total": len(attempts),
            "retries": sum(max(0, len(self.attempts(job.job_id)) - 1) for job in jobs),
            "duration_ms": round(sum(attempt.duration_ms for attempt in attempts), 3),
            "events": self.events(),
        }

    def decide(
        self, job_id: str, teacher_id: str, outcome: str, rationale: str
    ) -> TeacherDecision:
        if outcome not in OUTCOMES:
            raise AnalysisFailure("Неизвестное решение преподавателя")
        report = self.get_report(job_id)
        if report is None:
            raise AnalysisFailure("Решение требует готового отчёта")
        decision = new_decision(
            report.report_id, teacher_id, cast(Outcome, outcome), rationale
        )
        with self.connection:
            self.connection.execute(
                "INSERT INTO decisions VALUES (?, ?, ?)",
                (decision.decision_id, job_id, canonical_json(asdict(decision))),
            )
        return decision

    def decisions(self, job_id: str) -> list[TeacherDecision]:
        self.get_job(job_id)
        return [
            TeacherDecision(**json.loads(row[0]))
            for row in self.connection.execute(
                "SELECT payload FROM decisions WHERE job_id = ? ORDER BY rowid",
                (job_id,),
            )
        ]
