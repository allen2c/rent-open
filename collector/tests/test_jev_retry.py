import httpx
import pytest
from jev_lite import BadRequestError, OverloadedError

from rent_open_collector.pipeline import RetryingJevCalls

REQUEST = httpx.Request("POST", "https://example.invalid")


def error(cls, status):
    return cls("boom", response=httpx.Response(status, request=REQUEST), body=None)


class FlakyCalls:
    def __init__(self, failures):
        self.failures, self.calls = list(failures), 0

    def create(self, **kwargs):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return "ok"


def test_overload_waits_and_retries():
    waits = []
    inner = FlakyCalls([error(OverloadedError, 529), error(OverloadedError, 529)])
    calls = RetryingJevCalls(inner, wait_seconds=(1, 2, 3), sleep=waits.append)
    assert calls.create(messages=[]) == "ok"
    assert inner.calls == 3 and waits == [1, 2]


def test_gives_up_after_all_waits():
    inner = FlakyCalls([error(OverloadedError, 529)] * 3)
    calls = RetryingJevCalls(inner, wait_seconds=(1, 2), sleep=lambda _: None)
    with pytest.raises(OverloadedError):
        calls.create()
    assert inner.calls == 3


def test_bad_request_is_not_retried():
    inner = FlakyCalls([error(BadRequestError, 400)])
    calls = RetryingJevCalls(inner, wait_seconds=(1,), sleep=lambda _: None)
    with pytest.raises(BadRequestError):
        calls.create()
    assert inner.calls == 1
