"""``fetch``: content and the download of an attachment (M06-15 criteria 5 and 7). Synthetic."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from brain.core.connector_api import (
    ConnectorError,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
)

from .server import BASE, MEDIA, NOW, SIGNED, Cloud, checked, small_model, source

pytestmark = pytest.mark.anyio


async def get(cloud: Cloud, ident: str, limit: int | None = None) -> Any:
    return await checked().fetch(source(cloud, limit=limit), ItemRef(ident, "ENG/x"))


async def test_a_page_is_its_storage_format() -> None:
    cloud = Cloud(small_model())
    found = await get(cloud, "10")
    assert found.content == b"<p>synthetic</p>"
    assert found.media_type == "text/html; charset=utf-8"
    assert (found.title, found.source_revision, found.fetched_at) == ("Design notes", "3", NOW)
    assert found.canonical_url == f"{BASE}/wiki/spaces/ENG/pages/10"
    assert found.owner is None
    assert "body-format=storage" in cloud.sent[0].url
    assert (await get(cloud, "blog20")).content == b"<p>news</p>"


@pytest.mark.parametrize("title", ["a\x00b", "a\ud800b", "é" * 3000])
async def test_titles_are_cleaned(title: str) -> None:
    model = small_model()
    model.nodes["10"].title = title
    for ident in ("10", "att30"):
        found = await get(Cloud(model), ident)
        assert "\x00" not in found.title + found.path
        assert len(found.title.encode()) <= 4096


async def test_an_attachment_comes_over_one_redirect_without_the_credential(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    cloud = Cloud(small_model())
    found = await get(cloud, "att30")
    assert found.content == b"synthetic attachment"
    assert (found.media_type, found.source_revision) == ("text/plain", "2")
    assert found.canonical_url == f"{BASE}/wiki/spaces/ENG/pages/10?preview=att30"
    elsewhere = [s for s in cloud.sent if s.url.startswith(MEDIA)]
    assert len(elsewhere) == 1
    assert not [h for h in elsewhere[0].headers if h[0].lower() == "authorization"]
    assert "version=2" in cloud.sent[-2].url
    said = repr(found)
    for record in caplog.records:
        said += record.getMessage() + repr(getattr(record, "fields", None))
    assert SIGNED not in said


@pytest.mark.parametrize(
    "target",
    [
        f"https://internal.example.test/file?sig={SIGNED}",
        f"http://media.example.test/file/att30?sig={SIGNED}",
        "again",
    ],
)
async def test_redirects_that_are_errors(target: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    cloud = Cloud(small_model())
    if target == "again":
        cloud.redirect_again = True
    else:
        cloud.redirect = target
    with pytest.raises(ConnectorError) as failure:
        await get(cloud, "att30")
    assert not [s for s in cloud.sent if "internal" in s.url or s.url.startswith("http:")]
    assert len([s for s in cloud.sent if s.url.startswith(MEDIA)]) <= 1
    said = str(failure.value) + repr(failure.value)
    for record in caplog.records:
        said += record.getMessage() + repr(getattr(record, "fields", None))
    assert SIGNED not in said


@pytest.mark.parametrize("code", [403, 404])
async def test_an_error_after_the_redirect_says_nothing_of_the_item(code: int) -> None:
    cloud = Cloud(small_model())
    cloud.fail = {"/file/": code}
    with pytest.raises(ConnectorError) as failure:
        await get(cloud, "att30")
    assert not isinstance(failure.value, ItemGone | ItemDenied)


async def test_sizes() -> None:
    model = small_model()
    with pytest.raises(ItemTooLarge):
        await get(Cloud(model), "10", limit=3)
    cloud = Cloud(model)
    with pytest.raises(ItemTooLarge):
        await get(cloud, "att30", limit=3)
    assert not [s for s in cloud.sent if "download" in s.url]

    lying = Cloud(model)
    lying.tamper = lambda p, q, b: {**b, "fileSize": 1} if "/attachments/" in p else b
    with pytest.raises(ItemTooLarge):
        await get(lying, "att30", limit=3)


@pytest.mark.parametrize("ident", ["10", "att30"])
@pytest.mark.parametrize(("code", "error"), [(404, ItemGone), (410, ItemGone), (403, ItemDenied)])
async def test_the_read_of_the_item_itself(ident: str, code: int, error: type[Exception]) -> None:
    cloud = Cloud(small_model())
    cloud.fail = {"/pages/10" if ident == "10" else "/attachments/": code}
    with pytest.raises(error):
        await get(cloud, ident)


async def test_what_is_no_longer_synced_is_gone() -> None:
    model = small_model()
    model.nodes["10"].status = "archived"
    for ident in ("10", "att30"):
        with pytest.raises(ItemGone):
            await get(Cloud(model), ident)
    moved = small_model()
    moved.space_of("OPS", "901")
    moved.nodes["10"].space = "901"
    for ident in ("10", "att30"):
        with pytest.raises(ItemGone):
            await get(Cloud(moved), ident)


@pytest.mark.parametrize(
    "webui",
    [None, "https://other.example.test/x", "//other.example.test", "/a/../b", "/a b", "/a\\b"],
)
async def test_a_link_that_is_no_plain_path(webui: str | None) -> None:
    cloud = Cloud(small_model())
    cloud.tamper = lambda p, q, b: {**b, "_links": {"webui": webui}} if "/pages/" in p else b
    with pytest.raises(ConnectorError):
        await get(cloud, "10")


async def test_a_page_without_a_storage_body_raises() -> None:
    cloud = Cloud(small_model())
    cloud.tamper = lambda p, q, b: {**b, "body": {"view": {"value": "x"}}} if "/10" in p else b
    with pytest.raises(ConnectorError):
        await get(cloud, "10")


async def test_an_attachment_that_is_not_current_or_held_by_two() -> None:
    model = small_model()
    model.attachments["att30"].status = "archived"
    with pytest.raises(ItemGone):
        await get(Cloud(model), "att30")
    found = await checked().discover(source(Cloud(model)))
    assert "att30" not in {i.ref.external_id for i in found.items}
    cloud = Cloud(small_model())
    cloud.tamper = lambda p, q, b: {**b, "blogPostId": "20"} if "/attachments/" in p else b
    with pytest.raises(ItemGone):
        await get(cloud, "att30")


@pytest.mark.parametrize(
    ("suffix", "change"),
    [
        ("/spaces/900", {"status": "archived"}),
        ("/spaces/900", {"type": "personal"}),
        ("/pages/10", {"id": "11"}),
    ],
)
async def test_a_space_or_holder_that_does_not_fit(suffix: str, change: dict[str, str]) -> None:
    cloud = Cloud(small_model())
    cloud.tamper = lambda p, q, b: {**b, **change} if p.endswith(suffix) else b
    with pytest.raises(ItemGone):
        await get(cloud, "att30")


async def test_bytes_that_are_not_the_listed_file() -> None:
    cloud = Cloud(small_model())
    cloud.tamper = lambda p, q, b: {**b, "fileSize": 999} if "/attachments/" in p else b
    with pytest.raises(ConnectorError):
        await get(cloud, "att30")
