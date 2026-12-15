from importlib import import_module

from .analyzers import Analyzer
from .errors import AnalysisFailure, TransientAnalysisFailure
from .models import AnalysisContext, AnalysisReport, Submission
from .registry import AnalyzerRegistry


def load_plugins(registry: AnalyzerRegistry, plugins: tuple[str, ...]) -> None:
    """Загрузить доверенные фабрики в формате package.module:ClassName."""
    for specification in plugins:
        module_name, separator, factory_name = specification.partition(":")
        if not separator or not module_name or not factory_name:
            raise AnalysisFailure("Plugin задаётся как package.module:ClassName")
        try:
            factory = getattr(import_module(module_name), factory_name)
            analyzer: Analyzer = factory()
            registry.register(analyzer.analyzer_id, factory)
            registry.create(analyzer.analyzer_id)
        except Exception as exc:
            raise AnalysisFailure("Не удалось загрузить plugin") from exc


class BrokenAnalyzer:
    """Учебный plugin с постоянной ошибкой, без автоматических повторов."""

    analyzer_id = "broken"
    analyzer_version = "1.0"

    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        raise AnalysisFailure("Учебная постоянная ошибка")


class UnavailableAnalyzer:
    """Учебный plugin, моделирующий недоступную внешнюю зависимость."""

    analyzer_id = "unavailable"
    analyzer_version = "1.0"

    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        raise TransientAnalysisFailure("Учебная зависимость недоступна")
