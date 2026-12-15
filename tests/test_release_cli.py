import json
import os
import sqlite3
import subprocess
import sys

import pytest

from school.application import build_application
from school.cli import main
from school.errors import AnalysisFailure
from school.execution import ProcessAnalysisAdapter
from school.journal import SQLiteJournal
from school.plugins import load_plugins
from school.release_cli import copy_database
from school.reports import validate_report


def cli(*args, expected=0, env=None):
    completed = subprocess.run(
        [sys.executable, "-m", "school", *map(str, args)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        env=env,
    )
    assert completed.returncode == expected, completed.stderr
    return json.loads(completed.stdout) if completed.stdout.strip() else None


@pytest.mark.parametrize("point,code", [("after-compute", 86), ("after-save", 87)])
def test_real_crash_recovery_and_no_duplicate_report(
    project_root, tmp_path, point, code
):
    db = tmp_path / "crash.sqlite3"
    arguments = (
        "pipeline",
        project_root / "data/submissions.jsonl",
        "--db",
        db,
        "--assignments",
        project_root / "data/assignments.json",
        "--submission-id",
        "sub-001",
        "--analyzer",
        "length",
        "--idempotency-key",
        "crash",
        "--backoff",
        "0",
        "--jitter",
        "0",
    )
    cli(*arguments, "--crash-at", point, expected=code)
    before = cli("status", "--db", db)[0]
    result = cli("resume", "--db", db)
    job = result["jobs"][0]
    assert job["job_id"] == before["job_id"]
    assert job["status"] == "succeeded"
    report = cli("report", job["job_id"], "--db", db)
    with SQLiteJournal(db) as repository:
        attempts = repository.attempts(job["job_id"])
        assert [item.status for item in attempts] == (
            ["interrupted", "succeeded"] if point == "after-compute" else ["succeeded"]
        )
        assert (
            repository.connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
            == 1
        )
    cli(*arguments)
    cli("resume", "--db", db)
    assert cli("report", job["job_id"], "--db", db) == report
    with SQLiteJournal(db) as repository:
        assert repository.attempts(job["job_id"]) == attempts


def test_broken_plugin_does_not_damage_other_jobs_and_logs_are_safe(
    project_root, tmp_path
):
    db = tmp_path / "plugins.sqlite3"
    result = cli(
        "pipeline",
        project_root / "data/extensions.jsonl",
        "--db",
        db,
        "--assignments",
        project_root / "data/assignments.json",
        "--analyzer",
        "broken",
        "--analyzer",
        "length",
        "--analyzer",
        "unavailable",
        "--plugin",
        "school.plugins:BrokenAnalyzer",
        "--plugin",
        "school.plugins:UnavailableAnalyzer",
        "--idempotency-key",
        "plugins",
        "--backoff",
        "0",
        "--jitter",
        "0",
        expected=1,
    )
    assert result["summary"]["statuses"] == {"failed": 4, "succeeded": 2}
    with SQLiteJournal(db) as repository:
        for job in repository.planned_jobs():
            assert len(repository.attempts(job.job_id)) == (
                3 if job.analyzer_id == "unavailable" else 1
            )
    output, log = tmp_path / "diagnostics.json", tmp_path / "events.jsonl"
    diagnostics = cli("diagnostics", "--db", db, "--output", output, "--log", log)
    assert json.loads(output.read_text()) == diagnostics
    assert [json.loads(line) for line in log.read_text().splitlines()] == diagnostics[
        "events"
    ]
    assert "from typing" not in log.read_text()


def test_demo_teacher_student_and_backup_restore(project_root, tmp_path):
    db = tmp_path / "demo.sqlite3"
    batch = cli(
        "pipeline",
        project_root / "data/extensions.jsonl",
        "--db",
        db,
        "--assignments",
        project_root / "data/assignments.json",
        "--analyzer",
        "declaration",
        "--idempotency-key",
        "demo",
    )
    job = batch["jobs"][0]
    assert cli("decisions", job["job_id"], "--db", db) == []
    cli(
        "decide",
        job["job_id"],
        "--db",
        db,
        "--teacher-id",
        "t-1",
        "--outcome",
        "policy_violation",
        expected=2,
    )
    first = cli(
        "decide",
        job["job_id"],
        "--db",
        db,
        "--teacher-id",
        "t-1",
        "--outcome",
        "needs_clarification",
        "--rationale",
        "Нужно пояснение",
    )
    second = cli(
        "decide",
        job["job_id"],
        "--db",
        db,
        "--teacher-id",
        "t-2",
        "--outcome",
        "no_issue",
        "--rationale",
        "Пояснение получено",
    )
    assert cli("decisions", job["job_id"], "--db", db) == [first, second]
    feedback = cli("feedback", job["job_id"], "--db", db, "--student-id", "student-001")
    assert len(feedback["feedback"]) == 2
    assert "teacher_id" not in feedback["feedback"][0]
    cli(
        "feedback",
        job["job_id"],
        "--db",
        db,
        "--student-id",
        "another-student",
        expected=2,
    )
    backup, restored = tmp_path / "backup.sqlite3", tmp_path / "restored.sqlite3"
    cli("backup", backup, "--db", db)
    cli("restore", backup, "--db", restored)
    assert (
        cli("feedback", job["job_id"], "--db", restored, "--student-id", "student-001")
        == feedback
    )
    before = restored.read_bytes()
    cli("restore", backup, "--db", restored, expected=2)
    assert restored.read_bytes() == before


def test_external_plugin_contract_and_child_process(
    project_root, tmp_path, monkeypatch, submission, context
):
    import asyncio

    monkeypatch.syspath_prepend(str(project_root / "examples"))
    plugins = ("review_plugin:ExplanationHintAnalyzer",)
    registry = build_application().registry
    load_plugins(registry, plugins)
    analyzer = registry.create("explanation_hint")
    report = analyzer.analyze(submission, context)
    validate_report(report, submission, context)
    assert report.analyzer_id == analyzer.analyzer_id
    assert report.analyzer_version == analyzer.analyzer_version
    result = asyncio.run(
        ProcessAnalysisAdapter(plugins).run(submission, analyzer.analyzer_id, context)
    )
    assert result.findings == report.findings
    environment = dict(os.environ, PYTHONPATH=str(project_root / "examples"))
    batch = cli(
        "pipeline",
        project_root / "data/extensions.jsonl",
        "--db",
        tmp_path / "external.sqlite3",
        "--assignments",
        project_root / "data/assignments.json",
        "--plugin",
        plugins[0],
        "--analyzer",
        "explanation_hint",
        "--idempotency-key",
        "external",
        env=environment,
    )
    assert all(job["status"] == "succeeded" for job in batch["jobs"])


def test_bad_schema_not_retried(project_root, tmp_path):
    result = cli(
        "pipeline",
        project_root / "data/invalid_submissions.jsonl",
        "--db",
        tmp_path / "invalid.sqlite3",
        "--assignments",
        project_root / "data/assignments.json",
        "--analyzer",
        "length",
        "--idempotency-key",
        "invalid",
        expected=1,
    )
    assert len(result["import"]["errors"]) == 11
    assert result["summary"]["attempts_total"] == len(result["jobs"]) == 2


def test_invalid_plugin_and_retry_config_do_not_import(project_root, tmp_path, capsys):
    db = tmp_path / "bad.sqlite3"
    assert (
        main(
            [
                "pipeline",
                str(project_root / "data/submissions.jsonl"),
                "--db",
                str(db),
                "--assignments",
                str(project_root / "data/assignments.json"),
                "--idempotency-key",
                "bad",
                "--max-attempts",
                "0",
            ]
        )
        == 2
    )
    assert json.loads(capsys.readouterr().err)["code"] == "release_error"
    with SQLiteJournal(db) as repository:
        assert len(repository) == 0


def test_bad_backup_does_not_leave_target(tmp_path):
    source = tmp_path / "not-a-database.sqlite3"
    target = tmp_path / "copy.sqlite3"
    source.write_text("invalid")
    with pytest.raises(sqlite3.Error):
        copy_database(source, target)
    assert not target.exists()
    target.write_text("keep")
    with pytest.raises(AnalysisFailure):
        copy_database(source, target)
    assert target.read_text() == "keep"


def test_plugin_print_and_exception_do_not_leak_to_cli(project_root, tmp_path):
    (tmp_path / "noisy_plugin.py").write_text(
        "import sys\n"
        "class NoisyAnalyzer:\n"
        "    analyzer_id = 'noisy'\n"
        "    analyzer_version = '1.0'\n"
        "    def analyze(self, submission, context):\n"
        "        print('private-token', submission.code)\n"
        "        print('private-token', file=sys.stderr)\n"
        "        raise RuntimeError('private-token')\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "school",
            "pipeline",
            str(project_root / "data/extensions.jsonl"),
            "--db",
            str(tmp_path / "noisy.sqlite3"),
            "--assignments",
            str(project_root / "data/assignments.json"),
            "--plugin",
            "noisy_plugin:NoisyAnalyzer",
            "--analyzer",
            "noisy",
            "--idempotency-key",
            "noisy",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        env=dict(os.environ, PYTHONPATH=str(tmp_path)),
    )
    assert completed.returncode == 1, completed.stderr
    assert "private-token" not in completed.stdout + completed.stderr
    assert completed.stderr == ""
    result = json.loads(completed.stdout)
    assert result["summary"]["statuses"] == {"failed": 2}
