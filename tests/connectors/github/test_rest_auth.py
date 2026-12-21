"""M05-2 criterion 3: the token goes only as a ``Credential`` for the API origin."""

from __future__ import annotations

import pytest

from brain.connectors.github import (
    ApiError,
    AuthFailed,
    ConfigInvalid,
    GitHubClient,
    TokenCredentials,
)
from brain.core.connector_api import Credential, SecretUnavailable
from brain.testing.fake_connector import make_source

from .rest_support import (
    API,
    GHES,
    SECRET_NAME,
    TOKEN,
    CountingProvider,
    Reads,
    answer,
    fixture,
    ok,
    recording_fetcher,
    rig,
)

pytestmark = pytest.mark.anyio
BEARER = f"Bearer {TOKEN}"
REPO = f"{API}/repositories/1001"


async def test_every_api_request_carries_the_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    built = rig(fixture("listing_three_pages.json") + fixture("object_repository.json"))
    with recording_fetcher(monkeypatch) as recorded:
        await built.client.get_listing(
            ("repositories", 1001, "collaborators"), (("affiliation", "all"),)
        )
        await built.client.get_object(("repositories", 1001))
    assert len(built.transport.sent) == 4
    for hop in built.transport.sent:
        assert hop.url.startswith(API + "/")
        assert hop.header("Authorization") == BEARER
    for call in recorded.calls:
        credential = call["credential"]
        assert type(credential) is Credential
        assert credential.origin == API
        assert TOKEN not in repr(call)
        assert all(name.lower() != "authorization" for name, _ in call["headers"])
        assert all(TOKEN not in value for _, value in call["headers"])
        assert TOKEN not in call["url"]


async def test_redirect_to_another_origin_gets_no_credential_and_is_refused() -> None:
    built = rig(fixture("redirect_other_origin.json"))
    with pytest.raises(ApiError) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.reason == "redirect"
    first, second = built.transport.sent
    assert first.header("Authorization") == BEARER
    assert second.url.startswith("https://other.test/")
    assert second.header("Authorization") is None
    assert second.header("X-GitHub-Api-Version") is None  # connector headers stay on the origin


async def test_redirect_outside_the_base_is_refused() -> None:
    first = answer(
        "https://ghes.example.test/api/v3/repositories/1",
        301,
        (("Location", "https://ghes.example.test/other/1"),),
    )
    built = rig([first, ok("https://ghes.example.test/other/1")], api_url=GHES)
    with pytest.raises(ApiError) as raised:
        await built.client.get_object(("repositories", 1))
    assert raised.value.reason == "redirect"


async def test_redirect_within_the_base_is_used() -> None:
    moved = answer(REPO, 301, (("Location", f"{API}/repositories/1002"),))
    built = rig([moved, ok(f"{API}/repositories/1002", {"id": 1002})])
    found = await built.client.get_object(("repositories", 1001))
    assert getattr(found, "data", None) == {"id": 1002}
    assert all(hop.header("Authorization") == BEARER for hop in built.transport.sent)


async def test_link_next_to_another_host_is_refused_before_any_request() -> None:
    first = f"{REPO}/teams?per_page=100"
    elsewhere = "https://other.test/repositories/1001/teams?per_page=100&page=2"
    built = rig([ok(first, [{"id": 10}], (("Link", f'<{elsewhere}>; rel="next"'),))])
    listing = await built.client.get_listing(("repositories", 1001, "teams"))
    assert listing.complete is False
    assert listing.entries == ({"id": 10},)
    assert built.transport.urls_asked() == [first]


async def test_secret_read_once_on_first_use() -> None:
    built = rig([*fixture("object_repository.json"), ok(f"{API}/repositories/1002")])
    assert built.reads.count == 0
    await built.client.get_object(("repositories", 1001))
    await built.client.get_object(("repositories", 1002))
    assert built.reads.count == 1


async def test_missing_secret_fails_on_first_call_not_at_construction() -> None:
    reads = Reads(token=None)
    built = rig(fixture("object_repository.json"), reads=reads)
    assert reads.count == 0
    with pytest.raises(SecretUnavailable):
        await built.client.get_object(("repositories", 1001))
    assert built.transport.asked == []
    no_ref = make_source("github", {"api_url": API}, reads.reader())
    client = GitHubClient(no_ref)
    with pytest.raises(SecretUnavailable):
        await client.get_object(("repositories", 1001))


async def test_401_refreshes_once_then_succeeds() -> None:
    provider = CountingProvider()
    built = rig([answer(REPO, 401), ok(REPO)], provider=provider)
    await built.client.get_object(("repositories", 1001))
    assert provider.calls == 2
    assert len(built.transport.sent) == 2


async def test_second_401_is_auth_failed() -> None:
    provider = CountingProvider()
    built = rig([answer(REPO, 401, times=2)], provider=provider)
    with pytest.raises(AuthFailed) as raised:
        await built.client.get_object(("repositories", 1001))
    assert provider.calls == 2
    assert len(built.transport.sent) == 2
    assert str(raised.value) == "the GitHub API refused the configured credential"


async def test_401_refresh_is_per_request() -> None:
    provider = CountingProvider()
    page = f"{REPO}/teams?per_page=100"
    second = page + "&page=2"
    built = rig(
        [
            answer(page, 401),
            ok(page, [{"id": 1}], (("Link", f'<{second}>; rel="next"'),)),
            answer(second, 401),
            ok(second, [{"id": 2}]),
        ],
        provider=provider,
    )
    listing = await built.client.get_listing(("repositories", 1001, "teams"))
    assert listing.complete is True
    assert listing.entries == ({"id": 1}, {"id": 2})
    assert provider.calls == 4


async def test_credential_for_another_origin_is_refused() -> None:
    provider = CountingProvider(origin="https://other.test")
    built = rig(fixture("object_repository.json"), provider=provider)
    with pytest.raises(ConfigInvalid) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.reason == "credential"
    assert built.transport.asked == []


async def test_token_credentials_bind_the_api_origin() -> None:
    reads = Reads()
    source = make_source("github", {"api_url": GHES, "token_ref": SECRET_NAME}, reads.reader())
    client = GitHubClient(source)
    assert client.api.origin == "https://ghes.example.test"
    provider = TokenCredentials(source, client.api.origin)
    credential = await provider.credential()
    assert credential.origin == "https://ghes.example.test"
    assert await provider.credential() is credential
    assert reads.count == 1
    assert repr(provider) == "<TokenCredentials>"
    assert TOKEN not in repr(credential)
