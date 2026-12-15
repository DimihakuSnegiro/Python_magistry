from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from .errors import AnalysisFailure
from .jobs import now

Outcome = Literal["no_issue", "needs_clarification", "policy_violation"]
OUTCOMES = ("no_issue", "needs_clarification", "policy_violation")


@dataclass(frozen=True, slots=True)
class TeacherDecision:
    decision_id: str
    report_id: str
    teacher_id: str
    outcome: Outcome
    rationale: str
    created_at: str


def new_decision(
    report_id: str, teacher_id: str, outcome: Outcome, rationale: str
) -> TeacherDecision:
    if not report_id.strip() or not teacher_id.strip():
        raise AnalysisFailure("report_id и teacher_id обязательны")
    if outcome not in OUTCOMES:
        raise AnalysisFailure("Неизвестное решение преподавателя")
    if outcome == "policy_violation" and not rationale.strip():
        raise AnalysisFailure("Для policy_violation требуется rationale")
    return TeacherDecision(
        str(uuid4()), report_id, teacher_id, outcome, rationale, now()
    )
