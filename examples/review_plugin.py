from school.models import AnalysisContext, AnalysisReport, Finding, Submission
from school.reports import make_report


class ExplanationHintAnalyzer:
    """Пример собственного plugin без дополнительных зависимостей."""

    analyzer_id = "explanation_hint"
    analyzer_version = "1.0"

    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        missing = not submission.text.strip()
        finding = Finding(
            "rubric_feedback",
            None,
            (),
            "Добавьте пояснение решения." if missing else "Пояснение представлено.",
        )
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
            review_required=missing,
        )
