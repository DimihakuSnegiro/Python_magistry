import copy
import json
from dataclasses import FrozenInstanceError, asdict

import pytest

from school.errors import SubmissionError
from school.parser import decode_json, parse_submission, parse_submission_json


def test_roundtrip_preserves_input_and_original_strings(raw_submission):
    before = copy.deepcopy(raw_submission)
    value = parse_submission_json(json.dumps(raw_submission, ensure_ascii=False))
    assert asdict(value) == before
    assert raw_submission == before
    assert value.ai_declaration.verified_by_student is False
    with pytest.raises(FrozenInstanceError):
        value.text = "changed"
    with pytest.raises(FrozenInstanceError):
        value.ai_declaration.used = True
    raw_submission["ai_declaration"]["used"] = True
    assert value.ai_declaration.used is False


@pytest.mark.parametrize("value", [None, [], "{}", 1, True, {1: "value"}])
def test_object_shape(value):
    with pytest.raises(SubmissionError) as caught:
        parse_submission(value)
    assert caught.value.code == "schema_error"
    assert caught.value.field == "submission"


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("schema_version", True, "schema_error"),
        ("schema_version", 1.0, "schema_error"),
        ("schema_version", "1", "schema_error"),
        ("schema_version", 2, "unsupported_version"),
        ("student_id", " \t", "schema_error"),
        ("student_id", None, "schema_error"),
        ("student_id", 42, "schema_error"),
        ("assignment_id", "", "schema_error"),
        ("submission_id", False, "schema_error"),
        ("text", None, "schema_error"),
        ("code", 123, "schema_error"),
        ("code", [], "schema_error"),
        ("template_id", " ", "schema_error"),
        ("template_id", False, "schema_error"),
        ("submitted_at", "2026-09-01T10:00:00", "schema_error"),
        ("submitted_at", "2026-02-30T10:00:00Z", "schema_error"),
        ("submitted_at", "2026-09-01T10:00:00+25:00", "schema_error"),
        ("submitted_at", 1, "schema_error"),
        ("ai_declaration", [], "schema_error"),
        ("ai_declaration", None, "schema_error"),
    ],
)
def test_schema_errors_do_not_modify_input(raw_submission, field, value, code):
    raw_submission[field] = value
    before = copy.deepcopy(raw_submission)
    with pytest.raises(SubmissionError) as caught:
        parse_submission(raw_submission)
    assert caught.value.code == code
    assert caught.value.field == field
    assert raw_submission == before
    assert set(caught.value.to_dict()) == {"code", "field", "message"}


@pytest.mark.parametrize(
    "field",
    [
        "schema_version",
        "submission_id",
        "student_id",
        "assignment_id",
        "submitted_at",
        "text",
        "code",
        "template_id",
        "ai_declaration",
    ],
)
def test_all_submission_fields_required(raw_submission, field):
    del raw_submission[field]
    with pytest.raises(SubmissionError) as caught:
        parse_submission(raw_submission)
    assert caught.value.field == field


@pytest.mark.parametrize("field", ["used", "tool", "purpose", "verified_by_student"])
def test_all_nested_fields_required(raw_submission, field):
    del raw_submission["ai_declaration"][field]
    with pytest.raises(SubmissionError) as caught:
        parse_submission(raw_submission)
    assert caught.value.field == "ai_declaration." + field


@pytest.mark.parametrize("nested", [False, True])
def test_unknown_fields_rejected(raw_submission, nested):
    target = raw_submission["ai_declaration"] if nested else raw_submission
    target["unknown"] = None
    with pytest.raises(SubmissionError) as caught:
        parse_submission(raw_submission)
    assert caught.value.field == ("ai_declaration.unknown" if nested else "unknown")


