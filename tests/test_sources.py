import copy
import io
import json
from unittest.mock import patch

import pytest

from school.sources import InMemorySource, JSONLSource, StringIOSource


@pytest.mark.parametrize("kind", ["memory", "jsonl", "stringio"])
def test_common_source_contract(kind, raw_submission, second_submission, tmp_path):
    values = [raw_submission, second_submission]
    encoded = "".join(json.dumps(value, ensure_ascii=False) + "\n" for value in values)
    path = tmp_path / "submissions.jsonl"
    path.write_text(encoded, encoding="utf-8")
    stream = io.StringIO(encoded)
    sources = {
        "memory": InMemorySource(values),
        "jsonl": JSONLSource(path),
        "stringio": StringIOSource(stream),
    }
    source = sources[kind]
    try:
        with source.open() as records:
            first = list(records)
        with source.open() as records:
            second = list(records)
        assert [item.line_number for item in first] == [1, 2]
        assert [item.raw_data for item in first] == values
        assert all(item.parse_error is None for item in first)
        assert first == second
    finally:
        stream.close()


def test_memory_source_copies_both_input_and_output(raw_submission):
    values = [raw_submission]
    expected = copy.deepcopy(values)
    source = InMemorySource(values)
    raw_submission["ai_declaration"]["used"] = True
    values.append({})
    with source.open() as records:
        first = next(records)
        assert first.raw_data == expected[0]
        first.raw_data["ai_declaration"]["used"] = True
    with source.open() as records:
        assert next(records).raw_data == expected[0]


@pytest.mark.parametrize("kind", ["jsonl", "stringio"])
def test_text_sources_continue_after_invalid_and_blank_lines(kind, tmp_path):
    encoded = '{"first":1}\n{broken\n\n \t\n{"x":NaN}\n{"x":1,"x":2}\n{"last":2}\n'
    path = tmp_path / "mixed.jsonl"
    path.write_text(encoded, encoding="utf-8")
    stream = io.StringIO(encoded)
    source = JSONLSource(path) if kind == "jsonl" else StringIOSource(stream)
    try:
        with source.open() as records:
            loaded = list(records)
        assert [item.line_number for item in loaded] == list(range(1, 8))
        assert loaded[0].raw_data == {"first": 1}
        assert loaded[-1].raw_data == {"last": 2}
        assert all(item.parse_error.code == "invalid_json" for item in loaded[1:-1])
    finally:
        stream.close()


@pytest.mark.parametrize("mode", ["full", "break", "exception"])
def test_jsonl_closes_file_in_all_exit_paths(tmp_path, mode):
    path = tmp_path / "source.jsonl"
    path.write_text("{}\n{}\n", encoding="utf-8")
    with path.open(encoding="utf-8") as handle:
        with patch("school.sources.Path.open", return_value=handle):
            if mode == "exception":
                with pytest.raises(RuntimeError, match="consumer"):
                    with JSONLSource(path).open() as records:
                        next(records)
                        raise RuntimeError("consumer")
            else:
                with JSONLSource(path).open() as records:
                    for _ in records:
                        if mode == "break":
                            break
        assert handle.closed


def test_stringio_owner_keeps_stream_open():
    stream = io.StringIO("{}\n{}\n")
    try:
        source = StringIOSource(stream)
        with pytest.raises(RuntimeError):
            with source.open() as records:
                next(records)
                raise RuntimeError("consumer")
        assert not stream.closed
        with source.open() as records:
            assert len(list(records)) == 2
    finally:
        stream.close()


@pytest.mark.parametrize("kind", ["jsonl", "stringio"])
@pytest.mark.parametrize("suffix", ["\n{}\n", ""])
def test_oversized_record_is_bounded_and_keeps_physical_line_numbers(
    kind, suffix, tmp_path
):
    text = '"' + "x" * 100 + '"' + suffix
    path = tmp_path / "large.jsonl"
    path.write_text(text, encoding="utf-8")
    stream = io.StringIO(text)
    source = (
        JSONLSource(path, max_record_chars=8)
        if kind == "jsonl"
        else StringIOSource(stream, max_record_chars=8)
    )
    try:
        with source.open() as records:
            loaded = list(records)
        assert loaded[0].line_number == 1
        assert loaded[0].parse_error.code == "invalid_json"
        if suffix:
            assert len(loaded) == 2
            assert loaded[1].line_number == 2
            assert loaded[1].raw_data == {}
        else:
            assert len(loaded) == 1
    finally:
        stream.close()


@pytest.mark.parametrize("limit", [0, -1, True])
def test_invalid_record_limit(limit, tmp_path):
    with pytest.raises(ValueError):
        JSONLSource(tmp_path / "source", max_record_chars=limit)


def test_missing_or_bad_encoding_is_source_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        with JSONLSource(tmp_path / "missing").open():
            pass
    path = tmp_path / "bad.jsonl"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(UnicodeError):
        with JSONLSource(path).open() as records:
            list(records)


def test_sources_do_not_validate_domain_schema():
    with StringIOSource(io.StringIO('null\n[]\n{"student_id":""}\n')).open() as records:
        values = list(records)
    assert [item.raw_data for item in values] == [None, [], {"student_id": ""}]
    assert all(item.parse_error is None for item in values)
