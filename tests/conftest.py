import copy
from pathlib import Path

import pytest

from school.application import build_application
from school.models import AnalysisContext, Assignment
from school.parser import parse_submission


@pytest.fixture
def raw_submission():
    return {
        "schema_version": 1,
        "submission_id": "sub-001",
        "student_id": "student-001",
        "assignment_id": "assignment-01",
        "submitted_at": "2026-09-01T10:00:00+03:00",
        "text": "\nПояснение\n",
        "code": "\nfirst\nsecond\n\nfirst\nsecond\n",
        "template_id": None,
        "ai_declaration": {
            "used": False,
            "verified_by_student": False,
            "tool": None,
            "purpose": None,
        },
    }


@pytest.fixture
def second_submission(raw_submission):
    value = copy.deepcopy(raw_submission)
    value["submission_id"] = "sub-002"
    return value


@pytest.fixture
def submission(raw_submission):
    return parse_submission(raw_submission)


@pytest.fixture
def context():
    return AnalysisContext(
        Assignment("assignment-01", "first\nsecond\n", ("Объяснить решение",))
    )


@pytest.fixture
def app():
    return build_application()


@pytest.fixture
def project_root():
    return Path(__file__).resolve().parents[1]
