from pathlib import Path

from .errors import SubmissionError
from .models import Assignment
from .parser import decode_json, require_fields, require_object, require_string


def load_assignments(path: str | Path) -> dict[str, Assignment]:
    raw = decode_json(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise SubmissionError("schema_error", "assignments", "Ожидается массив заданий")
    result: dict[str, Assignment] = {}
    expected = frozenset({"assignment_id", "allowed_template", "requirements"})
    for number, item in enumerate(raw):
        prefix = f"assignments[{number}]."
        data = require_object(item, prefix[:-1])
        require_fields(data, expected, prefix)
        assignment_id = require_string(data["assignment_id"], prefix + "assignment_id")
        template = require_string(
            data["allowed_template"], prefix + "allowed_template", nonempty=False
        )
        requirements_data = data["requirements"]
        if not isinstance(requirements_data, list):
            raise SubmissionError(
                "schema_error", prefix + "requirements", "Ожидается массив строк"
            )
        requirements = tuple(
            require_string(value, f"{prefix}requirements[{index}]")
            for index, value in enumerate(requirements_data)
        )
        if assignment_id in result:
            raise SubmissionError(
                "conflict", prefix + "assignment_id", "Повтор идентификатора задания"
            )
        result[assignment_id] = Assignment(assignment_id, template, requirements)
    return result