@pytest.mark.parametrize("field", ["used", "verified_by_student"])
@pytest.mark.parametrize("value", [0, 1, "false", None])
def test_declaration_boolean_types(raw_submission, field, value):
    raw_submission["ai_declaration"][field] = value
    with pytest.raises(SubmissionError) as caught:
        parse_submission(raw_submission)
    assert caught.value.field == "ai_declaration." + field


@pytest.mark.parametrize("field", ["tool", "purpose"])
@pytest.mark.parametrize("value", ["", " \t", False, 123])
def test_declaration_nullable_strings(raw_submission, field, value):
    raw_submission["ai_declaration"][field] = value
    with pytest.raises(SubmissionError) as caught:
        parse_submission(raw_submission)
    assert caught.value.field == "ai_declaration." + field


def test_ai_use_requires_tool_and_purpose(raw_submission):
    raw_submission["ai_declaration"]["used"] = True
    with pytest.raises(SubmissionError):
        parse_submission(raw_submission)
    raw_submission["ai_declaration"].update(tool="assistant", purpose="review")
    value = parse_submission(raw_submission)
    assert value.ai_declaration.used
    assert value.ai_declaration.verified_by_student is False


def test_content_requirement_and_data_only_code(raw_submission, tmp_path):
    raw_submission.update(text=" \t", code="\n")
    with pytest.raises(SubmissionError) as caught:
        parse_submission(raw_submission)
    assert caught.value.field == "text/code"
    marker = tmp_path / "executed"
    raw_submission["code"] = (
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\ninvalid python ("
    )
    assert parse_submission(raw_submission).code == raw_submission["code"]
    assert not marker.exists()


@pytest.mark.parametrize(
    "timestamp", ["2026-09-01T10:00:00Z", "2026-09-01T10:00:00.123456-05:30"]
)
def test_timestamp_representation_is_preserved(raw_submission, timestamp):
    raw_submission["submitted_at"] = timestamp
    assert parse_submission(raw_submission).submitted_at == timestamp


@pytest.mark.parametrize(
    "field",
    [
        "submission_id",
        "student_id",
        "assignment_id",
        "submitted_at",
        "text",
        "code",
        "template_id",
        "ai_declaration.tool",
        "ai_declaration.purpose",
    ],
)
@pytest.mark.parametrize("value", ["\ud800", "\udfff"])
def test_unpaired_surrogates_are_schema_errors(raw_submission, field, value):
    if field.startswith("ai_declaration."):
        raw_submission["ai_declaration"][field.split(".")[1]] = value
    else:
        raw_submission[field] = value
    with pytest.raises(SubmissionError) as caught:
        parse_submission(raw_submission)
    assert caught.value.code == "schema_error"
    assert caught.value.field == field
    assert isinstance(caught.value.__cause__, UnicodeEncodeError)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "{broken",
        "{} {}",
        '{"a":1,}',
        '{"a":1,"a":2}',
        '{"nested":{"used":false,"used":true}}',
        '{"a":1,"\\u0061":2}',
        '{"value":NaN}',
        '{"value":Infinity}',
        '{"value":-Infinity}',
    ],
)
def test_strict_json(line):
    with pytest.raises(SubmissionError) as caught:
        decode_json(line)
    assert caught.value.code == "invalid_json"


def test_syntax_error_keeps_original_cause():
    with pytest.raises(SubmissionError) as caught:
        decode_json("{broken")
    assert isinstance(caught.value.__cause__, json.JSONDecodeError)


def test_decoder_complexity_failure_has_structured_error(monkeypatch):
    error = RecursionError("decoder limit")

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr("school.parser.json.loads", fail)
    with pytest.raises(SubmissionError) as caught:
        decode_json("[]")
    assert caught.value.code == "invalid_json"
    assert caught.value.__cause__ is error


@pytest.mark.parametrize("line", ["null", "[]", "true", '"text"'])
def test_valid_json_is_not_necessarily_valid_submission(line):
    with pytest.raises(SubmissionError) as caught:
        parse_submission_json(line)
    assert caught.value.code == "schema_error"
