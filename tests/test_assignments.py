import json

import pytest

from school.assignments import load_assignments
from school.errors import SubmissionError


def test_load_assignments_and_keep_original_template(tmp_path):
    path = tmp_path / "assignments.json"
    path.write_text(
        json.dumps(
            [
                {
                    "assignment_id": "a",
                    "allowed_template": " a\n\nb\n",
                    "requirements": ["Первое", "Второе"],
                }
            ]
        ),
        encoding="utf-8",
    )
    assignment = load_assignments(path)["a"]
    assert assignment.allowed_template == " a\n\nb\n"
    assert assignment.requirements == ("Первое", "Второе")


@pytest.mark.parametrize(
    "raw",
    [
        {},
        [None],
        [{"assignment_id": "a"}],
        [{"assignment_id": "a", "allowed_template": "", "requirements": "text"}],
        [{"assignment_id": "a", "allowed_template": "", "requirements": [""]}],
        [
            {
                "assignment_id": "a",
                "allowed_template": "",
                "requirements": [],
                "unknown": 1,
            }
        ],
        [{"assignment_id": "a", "allowed_template": "", "requirements": []}] * 2,
    ],
)
def test_invalid_assignment_configuration(tmp_path, raw):
    path = tmp_path / "assignments.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(SubmissionError):
        load_assignments(path)
