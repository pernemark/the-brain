"""M05-5 criterion 7: App mode end to end with the client and the connector (decisions 2, 7, 8).

Clients are built by ``default_client_factory`` over one replay transport. Synthetic values only.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from brain.connectors.github import (
    ApiError,
    AuthFailed,
    GitHubConnector,
    InstallationTokens,
    default_client_factory,
)
from brain.testing.fake_fetch import Exchange, ReplayTransport
from tests.connectors.github.app_support import (
    API,
    NOW,
    TOKEN,
    TOKEN2,
    AppRig,
    Transport,
    bearer,
    iso,
    jwt_parts,
    minted,
    sync_app_config,
)
from tests.connectors.github.app_support import app_rig as _app_rig
from tests.connectors.github.rest_support import Clock, answer, ok
from tests.connectors.github.rest_support import fixture as rest_fixture
from tests.connectors.github.sync_support import config, org_exchanges, record

pytestmark = pytest.mark.anyio
REPO = f"{API}/repositories/1001"
_TRANSPORTS: list[ReplayTransport] = []


def app_rig(exchanges: list[Exchange], **kwargs: Any) -> AppRig:
    transport = Transport(exchanges)
    _TRANSPORTS.append(transport)
    return _app_rig(transport, **kwargs)


@pytest.fixture(autouse=True)
def no_authorization_elsewhere() -> Iterator[None]:
    """Over every test of the file: a hop off the API origin carries no ``Authorization``."""
    _TRANSPORTS.clear()
    yield
    for transport in _TRANSPORTS:
        for hop in transport.sent:
            if not hop.url.startswith(API + "/"):
                assert hop.header("Authorization") is None, hop.url
    _TRANSPORTS.clear()


def is_jwt(value: str | None) -> bool:
    if value is None or value.count(".") != 2:
        return False
    try:
        jwt_parts(value)
    except ValueError:
        return False
    return True


def check_kinds(built: AppRig, token: str = TOKEN) -> None:
    """The JWT is only on ``POST``s, the installation token only on ``GET``s."""
    for hop in built.posts():
        assert is_jwt(bearer(hop))
    for hop in built.gets():
        if hop.url.startswith(API + "/"):
            assert bearer(hop) == token


async def test_get_object_mints_then_gets() -> None:
    built = app_rig([minted(), ok(REPO)])
    answer_found = await built.client().get_object(("repositories", 1001))
    assert answer_found.data == {"id": 1}  # type: ignore[union-attr]
    first, second = built.transport.sent
    assert first.method == "POST"
    assert second.method == "GET"
    assert bearer(second) == TOKEN
    check_kinds(built)


async def test_two_discovers_mint_once() -> None:
    exchanges = [
        # Listed disabled: no Git part (M05-4); each repository adds its marker item.
        *org_exchanges([record(1001, disabled=True), record(1002, disabled=True)]),
        *org_exchanges([record(1001, disabled=True), record(1002, disabled=True)]),
        minted(),
    ]
    built = app_rig(exchanges, config=sync_app_config(config()))
    connector = GitHubConnector(
        client_factory=default_client_factory(
            InstallationTokens(), clock=built.clock, sleep=built.clock.sleep
        )
    )
    first = await connector.discover(built.source)
    second = await connector.discover(built.source)
    assert len(first.items) == len(second.items) == 4
    assert [item.ref.external_id for item in first.items][::2] == ["repo/1001", "repo/1002"]
    assert len(built.posts()) == 1
    assert len(built.gets()) == 4
    check_kinds(built)
    built.transport.assert_all_used()


async def test_listing_of_three_pages_mints_once() -> None:
    built = app_rig([minted(), *rest_fixture("listing_three_pages.json")])
    listing = await built.client().get_listing(
        ("repositories", 1001, "collaborators"), (("affiliation", "all"),)
    )
    assert listing.complete is True
    assert len(built.posts()) == 1
    assert len(built.gets()) == 3
    check_kinds(built)


async def test_401_before_refresh_repeats_once_with_the_same_token() -> None:
    built = app_rig([minted(), answer(REPO, 401, times=2)])
    with pytest.raises(AuthFailed):
        await built.client().get_object(("repositories", 1001))
    assert len(built.posts()) == 1
    gets = built.gets()
    assert len(gets) == 2
    assert [bearer(hop) for hop in gets] == [TOKEN, TOKEN]


async def test_mints_again_after_refresh_at() -> None:
    clock = Clock()
    built = app_rig(
        [
            minted(TOKEN, expires_at=iso(NOW + 3600)),
            minted(TOKEN2, expires_at=iso(NOW + 7200)),
            ok(REPO, times=3),
        ],
        clock=clock,
    )
    client = built.client()
    await client.get_object(("repositories", 1001))
    clock.now = NOW + 3299
    await built.client().get_object(("repositories", 1001))
    assert len(built.posts()) == 1
    clock.now = NOW + 3300
    await client.get_object(("repositories", 1001))
    assert len(built.posts()) == 2
    assert [bearer(hop) for hop in built.gets()] == [TOKEN, TOKEN, TOKEN2]
    for hop in built.posts():
        assert is_jwt(bearer(hop))


async def test_redirect_off_the_api_origin() -> None:
    built = app_rig([minted(), *rest_fixture("redirect_other_origin.json")])
    with pytest.raises(ApiError) as raised:
        await built.client().get_object(("repositories", 1001))
    assert raised.value.reason == "redirect"
    other = [hop for hop in built.transport.sent if hop.url.startswith("https://other.test/")]
    assert len(other) == 1
    assert other[0].header("Authorization") is None
    check_kinds(built)
