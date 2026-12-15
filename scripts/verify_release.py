"""Установить wheel в новый venv вне проекта и проверить CLI без сети."""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path
from time import perf_counter


def verify_release(wheel: Path, project_root: Path) -> dict[str, object]:
    commands: list[dict[str, object]] = []
    started = perf_counter()
    with tempfile.TemporaryDirectory(prefix="school-release-") as directory:
        root = Path(directory)
        environment = root / "venv"
        work = root / "outside-source"
        work.mkdir()
        venv.EnvBuilder(with_pip=True).create(environment)
        python = environment / (
            "Scripts/python.exe" if os.name == "nt" else "bin/python"
        )
        clean_environment = dict(os.environ)
        clean_environment.pop("PYTHONPATH", None)
        clean_environment.pop("PYTHONHOME", None)

        def run(*arguments: str, isolated: bool = True, expected: int = 0) -> str:
            command = [str(python), "-X", "utf8", *(["-I"] if isolated else []), *arguments]
            completed = subprocess.run(
                command,
                cwd=work,
                env=clean_environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )
            commands.append(
                {
                    "command": command,
                    "cwd": str(work),
                    "exit_code": completed.returncode,
                }
            )
            if completed.returncode != expected:
                raise RuntimeError(
                    f"Команда завершилась ошибкой: {command}\n{completed.stderr}"
                )
            return completed.stdout

        run("-m", "pip", "install", "--no-index", "--no-deps", str(wheel.resolve()))
        installed_path = run("-c", "import school; print(school.__file__)").strip()
        if not Path(installed_path).resolve().is_relative_to(environment.resolve()):
            raise RuntimeError("Импортирован пакет за пределами чистого venv")
        run("-m", "school", "--help")
        shutil.copyfile(
            project_root / "data/extensions.jsonl", work / "submissions.jsonl"
        )
        shutil.copyfile(
            project_root / "data/assignments.json", work / "assignments.json"
        )
        shutil.copyfile(
            project_root / "examples/review_plugin.py", work / "review_plugin.py"
        )
        batch = json.loads(
            run(
                "-m",
                "school",
                "pipeline",
                "submissions.jsonl",
                "--assignments",
                "assignments.json",
                "--analyzer",
                "declaration",
                "--idempotency-key",
                "release-demo",
                "--db",
                "school.sqlite3",
            )
        )
        if batch["summary"]["statuses"] != {"succeeded": 2}:
            raise RuntimeError("Не все задания релиза завершились успешно")
        job_id = batch["jobs"][0]["job_id"]
        run("-m", "school", "report", job_id, "--db", "school.sqlite3")
        run(
            "-m",
            "school",
            "decide",
            job_id,
            "--db",
            "school.sqlite3",
            "--teacher-id",
            "teacher-demo",
            "--outcome",
            "needs_clarification",
            "--rationale",
            "Объясните, как проверялся результат помощника.",
        )
        feedback = json.loads(
            run(
                "-m",
                "school",
                "feedback",
                job_id,
                "--db",
                "school.sqlite3",
                "--student-id",
                "student-001",
            )
        )
        if len(feedback["feedback"]) != 1:
            raise RuntimeError("Не сохранено решение преподавателя")
        run("-m", "school", "backup", "backup.sqlite3", "--db", "school.sqlite3")
        run("-m", "school", "restore", "backup.sqlite3", "--db", "restored.sqlite3")
        restored = json.loads(
            run(
                "-m",
                "school",
                "feedback",
                job_id,
                "--db",
                "restored.sqlite3",
                "--student-id",
                "student-001",
            )
        )
        if restored != feedback:
            raise RuntimeError("Восстановленная БД отличается от исходной")
        external = json.loads(
            run(
                "-m",
                "school",
                "pipeline",
                "submissions.jsonl",
                "--assignments",
                "assignments.json",
                "--plugin",
                "review_plugin:ExplanationHintAnalyzer",
                "--analyzer",
                "explanation_hint",
                "--idempotency-key",
                "external-plugin",
                "--db",
                "plugin.sqlite3",
                isolated=False,
            )
        )
        if external["summary"]["statuses"] != {"succeeded": 2}:
            raise RuntimeError("Внешний plugin не прошёл проверку")
        diagnostics = json.loads(
            run(
                "-m",
                "school",
                "diagnostics",
                "--db",
                "school.sqlite3",
                "--output",
                "diagnostics.json",
                "--log",
                "events.jsonl",
            )
        )
        return {
            "python": sys.version,
            "platform": platform.platform(),
            "wheel": wheel.name,
            "network_required": False,
            "installed_path": installed_path,
            "source_root": str(project_root),
            "commands": commands,
            "statuses": batch["summary"]["statuses"],
            "external_plugin": external["summary"]["statuses"],
            "decisions": len(feedback["feedback"]),
            "backup_restore_equal": restored == feedback,
            "diagnostics": diagnostics,
            "duration_seconds": round(perf_counter() - started, 3),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument(
        "--output", type=Path, default=Path("reports/lab4/release_check.json")
    )
    args = parser.parse_args()
    project_root = Path(__file__).resolve().parents[1]
    result = verify_release(args.wheel, project_root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"output": str(args.output), "statuses": result["statuses"]}))


if __name__ == "__main__":
    main()
