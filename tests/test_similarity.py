import json
from dataclasses import replace

import pytest

from school.cli import main
from school.comparison import SimilarityIndex, compare_features, jaccard
from school.errors import AnalysisFailure
from school.features import (
    SimilarityConfig,
    build_features,
    feature_pipeline,
    validate_records,
)
from school.models import Assignment
from school.sources import InMemorySource


@pytest.fixture(params=["token", "ast"])
def config(request):
    return SimilarityConfig(request.param)


def features(submission, config, code, **changes):
    value = replace(submission, code=code, **changes)
    return build_features(value, Assignment(value.assignment_id, "", ()), config)


def test_copy_formatting_and_existing_evidence(submission, config):
    left = features(
        submission, config, "\ndef solve(values):\n    return sum(values)\n"
    )
    right = features(
        submission,
        config,
        "\n\ndef solve( values ):\n  return sum( values )\n",
        submission_id="other",
        student_id="another",
    )
    report = compare_features(left, right, config)
    assert report.score == 1.0
    assert report.review_required
    assert report.evidence
    for item in report.evidence:
        original = (
            left if item.submission_id == left.submission.submission_id else right
        )
        assert (
            1
            <= item.start_line
            <= item.end_line
            <= len(original.submission.code.splitlines())
        )


def test_renaming_is_normalized_only_by_ast(submission):
    for method, expected in [("ast", 1.0), ("token", None)]:
        config = SimilarityConfig(method)
        left = features(
            submission, config, "def solve(values):\n    return sum(values)\n"
        )
        right = features(
            submission,
            config,
            "def answer(items):\n    return sum(items)\n",
            submission_id="other",
            student_id="another",
        )
        report = compare_features(left, right, config)
        if expected is not None:
            assert report.score == expected
        else:
            assert report.score < 1


def test_template_is_excluded_and_lines_are_preserved(submission, config):
    template = "from math import prod\n\n"
    assignment = Assignment(submission.assignment_id, template, ())
    left = build_features(
        replace(submission, code=template + "value = 10\n"), assignment, config
    )
    right = build_features(
        replace(
            submission,
            code=template + "value = 10\n",
            submission_id="other",
            student_id="another",
        ),
        assignment,
        config,
    )
    report = compare_features(left, right, config)
    assert report.score == 1
    assert len(report.template_evidence) == 2
    assert all(item.start_line >= 3 for item in report.evidence)
    assert all(
        item.start_line == 1 and item.end_line == 2 for item in report.template_evidence
    )


def test_only_template_and_empty_code_are_uncertain(submission, config):
    assignment = Assignment(submission.assignment_id, "from math import prod\n", ())
    left = build_features(
        replace(submission, code=assignment.allowed_template), assignment, config
    )
    right = build_features(
        replace(submission, code="", submission_id="other", student_id="another"),
        assignment,
        config,
    )
    report = compare_features(left, right, config)
    assert report.score is None
    assert not report.review_required
    assert report.evidence == ()
    assert report.template_evidence


def test_syntax_error_is_explicit_for_ast(submission):
    config = SimilarityConfig("ast")
    left = features(submission, config, "def solve(values)\n    return 0\n")
    right = features(
        submission, config, "pass", submission_id="other", student_id="another"
    )
    report = compare_features(left, right, config)
    assert report.score is None
    assert report.errors and "SyntaxError" in report.errors[0]
    assert "ошибка" in report.explanation


def test_tokenizer_error_is_explicit(submission):
    item = features(submission, SimilarityConfig(), "value = (1\n")
    assert "TokenError" in item.error
    assert not item.grams


def test_comments_do_not_add_features(submission, config):
    original = features(submission, config, "value = 1\n")
    decorated = features(submission, config, "# explanation\nvalue = 1  # result\n")
    assert original.grams == decorated.grams
    assert set(decorated.locations.values()) == {(2, 2)}


@pytest.mark.parametrize(
    "change",
    [
        {"submission_id": "sub-001"},
        {"submission_id": "other", "student_id": "student-001"},
        {"submission_id": "other", "student_id": "another", "assignment_id": "other"},
    ],
)
def test_ineligible_pairs_are_rejected(submission, config, change):
    left = features(submission, config, "value = 1")
    right = features(submission, config, "value = 1", **change)
    with pytest.raises(AnalysisFailure):
        compare_features(left, right, config)


