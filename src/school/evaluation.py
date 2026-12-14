import hashlib
import platform
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import cast

from .assignments import load_assignments
from .comparison import PairReport, SimilarityIndex, compare_features
from .errors import AnalysisFailure
from .features import SimilarityConfig, feature_pipeline, validate_records
from .models import Assignment, Submission
from .parser import require_bool, require_object, require_string
from .sources import JSONLSource


@dataclass(frozen=True, slots=True)
class LabelledPair:
    left_id: str
    right_id: str
    derivation_relation: bool
    template_only: bool
    split: str


@dataclass(frozen=True, slots=True)
class Corpus:
    submissions: dict[str, Submission]
    assignments: dict[str, Assignment]
    origins: dict[str, dict[str, object]]
    pairs: tuple[LabelledPair, ...]


def _rows(path: Path) -> Iterator[dict[str, object]]:
    with JSONLSource(path).open() as records:
        for record in records:
            if record.parse_error is not None:
                raise record.parse_error
            yield require_object(record.raw_data, str(path))


def load_corpus(path: Path) -> Corpus:
    assignments = load_assignments(path / "assignments.json")
    submissions = {}
    with JSONLSource(path / "submissions.jsonl").open() as records:
        for submission in validate_records(records):
            if submission.submission_id in submissions:
                raise AnalysisFailure("Повтор ID в учебном корпусе")
            if submission.assignment_id not in assignments:
                raise AnalysisFailure("Неизвестное задание учебного корпуса")
            submissions[submission.submission_id] = submission
    origins = {}
    families: dict[str, str] = {}
    for row in _rows(path / "origins.jsonl"):
        submission_id = require_string(row.get("submission_id"), "submission_id")
        family = require_string(row.get("family_id"), "family_id")
        split = require_string(row.get("split"), "split")
        require_string(row.get("source"), "source")
        require_string(row.get("transformation"), "transformation")
        if split not in ("tune", "evaluation"):
            raise AnalysisFailure("Неизвестное разбиение корпуса")
        if submission_id not in submissions or submission_id in origins:
            raise AnalysisFailure("Неверный ID происхождения")
        if row.get("assignment_id") != submissions[submission_id].assignment_id:
            raise AnalysisFailure("Происхождение относится к другому заданию")
        if family in families and families[family] != split:
            raise AnalysisFailure("Утечка семейства между настройкой и оценкой")
        families[family] = split
        origins[submission_id] = row
    if origins.keys() != submissions.keys():
        raise AnalysisFailure("Происхождение указано не для всех сдач")
    for row in origins.values():
        parent = row.get("parent_id")
        if parent is not None:
            if not isinstance(parent, str) or parent not in origins:
                raise AnalysisFailure("Родительская сдача не найдена")
            if (
                origins[parent]["family_id"] != row["family_id"]
                or origins[parent]["split"] != row["split"]
            ):
                raise AnalysisFailure("Производная сдача отделена от семейства")
    pairs = []
    seen = set()
    for row in _rows(path / "pairs.jsonl"):
        pair = LabelledPair(
            require_string(row.get("left_id"), "left_id"),
            require_string(row.get("right_id"), "right_id"),
            require_bool(row.get("derivation_relation"), "derivation_relation"),
            require_bool(row.get("template_only"), "template_only"),
            require_string(row.get("split"), "split"),
        )
        if pair.left_id not in submissions or pair.right_id not in submissions:
            raise AnalysisFailure("Пара ссылается на неизвестную сдачу")
        left, right = submissions[pair.left_id], submissions[pair.right_id]
        if (
            left.assignment_id != right.assignment_id
            or left.student_id == right.student_id
        ):
            raise AnalysisFailure("Неподходящая пара учебного корпуса")
        if any(
            origins[key]["split"] != pair.split for key in (pair.left_id, pair.right_id)
        ):
            raise AnalysisFailure("Пара пересекает границу настройки и оценки")
        if pair.derivation_relation and (
            origins[pair.left_id]["family_id"] != origins[pair.right_id]["family_id"]
            or pair.template_only
        ):
            raise AnalysisFailure("Метка противоречит происхождению")
        key = tuple(sorted((pair.left_id, pair.right_id)))
        if key in seen or pair.left_id == pair.right_id:
            raise AnalysisFailure("Повторная пара или self-match в корпусе")
        seen.add(key)
        pairs.append(pair)
    if {pair.split for pair in pairs} != {"tune", "evaluation"}:
        raise AnalysisFailure("Нужны пары настройки и оценки")
    return Corpus(submissions, assignments, origins, tuple(pairs))


