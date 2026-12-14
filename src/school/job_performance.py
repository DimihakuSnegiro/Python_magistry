import asyncio
import platform
import statistics
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

from .application import build_application
from .assignments import load_assignments
from .execution import JobExecutor
from .features import SimilarityConfig, build_features, validate_records
from .hash import stable_hash
from .models import AnalysisContext, Assignment, Submission
from .sources import JSONLSource
from .storage import InMemoryJobRepository


@dataclass(frozen=True, slots=True)
class WorkItem:
    submission: Submission
    assignment: Assignment
    delay: float
    cpu_repeats: int


def _work(item: WorkItem) -> str:
    try:
        if item.delay:
            time.sleep(item.delay)
            return item.submission.submission_id
        features = None
        for _ in range(item.cpu_repeats):
            features = build_features(
                item.submission, item.assignment, SimilarityConfig("ast")
            )
        if features is None or features.error:
            return "error"
        return stable_hash(sorted(features.grams))
    except Exception:
        return "error"


def _length_work(item: WorkItem) -> str:
    report = (
        build_application()
        .registry.create("length")
        .analyze(item.submission, AnalysisContext(item.assignment))
    )
    return stable_hash([asdict(finding) for finding in report.findings])


async def _executor_work(items: list[WorkItem], workers: int) -> list[str]:
    repository = InMemoryJobRepository()
    for item in items:
        if repository.get(item.submission.submission_id) is None:
            repository.add(item.submission)
    async with JobExecutor(
        repository,
        build_application().registry,
        concurrency_limit=workers,
        queue_limit=len(items),
    ) as executor:
        jobs = [
            executor.submit(
                item.submission.submission_id,
                "length",
                AnalysisContext(item.assignment),
                str(index),
            )
            for index, item in enumerate(items)
        ]
        await executor.wait()
    results = []
    for job in jobs:
        report = repository.get_report(job.job_id)
        results.append(
            stable_hash([asdict(finding) for finding in report.findings])
            if report is not None
            else "error"
        )
    return results


def benchmark_jobs(
    corpus: Path,
    *,
    count: int = 20,
    workers: int = 3,
    delay: float = 0.05,
    cpu_repeats: int = 100,
    repeat: int = 3,
) -> dict[str, object]:
    if min(count, workers, cpu_repeats, repeat) < 1 or delay <= 0:
        raise ValueError("Параметры измерений должны быть положительными")
    assignments = load_assignments(corpus / "assignments.json")
    with JSONLSource(corpus / "submissions.jsonl").open() as records:
        submissions = list(validate_records(records))
    if not submissions:
        raise ValueError("Корпус пуст")
    rows: list[dict[str, object]] = []
    for workload, mode in (
        ("delayed_source", "sequential"),
        ("delayed_source", "threads"),
        ("cpu_ast", "sequential"),
        ("cpu_ast", "processes"),
        ("baseline_length", "sequential"),
        ("baseline_length", "executor_processes"),
    ):
        items = [
            WorkItem(
                submissions[index % len(submissions)],
                assignments[submissions[index % len(submissions)].assignment_id],
                delay if workload == "delayed_source" else 0,
                cpu_repeats,
            )
            for index in range(count)
        ]
        samples: list[dict[str, object]] = []
        durations: list[float] = []
        for _ in range(repeat):
            start = time.perf_counter()
            if mode == "sequential":
                work = _length_work if workload == "baseline_length" else _work
                results = list(map(work, items))
            elif mode == "threads":
                with ThreadPoolExecutor(max_workers=workers) as executor:
                    results = list(executor.map(_work, items))
            elif mode == "processes":
                with ProcessPoolExecutor(max_workers=workers) as executor:
                    results = list(executor.map(_work, items))
            else:
                results = asyncio.run(_executor_work(items, workers))
            duration = time.perf_counter() - start
            durations.append(duration)
            samples.append(
                {
                    "wall_seconds": duration,
                    "throughput_per_second": count / duration,
                    "errors": results.count("error"),
                    "checksum": stable_hash(results),
                }
            )
        median = statistics.median(durations)
        rows.append(
            {
                "workload": workload,
                "mode": mode,
                "jobs": count,
                "workers": 1 if mode == "sequential" else workers,
                "median_wall_seconds": median,
                "throughput_per_second": count / median,
                "samples": samples,
            }
        )
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "count": count,
        "workers": workers,
        "delay_seconds": delay,
        "cpu_repeats": cpu_repeats,
        "repeat": repeat,
        "includes_pool_startup_and_shutdown": True,
        "results": rows,
    }
