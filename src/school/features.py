import ast
import keyword
import tokenize
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass
from io import StringIO
from typing import Literal

from .analyzers import template_ranges
from .errors import AnalysisFailure, SubmissionError
from .hash import stable_hash, submission_hash
from .models import Assignment, Evidence, Submission
from .parser import parse_submission
from .sources import SourceRecord

Method = Literal["token", "ast"]
Feature = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SimilarityConfig:
    method: Method = "token"
    threshold: float = 0.8
    version: str = "1"
    extra_templates: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.method not in ("token", "ast"):
            raise ValueError("Метод должен быть token или ast")
        if type(self.threshold) not in (int, float) or not 0 <= self.threshold <= 1:
            raise ValueError("Порог должен быть числом от 0 до 1")
        if not self.version.strip():
            raise ValueError("Версия конфигурации должна быть непустой")


@dataclass(frozen=True, slots=True)
class CodeFeatures:
    submission: Submission
    content_hash: str
    method: Method
    config: SimilarityConfig
    config_hash: str
    grams: frozenset[Feature]
    locations: dict[Feature, tuple[int, int]]
    template_evidence: tuple[Evidence, ...]
    error: str | None = None


def validate_records(records: Iterator[SourceRecord]) -> Iterator[Submission]:
    for record in records:
        try:
            if record.parse_error is not None:
                raise record.parse_error
            submission = parse_submission(record.raw_data)
        except SubmissionError as exc:
            raise AnalysisFailure(f"Строка JSONL {record.line_number}: {exc}") from exc
        yield submission


def _without_template(
    submission: Submission, assignment: Assignment, config: SimilarityConfig
) -> tuple[str, tuple[Evidence, ...]]:
    ranges = sorted(
        {
            span
            for template in (assignment.allowed_template, *config.extra_templates)
            for span in template_ranges(submission.code, template)
        }
    )
    lines = submission.code.splitlines()
    for start, end in ranges:
        for index in range(start - 1, end):
            lines[index] = ""
    evidence = tuple(
        Evidence(submission.submission_id, "code", start, end) for start, end in ranges
    )
    return "\n".join(lines), evidence


def _tokens(code: str) -> list[tokenize.TokenInfo]:
    ignored = {
        tokenize.ENCODING,
        tokenize.ENDMARKER,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.NEWLINE,
        tokenize.NL,
        tokenize.COMMENT,
    }
    result = []
    for token in tokenize.generate_tokens(StringIO(code).readline):
        if token.type == tokenize.ERRORTOKEN and token.string.strip():
            raise ValueError(f"Недопустимый токен в строке {token.start[0]}")
        if token.type not in ignored and token.string.strip():
            result.append(token)
    return result


def _token_features(code: str) -> dict[Feature, tuple[int, int]]:
    tokens = _tokens(code)
    result: dict[Feature, tuple[int, int]] = {}
    for index in range(len(tokens) - 2):
        group = tokens[index : index + 3]
        gram = tuple(f"{token.type}:{token.string}" for token in group)
        result.setdefault(gram, (group[0].start[0], group[-1].end[0]))
    return result


class _NormalizeNames(ast.NodeTransformer):
    def __init__(self, names: dict[str, str]) -> None:
        self.names = names

    def generic_visit(self, node: ast.AST) -> ast.AST:
        for field in ("id", "arg"):
            value = getattr(node, field, None)
            if isinstance(value, str) and value in self.names:
                setattr(node, field, self.names[value])
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            node.name = self.names[node.name]
        if isinstance(node, ast.alias) and node.asname is not None:
            node.asname = self.names[node.asname]
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            node.names = [self.names[name] for name in node.names]
        return super().generic_visit(node)


def _ast_features(code: str) -> dict[Feature, tuple[int, int]]:
    tree = ast.parse(code)
    names: dict[str, str] = {}
    for token in _tokens(code):
        if token.type == tokenize.NAME and not keyword.iskeyword(token.string):
            names.setdefault(token.string, f"name_{len(names)}")
    _NormalizeNames(names).visit(tree)
    result: dict[Feature, tuple[int, int]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.stmt, ast.expr, ast.arg)):
            feature = (ast.dump(node, include_attributes=False),)
            result.setdefault(feature, (node.lineno, node.end_lineno or node.lineno))
    return result


def build_features(
    submission: Submission, assignment: Assignment, config: SimilarityConfig
) -> CodeFeatures:
    if submission.assignment_id != assignment.assignment_id:
        raise AnalysisFailure("Контекст относится к другому заданию")
    config_hash = stable_hash({"assignment": asdict(assignment), **asdict(config)})
    code, template_evidence = _without_template(submission, assignment, config)
    error = None
    try:
        locations = (
            _token_features(code) if config.method == "token" else _ast_features(code)
        )
    except (SyntaxError, tokenize.TokenError, ValueError, RecursionError) as exc:
        locations = {}
        error = f"{type(exc).__name__}: {exc}"
    return CodeFeatures(
        submission=submission,
        content_hash=submission_hash(submission),
        method=config.method,
        config=config,
        config_hash=config_hash,
        grams=frozenset(locations),
        locations=locations,
        template_evidence=template_evidence,
        error=error,
    )


def feature_pipeline(
    submissions: Iterator[Submission],
    assignments: Mapping[str, Assignment],
    config: SimilarityConfig,
) -> Iterator[CodeFeatures]:
    for submission in submissions:
        assignment = assignments.get(submission.assignment_id)
        if assignment is None:
            raise AnalysisFailure(f"Задание {submission.assignment_id} не найдено")
        yield build_features(submission, assignment, config)
