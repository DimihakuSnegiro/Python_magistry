import inspect

import pytest

from school.metrics import timed


def test_typed_decorator_preserves_return_parameters_and_metadata():
    measurements = []

    def add(left: int, right: int = 2) -> int:
        return left + right

    add.__doc__ = "Metadata example"
    wrapped = timed(measurements)(add)
    assert wrapped(3, right=4) == 7
    assert wrapped.__name__ == add.__name__
    assert wrapped.__doc__ == add.__doc__
    assert wrapped.__wrapped__ is add
    assert inspect.signature(wrapped) == inspect.signature(add)
    assert len(measurements) == 1
    assert measurements[0].function == "add"
    assert measurements[0].duration_ms >= 0


def test_failed_call_is_measured_and_original_exception_survives():
    measurements = []
    error = RuntimeError("failure")

    @timed(measurements)
    def fail():
        raise error

    with pytest.raises(RuntimeError) as caught:
        fail()
    assert caught.value is error
    assert len(measurements) == 1


def test_measurement_collections_are_independent():
    first, second = [], []
    one = timed(first)(lambda: 1)
    two = timed(second)(lambda: 2)
    assert one() == 1
    assert len(first) == 1 and second == []
    assert two() == 2
    assert len(first) == len(second) == 1
