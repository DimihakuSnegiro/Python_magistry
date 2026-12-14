import json
import shutil

import pytest

from school.errors import AnalysisFailure
from school.evaluation import (
    choose_threshold,
    evaluate_corpus,
    load_corpus,
    quality_metrics,
)


def test_corpus_size_templates_and_family_split(project_root):
    corpus = load_corpus(project_root / "data/lab2")
    assert len(corpus.submissions) >= 30
    assert len(corpus.pairs) >= 40
    assert sum(pair.template_only for pair in corpus.pairs) >= 5
    tune = {
        row["family_id"] for row in corpus.origins.values() if row["split"] == "tune"
    }
    evaluation = {
        row["family_id"]
        for row in corpus.origins.values()
        if row["split"] == "evaluation"
    }
    assert tune.isdisjoint(evaluation)


def test_family_leak_is_rejected(project_root, tmp_path):
    target = tmp_path / "corpus"
    shutil.copytree(project_root / "data/lab2", target)
    path = target / "origins.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    next(row for row in rows if row["submission_id"] == "task-04-base")["family_id"] = (
        "task-01"
    )
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    with pytest.raises(AnalysisFailure, match="Утечка"):
        load_corpus(target)


def test_metrics_include_uncertain_positive_as_missed_signal():
    result = quality_metrics([True, True, False, False], [1, None, 0.9, 0.1], 0.8)
    assert result["confusion_matrix"] == {"tp": 1, "fp": 1, "tn": 1, "fn": 1}
    assert result["precision"] == result["recall"] == result["f1"] == 0.5
    assert result["uncertain_rate"] == 0.25


def test_threshold_uses_given_tuning_data_only():
    assert choose_threshold([True, False], [0.7, 0.4]) == 0.7
    assert choose_threshold([True, False], [1.0, 0.4]) == 1.0
    with pytest.raises(AnalysisFailure):
        choose_threshold([], [])


def test_evaluation_is_reproducible_and_keeps_fixed_pairs(project_root):
    path = project_root / "data/lab2"
    first = evaluate_corpus(path)
    assert first == evaluate_corpus(path)
    token, ast = (first["methods"][method] for method in ("token", "ast"))
    for method in (token, ast):
        assert method["tune"]["pairs"] == method["evaluation"]["pairs"] == 33
        assert len(method["pair_reports"]) == 66
    assert [(row["left_id"], row["right_id"]) for row in token["pair_reports"]] == [
        (row["left_id"], row["right_id"]) for row in ast["pair_reports"]
    ]
