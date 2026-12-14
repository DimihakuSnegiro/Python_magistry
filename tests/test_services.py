from dataclasses import asdict, replace
from unittest.mock import Mock

import pytest

from school.analyzers import LengthAnalyzer
from school.errors import AnalysisFailure
from school.reports import make_report, validate_report


def test_saved_submission_analysis(app, raw_submission, context):
    app.submission_service.accept(raw_submission)
    original = asdict(app.repository.get("sub-001"))
    for name in ["length", "template", "declaration", "missing_explanation"]:
        report = app.analysis_service.run("sub-001", name, context)
        validate_report(report, app.repository.get("sub-001"), context)
    assert len(app.repository) == 1
    assert asdict(app.repository.get("sub-001")) == original


def test_analysis_preconditions(app, raw_submission, context):
    with pytest.raises(AnalysisFailure):
        app.analysis_service.run("missing", "length", context)
    app.submission_service.accept(raw_submission)
    with pytest.raises(AnalysisFailure):
        app.analysis_service.run("sub-001", "unknown", context)
    wrong = replace(
        context, assignment=replace(context.assignment, assignment_id="other")
    )
    with pytest.raises(AnalysisFailure):
        app.analysis_service.run("sub-001", "length", wrong)


def test_third_analyzer_needs_only_registration(app, raw_submission, context):
    class CustomAnalyzer(LengthAnalyzer):
        analyzer_id = "custom"

    app.submission_service.accept(raw_submission)
    app.registry.register("custom", CustomAnalyzer)
    assert (
        app.analysis_service.run("sub-001", "custom", context).analyzer_id == "custom"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"submission_hash": "bad"},
        {"config_hash": "bad"},
        {"analyzer_id": "length"},
        {"analyzer_version": "other"},
    ],
)
def test_service_rejects_defective_report_without_changing_submission(
    app, raw_submission, context, change
):
    app.submission_service.accept(raw_submission)
    original = app.repository.get("sub-001")
    good = make_report(original, context, "broken", "1.0", ())
    analyzer = Mock(analyzer_id="broken", analyzer_version="1.0")
    analyzer.analyze.return_value = replace(good, **change)
    app.registry.register("broken", lambda: analyzer)
    with pytest.raises(AnalysisFailure):
        app.analysis_service.run("sub-001", "broken", context)
    assert app.repository.get("sub-001") == original
    assert len(app.repository) == 1


def test_analyzer_exception_propagates(app, raw_submission, context):
    app.submission_service.accept(raw_submission)
    analyzer = Mock(analyzer_id="broken", analyzer_version="1.0")
    error = RuntimeError("unexpected defect")
    analyzer.analyze.side_effect = error
    app.registry.register("broken", lambda: analyzer)
    with pytest.raises(RuntimeError) as caught:
        app.analysis_service.run("sub-001", "broken", context)
    assert caught.value is error
    assert len(app.repository) == 1


def test_report_version_matches_analyzer_at_start_of_call(app, raw_submission, context):
    app.submission_service.accept(raw_submission)
    analyzer = Mock(analyzer_id="broken", analyzer_version="1.0")

    def analyze(submission, context):
        analyzer.analyzer_version = "2.0"
        return make_report(submission, context, "broken", "2.0", ())

    analyzer.analyze.side_effect = analyze
    app.registry.register("broken", lambda: analyzer)
    with pytest.raises(AnalysisFailure):
        app.analysis_service.run("sub-001", "broken", context)
