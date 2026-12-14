import json
import subprocess
import sys

import pytest

from school.cli import main


def cli(*args, expected=0):
    result = subprocess.run(
        [sys.executable, "-m", "school", *map(str, args)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert result.returncode == expected, result.stderr
    return json.loads(result.stdout)


def test_persistent_cli_across_processes(project_root, tmp_path):
    db = tmp_path / "school.sqlite3"
    imported = cli("submit", project_root / "data/submissions.jsonl", "--db", db)
    assert len(imported["accepted"]) == 12
    args = (
        "analyze",
        "--db",
        db,
        "--submission-id",
        "sub-001",
        "--assignments",
        project_root / "data/assignments.json",
        "--analyzer",
        "length",
        "--idempotency-key",
        "request-1",
    )
    first = cli(*args)["jobs"][0]
    assert first["status"] == "succeeded"
    repeated = cli(*args)["jobs"][0]
    assert repeated == first
    assert cli("status", first["job_id"], "--db", db) == first
    report = cli("report", first["job_id"], "--db", db)
    assert report["submission_hash"] == first["submission_hash"]
    assert report["analyzer_id"] == "length"
    assert len(cli("status", "--db", db)) == 1
    conflict = cli(*args, "--config-version", "2", expected=1)
    assert conflict["errors"][0]["code"] == "conflict"


def test_batch_cli_queue_limit_and_saved_submissions(project_root, tmp_path, capsys):
    db = tmp_path / "queue.sqlite3"
    assert (
        main(
            [
                "analyze",
                str(project_root / "data/submissions.jsonl"),
                "--db",
                str(db),
                "--assignments",
                str(project_root / "data/assignments.json"),
                "--analyzer",
                "length",
                "--queue-limit",
                "1",
            ]
        )
        == 1
    )
    result = json.loads(capsys.readouterr().out)
    assert len(result["import"]["accepted"]) == 12
    assert len(result["jobs"]) == 1
    assert len(result["errors"]) == 11
    assert all(error["code"] == "queue_full" for error in result["errors"])
    assert result["jobs"][0]["status"] == "succeeded"


@pytest.mark.parametrize(
    "mode,extra,status",
    [
        ("error", [], "failed"),
        ("hang", ["--timeout", "0.05"], "timed_out"),
    ],
)
def test_controlled_adapters(project_root, tmp_path, capsys, mode, extra, status):
    assert (
        main(
            [
                "analyze",
                str(project_root / "data/submissions.jsonl"),
                "--db",
                str(tmp_path / "adapter.sqlite3"),
                "--assignments",
                str(project_root / "data/assignments.json"),
                "--submission-id",
                "sub-001",
                "--analyzer",
                "length",
                "--adapter",
                mode,
                *extra,
            ]
        )
        == 1
    )
    result = json.loads(capsys.readouterr().out)
    assert result["jobs"][0]["status"] == status


def test_bad_configuration_does_not_import(project_root, tmp_path, capsys):
    assert (
        main(
            [
                "analyze",
                str(project_root / "data/submissions.jsonl"),
                "--db",
                str(tmp_path / "bad.sqlite3"),
                "--assignments",
                str(project_root / "data/assignments.json"),
                "--concurrency-limit",
                "0",
            ]
        )
        == 2
    )
    assert json.loads(capsys.readouterr().err)["code"] == "job_error"
