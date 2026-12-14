from collections.abc import Callable

from .analyzers import Analyzer
from .errors import AnalysisFailure


class AnalyzerRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, Callable[[], Analyzer]] = {}

    def register(self, name: str, factory: Callable[[], Analyzer]) -> None:
        if not name.strip():
            raise AnalysisFailure("Имя анализатора должно быть непустым")
        if name in self._factories:
            raise AnalysisFailure(f"Анализатор уже зарегистрирован: {name}")
        if not callable(factory):
            raise AnalysisFailure("Фабрика анализатора должна быть вызываемым объектом")
        self._factories[name] = factory

    def create(self, name: str) -> Analyzer:
        try:
            factory = self._factories[name]
        except KeyError as exc:
            raise AnalysisFailure(f"Неизвестный анализатор: {name}") from exc

        analyzer = factory()
        if getattr(analyzer, "analyzer_id", None) != name:
            raise AnalysisFailure("Имя регистрации не совпадает с analyzer_id")
        if (
            not isinstance(getattr(analyzer, "analyzer_version", None), str)
            or not analyzer.analyzer_version.strip()
        ):
            raise AnalysisFailure("Версия анализатора должна быть непустой строкой")
        if not callable(getattr(analyzer, "analyze", None)):
            raise AnalysisFailure("Анализатор должен предоставлять метод analyze")
        return analyzer

