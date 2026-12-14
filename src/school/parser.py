import json
from collections.abc import Mapping
from datetime import datetime
from typing import cast

from .errors import SubmissionError
from .models import AIDeclaration, Submission

SUBMISSION_FIELDS = frozenset(
    {
        "schema_version",
        "submission_id",
        "student_id",
        "assignment_id",
        "submitted_at",
        "text",
        "code",
        "template_id",
        "ai_declaration",
    }
)
DECLARATION_FIELDS = frozenset(
    {
        "used",
        "verified_by_student",
        "tool",
        "purpose",
    }
)


def require_object(raw: object, name: str) -> dict[str, object]:
    if not isinstance(raw, dict) or any(not isinstance(key, str) for key in raw):
        raise SubmissionError(
            "schema_error",
            name,
            "Ожидается JSON-объект со строковыми ключами",
        )
    return cast(dict[str, object], raw)


def require_fields(
    raw: Mapping[str, object],
    expected: frozenset[str],
    prefix: str = "",
) -> None:
    missing = expected - raw.keys()
    extra = raw.keys() - expected
    if missing:
        raise SubmissionError(
            "schema_error",
            prefix + sorted(missing)[0],
            "Обязательное поле отсутствует",
        )
    if extra:
        raise SubmissionError(
            "schema_error",
            prefix + sorted(extra)[0],
            "Неизвестное поле не допускается",
        )


def require_string(value: object, name: str, *, nonempty: bool = True) -> str:
    if not isinstance(value, str):
        raise SubmissionError(
            "schema_error", name, "Ожидается строка без преобразования типа"
        )
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise SubmissionError(
            "schema_error", name, "Строка содержит непарный суррогат Unicode"
        ) from exc
    if nonempty and not value.strip():
        raise SubmissionError("schema_error", name, "Ожидается непустая строка")
    return value


def optional_string(value: object, name: str) -> str | None:
    return None if value is None else require_string(value, name)


def require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise SubmissionError(
            "schema_error", name, "Ожидается bool, а не строка или число"
        )
    return value


def validate_timestamp(value: object) -> str:
    text = require_string(value, "submitted_at")
    iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(iso_text)
    except ValueError as exc:
        raise SubmissionError(
            "schema_error",
            "submitted_at",
            "Ожидается дата и время ISO 8601 с часовым поясом",
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SubmissionError("schema_error", "submitted_at", "Часовой пояс обязателен")
    return text


def parse_submission(raw: object) -> Submission:
    data = require_object(raw, "submission")
    require_fields(data, SUBMISSION_FIELDS)

    version = data["schema_version"]
    if type(version) is not int:
        raise SubmissionError(
            "schema_error",
            "schema_version",
            "Ожидается целое число; bool не допускается",
        )
    if version != 1:
        raise SubmissionError(
            "unsupported_version", "schema_version", "Поддерживается версия схемы 1"
        )

    declaration_data = require_object(data["ai_declaration"], "ai_declaration")
    require_fields(declaration_data, DECLARATION_FIELDS, "ai_declaration.")
    declaration = AIDeclaration(
        used=require_bool(declaration_data["used"], "ai_declaration.used"),
        verified_by_student=require_bool(
            declaration_data["verified_by_student"],
            "ai_declaration.verified_by_student",
        ),
        tool=optional_string(declaration_data["tool"], "ai_declaration.tool"),
        purpose=optional_string(declaration_data["purpose"], "ai_declaration.purpose"),
    )
    if declaration.used and (declaration.tool is None or declaration.purpose is None):
        raise SubmissionError(
            "schema_error",
            "ai_declaration",
            "Инструмент и цель применения ИИ обязательны",
        )

    text = require_string(data["text"], "text", nonempty=False)
    code = require_string(data["code"], "code", nonempty=False)
    if not text.strip() and not code.strip():
        raise SubmissionError(
            "schema_error", "text/code", "Текст или код должны быть непустыми"
        )

    return Submission(
        schema_version=version,
        submission_id=require_string(data["submission_id"], "submission_id"),
        student_id=require_string(data["student_id"], "student_id"),
        assignment_id=require_string(data["assignment_id"], "assignment_id"),
        submitted_at=validate_timestamp(data["submitted_at"]),
        text=text,
        code=code,
        template_id=optional_string(data["template_id"], "template_id"),
        ai_declaration=declaration,
    )


def reject_repeated_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise SubmissionError(
                "invalid_json", key, "Повтор ключа в JSON-объекте не допускается"
            )
        result[key] = value
    return result


def reject_constant(value: str) -> object:
    raise SubmissionError(
        "invalid_json", "json", f"Нестандартное значение не допускается: {value}"
    )


def decode_json(line: str) -> object:
    if not isinstance(line, str):
        raise SubmissionError("invalid_json", "json", "Ожидается строка JSON")
    try:
        value: object = json.loads(
            line,
            object_pairs_hook=reject_repeated_keys,
            parse_constant=reject_constant,
        )
        return value
    except json.JSONDecodeError as exc:
        raise SubmissionError(
            "invalid_json",
            "json",
            f"Ошибка JSON: строка {exc.lineno}, столбец {exc.colno}",
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise SubmissionError(
            "invalid_json",
            "json",
            "JSON превышает допустимую сложность или содержит недопустимое значение",
        ) from exc


def parse_submission_json(line: str) -> Submission:
    return parse_submission(decode_json(line))
