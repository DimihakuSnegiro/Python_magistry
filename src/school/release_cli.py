import argparse
import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from .application import build_application
from .assignments import load_assignments
from .decisions import OUTCOMES
from .errors import AnalysisFailure, SubmissionError
from .importer import import_source
from .job_cli import DEFAULT_DB, positive_float
from .journal import SQLiteJournal
from .models import AnalysisContext, ImportReport
from .pipeline import ReliablePipeline
from .plugins import load_plugins
from .reliability import RetryPolicy
from .service import SubmissionService
from .sources import JSONLSource

RELEASE_COMMANDS = (
    "pipeline",
    "resume",
    "diagnostics",
    "decide",
    "decisions",
    "feedback",
    "backup",
    "restore",
)


def add_release_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    pipeline = commands.add_parser("pipeline", help="Надёжный конвейер ЛР 4")
    pipeline.add_argument("path", type=Path, nargs="?")
    pipeline.add_argument("--assignments", type=Path, required=True)
    pipeline.add_argument("--submission-id", action="append", dest="submission_ids")
    pipeline.add_argument("--analyzer", action="append", dest="analyzers")
    pipeline.add_argument("--plugin", action="append", default=[])
    pipeline.add_argument("--config-version", default="1")
    pipeline.add_argument("--idempotency-key", required=True)
    pipeline.add_argument("--max-attempts", type=int, default=3)
    pipeline.add_argument("--backoff", type=float, default=0.1)
    pipeline.add_argument("--jitter", type=float, default=0.05)
    pipeline.add_argument("--seed", type=int, default=42)
    pipeline.add_argument("--timeout", type=positive_float, default=10)
    resume = commands.add_parser("resume", help="Продолжить сохранённый пакет")
    for command in (pipeline, resume):
        command.add_argument(
            "--crash-at",
            choices=("after-compute", "after-save"),
            help="Учебное аварийное завершение процесса (86 или 87)",
        )
    diagnostics = commands.add_parser("diagnostics", help="Сводка и безопасный журнал")
    diagnostics.add_argument("--output", type=Path)
    diagnostics.add_argument("--log", type=Path, help="Экспорт журнала в JSONL")
    decide = commands.add_parser("decide", help="Сохранить решение преподавателя")
    decide.add_argument("job_id")
    decide.add_argument("--teacher-id", required=True)
    decide.add_argument("--outcome", choices=OUTCOMES, required=True)
    decide.add_argument("--rationale", default="")
    decisions = commands.add_parser("decisions", help="История решений преподавателя")
    decisions.add_argument("job_id")
    feedback = commands.add_parser("feedback", help="Отчёт и обратная связь студенту")
    feedback.add_argument("job_id")
    feedback.add_argument("--student-id", required=True)
    backup = commands.add_parser("backup", help="Резервная копия SQLite")
    backup.add_argument("path", type=Path, help="Новый файл резервной копии")
    restore = commands.add_parser("restore", help="Восстановить SQLite в новый файл")
    restore.add_argument("path", type=Path, help="Файл резервной копии")
    for command in (
        pipeline,
        resume,
        diagnostics,
        decide,
        decisions,
        feedback,
        backup,
        restore,
    ):
        command.add_argument("--db", type=Path, default=DEFAULT_DB)


def copy_database(source: Path, target: Path) -> None:
    if not source.is_file():
        raise AnalysisFailure("Исходная БД не найдена")
    if target.exists():
        raise AnalysisFailure("Файл назначения уже существует; перезапись запрещена")
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(
        sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    ) as original:
        if original.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise AnalysisFailure("Нарушена целостность исходной БД")
        with target.open("xb"):
            pass
        try:
            with closing(sqlite3.connect(target)) as destination:
                original.backup(destination)
                if destination.execute("PRAGMA foreign_key_check").fetchone():
                    raise AnalysisFailure("Нарушены связи в резервной копии")
        except Exception:
            # Пустая или неполная копия не должна выглядеть готовым backup.
            target.unlink(missing_ok=True)
            raise