def test_top_k_excludes_self_other_assignment_and_revisions(submission, config):
    items = [
        features(submission, config, "value = 1"),
        features(submission, config, "value = 1", submission_id="revision"),
        features(
            submission, config, "value = 1", submission_id="copy", student_id="another"
        ),
        features(
            submission,
            config,
            "value = 1",
            submission_id="other",
            student_id="another",
            assignment_id="other",
        ),
    ]
    index = SimilarityIndex(iter(items))
    assert index.revision_pairs == [(submission.submission_id, "revision")]
    reports = index.top_k(submission.submission_id, config, 5)
    assert [report.right_id for report in reports] == ["copy"]
    assert len(list(index.pairs(config))) == 2


def test_index_rejects_conflict_and_records_duplicate(submission, config):
    item = features(submission, config, "value = 1")
    index = SimilarityIndex([item, item])
    assert len(index.items) == 1
    assert index.duplicate_ids == [submission.submission_id]
    with pytest.raises(AnalysisFailure):
        SimilarityIndex([item, features(submission, config, "value = 2")])


def test_pipeline_is_lazy(raw_submission, config):
    source = InMemorySource([raw_submission, {"broken": True}])
    assignments = {
        raw_submission["assignment_id"]: Assignment(
            raw_submission["assignment_id"], "", ()
        )
    }
    with source.open() as records:
        pipeline = feature_pipeline(validate_records(records), assignments, config)
        first = next(pipeline)
        assert first.submission.submission_id == raw_submission["submission_id"]
        with pytest.raises(AnalysisFailure, match="Строка JSONL 2"):
            next(pipeline)


def test_configuration_and_template_change_invalidate_features(submission, config):
    assignment = Assignment(submission.assignment_id, "", ())
    value = replace(submission, code="value = 1\n")
    first = build_features(value, assignment, config)
    changed = build_features(
        value, replace(assignment, allowed_template="value = 1\n"), config
    )
    assert first.config_hash != changed.config_hash
    updated = replace(config, version="2")
    assert build_features(value, assignment, updated).config_hash != first.config_hash
    right = replace(
        first, submission=replace(value, submission_id="other", student_id="another")
    )
    with pytest.raises(AnalysisFailure):
        compare_features(first, right, updated)


def test_adding_template_removes_shared_block(submission, config):
    template = "from math import prod\n"
    assignment = Assignment(submission.assignment_id, "", ())
    left = replace(submission, code=template)
    right = replace(left, submission_id="other", student_id="another")
    old = compare_features(
        build_features(left, assignment, config),
        build_features(right, assignment, config),
        config,
    )
    updated = replace(config, version="2", extra_templates=(template,))
    new = compare_features(
        build_features(left, assignment, updated),
        build_features(right, assignment, updated),
        updated,
    )
    assert old.score == 1
    assert new.score is None
    assert old.config_hash != new.config_hash
    assert new.template_evidence


def test_optimization_preserves_entire_report(submission, config):
    left = features(submission, config, "def solve(x):\n    return x + 1\n")
    right = features(
        submission,
        config,
        "def solve(y):\n    return y + 2\n",
        submission_id="other",
        student_id="another",
    )
    assert compare_features(left, right, config) == compare_features(
        left, right, config, reference=True
    )
    assert jaccard(left.grams, right.grams) == jaccard(right.grams, left.grams)
    assert 0 <= jaccard(left.grams, right.grams) <= 1


@pytest.mark.parametrize("threshold", [-1, 1.1, float("nan"), float("inf"), True])
def test_invalid_threshold(threshold):
    with pytest.raises(ValueError):
        SimilarityConfig(threshold=threshold)


def test_comparison_cli_and_saved_report(project_root, tmp_path, capsys):
    output = tmp_path / "result.json"
    assert (
        main(
            [
                "compare",
                str(project_root / "data/lab2/submissions.jsonl"),
                "--assignments",
                str(project_root / "data/lab2/assignments.json"),
                "--method",
                "ast",
                "--submission-id",
                "task-01-base",
                "--top-k",
                "2",
                "--output",
                str(output),
            ]
        )
        == 0
    )
    assert capsys.readouterr().err == ""
    result = json.loads(output.read_text(encoding="utf-8"))
    assert len(result["reports"]) == 2
    assert all(report["score"] == 1 for report in result["reports"])


@pytest.mark.parametrize(
    "extra", [["--threshold", "nan"], ["--submission-id", "missing"]]
)
def test_comparison_cli_configuration_error(project_root, capsys, extra):
    assert (
        main(
            [
                "compare",
                str(project_root / "data/lab2/submissions.jsonl"),
                "--assignments",
                str(project_root / "data/lab2/assignments.json"),
                *extra,
            ]
        )
        == 2
    )
    assert json.loads(capsys.readouterr().err)["code"] == "similarity_error"
