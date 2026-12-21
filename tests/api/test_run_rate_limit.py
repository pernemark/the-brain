"""The 429 answer (M12-10 criterion 6): before any 401 or 400, borrowing nothing, calling no
adapter. Through ``read_in_run`` and ``resolve`` on test routes, real PostgreSQL."""

from __future__ import annotations

import math
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from brain.api import refusals
from brain.api.rate_limiter import Admission
from brain.api.run_identity import authenticate_run
from brain.config import Settings
from tests.api.limit_support import READ, RUN, TOO_MANY_BODY, Limited, limited
from tests.api.run_support import REQUEST_ID, raw

pytestmark = pytest.mark.anyio

PEER = "198.51.100.7"


def drain(harness: Limited, key: str = PEER) -> None:
    """Empty the key's request bucket (the burst is 2 here) without a request."""
    limiter = harness.limiter
    for _ in range(2):
        admission = limiter.admit(key, harness.clock())
        assert isinstance(admission, Admission)
        limiter.settle(admission, "ok", harness.clock())


def without_retry_after(response: httpx.Response) -> tuple[object, ...]:
    status, headers, body = raw(response)
    return status, [h for h in headers if h[0].lower() != b"retry-after"], body


@pytest.mark.parametrize("path", [READ, RUN])
async def test_every_request_over_the_limit_gets_the_same_429(db_url: str, path: str) -> None:
    harness = limited(db_url, Settings(api_rate_limit_burst=2))
    drain(harness)
    valid = harness.user_token()
    cases = [
        (valid, []),
        ("not-a-token", []),
        (None, []),
        (valid, [("X-Brain-Sources", "not-a-uuid")]),
        (None, [("Authorization", "Basic eA=="), ("Authorization", "Bearer x")]),
    ]
    answers = [await harness.get(path, token, headers=headers) for token, headers in cases]
    for response in answers:
        assert response.status_code == 429
        assert response.content == TOO_MANY_BODY
        assert response.headers["Retry-After"] == "1"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Request-ID"] == REQUEST_ID
        assert "www-authenticate" not in response.headers
    first = without_retry_after(answers[0])
    assert all(without_retry_after(r) == first for r in answers)
    assert harness.connections.borrowed == 0
    assert harness.authenticator.calls == 0
    assert harness.counted("brain_api_rate_limited_total") == {
        (("bucket", "requests"),): float(len(cases))
    }


async def test_the_failure_bucket_gives_the_same_429(db_url: str) -> None:
    harness = limited(db_url)
    for _ in range(10):
        assert (await harness.get(token="wrong")).status_code == 401
    response = await harness.get(token=harness.user_token())
    assert response.status_code == 429
    assert response.content == TOO_MANY_BODY
    assert response.headers["Retry-After"] == "5"
    assert harness.counted("brain_api_rate_limited_total") == {(("bucket", "failures"),): 1.0}


async def test_the_429_carries_no_context(db_url: str) -> None:
    harness = limited(db_url, Settings(api_rate_limit_burst=2))
    drain(harness, "unknown")
    with pytest.raises(HTTPException) as raised:
        await authenticate_run(harness.config, ["Bearer x"], [str(uuid4())])
    assert raised.value.status_code == 429
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert harness.authenticator.calls == 0


async def test_another_client_is_not_limited(db_url: str) -> None:
    harness = limited(db_url, Settings(api_rate_limit_burst=2))
    drain(harness)
    assert (await harness.get(token=harness.user_token())).status_code == 429
    other = await harness.get(token=harness.user_token(), client=("198.51.100.8", 1))
    assert other.status_code == 200


@pytest.mark.parametrize(
    ("wait", "shown"), [(0.0, "1"), (0.2, "1"), (1.0, "1"), (1.01, "2"), (math.inf, "86400")]
)
def test_retry_after_is_whole_seconds_at_least_one(wait: float, shown: str) -> None:
    answer = refusals.rate_limited(wait)
    assert answer.status_code == 429
    assert answer.detail == "rate_limited"
    assert answer.headers == {"Cache-Control": "no-store", "Retry-After": shown}