async def _pipeline(
    args: argparse.Namespace, repository: SQLiteJournal
) -> tuple[dict[str, object], int]:
    imported = ImportReport()
    errors: list[dict[str, str]] = []
    pipeline = ReliablePipeline(repository)
    if args.command == "pipeline":
        policy = RetryPolicy(args.max_attempts, args.backoff, args.jitter, args.seed)
        if not args.config_version.strip() or not args.idempotency_key.strip():
            raise AnalysisFailure("Версия конфигурации и ключ должны быть непустыми")
        assignments = load_assignments(args.assignments)
        plugins = tuple(args.plugin)
        names = list(dict.fromkeys(args.analyzers or ["length", "declaration"]))
        registry = build_application().registry
        load_plugins(registry, plugins)
        for name in names:
            registry.create(name)
        if args.path is not None:
            imported = import_source(
                JSONLSource(args.path), SubmissionService(repository)
            )
        ids = list(
            dict.fromkeys(args.submission_ids or imported.accepted + imported.duplicate)
        )
        if not ids and args.path is None:
            raise AnalysisFailure("Укажите JSONL или --submission-id")
        correlation_id = str(uuid4())
        for submission_id in ids:
            submission = repository.get(submission_id)
            if submission is None or submission.assignment_id not in assignments:
                errors.append({"submission_id": submission_id, "code": "not_found"})
                continue
            context = AnalysisContext(
                assignments[submission.assignment_id],
                config_version=args.config_version,
            )
            for name in names:
                key = (
                    args.idempotency_key
                    if len(ids) * len(names) == 1
                    else json.dumps([args.idempotency_key, submission_id, name])
                )
                try:
                    pipeline.submit(
                        submission_id,
                        name,
                        context,
                        key,
                        policy=policy,
                        plugins=plugins,
                        timeout=args.timeout,
                        correlation_id=correlation_id,
                    )
                except SubmissionError as exc:
                    errors.append({"submission_id": submission_id, "code": exc.code})
    await pipeline.run(crash_at=args.crash_at)
    jobs = repository.planned_jobs()
    result: dict[str, object] = {
        "import": asdict(imported),
        "jobs": [asdict(job) for job in jobs],
        "errors": errors,
        "summary": repository.diagnostics(),
    }
    exit_code = int(
        bool(errors or imported.errors)
        or any(job.status != "succeeded" for job in jobs)
    )
    return result, exit_code


def release_command(args: argparse.Namespace) -> int:
    try:
        if args.command in ("backup", "restore"):
            source, target = (
                (args.db, args.path)
                if args.command == "backup"
                else (args.path, args.db)
            )
            copy_database(source, target)
            print(json.dumps({"output": str(target)}))
            return 0
        if args.command != "pipeline" and not args.db.is_file():
            raise AnalysisFailure("БД не найдена")
        with SQLiteJournal(args.db) as repository:
            if args.command in ("pipeline", "resume"):
                with repository.execution(recover=False):
                    pipeline_result, exit_code = asyncio.run(
                        _pipeline(args, repository)
                    )
                result: object = pipeline_result
            elif args.command == "diagnostics":
                for path in (args.output, args.log):
                    if path is not None and path.resolve() == args.db.resolve():
                        raise AnalysisFailure("Экспорт не должен заменять БД")
                result = repository.diagnostics()
                if args.output is not None:
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    args.output.write_text(
                        json.dumps(result, indent=2) + "\n", encoding="utf-8"
                    )
                if args.log is not None:
                    args.log.parent.mkdir(parents=True, exist_ok=True)
                    args.log.write_text(
                        "".join(
                            json.dumps(event) + "\n" for event in repository.events()
                        ),
                        encoding="utf-8",
                    )
                exit_code = 0
            elif args.command == "decide":
                result = asdict(
                    repository.decide(
                        args.job_id, args.teacher_id, args.outcome, args.rationale
                    )
                )
                exit_code = 0
            elif args.command == "decisions":
                result = [asdict(item) for item in repository.decisions(args.job_id)]
                exit_code = 0
            else:
                job = repository.get_job(args.job_id)
                submission = repository.get(job.submission_id)
                if submission is None or submission.student_id != args.student_id:
                    raise AnalysisFailure("Отчёт относится к другому студенту")
                report = repository.get_report(job.job_id)
                if report is None:
                    raise AnalysisFailure("Готового отчёта нет")
                result = {
                    "report": asdict(report),
                    "feedback": [
                        {
                            "outcome": item.outcome,
                            "rationale": item.rationale,
                            "created_at": item.created_at,
                        }
                        for item in repository.decisions(job.job_id)
                    ],
                }
                exit_code = 0
        print(json.dumps(result, ensure_ascii=True))
        return exit_code
    except KeyboardInterrupt:
        print(json.dumps({"code": "interrupted"}), file=sys.stderr)
        return 130
    except (
        OSError,
        UnicodeError,
        sqlite3.Error,
        AnalysisFailure,
        SubmissionError,
        ValueError,
    ):
        # Текст исключения plugin/БД может включать исходники и секреты.
        print(
            json.dumps(
                {
                    "code": "release_error",
                    "message": "Проверьте параметры, БД и конфигурацию plugin",
                }
            ),
            file=sys.stderr,
        )
        return 2
