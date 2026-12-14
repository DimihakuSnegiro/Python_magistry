import json
import os
import subprocess
import sys

import pytest

from school.cli import main


def test_successful_import_and_duplicate_stdout(raw_submission, tmp_path, capsys):
    path = tmp_path / "работы студентов.jsonl"
    path.write_text((json.dumps(raw_submission) + "\n") * 2, encoding="utf-8")
    assert main(["import", str(path)]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == {
        "accepted": ["sub-001"],
        "duplicate": ["sub-001"],
        "errors": [],
    }


def test_import_record_errors_return_one(project_root, capsys):
    assert main(["import", str(project_root / "data/invalid_submissions.jsonl")]) == 1
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert report["accepted"] == ["sub-001", "sub-002"]
    assert report["duplicate"] == ["sub-001"]
    assert report["errors"]
    assert output.err == ""


def test_import_surrogate_is_record_error_and_keeps_next_submission(
    raw_submission, second_submission, tmp_path, capsys
):
    raw_submission["text"] = "\ud800"
    path = tmp_path / "surrogate.jsonl"
    path.write_text(
        json.dumps(raw_submission) + "\n" + json.dumps(second_submission) + "\n",
        encoding="utf-8",
    )
    assert main(["import", str(path)]) == 1
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert output.err == ""
    assert report["accepted"] == ["sub-002"]
    assert len(report["errors"]) == 1
    assert report["errors"][0]["line_number"] == 1
    assert report["errors"][0]["code"] == "schema_error"


@pytest.mark.parametrize("kind", ["missing", "encoding"])
def test_unavailable_source_returns_two(kind, tmp_path, capsys):
    path = tmp_path / "bad.jsonl"
    if kind == "encoding":
        path.write_bytes(b"\xff\xfe")
    assert main(["import", str(path)]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert json.loads(output.err)["code"] == "source_unavailable"


def test_analysis_command_runs_all_requested_analyzers(project_root, capsys):
    arguments = [
        "analyze",
        str(project_root / "data/extensions.jsonl"),
        "--assignments",
        str(project_root / "data/assignments.json"),
        "--analyzer",
        "declaration",
        "--analyzer",
        "missing_explanation",
    ]
    assert main(arguments) == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert len(result["reports"]) == 4
    assert result["analysis_errors"] == []
    assert any(report["review_required"] for report in result["reports"])
    assert output.err == ""


@pytest.mark.parametrize(
    "extra", [["--analyzer", "unknown"], ["--config-version", " "]]
)
def test_analysis_configuration_fails_before_processing(project_root, capsys, extra):
    assert (
        main(
            [
                "analyze",
                str(project_root / "data/submissions.jsonl"),
                "--assignments",
                str(project_root / "data/assignments.json"),
                *extra,
            ]
        )
        == 2
    )
    output = capsys.readouterr()
    assert output.out == ""
    assert json.loads(output.err)["code"] == "configuration_error"


def test_unknown_assignment_is_analysis_error(project_root, tmp_path, capsys):
    path = tmp_path / "assignments.json"
    path.write_text("[]", encoding="utf-8")
    assert (
        main(
            [
                "analyze",
                str(project_root / "data/submissions.jsonl"),
                "--assignments",
                str(path),
            ]
        )
        == 1
    )
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert len(result["analysis_errors"]) == 12
    assert result["reports"] == []


def test_benchmark_uses_separate_repositories(project_root, capsys):
    assert (
        main(
            ["benchmark", str(project_root / "data/submissions.jsonl"), "--repeat", "3"]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["accepted"] == 12
    assert result["errors"] == 0
    assert len(result["timings"]) == 3
    assert all(item["duration_ms"] >= 0 for item in result["timings"])


@pytest.mark.parametrize(
    "arguments,exit_code",
    [
        ([], 2),
        (["import"], 2),
        (["--help"], 0),
        (["benchmark", "file", "--repeat", "0"], 2),
    ],
)
def test_argument_handling(arguments, exit_code, capsys):
    with pytest.raises(SystemExit) as caught:
        main(arguments)
    assert caught.value.code == exit_code


def test_cli_module_entry_point_from_another_directory(tmp_path, project_root):
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["PYTHONUTF8"] = "1"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "school",
            "import",
            str(project_root / "data/submissions.jsonl"),
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert len(json.loads(result.stdout)["accepted"]) == 12


def test_unicode_ids_survive_legacy_console_encoding(raw_submission, tmp_path):
    raw_submission["submission_id"] = "работа-😀"
    path = tmp_path / "unicode.jsonl"
    path.write_text(json.dumps(raw_submission), encoding="utf-8")
    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "cp1251"
    result = subprocess.run(
        [sys.executable, "-m", "school", "import", str(path)],
        env=environment,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["accepted"] == ["работа-😀"]
