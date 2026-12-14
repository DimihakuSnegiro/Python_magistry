from dataclasses import asdict, replace

import pytest

from school.analyzers import (
    DeclarationAnalyzer,
    LengthAnalyzer,
    MissingExplanationAnalyzer,
    TemplateAnalyzer,
    nonempty_line_numbers,
    template_ranges,
)
from school.errors import AnalysisFailure
from school.reports import validate_report


@pytest.mark.parametrize(
    "factory",
    [LengthAnalyzer, TemplateAnalyzer, DeclarationAnalyzer, MissingExplanationAnalyzer],
)
def test_common_analyzer_contract(factory, submission, context):
    before = asdict(submission)
    analyzer = factory()
    first = analyzer.analyze(submission, context)
    second = analyzer.analyze(submission, context)
    validate_report(first, submission, context)
    validate_report(second, submission, context)
    assert first.analyzer_id == analyzer.analyzer_id
    assert first.analyzer_version == analyzer.analyzer_version
    assert first.findings == second.findings
    assert first.submission_hash == second.submission_hash
    assert first.config_hash == second.config_hash
    assert first.report_id != second.report_id
    assert asdict(submission) == before
    for finding in first.findings:
        assert finding.explanation.strip()
        assert finding.score is None
    with pytest.raises(AnalysisFailure):
        analyzer.analyze(
            submission,
            replace(
                context, assignment=replace(context.assignment, assignment_id="other")
            ),
        )


@pytest.mark.parametrize(
    "text,numbers",
    [("", ()), (" \t\n\r\n", ()), ("a\n", (1,)), ("\n a \n\n b\n", (2, 4))],
)
def test_nonempty_lines_keep_original_positions(text, numbers):
    assert nonempty_line_numbers(text) == numbers


def test_length_report_has_separate_counts_and_original_evidence(submission, context):
    report = LengthAnalyzer().analyze(submission, context)
    finding = report.findings[0]
    assert "text=1, code=4" in finding.explanation
    assert [
        (item.field, item.start_line, item.end_line) for item in finding.evidence
    ] == [
        ("text", 2, 2),
        ("code", 2, 2),
        ("code", 3, 3),
        ("code", 5, 5),
        ("code", 6, 6),
    ]


@pytest.mark.parametrize(
    "source,template,expected",
    [
        ("a\nb\n", "a\nb\n", ((1, 2),)),
        ("a\nb\na\nb\n", "a\nb", ((1, 2), (3, 4))),
        ("a\na\na\n", "a\na", ((1, 2), (2, 3))),
        ("\na\nb\n", "a\nb", ((2, 3),)),
        ("a\r\nb\r\n", "a\nb\n", ((1, 2),)),
        (" a\nb\n", "a\nb", ()),
        ("a \nb\n", "a\nb", ()),
        ("prefix a suffix", "a", ()),
        ("a\nx\nb", "a\nb", ()),
        ("a", "a\nb", ()),
        ("", "a", ()),
        ("a", "", ()),
        ("a", " \n", ()),
    ],
)
def test_exact_template_search(source, template, expected):
    assert template_ranges(source, template) == expected


def test_template_report_all_matches_and_allowed_explanation(submission, context):
    finding = TemplateAnalyzer().analyze(submission, context).findings[0]
    assert finding.kind == "similarity"
    assert finding.score is None
    assert "допустимое совпадение" in finding.explanation
    assert [(item.start_line, item.end_line) for item in finding.evidence] == [
        (2, 3),
        (5, 6),
    ]


def test_template_scans_code_only(submission, context):
    value = replace(submission, text="first\nsecond", code="pass")
    finding = TemplateAnalyzer().analyze(value, context).findings[0]
    assert finding.evidence == ()
    assert "не найдено" in finding.explanation


@pytest.mark.parametrize(
    "used,verified,review",
    [
        (False, False, False),
        (False, True, False),
        (True, False, True),
        (True, True, False),
    ],
)
def test_declaration_feedback_is_self_report(
    submission, context, used, verified, review
):
    declaration = replace(
        submission.ai_declaration,
        used=used,
        verified_by_student=verified,
        tool="assistant" if used else None,
        purpose="review" if used else None,
    )
    report = DeclarationAnalyzer().analyze(
        replace(submission, ai_declaration=declaration), context
    )
    assert report.review_required is review
    assert report.findings[0].score is None


@pytest.mark.parametrize(
    "tool,purpose,missing",
    [
        (None, "объяснение алгоритма", {"tool"}),
        ("Codex", " \t", {"purpose"}),
        ("", None, {"tool", "purpose"}),
    ],
)
def test_incomplete_declaration_requires_review(app, submission, context, tool, purpose, missing):
    declaration = replace(
        submission.ai_declaration, used=True, verified_by_student=True, tool=tool, purpose=purpose
    )
    analyzer = app.registry.create("declaration")
    report = analyzer.analyze(replace(submission, ai_declaration=declaration), context)
    assert report.review_required
    finding, = report.findings
    assert finding.kind == "rubric_feedback"
    for field in ("tool", "purpose"):
        assert (field in finding.explanation) == (field in missing)


@pytest.mark.parametrize(
    "text,code,missing",
    [
        ("", "pass", True),
        (" \n", "pass", True),
        ("Объяснение", "pass", False),
        ("Объяснение", "", False),
    ],
)
def test_missing_explanation(submission, context, text, code, missing):
    value = replace(submission, text=text, code=code)
    report = MissingExplanationAnalyzer().analyze(value, context)
    assert report.review_required is missing
    assert report.findings[0].score is None
    assert bool(report.findings[0].evidence) is missing
