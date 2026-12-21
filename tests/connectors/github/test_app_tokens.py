"""M05-5 criteria 4 and 5: the mint request and its answer (decisions 5, 6 and 8).

Synthetic values only; generated keys; the replay transport (``transport.sent``).
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from typing import Any

import pytest

from brain.connectors.github import (
    ApiError,
    ApiUnavailable,
    AppAuthFailed,
    RateLimited,
)
from brain.connectors.github.app_tokens import MAX_TOKEN_RESPONSE_BYTES
from brain.core.connector_api import ResponseTooLarge
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.app_support import (
    GHES,
    NOW,
    TOKEN,
    TOKEN_CANARY,
    app_config,
    app_rig,
    bearer,
    captured_logs,
    credential_token,
    error_texts,
    fixture,
    iso,
    jwt_parts,
    mint_answer,
    mint_url,
    minted,
    verify_jwt,
)
from tests.connectors.github.rest_support import JSON, Clock, recording_fetcher

pytestmark = pytest.mark.anyio
CANARY_BODY = json.dumps({"token": TOKEN_CANARY, "message": TOKEN_CANARY}).encode("utf-8")
RATE_RESET = (("x-ratelimit-remaining", "0"), ("x-ratelimit-reset", str(int(NOW) + 10)))
RETRY_AFTER = (("retry-after", "5"),)


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    with captured_logs() as stream:
        yield stream


# --- criterion 4: the request ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "api"),
    [("mint_github.json", "https://api.github.com"), ("mint_ghes.json", GHES)],
)
async def test_one_post_per_mint(name: str, api: str) -> None:
    built = app_rig(fixture(name), config=app_config(api_url=api))
    credential = await built.provider().credential()
    assert credential_token(credential) == TOKEN
    (hop,) = built.transport.sent
    assert hop.method == "POST"
    assert hop.url == mint_url(api)
    assert hop.url.endswith("/app/installations/2002/access_tokens")
    jwt = bearer(hop)
    assert jwt is not None
    verify_jwt(jwt)
    assert hop.header("Accept") == "application/vnd.github+json"
    assert hop.header("X-GitHub-Api-Version") == "2022-11-28"
    assert hop.header("Content-Length") == "0"
    assert hop.body == b""
    built.transport.assert_all_used()


async def test_request_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    built = app_rig([minted()])
    with recording_fetcher(monkeypatch) as recorded:
        await built.provider().credential()
    (call,) = recorded.calls
    assert call["method"] == "POST"
    assert call.get("accept") is None
    assert call["body"] is None
    assert call["max_redirects"] == 0
    assert call["max_bytes"] == MAX_TOKEN_RESPONSE_BYTES == 64 * 1024
    assert dict(call["headers"]) == {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


async def test_redirected_mint_is_refused() -> None:
    """A 307 on the mint is never followed: the fetch layer follows redirects only for ``GET`` and
    ``HEAD`` (``fetch_exchange.FOLLOWED_METHODS``), so the 307 comes back as the final response
    and is ``ApiError("status")``; ``max_redirects=0`` is passed as well (decision 5). One hop is
    sent and nothing reaches ``other.test``."""
    elsewhere = "https://other.test/app/installations/2002/access_tokens"
    built = app_rig(
        [
            mint_answer(307, (("Location", elsewhere),)),
            Exchange("POST", elsewhere, 201, JSON, CANARY_BODY),
        ]
    )
    with pytest.raises(ApiError) as raised:
        await built.provider().credential()
    assert raised.value.reason == "status"
    assert len(built.transport.sent) == 1
    assert all("other.test" not in hop.url for hop in built.transport.sent)


async def test_oversized_answer() -> None:
    padding = "x" * (MAX_TOKEN_RESPONSE_BYTES + 1)
    data = json.dumps({"token": TOKEN, "expires_at": iso(NOW + 3600), "pad": padding})
    built = app_rig([Exchange("POST", mint_url(), 201, JSON, data.encode("utf-8"))])
    with pytest.raises(ResponseTooLarge):
        await built.provider().credential()


# --- criterion 5: the answer ----------------------------------------------------------------

STATUSES: dict[str, tuple[int, tuple[tuple[str, str], ...], int, type[Exception], str | None]] = {
    "200": (200, JSON, 1, ApiError, "status"),
    "304": (304, (), 1, ApiError, "status"),
    "400": (400, JSON, 1, ApiError, "status"),
    "401": (401, JSON, 1, AppAuthFailed, "jwt"),
    "403": (403, JSON, 1, AppAuthFailed, "installation"),
    "403-rate-reset": (403, JSON + RATE_RESET, 4, RateLimited, None),
    "403-retry-after": (403, JSON + RETRY_AFTER, 4, RateLimited, None),
    "404": (404, JSON, 1, AppAuthFailed, "installation"),
    "409": (409, JSON, 1, ApiError, "status"),
    "422": (422, JSON, 1, AppAuthFailed, "installation"),
    "429": (429, JSON, 4, RateLimited, None),
    "500": (500, JSON, 3, ApiUnavailable, None),
    "502": (502, JSON, 3, ApiUnavailable, None),
    "503": (503, JSON, 3, ApiUnavailable, None),
    "504": (504, JSON, 3, ApiUnavailable, None),
}


async def test_201_is_a_token() -> None:
    built = app_rig([minted()])
    credential = await built.provider().credential()
    assert credential_token(credential) == TOKEN


@pytest.mark.parametrize(
    ("status", "headers", "times", "kind", "reason"), STATUSES.values(), ids=STATUSES.keys()
)
async def test_status(
    status: int,
    headers: tuple[tuple[str, str], ...],
    times: int,
    kind: type[Exception],
    reason: str | None,
    captured: io.StringIO,
) -> None:
    built = app_rig([mint_answer(status, headers, CANARY_BODY, times=times)])
    with pytest.raises(kind) as raised:
        await built.provider().credential()
    assert type(raised.value) is kind
    if reason is not None:
        assert getattr(raised.value, "reason", None) == reason
    assert len(built.posts()) == times
    built.transport.assert_all_used()
    for text in [*error_texts(raised.value), captured.getvalue()]:
        assert TOKEN_CANARY not in text
    records = [json.loads(line) for line in captured.getvalue().splitlines()]
    (record,) = [r for r in records if r.get("msg") == "github app installation token mint failed"]
    assert set(record) == {"ts", "level", "logger", "msg", "source_id", "reason", "status"}
    assert record["status"] == status
    assert record["source_id"] == str(built.source.id)


async def test_transient_then_success() -> None:
    built = app_rig([mint_answer(503, times=2), minted()])
    credential = await built.provider().credential()
    assert credential_token(credential) == TOKEN
    assert built.clock.sleeps == [1, 4]


async def test_three_transients() -> None:
    built = app_rig([mint_answer(503, times=3)])
    with pytest.raises(ApiUnavailable):
        await built.provider().credential()
    assert built.clock.sleeps == [1, 4]


async def test_retry_after_sleeps() -> None:
    built = app_rig([mint_answer(403, JSON + RETRY_AFTER), minted()])
    await built.provider().credential()
    assert built.clock.sleeps == [5]


async def test_reset_an_hour_ahead_is_given_up() -> None:
    hour = (("x-ratelimit-remaining", "0"), ("x-ratelimit-reset", str(int(NOW) + 3600)))
    built = app_rig([mint_answer(403, JSON + hour)])
    with pytest.raises(RateLimited) as raised:
        await built.provider().credential()
    assert raised.value.retry_after == 3601
    assert built.clock.sleeps == []


def _body(**fields: Any) -> bytes:
    value: dict[str, Any] = {"token": TOKEN_CANARY, "expires_at": iso(NOW + 3600)}
    for key, given in fields.items():
        if given is _DROP:
            del value[key]
        else:
            value[key] = given
    if value.get("token") != TOKEN_CANARY:
        value["note"] = TOKEN_CANARY
    return json.dumps(value).encode("utf-8")


_DROP = object()
HTML = (("Content-Type", "text/html; charset=utf-8"),)
LATIN = (("Content-Type", "application/json; charset=iso-8859-1"),)
CANARY_JSON = json.dumps({"token": TOKEN_CANARY})
REFUSED_201: dict[str, tuple[tuple[tuple[str, str], ...], bytes, type[Exception], str]] = {
    "text-html": (HTML, _body(), ApiError, "content_type"),
    "no-type": ((), _body(), ApiError, "content_type"),
    "latin-1": (LATIN, _body(), ApiError, "content_type"),
    "array": (JSON, f"[{CANARY_JSON}]".encode(), ApiError, "json"),
    "invalid-json": (JSON, CANARY_JSON.encode()[:-1], ApiError, "json"),
    "duplicate-key": (
        JSON,
        f'{{"token": "{TOKEN_CANARY}", "token": "{TOKEN_CANARY}"}}'.encode(),
        ApiError,
        "json",
    ),
    "token-missing": (JSON, _body(token=_DROP), AppAuthFailed, "token"),
    "token-null": (JSON, _body(token=None), AppAuthFailed, "token"),
    "token-int": (JSON, _body(token=1234567890123456789), AppAuthFailed, "token"),
    "token-19": (JSON, _body(token="s" * 19), AppAuthFailed, "token"),
    "token-1025": (JSON, _body(token="s" * 1025), AppAuthFailed, "token"),
    "token-space": (JSON, _body(token="synthetic token 00000001"), AppAuthFailed, "token"),
    "token-quote": (JSON, _body(token='synthetic"token-00000001'), AppAuthFailed, "token"),
    "token-cr": (JSON, _body(token="synthetic-token-0000001\r"), AppAuthFailed, "token"),
    "token-newline": (JSON, _body(token="synthetic-token-0000001\n"), AppAuthFailed, "token"),
    "token-non-ascii": (JSON, _body(token="synthetic-token-00000é1"), AppAuthFailed, "token"),
    "expiry-missing": (JSON, _body(expires_at=_DROP), AppAuthFailed, "expiry"),
    "expiry-int": (JSON, _body(expires_at=int(NOW) + 3600), AppAuthFailed, "expiry"),
    "expiry-offset": (JSON, _body(expires_at="2027-01-15T09:00:00+00:00"), AppAuthFailed, "expiry"),
    "expiry-fraction": (JSON, _body(expires_at="2027-01-15T09:00:00.0Z"), AppAuthFailed, "expiry"),
    "expiry-no-z": (JSON, _body(expires_at="2027-01-15T09:00:00"), AppAuthFailed, "expiry"),
    "expiry-newline": (JSON, _body(expires_at="2027-01-15T09:00:00Z\n"), AppAuthFailed, "expiry"),
    "expiry-arabic-indic": (
        JSON,
        _body(expires_at="\u0662\u0660\u0662\u0667-01-15T09:00:00Z"),
        AppAuthFailed,
        "expiry",
    ),
    "expiry-fullwidth": (
        JSON,
        _body(expires_at="\uff12\uff10\uff12\uff17-01-15T09:00:00Z"),
        AppAuthFailed,
        "expiry",
    ),
    "expiry-feb-30": (JSON, _body(expires_at="2026-02-30T00:00:00Z"), AppAuthFailed, "expiry"),
    "expiry-60-seconds": (JSON, _body(expires_at=iso(NOW + 60)), AppAuthFailed, "expiry"),
}


@pytest.mark.parametrize(
    ("headers", "data", "kind", "reason"), REFUSED_201.values(), ids=REFUSED_201.keys()
)
async def test_refused_201(
    headers: tuple[tuple[str, str], ...],
    data: bytes,
    kind: type[Exception],
    reason: str,
    captured: io.StringIO,
) -> None:
    built = app_rig([Exchange("POST", mint_url(), 201, headers, data)])
    provider = built.provider()
    with pytest.raises(kind) as raised:
        await provider.credential()
    assert type(raised.value) is kind
    assert getattr(raised.value, "reason", None) == reason
    assert raised.value.__cause__ is None
    assert len(built.tokens) == 0
    for text in [*error_texts(raised.value), captured.getvalue(), repr(provider)]:
        assert TOKEN_CANARY not in text


async def test_a_jwt_per_attempt() -> None:
    """With a sleep that advances the clock, each attempt signs its own JWT from its own time."""
    clock = Clock()
    built = app_rig([mint_answer(503, times=2), minted()], clock=clock)
    await built.provider().credential()
    jwts = [bearer(hop) for hop in built.posts()]
    assert len(set(jwts)) == 3
    iats = [jwt_parts(jwt)[1]["iat"] for jwt in jwts if jwt is not None]
    assert iats == [int(NOW) - 60, int(NOW) + 1 - 60, int(NOW) + 5 - 60]


async def test_a_jwt_after_a_rate_wait() -> None:
    clock = Clock()
    built = app_rig([mint_answer(403, JSON + RETRY_AFTER), minted()], clock=clock)
    await built.provider().credential()
    jwts = [bearer(hop) for hop in built.posts()]
    assert len(set(jwts)) == 2
    iats = [jwt_parts(jwt)[1]["iat"] for jwt in jwts if jwt is not None]
    assert iats == [int(NOW) - 60, int(NOW) + 5 - 60]
