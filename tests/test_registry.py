from unittest.mock import Mock

import pytest

from school.analyzers import LengthAnalyzer, TemplateAnalyzer
from school.errors import AnalysisFailure
from school.registry import AnalyzerRegistry


def test_factory_registration_is_lazy_and_creates_fresh_instances():
    registry = AnalyzerRegistry()
    factory = Mock(side_effect=LengthAnalyzer)
    registry.register("length", factory)
    factory.assert_not_called()
    assert registry.create("length") is not registry.create("length")
    assert factory.call_count == 2


def test_duplicate_name_does_not_replace_factory():
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    with pytest.raises(AnalysisFailure):
        registry.register("length", TemplateAnalyzer)
    assert isinstance(registry.create("length"), LengthAnalyzer)


def test_unknown_and_empty_names():
    registry = AnalyzerRegistry()
    with pytest.raises(AnalysisFailure) as caught:
        registry.create("missing")
    assert isinstance(caught.value.__cause__, KeyError)
    with pytest.raises(AnalysisFailure):
        registry.register(" ", LengthAnalyzer)
    registry.register("other", LengthAnalyzer)
    with pytest.raises(AnalysisFailure):
        registry.create("other")


def test_factory_errors_are_not_hidden():
    registry = AnalyzerRegistry()
    error = KeyError("factory failed")
    registry.register("broken", Mock(side_effect=error))
    with pytest.raises(KeyError) as caught:
        registry.create("broken")
    assert caught.value is error
