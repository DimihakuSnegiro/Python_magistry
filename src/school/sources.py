from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Protocol, TextIO

from .errors import SubmissionError
from .parser import decode_json


@dataclass(frozen=True, slots=True)
class SourceRecord:
    line_number: int
    raw_data: object = None
    parse_error: SubmissionError | None = None


class SubmissionSource(Protocol):
    def open(self) -> AbstractContextManager[Iterator[SourceRecord]]: ...


def _read_records(handle: TextIO, max_record_chars: int) -> Iterator[SourceRecord]:
    number = 0
    while line := handle.readline(max_record_chars + 2):
        number += 1
        if len(line.removesuffix("\n").removesuffix("\r")) > max_record_chars:
            while line and not line.endswith("\n"):
                line = handle.readline(max_record_chars + 2)
            yield SourceRecord(
                number,
                parse_error=SubmissionError(
                    "invalid_json",
                    "json",
                    f"Строка превышает лимит {max_record_chars} символов",
                ),
            )
            continue
        try:
            raw_data = decode_json(line)
        except SubmissionError as exc:
            yield SourceRecord(number, parse_error=exc)
        else:
            yield SourceRecord(number, raw_data=raw_data)


def _check_limit(max_record_chars: int) -> None:
    if type(max_record_chars) is not int or max_record_chars < 1:
        raise ValueError("Лимит строки должен быть положительным целым числом")


class InMemorySource:
    def __init__(self, values: Sequence[object]) -> None:
        self._values = tuple(deepcopy(value) for value in values)

    @contextmanager
    def open(self) -> Iterator[Iterator[SourceRecord]]:
        def records() -> Iterator[SourceRecord]:
            for number, raw_data in enumerate(self._values, start=1):
                yield SourceRecord(
                    line_number=number,
                    raw_data=deepcopy(raw_data),
                )

        yield records()


class JSONLSource:
    def __init__(
        self, json_path: str | Path, *, max_record_chars: int = 1_000_000
    ) -> None:
        _check_limit(max_record_chars)
        self._path = Path(json_path)
        self._max_record_chars = max_record_chars

    @contextmanager
    def open(self) -> Iterator[Iterator[SourceRecord]]:
        with self._path.open("r", encoding="utf-8") as handle:
            yield _read_records(handle, self._max_record_chars)


class StringIOSource:
    def __init__(self, stream: StringIO, *, max_record_chars: int = 1_000_000) -> None:
        _check_limit(max_record_chars)
        self._stream = stream
        self._max_record_chars = max_record_chars

    @contextmanager
    def open(self) -> Iterator[Iterator[SourceRecord]]:
        self._stream.seek(0)
        yield _read_records(self._stream, self._max_record_chars)
