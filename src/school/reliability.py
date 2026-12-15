import math
import random
import sqlite3
from dataclasses import dataclass

from .errors import InvalidCodeFailure, InvalidReportFailure, TransientAnalysisFailure


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    backoff: float = 0.1
    jitter: float = 0.05
    seed: int = 42

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 20:
            raise ValueError("max_attempts должен быть целым числом от 1 до 20")
        for value in (self.backoff, self.jitter):
            if not math.isfinite(value) or not 0 <= value <= 60:
                raise ValueError("backoff и jitter должны быть от 0 до 60 секунд")

    def delay(self, attempt_no: int) -> float:
        generator = random.Random(self.seed + attempt_no)
        return min(60.0, self.backoff * 2.0 ** (attempt_no - 1)) + generator.uniform(
            0, self.jitter
        )


def classify_error(error: Exception) -> tuple[str, bool]:
    if isinstance(error, (SyntaxError, InvalidCodeFailure)):
        return "invalid_code", False
    if isinstance(error, InvalidReportFailure):
        return "invalid_report", False
    if isinstance(error, TimeoutError):
        return "timeout", True
    if isinstance(error, (TransientAnalysisFailure, OSError)):
        return "dependency_unavailable", True
    if isinstance(error, sqlite3.OperationalError):
        return "database_unavailable", True
    return "permanent_error", False
