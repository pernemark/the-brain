"""M08-1 criterion 8 (the pure rules) and 3 (the vector rule). Synthetic values only."""

import math

import pytest

from brain.core import embeddings_endpoint
from brain.core import embeddings_policy as policy


@pytest.mark.parametrize(
    ("attempt", "delay"), [(1, 0.5), (2, 1.0), (3, 2.0), (4, 4.0), (5, 8.0), (6, 8.0)]
)
def test_backoff_table(attempt: int, delay: float) -> None:
    assert policy.backoff_seconds(attempt) == delay


@pytest.mark.parametrize(
    ("status", "header", "expected"),
    [
        (429, "2", 2.0),
        (503, "0", 0.0),
        (429, "30", 30.0),
        (503, " 7 ", 7.0),
        (429, "31", None),
        (429, "3600", None),
        (429, "-1", None),
        (429, "1.5", None),
        (429, "Wed, 21 Oct 2026 07:28:00 GMT", None),
        (429, "", None),
        (429, None, None),
        (500, "2", None),
        (502, "2", None),
        (429, "\uff12", None),  # a fullwidth digit
    ],
)
def test_retry_after(status: int, header: str | None, expected: float | None) -> None:
    assert policy.retry_after_seconds(status, header) == expected


def test_retry_delay_prefers_a_valid_retry_after() -> None:
    assert policy.retry_delay(3, 429, "2") == 2.0
    assert policy.retry_delay(3, 429, "3600") == 2.0  # falls back to the backoff of attempt 3
    assert policy.retry_delay(2, None, None) == 1.0


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (429, "rate_limited"),
        (500, "unavailable"),
        (502, "unavailable"),
        (503, "unavailable"),
        (504, "unavailable"),
        (401, "unauthorised"),
        (403, "unauthorised"),
        (400, "rejected"),
        (404, "rejected"),
        (413, "rejected"),
        (422, "rejected"),
        (301, "rejected"),
        (302, "rejected"),
        (501, "rejected"),
        (100, "rejected"),
    ],
)
def test_reason_for_status(status: int, reason: str) -> None:
    assert policy.reason_for_status(status) == reason


def test_normalise() -> None:
    assert policy.normalise((3.0, 4.0)) == (0.6, 0.8)
    assert policy.normalise((0.0, 0.0)) is None
    assert policy.normalise((1e308, 1e308)) is None
    assert policy.normalise((math.nan, 1.0)) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080",
        "https://embed.example.test",
        "http://embed.example.test/",
        "http://embed.example.test/emb",
        "http://embed.example.test:9/a/b-c/d_e.f",
        "http://[::1]:80/x",
    ],
)
def test_endpoint_accepted(url: str) -> None:
    assert embeddings_endpoint.endpoint_ok(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://user:pass@host",
        "http://user@host",
        "http://host?x=1",
        "http://host/?",
        "http://host#f",
        "http://host#",
        "ftp://host",
        "http://",
        "host",
        "http://host:99999",
        "http://host:abc",
        "http://host/emb/",
        "http://host//x",
        "http://host/../x",
        "http://host/./x",
        "http://host/a;b",
        "http://host/a b",
        "http://host/\u00e5",
        "http://host/%2e%2e",
        "http://host/a\n",
    ],
)
def test_endpoint_refused(url: str) -> None:
    assert not embeddings_endpoint.endpoint_ok(url)
