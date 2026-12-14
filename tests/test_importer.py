import copy
import io
import json
from dataclasses import asdict
from unittest.mock import patch

import pytest

from school.importer import import_source
from school.sources import InMemorySource, JSONLSource, StringIOSource


@pytest.mark.parametrize("kind", ["memory", "jsonl", "stringio"])
def test_repeat_import_is_duplicate(
    kind, app, raw_submission, second_submission, tmp_path
):
    values = [raw_submission, second_submission]
    text = "".join(json.dumps(value) + "\n" for value in values)
    path = tmp_path / "source.jsonl"
    path.write_text(text, encoding="utf-8")
    stream = io.StringIO(text)
    source = {
        "memory": InMemorySource(values),
        "jsonl": JSONLSource(path),
        "stringio": StringIOSource(stream),
    }[kind]
    try:
        first = import_source(source, app.submission_service)
        second = import_source(source, app.submission_service)
    finally:
        stream.close()
    assert first.accepted == ["sub-001", "sub-002"]
    assert first.duplicate == first.errors == []
    assert second.accepted == second.errors == []
    assert second.duplicate == ["sub-001", "sub-002"]
    assert len(app.repository) == 2
    assert first.errors is not second.errors


def test_mixed_import_keeps_successes_and_original_versions(
    app, raw_submission, second_submission, tmp_path
):
    conflict = copy.deepcopy(raw_submission)
    conflict["text"] = "changed"
    invalid = copy.deepcopy(raw_submission)
    invalid.update(submission_id="bad", student_id="")
    lines = [
        json.dumps(raw_submission),
        "{broken",
        json.dumps(raw_submission),
        json.dumps(conflict),
        json.dumps(invalid),
        json.dumps(second_submission),
    ]
    path = tmp_path / "mixed.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = import_source(JSONLSource(path), app.submission_service)
    assert report.accepted == ["sub-001", "sub-002"]
    assert report.duplicate == ["sub-001"]
    assert [(item["line_number"], item["code"]) for item in report.errors] == [
        (2, "invalid_json"),
        (4, "conflict"),
        (5, "schema_error"),
    ]
    assert all(
        set(item) == {"line_number", "code", "field", "message"}
        for item in report.errors
    )
    assert asdict(app.repository.get("sub-001")) == raw_submission
    assert len(app.repository) == 2
    assert app.repository.get("bad") is None


def test_importer_does_not_swallow_unexpected_service_failure(app, raw_submission):
    with patch.object(
        app.submission_service, "accept", side_effect=RuntimeError("unexpected")
    ):
        with pytest.raises(RuntimeError):
            import_source(InMemorySource([raw_submission]), app.submission_service)


@pytest.mark.parametrize("kind", ["memory", "jsonl", "stringio"])
def test_import_continues_after_unpaired_surrogate(
    kind, app, raw_submission, second_submission, tmp_path
):
    invalid = copy.deepcopy(raw_submission)
    invalid.update(submission_id="bad", text="\ud800")
    values = [raw_submission, invalid, second_submission]
    text = "".join(json.dumps(value) + "\n" for value in values)
    path = tmp_path / "surrogate.jsonl"
    path.write_text(text, encoding="utf-8")
    with io.StringIO(text) as stream:
        source = {
            "memory": InMemorySource(values),
            "jsonl": JSONLSource(path),
            "stringio": StringIOSource(stream),
        }[kind]
        report = import_source(source, app.submission_service)
    assert report.accepted == ["sub-001", "sub-002"]
    assert report.duplicate == []
    assert len(report.errors) == 1
    assert report.errors[0]["line_number"] == 2
    assert report.errors[0]["code"] == "schema_error"
    assert report.errors[0]["field"] == "text"
    assert app.repository.get("bad") is None
    assert len(app.repository) == 2


def test_empty_and_missing_source(app, tmp_path):
    assert asdict(import_source(InMemorySource([]), app.submission_service)) == {
        "accepted": [],
        "duplicate": [],
        "errors": [],
    }
    with pytest.raises(FileNotFoundError):
        import_source(JSONLSource(tmp_path / "missing"), app.submission_service)


def test_full_lecture_corpus_end_to_end(app, project_root):
    from school.assignments import load_assignments
    from school.models import AnalysisContext
    from school.reports import validate_report

    source = JSONLSource(project_root / "data/submissions.jsonl")
    first = import_source(source, app.submission_service)
    second = import_source(source, app.submission_service)
    assert len(first.accepted) == 12
    assert not first.errors and not first.duplicate
    assert second.duplicate == first.accepted
    assert not second.accepted and not second.errors
    context = AnalysisContext(
        load_assignments(project_root / "data/assignments.json")["assignment-01"]
    )
    count = 0
    for submission_id in first.accepted:
        value = app.repository.get(submission_id)
        for analyzer in ("length", "template"):
            report = app.analysis_service.run(submission_id, analyzer, context)
            validate_report(report, value, context)
            assert app.repository.get(submission_id) == value
            count += 1
    assert count == 24
