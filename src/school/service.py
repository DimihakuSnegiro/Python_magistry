from .errors import AnalysisFailure, SubmissionError
from .hash import submission_hash
from .models import Acceptance, AnalysisContext, AnalysisReport
from .parser import parse_submission
from .registry import AnalyzerRegistry
from .reports import validate_report
from .repository import SubmissionRepository


class SubmissionService:
    def __init__(self, repository: SubmissionRepository) -> None:
        self._repository = repository

    def accept(self, raw_data: object) -> Acceptance:
        submission = parse_submission(raw_data)
        content_hash = submission_hash(submission)
        existing_submission = self._repository.get(submission.submission_id)

        if existing_submission is not None:
            existing_hash = submission_hash(existing_submission)

            if content_hash == existing_hash:
                return Acceptance(
                    status="duplicate",
                    submission_id=submission.submission_id,
                    content_hash=content_hash,
                )

            else:
                raise SubmissionError(
                    "conflict",
                    "submission_id",
                    "сдача с таким id имеет другое содержимое",
                )

        self._repository.add(submission)

        return Acceptance(
            status="accepted",
            submission_id=submission.submission_id,
            content_hash=content_hash,
        )


class AnalysisService:
    def __init__(
        self,
        repository: SubmissionRepository,
        registry: AnalyzerRegistry,
    ) -> None:
        self._repository = repository
        self._registry = registry

    def run(
        self,
        submission_id: str,
        analyzer_name: str,
        context: AnalysisContext,
    ) -> AnalysisReport:
        submission = self._repository.get(submission_id)
        if submission is None:
            raise AnalysisFailure("Анализ возможен только после приёма сдачи")
        if submission.assignment_id != context.assignment.assignment_id:
            raise AnalysisFailure("Контекст относится к другому заданию")

        analyzer = self._registry.create(analyzer_name)
        analyzer_id = analyzer.analyzer_id
        analyzer_version = analyzer.analyzer_version
        report = analyzer.analyze(submission, context)
        validate_report(report, submission, context)

        if (
            report.analyzer_id != analyzer_id
            or report.analyzer_version != analyzer_version
        ):
            raise AnalysisFailure("Отчёт не соответствует вызванному анализатору")

        return report
