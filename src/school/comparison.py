from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from heapq import nlargest

from .errors import AnalysisFailure
from .features import CodeFeatures, Feature, Method, SimilarityConfig
from .hash import submission_hash
from .models import Evidence


@dataclass(frozen=True, slots=True)
class PairReport:
    left_id: str
    right_id: str
    left_hash: str
    right_hash: str
    method: Method
    analyzer_version: str
    config_hash: str
    threshold: float
    score: float | None
    review_required: bool
    evidence: tuple[Evidence, ...]
    template_evidence: tuple[Evidence, ...]
    explanation: str
    errors: tuple[str, ...]


def eligible(left: CodeFeatures, right: CodeFeatures) -> bool:
    first, second = left.submission, right.submission
    return (
        first.submission_id != second.submission_id
        and first.assignment_id == second.assignment_id
        and first.student_id != second.student_id
    )


def jaccard(
    left: frozenset[Feature], right: frozenset[Feature], *, reference: bool = False
) -> float | None:
    shared = len(left & right)
    union_size = len(left | right) if reference else len(left) + len(right) - shared
    return shared / union_size if union_size else None


def compare_features(
    left: CodeFeatures,
    right: CodeFeatures,
    config: SimilarityConfig,
    *,
    reference: bool = False,
) -> PairReport:
    if not eligible(left, right):
        raise AnalysisFailure("Нужны разные студенты одного задания без self-match")
    if left.config != config or right.config != config:
        raise AnalysisFailure("Признаки не соответствуют конфигурации")
    if left.config_hash != right.config_hash:
        raise AnalysisFailure("Признаки используют разные конфигурации")
    errors = tuple(value for value in (left.error, right.error) if value is not None)
    score = None if errors else jaccard(left.grams, right.grams, reference=reference)
    evidence = []
    if score is not None:
        for feature in sorted(left.grams & right.grams)[:5]:
            for item in (left, right):
                start, end = item.locations[feature]
                evidence.append(
                    Evidence(item.submission.submission_id, "code", start, end)
                )
    if errors:
        explanation = "Недостаточно данных: ошибка обработки кода."
    elif score is None:
        explanation = "Недостаточно данных: объединение признаков пусто."
    elif config.method == "token":
        explanation = "Jaccard множеств токеновых 3-грамм."
    else:
        explanation = "Jaccard множеств нормализованных поддеревьев AST."
    return PairReport(
        left_id=left.submission.submission_id,
        right_id=right.submission.submission_id,
        left_hash=submission_hash(left.submission) if reference else left.content_hash,
        right_hash=submission_hash(right.submission)
        if reference
        else right.content_hash,
        method=config.method,
        analyzer_version="1.0",
        config_hash=left.config_hash,
        threshold=config.threshold,
        score=score,
        review_required=score is not None and score >= config.threshold,
        evidence=tuple(evidence),
        template_evidence=left.template_evidence + right.template_evidence,
        explanation=explanation + " Точные блоки разрешённого шаблона исключены. "
        "Сигнал означает ручной разбор, сходство не доказывает нарушение.",
        errors=errors,
    )


class SimilarityIndex:
    def __init__(self, items: Iterable[CodeFeatures]) -> None:
        self.items: dict[str, CodeFeatures] = {}
        self.duplicate_ids: list[str] = []
        self.revision_pairs: list[tuple[str, str]] = []
        versions: dict[tuple[str, str], list[str]] = {}
        for item in items:
            submission = item.submission
            existing = self.items.get(submission.submission_id)
            if existing is not None:
                if existing != item:
                    raise AnalysisFailure(f"Конфликт ID: {submission.submission_id}")
                self.duplicate_ids.append(submission.submission_id)
                continue
            key = (submission.assignment_id, submission.student_id)
            for previous_id in versions.get(key, []):
                self.revision_pairs.append((previous_id, submission.submission_id))
            versions.setdefault(key, []).append(submission.submission_id)
            self.items[submission.submission_id] = item

    def pairs(self, config: SimilarityConfig) -> Iterator[PairReport]:
        items = list(self.items.values())
        for index, left in enumerate(items):
            for right in items[index + 1 :]:
                if eligible(left, right):
                    yield compare_features(left, right, config)

    def top_k(
        self, submission_id: str, config: SimilarityConfig, k: int = 5
    ) -> list[PairReport]:
        if type(k) is not int or k < 1:
            raise ValueError("k должен быть положительным целым числом")
        left = self.items.get(submission_id)
        if left is None:
            raise AnalysisFailure("Сдача не найдена")
        reports = (
            compare_features(left, right, config)
            for right in self.items.values()
            if eligible(left, right)
        )
        return nlargest(
            k,
            reports,
            key=lambda report: (
                report.score is not None,
                report.score if report.score is not None else -1.0,
                report.right_id,
            ),
        )
