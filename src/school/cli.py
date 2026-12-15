import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from .application import build_application
from .assignments import load_assignments
from .comparison import SimilarityIndex
from .errors import AnalysisFailure, SubmissionError
from .evaluation import evaluate_corpus
from .features import SimilarityConfig, feature_pipeline, validate_records
from .importer import import_source
from .job_cli import add_job_commands, job_command
from .metrics import Timing, timed
from .models import AnalysisContext, ImportReport
from .performance import profile_similarity
from .release_cli import RELEASE_COMMANDS, add_release_commands, release_command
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


def _similarity_command(args: argparse.Namespace) -> int:
    try:
        if args.command == "compare":
            templates = tuple(
                path.read_text(encoding="utf-8") for path in args.templates
            )
            config = SimilarityConfig(
                args.method, args.threshold, args.config_version, templates
            )
            assignments = load_assignments(args.assignments)
            with JSONLSource(args.path).open() as records:
                index = SimilarityIndex(
                    feature_pipeline(validate_records(records), assignments, config)
                )
            reports = (
                index.top_k(args.submission_id, config, args.top_k)
                if args.submission_id
                else index.pairs(config)
            )
            result: dict[str, object] = {
                "method": config.method,
                "config_version": config.version,
                "reports": [asdict(report) for report in reports],
                "duplicate_ids": index.duplicate_ids,
                "revision_pairs": index.revision_pairs,
            }
        elif args.command == "evaluate":
            result = evaluate_corpus(args.path)
        else:
            result = profile_similarity(
                args.output_dir,
                sizes=tuple(args.sizes),
                repeat=args.repeat,
                seed=args.seed,
                queries=args.queries,
            )
        payload = json.dumps(result, ensure_ascii=True, indent=2)
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(payload + "\n", encoding="utf-8")
            print(json.dumps({"output": str(args.output)}, ensure_ascii=True))
        elif args.command == "profile-similarity":
            print(
                json.dumps(
                    {"output": str(args.output_dir / "performance.json")},
                    ensure_ascii=True,
                )
            )
        else:
            print(payload)
    except (OSError, UnicodeError) as exc:
        return _source_error(exc)
    except (AnalysisFailure, SubmissionError, ValueError) as exc:
        print(
            json.dumps(
                {"code": "similarity_error", "message": str(exc)}, ensure_ascii=True
            ),
            file=sys.stderr,
        )
        return 2
    return 0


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
    analyze_command.add_argument("path", type=Path, nargs="?")
    analyze_command.add_argument("--assignments", type=Path, required=True)
    analyze_command.add_argument("--analyzer", action="append", dest="analyzers")
    analyze_command.add_argument("--config-version", default="1")
    add_job_commands(commands, analyze_command)
    add_release_commands(commands)
    benchmark_command = commands.add_parser(
        "benchmark", help="Измерить время импорта в свежий репозиторий"
    )
    benchmark_command.add_argument("path", type=Path)
    benchmark_command.add_argument("--repeat", type=_positive_int, default=5)
    compare_command = commands.add_parser(
        "compare", help="Сходство кода одного задания"
    )
    compare_command.add_argument("path", type=Path)
    compare_command.add_argument("--assignments", type=Path, required=True)
    compare_command.add_argument("--method", choices=("token", "ast"), default="token")
    compare_command.add_argument("--threshold", type=float, default=0.8)
    compare_command.add_argument("--config-version", default="1")
    compare_command.add_argument(
        "--template", type=Path, action="append", dest="templates", default=[]
    )
    compare_command.add_argument("--submission-id")
    compare_command.add_argument("--top-k", type=_positive_int, default=5)
    compare_command.add_argument("--output", type=Path)
    evaluate_command = commands.add_parser(
        "evaluate", help="Настройка порогов и оценка двух методов"
    )
    evaluate_command.add_argument("path", type=Path)
    evaluate_command.add_argument("--output", type=Path)
    profile_command = commands.add_parser(
        "profile-similarity", help="Замеры времени, памяти и cProfile"
    )
    profile_command.add_argument(
        "--output-dir", type=Path, default=Path("reports/lab2")
    )
    profile_command.add_argument(
        "--sizes", type=_positive_int, nargs="+", default=[100, 1000, 5000]
    )
    profile_command.add_argument("--repeat", type=_positive_int, default=3)
    profile_command.add_argument("--seed", type=int, default=42)
    profile_command.add_argument("--queries", type=_positive_int, default=3)
    profile_command.set_defaults(output=None)
    args = parser.parse_args(argv)

    if args.command in RELEASE_COMMANDS:
        return release_command(args)

    if args.command in ("submit", "status", "report", "cancel", "benchmark-jobs"):
        return job_command(args)
    if args.command == "analyze":
        if args.db is not None:
            return job_command(args)
        if args.path is None or args.submission_ids or args.idempotency_key:
            parser.error("Для анализа сохранённых сдач укажите --db")

    if args.command in ("compare", "evaluate", "profile-similarity"):
        return _similarity_command(args)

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
