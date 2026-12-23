"""M05-2 criterion 4: the request headers, and the status read before the content type."""

from __future__ import annotations

import pytest

from brain.connectors.github import ApiError, ApiObject, ApiUnavailable
from brain.core.connector_api import ItemGone
from brain.testing.fake_fetch import Exchange

from .rest_support import API, answer, body, fixture, ok, recording_fetcher, rig

pytestmark = pytest.mark.anyio
REPO = f"{API}/repositories/1001"
HTML = (("Content-Type", "text/html"),)


async def test_every_request_sends_the_api_headers_and_no_accept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built = rig(fixture("listing_three_pages.json") + fixture("object_repository.json"))
    with recording_fetcher(monkeypatch) as recorded:
        await built.client.get_listing(
            ("repositories", 1001, "collaborators"), (("affiliation", "all"),)
        )
        await built.client.get_object(("repositories", 1001), etag='"synthetic-etag-0"')
    assert len(recorded.calls) == 4
    for call in recorded.calls:
        assert call["accept"] is None
        assert call["method"] == "GET"
        assert call["max_bytes"] == 8 * 1024 * 1024
        assert ("Accept", "application/vnd.github+json") in call["headers"]
        assert ("X-GitHub-Api-Version", "2022-11-28") in call["headers"]
    for hop in built.transport.sent:
        assert hop.header("Accept") == "application/vnd.github+json"
        assert hop.header("X-GitHub-Api-Version") == "2022-11-28"
        assert hop.header("User-Agent")  # the layer's own
    assert [hop.header("If-None-Match") for hop in built.transport.sent] == [
        None,
        None,
        None,
        '"synthetic-etag-0"',
    ]


async def test_html_502_keeps_its_status() -> None:
    built = rig([answer(REPO, 502, HTML, b"<html>bad gateway</html>", times=3)])
    with pytest.raises(ApiUnavailable):
        await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == [1, 4]
    assert len(built.transport.sent) == 3


async def test_html_404_keeps_its_status() -> None:
    built = rig([answer(REPO, 404, HTML, b"<html>not found</html>")])
    with pytest.raises(ItemGone):
        await built.client.get_object(("repositories", 1001))


@pytest.mark.parametrize(
    "headers",
    [
        HTML,
        (),
        (("Content-Type", "application/json; charset=iso-8859-1"),),
        (("Content-Type", "text/json"),),
        (("Content-Type", "application/vnd.github+json"),),
        (("Content-Type", "application/json"), ("Content-Type", "application/json")),
    ],
)
async def test_200_of_another_type_is_refused(headers: tuple[tuple[str, str], ...]) -> None:
    built = rig([Exchange("GET", REPO, 200, headers, body({"id": 1001}))])
    with pytest.raises(ApiError) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.reason == "content_type"


@pytest.mark.parametrize(
    "value",
    ["application/json", "application/json; charset=utf-8", "application/json;charset=UTF-8"],
)
async def test_200_json_is_accepted(value: str) -> None:
    built = rig([Exchange("GET", REPO, 200, (("Content-Type", value),), body({"id": 1001}))])
    found = await built.client.get_object(("repositories", 1001))
    assert isinstance(found, ApiObject)
    assert found.data == {"id": 1001}


async def test_payload_urls_are_never_requested() -> None:
    built = rig(fixture("object_repository.json"))
    found = await built.client.get_object(("repositories", 1001))
    assert isinstance(found, ApiObject)
    assert isinstance(found.data, dict)
    assert "html_url" in found.data
    assert built.transport.urls_asked() == [REPO]
    built.transport.assert_all_used()
    assert ok(REPO).url == REPO
