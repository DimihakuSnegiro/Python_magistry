import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from .application import build_application
from .assignments import load_assignments
from .errors import AnalysisFailure, SubmissionError
from .importer import import_source
from .metrics import Timing, timed
from .models import AnalysisContext, ImportReport
from .repository import InMemorySubmissionRepository
from .service import SubmissionService
from .sources import JSONLSource


def _source_error(exc: OSError | UnicodeError) -> int:
    print(
        json.dumps(
            {"code": "source_unavailable", "message": str(exc)}, ensure_ascii=True
        ),
        file=sys.stderr,
    )
    return 2


def _analyze(
    path: Path,
    assignments_path: Path,
    analyzer_names: Sequence[str],
    config_version: str,
) -> int:
    try:
        if not config_version.strip():
            raise AnalysisFailure("Версия конфигурации должна быть непустой")
        assignments = load_assignments(assignments_path)
        app = build_application()
        for name in analyzer_names:
            app.registry.create(name)
    except (OSError, UnicodeError) as exc:
        return _source_error(exc)
    except (SubmissionError, AnalysisFailure) as exc:
        print(
            json.dumps(
                {"code": "configuration_error", "message": str(exc)}, ensure_ascii=True
            ),
            file=sys.stderr,
        )
        return 2

    try:
        imported = import_source(JSONLSource(path), app.submission_service)
    except (OSError, UnicodeError) as exc:
        return _source_error(exc)

    reports: list[dict[str, object]] = []
    errors: list[dict[str, object]] = []
    for submission_id in dict.fromkeys(imported.accepted + imported.duplicate):
        submission = app.repository.get(submission_id)
        if submission is None:
            raise RuntimeError("Принятая сдача отсутствует в репозитории")
        assignment = assignments.get(submission.assignment_id)
        if assignment is None:
            errors.append(
                {"submission_id": submission_id, "message": "Задание не найдено"}
            )
            continue
        context = AnalysisContext(assignment, config_version=config_version)
        for name in analyzer_names:
            try:
                report = app.analysis_service.run(submission_id, name, context)
            except AnalysisFailure as exc:
                errors.append(
                    {
                        "submission_id": submission_id,
                        "analyzer_id": name,
                        "message": str(exc),
                    }
                )
            else:
                reports.append(asdict(report))

    print(
        json.dumps(
            {"import": asdict(imported), "reports": reports, "analysis_errors": errors},
            ensure_ascii=True,
        )
    )
    return 1 if imported.errors or errors else 0


def _benchmark(path: Path, repeat: int) -> int:
    measurements: list[Timing] = []

    @timed(measurements)
    def import_once() -> ImportReport:
        app = build_application()
        return import_source(JSONLSource(path), app.submission_service)

    try:
        summaries = [import_once() for _ in range(repeat)]
    except (OSError, UnicodeError) as exc:
        return _source_error(exc)
    print(
        json.dumps(
            {
                "repeat": repeat,
                "timings": [asdict(item) for item in measurements],
                "accepted": len(summaries[-1].accepted),
                "errors": len(summaries[-1].errors),
            },
            ensure_ascii=True,
        )
    )
    return 1 if any(summary.errors for summary in summaries) else 0


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Ожидается положительное целое число") from exc
    if number < 1:
        raise argparse.ArgumentTypeError("Ожидается положительное целое число")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="school",
        description="Приём учебных сдач из JSONL",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    import_command = commands.add_parser("import", help="Импорт файла сдач")
    import_command.add_argument("path", type=Path, help="Путь к файлу JSONL в UTF-8")
    analyze_command = commands.add_parser(
        "analyze", help="Импорт и анализ в одном процессе"
    )
    analyze_command.add_argument("path", type=Path)
    analyze_command.add_argument("--assignments", type=Path, required=True)
    analyze_command.add_argument("--analyzer", action="append", dest="analyzers")
    analyze_command.add_argument("--config-version", default="1")
    benchmark_command = commands.add_parser(
        "benchmark", help="Измерить время импорта в свежий репозиторий"
    )
    benchmark_command.add_argument("path", type=Path)
    benchmark_command.add_argument("--repeat", type=_positive_int, default=5)
    args = parser.parse_args(argv)

    if args.command == "analyze":
        return _analyze(
            args.path,
            args.assignments,
            args.analyzers or ["length", "template"],
            args.config_version,
        )
    if args.command == "benchmark":
        return _benchmark(args.path, args.repeat)

    repository = InMemorySubmissionRepository()
    service = SubmissionService(repository)

    try:
        report = import_source(JSONLSource(args.path), service)
    except (OSError, UnicodeError) as exc:
        return _source_error(exc)

    print(json.dumps(asdict(report), ensure_ascii=True))
    return 1 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
