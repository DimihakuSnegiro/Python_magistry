import cProfile
import gc
import hashlib
import json
import platform
import pstats
import random
import statistics
import sys
import tracemalloc
from dataclasses import asdict
from io import StringIO
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import cast

from .comparison import SimilarityIndex, compare_features, eligible
from .features import Method, SimilarityConfig, feature_pipeline, validate_records
from .models import AIDeclaration, Assignment, Submission
from .sources import JSONLSource

LOAD_TEMPLATE = "from math import prod\n\n"


def _write_load(path: Path, size: int, seed: int) -> None:
    generator = random.Random(seed)
    with path.open("w", encoding="utf-8") as handle:
        for index in range(size):
            code = (
                LOAD_TEMPLATE + "def solve(values):\n"
                f"    total = {generator.randrange(100)}\n"
                "    for value in values:\n"
                f"        if value % {generator.randrange(2, 10)} == 0:\n"
                "            total += value * value\n"
                "    return total\n"
            )
            submission = Submission(
                1,
                f"load-{index}",
                f"student-{index}",
                "load",
                "2026-12-14T12:00:00+03:00",
                "Нагрузочный пример",
                code,
                "load-template",
                AIDeclaration(False, True, None, None),
            )
            handle.write(json.dumps(asdict(submission), ensure_ascii=False) + "\n")


def _process(
    path: Path, method: Method, reference: bool, queries: int
) -> dict[str, object]:
    config = SimilarityConfig(method)
    assignments = {"load": Assignment("load", LOAD_TEMPLATE, ())}
    with JSONLSource(path).open() as records:
        index = SimilarityIndex(
            feature_pipeline(validate_records(records), assignments, config)
        )
    digest = hashlib.sha256()
    comparisons = 0
    for left in islice(index.items.values(), queries):
        for right in index.items.values():
            if eligible(left, right):
                report = compare_features(left, right, config, reference=reference)
                digest.update(
                    f"{report.left_hash}:{report.right_hash}:{report.score}\n".encode(
                        "ascii"
                    )
                )
                comparisons += 1
    return {"comparisons": comparisons, "checksum": digest.hexdigest()}


def _measure(
    path: Path, method: Method, reference: bool, queries: int
) -> dict[str, object]:
    gc.collect()
    tracemalloc.start()
    try:
        started = perf_counter()
        result = _process(path, method, reference, queries)
        elapsed = perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return {"wall_seconds": elapsed, "peak_bytes": peak, **result}


def profile_similarity(
    output: Path,
    *,
    sizes: tuple[int, ...] = (100, 1000, 5000),
    repeat: int = 3,
    seed: int = 42,
    queries: int = 3,
) -> dict[str, object]:
    if repeat < 3 or not sizes or any(size < 2 for size in sizes) or queries < 1:
        raise ValueError(
            "Нужны минимум 3 повтора, размеры от 2 и положительное число запросов"
        )
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    with TemporaryDirectory(prefix="school-lab2-") as temporary:
        for size in sizes:
            path = Path(temporary) / f"load-{size}.jsonl"
            _write_load(path, size, seed)
            for method in ("token", "ast"):
                checksums: set[str] = set()
                for stage, reference in (("before", True), ("after", False)):
                    print(
                        f"{method}: {size}, {stage}, {repeat} повтора", file=sys.stderr
                    )
                    runs = [
                        _measure(path, method, reference, queries)
                        for _ in range(repeat)
                    ]
                    checksums.update(str(run["checksum"]) for run in runs)
                    rows.append(
                        {
                            "size": size,
                            "method": method,
                            "stage": stage,
                            "median_wall_seconds": statistics.median(
                                cast(float, run["wall_seconds"]) for run in runs
                            ),
                            "median_peak_bytes": statistics.median(
                                cast(int, run["peak_bytes"]) for run in runs
                            ),
                            "all_pairs_count": size * (size - 1) // 2,
                            "runs": runs,
                        }
                    )
                    if size == 1000:
                        profiler = cProfile.Profile()
                        profiler.runcall(_process, path, method, reference, queries)
                        stream = StringIO()
                        pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats(
                            "cumulative"
                        ).print_stats(25)
                        (output / f"profile_{method}_{stage}.txt").write_text(
                            stream.getvalue(),
                            encoding="utf-8",
                        )
                if len(checksums) != 1:
                    raise RuntimeError("Оптимизация изменила результаты сравнения")
    result: dict[str, object] = {
        "python": sys.version,
        "platform": platform.platform(),
        "seed": seed,
        "repeat": repeat,
        "queries": queries,
        "sizes": sizes,
        "workload": "read -> validate -> features -> index -> queries * (N - 1) сравнений",
        "memory": "tracemalloc: peak Python allocations, не RSS; включает код и индекс",
        "optimization": "Хеш сдачи вычисляется один раз; размер объединения без нового множества",
        "rows": rows,
    }
    (output / "performance.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result
