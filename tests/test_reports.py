from dataclasses import replace
from datetime import datetime
from uuid import UUID

import pytest

from school.errors import AnalysisFailure
from school.hash import stable_hash, submission_hash
from school.models import Evidence, Finding
from school.reports import make_report, validate_report


@pytest.fixture
def report(submission, context):
    finding = Finding(
        "rubric_feedback", None, (Evidence("sub-001", "code", 2, 3),), "Объяснение"
    )
    return make_report(submission, context, "length", "1.0", (finding,))


def test_report_links_exact_input_configuration_and_run(report, submission, context):
    validate_report(report, submission, context)
    assert UUID(report.report_id).version == 4
    assert datetime.fromisoformat(report.created_at).utcoffset() is not None
    assert report.submission_hash == submission_hash(submission)
    assert report.config_hash == stable_hash(context.config_payload())
    assert report.review_required is False
    second = make_report(submission, context, "length", "1.0", report.findings)
    assert report.report_id != second.report_id
    assert report.findings == second.findings


@pytest.mark.parametrize(
    "field,value",
    [
        ("report_id", ""),
        ("analyzer_id", " "),
        ("analyzer_version", None),
        ("submission_id", "other"),
        ("submission_hash", "bad"),
        ("config_hash", "bad"),
        ("review_required", 1),
        ("created_at", "2026-09-01T10:00:00"),
        ("created_at", None),
        ("created_at", "bad"),
        ("findings", []),
    ],
)
def test_report_invariants(report, submission, context, field, value):
    with pytest.raises(AnalysisFailure):
        validate_report(replace(report, **{field: value}), submission, context)


@pytest.mark.parametrize(
    "score",
    [True, False, float("nan"), float("inf"), -float("inf"), 1.5, -0.1, "0.5", 10**400],
)
def test_invalid_score_rejected(report, submission, context, score):
    finding = replace(report.findings[0], score=score)
    with pytest.raises(AnalysisFailure):
        validate_report(replace(report, findings=(finding,)), submission, context)


@pytest.mark.parametrize("score", [None, 0, 0.5, 1])
def test_valid_score(report, submission, context, score):
    finding = replace(report.findings[0], score=score)
    validate_report(replace(report, findings=(finding,)), submission, context)


@pytest.mark.parametrize(
    "changes",
    [
        {"start_line": 0},
        {"start_line": True},
        {"start_line": 2.0},
        {"end_line": 99},
        {"start_line": 4},
        {"field": "missing"},
        {"submission_id": "other"},
    ],
)
def test_evidence_must_reference_original_existing_lines(
    report, submission, context, changes
):
    evidence = replace(report.findings[0].evidence[0], **changes)
    finding = replace(report.findings[0], evidence=(evidence,))
    with pytest.raises(AnalysisFailure):
        validate_report(replace(report, findings=(finding,)), submission, context)


@pytest.mark.parametrize(
    "change", [{"explanation": " "}, {"kind": "unknown"}, {"evidence": []}]
)
def test_finding_contract(report, submission, context, change):
    finding = replace(report.findings[0], **change)
    with pytest.raises(AnalysisFailure):
        validate_report(replace(report, findings=(finding,)), submission, context)


def test_wrong_nested_types_are_analysis_failures(report, submission, context):
    for value in [
        {},
        replace(report, findings=(object(),)),
        replace(report, findings=(replace(report.findings[0], evidence=(object(),)),)),
    ]:
        with pytest.raises(AnalysisFailure):
            validate_report(value, submission, context)


def test_changed_configuration_invalidates_previous_report(report, submission, context):
    for changed in [
        replace(context, config_version="2"),
        replace(
            context, assignment=replace(context.assignment, allowed_template="other")
        ),
    ]:
        with pytest.raises(AnalysisFailure):
            validate_report(report, submission, changed)
        current = make_report(submission, changed, "length", "1.0", report.findings)
        assert current.config_hash != report.config_hash


def test_make_report_validates_before_return(submission, context):
    finding = Finding(
        "rubric_feedback", None, (Evidence("sub-001", "text", 0, 1),), "Объяснение"
    )
    with pytest.raises(AnalysisFailure):
        make_report(submission, context, "length", "1.0", (finding,))
