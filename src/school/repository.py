from typing import Protocol

from .errors import SubmissionError
from .models import Submission


class SubmissionRepository(Protocol):
    def get(self, submission_id: str) -> Submission | None: ...

    def add(self, submission: Submission) -> None: ...

    def __len__(self) -> int: ...


class InMemorySubmissionRepository:
    def __init__(self) -> None:
        self._submissions: dict[str, Submission] = {}

    def get(self, submission_id: str) -> Submission | None:
        result = self._submissions.get(submission_id)
        return result

    def add(self, submission: Submission) -> None:
        if submission.submission_id in self._submissions:
            raise SubmissionError(
                "conflict",
                "submission_id",
                "Сдача с таким id уже есть",
            )

        self._submissions[submission.submission_id] = submission

    def __len__(self) -> int:
        return len(self._submissions)
