from typing import Protocol

from .errors import AnalysisFailure
from .models import AnalysisContext, AnalysisReport, Evidence, Finding, Submission
from .reports import make_report


def nonempty_line_numbers(text: str) -> tuple[int, ...]:
    numbers = []

    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            numbers.append(number)

    return tuple(numbers)


def count_nonempty_lines(text: str) -> int:
    return len(nonempty_line_numbers(text))


def template_ranges(source_code: str, template: str) -> tuple[tuple[int, int], ...]:
    if not template.strip():
        return ()

    source_lines = source_code.splitlines()
    template_lines = template.splitlines()
    width = len(template_lines)
    ranges = []

    for index in range(len(source_lines) - width + 1):
        if source_lines[index : index + width] == template_lines:
            ranges.append((index + 1, index + width))

    return tuple(ranges)


class Analyzer(Protocol):
    @property
    def analyzer_id(self) -> str: ...

    @property
    def analyzer_version(self) -> str: ...

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport: ...


class LengthAnalyzer:
    analyzer_id = "length"
    analyzer_version = "1.0"

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        text_numbers = nonempty_line_numbers(submission.text)
        code_numbers = nonempty_line_numbers(submission.code)
        evidence: list[Evidence] = []

        for number in text_numbers:
            evidence.append(
                Evidence(
                    submission_id=submission.submission_id,
                    field="text",
                    start_line=number,
                    end_line=number,
                )
            )

        for number in code_numbers:
            evidence.append(
                Evidence(
                    submission_id=submission.submission_id,
                    field="code",
                    start_line=number,
                    end_line=number,
                )
            )

        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=tuple(evidence),
            explanation=(
                f"Непустые строки: text={len(text_numbers)}, code={len(code_numbers)}. "
                "Длина не оценивает корректность решения."
            ),
        )

        return make_report(
            submission=submission,
            context=context,
            analyzer_id=self.analyzer_id,
            analyzer_version=self.analyzer_version,
            findings=(finding,),
        )


class TemplateAnalyzer:
    analyzer_id = "template"
    analyzer_version = "1.0"

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        if submission.assignment_id != context.assignment.assignment_id:
            raise AnalysisFailure("Контекст относится к другому заданию")

        ranges = template_ranges(submission.code, context.assignment.allowed_template)
        evidence = tuple(
            Evidence(
                submission_id=submission.submission_id,
                field="code",
                start_line=start,
                end_line=end,
            )
            for start, end in ranges
        )

        if ranges:
            explanation = (
                f"Найдены разрешённые блоки шаблона: {len(ranges)}. "
                "Это допустимое совпадение и не является доказательством плагиата."
            )
        else:
            explanation = (
                "Точное совпадение с разрешённым шаблоном не найдено. "
                "Нечёткое сходство не проверялось."
            )

        finding = Finding(
            kind="similarity",
            score=None,
            evidence=evidence,
            explanation=explanation,
        )

        return make_report(
            submission=submission,
            context=context,
            analyzer_id=self.analyzer_id,
            analyzer_version=self.analyzer_version,
            findings=(finding,),
        )


class DeclarationAnalyzer:
    analyzer_id = "declaration"
    analyzer_version = "1.1"

    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        declaration = submission.ai_declaration
        review_required = False
        if declaration.used:
            missing = []
            if not (declaration.tool or "").strip():
                missing.append("tool")
            if not (declaration.purpose or "").strip():
                missing.append("purpose")
            review_required = bool(missing) or not declaration.verified_by_student
            if missing:
                explanation = (
                    "Использование ИИ заявлено. Для проверки декларации "
                    f"заполните следующие поля: {', '.join(missing)}."
                )
            else:
                explanation = (
                    f"Использование ИИ заявлено. Инструмент: {declaration.tool}; "
                    f"цель: {declaration.purpose}. Декларация является самоотчётом студента."
                )
        else:
            explanation = (
                "Использование ИИ не заявлено. Авторство автоматически не определялось."
            )
        finding = Finding("rubric_feedback", None, (), explanation)
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
            review_required=review_required,
        )


class MissingExplanationAnalyzer:
    analyzer_id = "missing_explanation"
    analyzer_version = "1.0"

    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        missing = not submission.text.strip() and bool(submission.code.strip())
        explanation = (
            "Код представлен без текстового объяснения. Требуется проверка преподавателем."
            if missing
            else "Отсутствие объяснения при непустом коде не обнаружено."
        )
        evidence = (
            tuple(
                Evidence(submission.submission_id, "code", number, number)
                for number in nonempty_line_numbers(submission.code)
            )
            if missing
            else ()
        )
        finding = Finding("rubric_feedback", None, evidence, explanation)
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
            review_required=missing,
        )
