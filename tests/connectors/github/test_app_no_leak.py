"""M05-5 criterion 8: no token, JWT or key material leaves through a log, an error or a ``repr``.

Canaries: the installation-token canary (a valid ``b64token``, so it is accepted as a token where
the body passes), the key canary inside an invalid PEM, the generated key's PEM body (any
32-character run of it) and every JWT minted. Synthetic values only.
"""

from __future__ import annotations

import io
import json
import pickle
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest

from brain.connectors.github import AppCredentials, InstallationTokens, NotModified
from brain.core.connector_api import Credential
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.app_support import (
    API,
    KEY_CANARY,
    NOW,
    TOKEN_CANARY,
    AppRig,
    KeyReads,
    app_rig,
    bearer,
    captured_logs,
    default_pem,
    error_texts,
    iso,
    mint_answer,
    mint_url,
    minted,
    pem_body_runs,
)
from tests.connectors.github.rest_support import JSON, answer, ok
from tests.connectors.github.rest_support import fixture as rest_fixture

pytestmark = pytest.mark.anyio
REPO = f"{API}/repositories/1001"
ETAG = '"synthetic-etag-1"'
CANARY_BODY = json.dumps({"token": TOKEN_CANARY, "message": TOKEN_CANARY}).encode("utf-8")
KEY_PEM = f"-----BEGIN RSA PRIVATE KEY-----\n{KEY_CANARY}\n-----END RSA PRIVATE KEY-----\n"
Run = Callable[[AppRig], Awaitable[Any]]


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    with captured_logs() as stream:
        yield stream


def body(**fields: Any) -> bytes:
    value: dict[str, Any] = {"token": TOKEN_CANARY, "expires_at": iso(NOW + 3600)}
    value.update(fields)
    if value.get("token") != TOKEN_CANARY:
        value["note"] = TOKEN_CANARY
    return json.dumps(value).encode("utf-8")


def mint_201(data: bytes, headers: tuple[tuple[str, str], ...] = JSON) -> Exchange:
    return Exchange("POST", mint_url(), 201, headers, data)


def canary_mint() -> Exchange:
    return mint_201(body())


async def credential_only(built: AppRig) -> Any:
    return await built.provider().credential()


async def get_repo(built: AppRig) -> Any:
    return await built.client().get_object(("repositories", 1001))


async def get_repo_etag(built: AppRig) -> Any:
    return await built.client().get_object(("repositories", 1001), etag=ETAG)


async def get_listing(built: AppRig) -> Any:
    return await built.client().get_listing(
        ("repositories", 1001, "collaborators"), (("affiliation", "all"),)
    )


SCENARIOS: dict[str, tuple[list[Exchange], Run, str | None]] = {
    "mint-ok": ([canary_mint()], credential_only, None),
    "get-ok": ([canary_mint(), ok(REPO)], get_repo, None),
    "get-not-modified": ([canary_mint(), answer(REPO, 304)], get_repo_etag, None),
    "listing-ok": ([canary_mint(), *rest_fixture("listing_three_pages.json")], get_listing, None),
    "get-401": ([canary_mint(), answer(REPO, 401, times=2)], get_repo, None),
    "get-redirect": (
        [canary_mint(), *rest_fixture("redirect_other_origin.json")],
        get_repo,
        None,
    ),
    "key-canary": ([canary_mint()], credential_only, KEY_PEM),
    "mint-200": ([mint_answer(200, JSON, CANARY_BODY)], credential_only, None),
    "mint-401": ([mint_answer(401, JSON, CANARY_BODY)], credential_only, None),
    "mint-403": ([mint_answer(403, JSON, CANARY_BODY)], credential_only, None),
    "mint-404": ([mint_answer(404, JSON, CANARY_BODY)], credential_only, None),
    "mint-422": ([mint_answer(422, JSON, CANARY_BODY)], credential_only, None),
    "mint-429": ([mint_answer(429, JSON, CANARY_BODY, times=4)], credential_only, None),
    "mint-500": ([mint_answer(500, JSON, CANARY_BODY, times=3)], credential_only, None),
    "mint-307": (
        [mint_answer(307, (("Location", "https://other.test/x"),), CANARY_BODY)],
        credential_only,
        None,
    ),
    "mint-html": (
        [mint_201(body(), (("Content-Type", "text/html"),))],
        credential_only,
        None,
    ),
    "mint-bad-json": ([mint_201(body()[:-1])], credential_only, None),
    "mint-array": ([mint_201(b"[" + body() + b"]")], credential_only, None),
    "mint-token-space": ([mint_201(body(token="synthetic token 00000001"))], credential_only, None),
    "mint-expiry-offset": (
        [mint_201(body(expires_at="2027-01-15T09:00:00+00:00"))],
        credential_only,
        None,
    ),
    "mint-expiry-short": ([mint_201(body(expires_at=iso(NOW + 60)))], credential_only, None),
    "mint-too-large": (
        [mint_201(body(pad="x" * (64 * 1024)))],
        credential_only,
        None,
    ),
}


def forbidden(built: AppRig, key_text: str) -> list[str]:
    jwts = [jwt for jwt in (bearer(hop) for hop in built.posts()) if jwt is not None]
    pieces = [*jwts, *(jwt.split(".")[2] for jwt in jwts)]
    return [TOKEN_CANARY, KEY_CANARY, *pieces, *pem_body_runs(key_text)]


@pytest.mark.parametrize(("exchanges", "run", "key"), SCENARIOS.values(), ids=SCENARIOS.keys())
async def test_nothing_leaks(
    exchanges: list[Exchange], run: Run, key: str | None, captured: io.StringIO
) -> None:
    built = app_rig(exchanges, reads=KeyReads(key=key))
    key_text = default_pem() if key is None else key
    provider = built.provider()
    client = built.client()
    texts: list[str] = [repr(provider), str(provider), repr(client), str(client)]
    texts += [repr(built.tokens), str(built.tokens), repr(NotModified()), str(NotModified())]
    try:
        result = await run(built)
    except Exception as error:
        texts += error_texts(error)
    else:
        texts += [repr(result), str(result)]
        if type(result) is Credential:
            assert result.origin == API
    credentials = [await provider.credential()] if len(built.tokens) else []
    texts += [repr(c) for c in credentials] + [str(c) for c in credentials]
    texts += [repr(built.tokens), captured.getvalue()]
    bad = forbidden(built, key_text)
    for text in texts:
        for piece in bad:
            assert piece not in text


def test_pickling_is_refused() -> None:
    built = app_rig([])
    with pytest.raises(TypeError):
        pickle.dumps(built.provider())
    with pytest.raises(TypeError):
        pickle.dumps(InstallationTokens())
    assert type(built.provider()) is AppCredentials
    assert repr(built.provider()) == str(built.provider()) == "<AppCredentials>"
    assert repr(InstallationTokens()) == str(InstallationTokens()) == "<InstallationTokens>"


async def test_filled_cache_repr_holds_no_token() -> None:
    built = app_rig([minted(TOKEN_CANARY)])
    await built.provider().credential()
    assert len(built.tokens) == 1
    assert TOKEN_CANARY not in repr(built.tokens)
    assert TOKEN_CANARY not in str(built.tokens)
