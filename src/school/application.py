from dataclasses import dataclass

from .analyzers import (
    DeclarationAnalyzer,
    LengthAnalyzer,
    MissingExplanationAnalyzer,
    TemplateAnalyzer,
)
from .registry import AnalyzerRegistry
from .repository import InMemorySubmissionRepository
from .service import AnalysisService, SubmissionService


@dataclass(frozen=True, slots=True)
class Application:
    repository: InMemorySubmissionRepository
    registry: AnalyzerRegistry
    submission_service: SubmissionService
    analysis_service: AnalysisService


def build_application() -> Application:
    repository = InMemorySubmissionRepository()
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    registry.register("template", TemplateAnalyzer)
    registry.register("declaration", DeclarationAnalyzer)
    registry.register("missing_explanation", MissingExplanationAnalyzer)
    return Application(
        repository,
        registry,
        SubmissionService(repository),
        AnalysisService(repository, registry),
    )
