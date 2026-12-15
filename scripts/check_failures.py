"""Повторить отказы ЛР 4 в отдельных процессах и сохранить измерения."""

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from school.journal import SQLiteJournal


def check_failures(project_root: Path) -> dict[str, object]:
    results: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="school-failures-") as directory:
        for name in (
            "baseline",
            "permanent",
            "transient",
            "after-compute",
            "after-save",
        ):
            db = Path(directory) / f"{name}.sqlite3"
            arguments = [
                sys.executable,
                "-m",
                "school",
                "pipeline",
                str(project_root / "data/extensions.jsonl"),
                "--assignments",
                str(project_root / "data/assignments.json"),
                "--db",
                str(db),
                "--submission-id",
                "extra-001",
                "--idempotency-key",
                "experiment",
                "--analyzer",
                "length",
                "--backoff",
                "0",
                "--jitter",
                "0",
            ]
            expected = 0
            if name == "permanent":
                arguments.extend(
                    [
                        "--plugin",
                        "school.plugins:BrokenAnalyzer",
                        "--analyzer",
                        "broken",
                    ]
                )
                expected = 1
            elif name == "transient":
                arguments.extend(
                    [
                        "--plugin",
                        "school.plugins:UnavailableAnalyzer",
                        "--analyzer",
                        "unavailable",
                    ]
                )
                expected = 1
            elif name.startswith("after-"):
                arguments.extend(["--crash-at", name])
                expected = 86 if name == "after-compute" else 87
            started = perf_counter()
            completed = subprocess.run(
                arguments, capture_output=True, text=True, timeout=60
            )
            duration = perf_counter() - started
            if completed.returncode != expected:
                raise RuntimeError(f"Неожиданный результат {name}: {completed.stderr}")
            entry: dict[str, object] = {
                "scenario": name,
                "command": arguments,
                "exit_code": completed.returncode,
                "duration_seconds": round(duration, 6),
            }
            if name.startswith("after-"):
                resume_command = [
                    sys.executable,
                    "-m",
                    "school",
                    "resume",
                    "--db",
                    str(db),
                ]
                started = perf_counter()
                resumed = subprocess.run(
                    resume_command, capture_output=True, text=True, timeout=60
                )
                entry["resume_seconds"] = round(perf_counter() - started, 6)
                entry["resume_command"] = resume_command
                entry["resume_exit_code"] = resumed.returncode
                if resumed.returncode:
                    raise RuntimeError(resumed.stderr)
            with SQLiteJournal(db) as repository:
                entry["diagnostics"] = repository.diagnostics()
                entry["reports"] = repository.connection.execute(
                    "SELECT COUNT(*) FROM reports"
                ).fetchone()[0]
                entry["attempts"] = [
                    {
                        "analyzer_id": job.analyzer_id,
                        "history": [
                            {
                                "attempt_no": item.attempt_no,
                                "status": item.status,
                                "error_code": item.error_code,
                            }
                            for item in repository.attempts(job.job_id)
                        ],
                    }
                    for job in repository.planned_jobs()
                ]
            results.append(entry)
    return {
        "python": sys.version,
        "platform": platform.platform(),
        "pid": os.getpid(),
        "repeat": 1,
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path("reports/lab4/failures.json")
    )
    args = parser.parse_args()
    result = check_failures(Path(__file__).resolve().parents[1])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"output": str(args.output)}))


if __name__ == "__main__":
    main()
