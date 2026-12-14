import math
from datetime import datetime, timezone
from uuid import uuid4

from .errors import AnalysisFailure
from .hash import stable_hash, submission_hash
from .models import AnalysisContext, AnalysisReport, Evidence, Finding, Submission


def validate_report(
    report: AnalysisReport,
    submission: Submission,
    context: AnalysisContext,
) -> None:
    if not isinstance(report, AnalysisReport):
        raise AnalysisFailure("Ожидается AnalysisReport")
    if submission.assignment_id != context.assignment.assignment_id:
        raise AnalysisFailure("Контекст относится к другому заданию")
    if (
        report.submission_id != submission.submission_id
        or report.submission_hash != submission_hash(submission)
    ):
        raise AnalysisFailure("Отчёт ссылается на другую версию сдачи")
    if report.config_hash != stable_hash(context.config_payload()):
        raise AnalysisFailure("Отчёт использует другую конфигурацию")
    for value in (report.report_id, report.analyzer_id, report.analyzer_version):
        if not isinstance(value, str) or not value.strip():
            raise AnalysisFailure(
                "Идентификаторы отчёта и версия анализатора обязательны"
            )
    if type(report.review_required) is not bool:
        raise AnalysisFailure("review_required должен быть bool")
    if not isinstance(report.created_at, str):
        raise AnalysisFailure("Время отчёта должно быть строкой ISO 8601")
    timestamp = report.created_at
    iso_timestamp = timestamp[:-1] + "+00:00" if timestamp.endswith("Z") else timestamp
    try:
        created = datetime.fromisoformat(iso_timestamp)
    except ValueError as exc:
        raise AnalysisFailure("Время отчёта имеет неверный формат") from exc
    if created.tzinfo is None or created.utcoffset() is None:
        raise AnalysisFailure("Часовой пояс времени отчёта обязателен")
    if not isinstance(report.findings, tuple):
        raise AnalysisFailure("findings должен быть кортежем наблюдений")

    for finding in report.findings:
        if not isinstance(finding, Finding):
            raise AnalysisFailure("Ожидается Finding")
        if finding.kind not in ("similarity", "rubric_feedback", "processing_error"):
            raise AnalysisFailure("Неизвестный вид наблюдения")
        score = finding.score
        if score is not None:
            if (
                type(score) not in (int, float)
                or not 0 <= score <= 1
                or not math.isfinite(score)
            ):
                raise AnalysisFailure(
                    "score должен быть конечным числом от 0 до 1 либо None"
                )
        if not isinstance(finding.explanation, str) or not finding.explanation.strip():
            raise AnalysisFailure("Объяснение наблюдения обязательно")
        if not isinstance(finding.evidence, tuple):
            raise AnalysisFailure("evidence должен быть кортежем ссылок")

        for evidence in finding.evidence:
            if not isinstance(evidence, Evidence):
                raise AnalysisFailure("Ожидается Evidence")
            if (
                evidence.submission_id != submission.submission_id
                or evidence.field not in ("text", "code")
            ):
                raise AnalysisFailure(
                    "Evidence ссылается на неизвестную сдачу или поле"
                )
            if (
                type(evidence.start_line) is not int
                or type(evidence.end_line) is not int
            ):
                raise AnalysisFailure("Номер строки должен быть int")
            lines = getattr(submission, evidence.field).splitlines()
            if not 1 <= evidence.start_line <= evidence.end_line <= len(lines):
                raise AnalysisFailure("Evidence выходит за границы исходного текста")


def make_report(
    submission: Submission,
    context: AnalysisContext,
    analyzer_id: str,
    analyzer_version: str,
    findings: tuple[Finding, ...],
    *,
    review_required: bool = False,
) -> AnalysisReport:
    report = AnalysisReport(
        report_id=str(uuid4()),
        submission_id=submission.submission_id,
        submission_hash=submission_hash(submission),
        analyzer_id=analyzer_id,
        analyzer_version=analyzer_version,
        config_hash=stable_hash(context.config_payload()),
        findings=findings,
        created_at=datetime.now(timezone.utc).isoformat(),
        review_required=review_required,
    )
    validate_report(report, submission, context)
    return report