def quality_metrics(
    labels: Sequence[bool], scores: Sequence[float | None], threshold: float
) -> dict[str, object]:
    if len(labels) != len(scores):
        raise ValueError("Число меток и результатов должно совпадать")
    tp = fp = tn = fn = uncertain = 0
    for related, score in zip(labels, scores):
        predicted = score is not None and score >= threshold
        uncertain += score is None
        tp += related and predicted
        fp += not related and predicted
        tn += not related and not predicted
        fn += related and not predicted
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "pairs": len(labels),
        "confusion_matrix": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "uncertain": uncertain,
        "uncertain_rate": uncertain / len(labels) if labels else 0.0,
    }


def choose_threshold(labels: Sequence[bool], scores: Sequence[float | None]) -> float:
    if not labels:
        raise AnalysisFailure("Набор настройки пуст")
    candidates = sorted({0.0, 1.0, *(score for score in scores if score is not None)})
    return max(
        candidates,
        key=lambda value: (
            cast(float, quality_metrics(labels, scores, value)["f1"]),
            value,
        ),
    )


def _pair_reports(
    corpus: Corpus, config: SimilarityConfig, *, exclude_template: bool = True
) -> list[PairReport]:
    assignments = corpus.assignments
    if not exclude_template:
        assignments = {
            key: replace(value, allowed_template="")
            for key, value in assignments.items()
        }
    index = SimilarityIndex(
        feature_pipeline(iter(corpus.submissions.values()), assignments, config)
    )
    return [
        compare_features(index.items[pair.left_id], index.items[pair.right_id], config)
        for pair in corpus.pairs
    ]


def evaluate_corpus(path: Path) -> dict[str, object]:
    corpus = load_corpus(path)
    results = {}
    for method in ("token", "ast"):
        config = SimilarityConfig(method)
        initial = _pair_reports(corpus, config)
        tuning = [
            (pair, report)
            for pair, report in zip(corpus.pairs, initial)
            if pair.split == "tune"
        ]
        threshold = choose_threshold(
            [pair.derivation_relation for pair, _ in tuning],
            [report.score for _, report in tuning],
        )
        config = replace(config, threshold=threshold)
        reports = _pair_reports(corpus, config)
        splits = {}
        rows = []
        for split in ("tune", "evaluation"):
            selected = [
                (pair, report)
                for pair, report in zip(corpus.pairs, reports)
                if pair.split == split
            ]
            splits[split] = quality_metrics(
                [pair.derivation_relation for pair, _ in selected],
                [report.score for _, report in selected],
                threshold,
            )
        for pair, report in zip(corpus.pairs, reports):
            rows.append({**asdict(pair), **asdict(report)})
        ablation = _pair_reports(corpus, config, exclude_template=False)
        template_cases = [
            {
                **asdict(pair),
                "score": report.score,
                "review_required": report.review_required,
            }
            for pair, report in zip(corpus.pairs, ablation)
            if pair.split == "evaluation" and pair.template_only
        ]
        results[method] = {
            "threshold": threshold,
            "config_version": config.version,
            "analyzer_version": "1.0",
            **splits,
            "pair_reports": rows,
            "without_template_exclusion": template_cases,
        }
    return {
        "python": platform.python_version(),
        "submissions": len(corpus.submissions),
        "labelled_pairs": len(corpus.pairs),
        "threshold_selection": "Максимум F1 на tune, при равенстве больший порог",
        "uncertain_policy": "Нет сигнала review: положительная метка даёт FN, отрицательная TN",
        "files_sha256": {
            name: hashlib.sha256((path / name).read_bytes()).hexdigest()
            for name in (
                "submissions.jsonl",
                "origins.jsonl",
                "pairs.jsonl",
                "assignments.json",
            )
        },
        "methods": results,
    }
