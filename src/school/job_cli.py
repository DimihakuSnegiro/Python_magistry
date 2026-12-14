import argparse
import asyncio
import json
import math
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from .application import build_application
from .assignments import load_assignments
from .errors import AnalysisFailure, SubmissionError
from .execution import JobExecutor, ProcessAnalysisAdapter, QueueFull, SlowAdapter
from .importer import import_source
from .job_performance import benchmark_jobs
from .jobs import AnalysisJob
from .models import AnalysisContext, ImportReport
from .service import SubmissionService
from .sources import JSONLSource
from .storage import SQLiteRepository

DEFAULT_DB = Path("data/school.sqlite3")


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Ожидается положительное число") from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("Ожидается конечное положительное число")
    return number


def add_job_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    analyze: argparse.ArgumentParser,
) -> None:
    submit = commands.add_parser("submit", help="Сохранить сдачи в SQLite")
    submit.add_argument("path", type=Path)
    status = commands.add_parser("status", help="Состояние одного или всех заданий")
    status.add_argument("job_id", nargs="?")
    report = commands.add_parser("report", help="Сохранённый отчёт по job_id")
    report.add_argument("job_id")
    cancel = commands.add_parser("cancel", help="Запросить отмену задания")
    cancel.add_argument("job_id")
    benchmark = commands.add_parser(
        "benchmark-jobs", help="Сравнить последовательный режим, потоки и процессы"
    )
    benchmark.add_argument("path", type=Path, nargs="?", default=Path("data/lab2"))
    benchmark.add_argument("--count", type=int, default=20)
    benchmark.add_argument("--workers", type=int, default=3)
    benchmark.add_argument("--delay", type=positive_float, default=0.05)
    benchmark.add_argument("--cpu-repeats", type=int, default=100)
    benchmark.add_argument("--repeat", type=int, default=3)
    benchmark.add_argument(
        "--output", type=Path, default=Path("reports/lab3/performance.json")
    )
    for command in (submit, status, report, cancel):
        command.add_argument("--db", type=Path, default=DEFAULT_DB)
    analyze.add_argument("--db", type=Path, help="SQLite; включает исполнитель ЛР 3")
    analyze.add_argument("--submission-id", action="append", dest="submission_ids")
    analyze.add_argument("--idempotency-key")
    analyze.add_argument("--concurrency-limit", type=int, default=3)
    analyze.add_argument("--queue-limit", type=int, default=20)
    analyze.add_argument("--timeout", type=positive_float, default=10)
    analyze.add_argument(
        "--adapter", choices=("process", "delay", "error", "hang"), default="process"
    )
    analyze.add_argument("--delay", type=positive_float, default=0.1)


async def _batch(args: argparse.Namespace, repository: SQLiteRepository) -> int:
    assignments = load_assignments(args.assignments)
    registry = build_application().registry
    names = args.analyzers or ["length", "template"]
    for name in names:
        registry.create(name)
    if not args.config_version.strip():
        raise AnalysisFailure("Версия конфигурации должна быть непустой")
    if args.idempotency_key is not None and not args.idempotency_key.strip():
        raise AnalysisFailure("idempotency_key должен быть непустым")
    adapter = (
        ProcessAnalysisAdapter()
        if args.adapter == "process"
        else SlowAdapter(args.delay, args.adapter)
    )
    imported = ImportReport()
    async with JobExecutor(
        repository,
        registry,
        adapter,
        concurrency_limit=args.concurrency_limit,
        queue_limit=args.queue_limit,
        timeout=args.timeout,
    ) as executor:
        if args.path is not None:
            imported = import_source(
                JSONLSource(args.path), SubmissionService(repository)
            )
        ids = list(
            dict.fromkeys(args.submission_ids or imported.accepted + imported.duplicate)
        )
        if not ids and args.path is None:
            raise AnalysisFailure("Укажите JSONL или --submission-id")
        prefix = (
            args.idempotency_key if args.idempotency_key is not None else str(uuid4())
        )
        jobs: list[AnalysisJob] = []
        errors: list[dict[str, str]] = []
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
                    prefix
                    if len(ids) * len(names) == 1
                    else json.dumps([prefix, submission_id, name], ensure_ascii=True)
                )
                try:
                    jobs.append(executor.submit(submission_id, name, context, key))
                except (QueueFull, SubmissionError) as exc:
                    errors.append(
                        {
                            "submission_id": submission_id,
                            "analyzer_id": name,
                            "code": "queue_full"
                            if isinstance(exc, QueueFull)
                            else exc.code,
                            "message": str(exc),
                        }
                    )
        await executor.wait()
        final = [asdict(repository.get_job(job.job_id)) for job in jobs]
    print(
        json.dumps(
            {"import": asdict(imported), "jobs": final, "errors": errors},
            ensure_ascii=True,
        )
    )
    return int(
        bool(
            imported.errors
            or errors
            or any(job["status"] != "succeeded" for job in final)
        )
    )


def job_command(args: argparse.Namespace) -> int:
    try:
        if args.command == "benchmark-jobs":
            measurement = benchmark_jobs(
                args.path,
                count=args.count,
                workers=args.workers,
                delay=args.delay,
                cpu_repeats=args.cpu_repeats,
                repeat=args.repeat,
            )
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(measurement, indent=2) + "\n", encoding="utf-8"
            )
            print(json.dumps({"output": str(args.output)}))
            return 0
        with SQLiteRepository(args.db) as repository:
            if args.command == "analyze":
                with repository.execution():
                    return asyncio.run(_batch(args, repository))
            if args.command == "submit":
                imported = import_source(
                    JSONLSource(args.path), SubmissionService(repository)
                )
                result: object = asdict(imported)
                exit_code = int(bool(imported.errors))
            elif args.command == "status":
                result = (
                    asdict(repository.get_job(args.job_id))
                    if args.job_id
                    else [asdict(job) for job in repository.list_jobs()]
                )
                exit_code = 0
            elif args.command == "cancel":
                result = asdict(repository.request_cancel(args.job_id))
                exit_code = 0
            else:
                report = repository.get_report(args.job_id)
                if report is None:
                    raise AnalysisFailure("Готового отчёта нет")
                result = asdict(report)
                exit_code = 0
        print(json.dumps(result, ensure_ascii=True))
        return exit_code
    except KeyboardInterrupt:
        print(
            json.dumps({"code": "interrupted", "message": "Обработка отменена"}),
            file=sys.stderr,
        )
        return 130
    except (
        OSError,
        UnicodeError,
        sqlite3.Error,
        AnalysisFailure,
        SubmissionError,
        ValueError,
    ) as exc:
        print(
            json.dumps(
                {"code": getattr(exc, "code", "job_error"), "message": str(exc)},
                ensure_ascii=True,
            ),
            file=sys.stderr,
        )
        return 2
