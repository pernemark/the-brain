"""M05-5 criterion 6: expiry, refresh, single flight and the token cache (decision 7).

Synthetic values only; generated keys; the clock is stepped by the test.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from brain.connectors.github import (
    MAX_CACHED_TOKENS,
    ApiUnavailable,
    AppAuthFailed,
)
from brain.connectors.github.api_config_policy import GITHUB_WEB
from brain.connectors.github.app_credentials import InstallationTokens
from brain.connectors.github.token_policy import Minted
from brain.core.connector_api import Credential, Secret
from tests.connectors.github.app_support import (
    API,
    GHES,
    GHES_ORIGIN,
    INSTALLATION_ID,
    KEY_NAME_2,
    NOW,
    TOKEN,
    TOKEN2,
    KeyReads,
    app_rig,
    credential_token,
    iso,
    mint_answer,
    minted,
)
from tests.connectors.github.rest_support import Clock

pytestmark = pytest.mark.anyio


def check(credential: Credential, origin: str = API) -> None:
    assert type(credential) is Credential
    assert credential.origin == origin
    assert type(credential._secret) is Secret


async def test_cached_until_refresh_at() -> None:
    clock = Clock()
    built = app_rig(
        [minted(TOKEN, expires_at=iso(NOW + 3600)), minted(TOKEN2, expires_at=iso(NOW + 7200))],
        clock=clock,
    )
    provider = built.provider()
    first = await provider.credential()
    check(first)
    refresh_at = NOW + 3300
    for now in (NOW + 1, NOW + 1800, refresh_at - 1):
        clock.now = now
        assert await provider.credential() is first
    assert len(built.posts()) == 1
    clock.now = refresh_at
    second = await provider.credential()
    check(second)
    assert credential_token(second) == TOKEN2
    assert len(built.posts()) == 2


@pytest.mark.parametrize(
    ("ahead", "refresh_after"),
    [(3600, 3300), (3 * 3600, 3300), (20 * 60, 900)],
    ids=["one-hour", "three-hours-capped", "twenty-minutes"],
)
async def test_refresh_at(ahead: int, refresh_after: int) -> None:
    clock = Clock()
    built = app_rig(
        [minted(expires_at=iso(NOW + ahead)), minted(TOKEN2, expires_at=iso(NOW + 9 * 3600))],
        clock=clock,
    )
    provider = built.provider()
    first = await provider.credential()
    clock.now = NOW + refresh_after - 1
    assert await provider.credential() is first
    clock.now = NOW + refresh_after
    assert credential_token(await provider.credential()) == TOKEN2
    assert len(built.posts()) == 2


async def test_minted_at_is_taken_before_the_post() -> None:
    """``minted_at`` is the clock before the ``POST`` that answered 201, not after it (the local
    cap decides ``refresh_at`` here, so it moves with ``minted_at``)."""
    clock = Clock()
    built = app_rig(
        [minted(expires_at=iso(NOW + 3 * 3600)), minted(TOKEN2, expires_at=iso(NOW + 9 * 3600))],
        clock=clock,
    )
    # The send moves the clock 100 seconds, as if the request took that long.
    built.transport.clock = clock  # type: ignore[attr-defined]
    built.transport.tick = 100  # type: ignore[attr-defined]
    provider = built.provider()
    first = await provider.credential()
    clock.now = NOW + 3299
    assert await provider.credential() is first
    clock.now = NOW + 3300
    assert credential_token(await provider.credential()) == TOKEN2


async def test_failed_refresh_never_returns_the_old_token() -> None:
    clock = Clock()
    built = app_rig(
        [
            minted(TOKEN, expires_at=iso(NOW + 3600)),
            mint_answer(500, times=3),
            mint_answer(401),
            minted(TOKEN2, expires_at=iso(NOW + 9 * 3600)),
        ],
        clock=clock,
    )
    provider = built.provider()
    old = await provider.credential()
    clock.now = NOW + 3300
    with pytest.raises(ApiUnavailable):
        await provider.credential()
    assert len(built.tokens) == 0
    with pytest.raises(AppAuthFailed) as raised:
        await provider.credential()
    assert raised.value.reason == "jwt"
    new = await provider.credential()
    assert new is not old
    assert credential_token(new) == TOKEN2
    assert len(built.posts()) == 1 + 3 + 1 + 1
    built.transport.assert_all_used()


async def test_concurrent_calls_share_one_post() -> None:
    clock = Clock()
    built = app_rig(
        [minted(TOKEN, expires_at=iso(NOW + 3600)), minted(TOKEN2, expires_at=iso(NOW + 7200))],
        clock=clock,
    )
    provider = built.provider()
    found = await asyncio.gather(*(provider.credential() for _ in range(20)))
    assert len(built.posts()) == 1
    assert all(credential is found[0] for credential in found)
    clock.now = NOW + 3300
    again = await asyncio.gather(*(provider.credential() for _ in range(20)))
    assert len(built.posts()) == 2
    assert all(credential is again[0] for credential in again)
    assert again[0] is not found[0]


async def test_second_provider_uses_the_cache() -> None:
    reads = KeyReads()
    built = app_rig([minted()], reads=reads)
    first = await built.provider().credential()
    assert reads.count == 1
    second = await built.provider().credential()
    assert second is first
    assert reads.count == 1
    assert len(built.posts()) == 1


@pytest.mark.parametrize(
    "change", ["source_id", "installation_id", "app_id", "private_key_ref", "api_origin"]
)
async def test_cache_key(change: str) -> None:
    other_installation = INSTALLATION_ID + 1
    built = app_rig(
        [
            minted(),
            minted(TOKEN2, installation_id=other_installation),
            minted(TOKEN2, api=GHES),
            minted(TOKEN2, times=3),
        ]
    )
    first = await built.provider().credential()
    config = dict(built.source.config)
    source_id = built.source.id
    origin = API
    if change == "source_id":
        source_id = uuid4()
    elif change == "installation_id":
        config["installation_id"] = other_installation
    elif change == "app_id":
        config["app_id"] = config["app_id"] + 1
    elif change == "private_key_ref":
        config["private_key_ref"] = KEY_NAME_2
    else:
        config["api_url"] = GHES
        origin = GHES_ORIGIN
    other = built.source_with(config, source_id)
    second = await built.provider(other).credential()
    check(second, origin)
    assert second is not first
    assert credential_token(second) == TOKEN2
    assert len(built.posts()) == 2


def cached(credential: Credential, refresh_at: float) -> Minted:
    """A cache entry (M05-4 decision 7: one entry holds the API and the Git credential)."""
    return Minted(
        credential, Credential.basic(GITHUB_WEB, "x-access-token", Secret(TOKEN)), refresh_at
    )


async def test_lru_bound() -> None:
    tokens = InstallationTokens()
    credential = Credential.bearer(API, Secret(TOKEN))
    keys = [(f"source-{n}", API, 1, n, "github_app_key") for n in range(MAX_CACHED_TOKENS + 1)]
    for key in keys[:MAX_CACHED_TOKENS]:
        tokens.put(key, cached(credential, NOW + 3300))
    assert tokens.get(keys[0], NOW) is credential  # the first is now the most recently used
    tokens.put(keys[MAX_CACHED_TOKENS], cached(credential, NOW + 3300))
    assert len(tokens) == MAX_CACHED_TOKENS
    assert tokens.get(keys[1], NOW) is None  # the least recently used was evicted
    assert tokens.get(keys[0], NOW) is credential
    assert tokens.get(keys[MAX_CACHED_TOKENS], NOW) is credential


async def test_1025_keys_evict_the_oldest() -> None:
    tokens = InstallationTokens()
    credential = Credential.bearer(API, Secret(TOKEN))
    keys = [(f"source-{n}", API, 1, n, "github_app_key") for n in range(MAX_CACHED_TOKENS + 1)]
    for key in keys:
        tokens.put(key, cached(credential, NOW + 3300))
    assert len(tokens) == MAX_CACHED_TOKENS
    assert tokens.get(keys[0], NOW) is None
    assert tokens.get(keys[-1], NOW) is credential


async def test_stale_entry_never_returned() -> None:
    tokens = InstallationTokens()
    credential = Credential.bearer(API, Secret(TOKEN))
    key = ("source", API, 1, 2, "github_app_key")
    entry = cached(credential, NOW + 10)
    tokens.put(key, entry)
    assert tokens.get(key, NOW + 9) is credential
    assert tokens.entry(key, NOW + 9) is entry  # one entry holds both credentials (M05-4)
    assert tokens.get(key, NOW + 10) is None
    assert len(tokens) == 0
    tokens.put(key, cached(credential, NOW + 10))
    assert tokens.get(key, NOW + 11) is None


async def test_stale_entry_not_returned_to_another_provider() -> None:
    clock = Clock()
    built = app_rig(
        [minted(TOKEN, expires_at=iso(NOW + 3600)), minted(TOKEN2, expires_at=iso(NOW + 7200))],
        clock=clock,
    )
    first = await built.provider().credential()
    clock.now = NOW + 3300
    second = await built.provider().credential()
    assert second is not first
    assert credential_token(second) == TOKEN2
