"""``discover``, ``changes`` and paging (M06-15 criteria 1 to 3). Synthetic."""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.confluencecloud import listing
from brain.connectors.confluencecloud.errors import (
    ConfluenceCloudConfigError,
    ConfluenceCloudError,
)
from brain.core.connector_api import Checkpoint, ConnectorError

from .server import GATEWAY, Cloud, Model, checked, small_model, source

pytestmark = pytest.mark.anyio

ALL = {"10", "11", "blog20", "att30"}


def ids(found: Any) -> set[str]:
    return {item.ref.external_id for item in found.items}


async def test_discover_lists_every_kind() -> None:
    cloud = Cloud(small_model())
    found = await checked().discover(source(cloud))
    assert ids(found) == ALL
    assert [c.name for c in found.collections] == ["Space ENG"]
    paths = {i.ref.external_id: i.ref.path for i in found.items}
    assert paths["att30"] == "ENG/Design notes/plan.txt"
    assert not [p for p in cloud.paths() if "elsewhere" in p]


def many() -> Model:
    model = small_model()
    for n in range(100, 107):
        model.add(str(n), "page", f"P{n}")
        model.add(str(n + 100), "blogpost", f"B{n}")
        model.attach(f"att{n + 200}", str(n), "f.txt")
    return model


async def test_more_pages_of_each_kind_are_read_to_the_end() -> None:
    cloud = Cloud(many())
    found = await checked().discover(source(cloud))
    assert len(found.items) == len(ALL) + 21
    for sent in cloud.sent:
        assert sent.url.startswith("https://site.example.test/")


@pytest.mark.parametrize("kind", ["pages", "blogposts", "search"])
@pytest.mark.parametrize(
    "broken",
    [
        {"next": "/x?cursor=c%3D0"},
        {"next": "/x"},
        {"next": "/x?cursor="},
        {"next": "/x?cursor=a&cursor=b"},
        {"next": "/x?cursor=" + "a" * 2049},
        {"next": 7},
        "empty",
    ],
)
async def test_a_bad_cursor_or_middle_page_raises(kind: str, broken: object) -> None:
    cloud = Cloud(many())

    def tamper(path: str, query: dict[str, str], body: Any) -> Any:
        if not path.endswith(kind):
            return body
        if broken == "empty":
            return {"results": [], "_links": {"next": "/x?cursor=z"}}
        if broken == {"next": "/x?cursor=c%3D0"}:
            # The same cursor on every page: seen twice.
            return {**body, "_links": {"next": "/x?cursor=c%3D0"}}
        return {**body, "_links": broken}

    cloud.tamper = tamper
    with pytest.raises(ConnectorError):
        await checked().discover(source(cloud))


@pytest.mark.parametrize("kind", ["pages", "blogposts", "search"])
async def test_what_only_the_second_listing_has_is_read_on_its_own(kind: str) -> None:
    cloud = Cloud(small_model())
    seen: list[str] = []

    def tamper(path: str, query: dict[str, str], body: Any) -> Any:
        if not path.endswith(kind) or kind in seen:
            return body
        seen.append(kind)
        return {"results": [], "_links": body["_links"] | {}}

    cloud.tamper = tamper
    found = await checked().discover(source(cloud))
    assert seen
    assert ids(found) == ALL


async def test_left_out_entries() -> None:
    model = small_model()
    model.add("40", "page", "Gone", status="archived")
    model.attach("att41", "40", "of-an-unlisted-page.txt")
    model.space_of("OPS", "901")
    model.add("50", "page", "Other", space="OPS")
    model.attach("att51", "50", "other.txt")
    cloud = Cloud(model)

    def tamper(path: str, query: dict[str, str], body: Any) -> Any:
        extra = cloud.content(model.nodes["50"])
        if path.endswith("/pages") and "cursor" not in query:
            return {**body, "results": [*body["results"], extra]}
        if path.endswith("/search") and "cursor" not in query:
            one = cloud.result("attachment", model.attachments["att51"], "expand" in query)
            return {**body, "results": [*body["results"], one]}
        return body

    cloud.tamper = tamper
    assert ids(await checked().discover(source(cloud))) == ALL


async def test_invalid_entries_are_skipped_or_refused() -> None:
    cloud = Cloud(small_model())

    def tamper(path: str, query: dict[str, str], body: Any) -> Any:
        if path.endswith("/blogposts"):
            return {**body, "results": [{**body["results"][0], "version": {}}]}
        return body

    cloud.tamper = tamper
    found = await checked().discover(source(cloud))
    assert {i.status for i in found.items if i.ref.external_id == "blog20"} == {"skipped"}
    cloud.tamper = lambda p, q, b: {**b, "results": [{}]} if p.endswith("/pages") else b
    with pytest.raises(ConfluenceCloudError):
        await checked().discover(source(cloud))


@pytest.mark.parametrize(
    "space",
    [{"type": "personal"}, {"status": "archived"}, {"id": "x"}, None],
)
async def test_a_space_that_is_not_synced_is_a_config_error(space: dict[str, str] | None) -> None:
    model = small_model()
    if space is None:
        del model.spaces["ENG"]["key"]
        model.spaces = {}
    else:
        model.spaces["ENG"] |= space
    cloud = Cloud(model)
    with pytest.raises(ConfluenceCloudConfigError):
        await checked().discover(source(cloud))


@pytest.mark.parametrize("base", [None, "https://other.example.test/wiki", "http://x", 7])
@pytest.mark.parametrize("method", ["discover", "changes"])
async def test_the_api_must_belong_to_the_site(base: object, method: str) -> None:
    cloud = Cloud(small_model(), api=GATEWAY)
    cloud.base_link = base  # type: ignore[assignment]
    run = _discover if method == "discover" else _changes
    with pytest.raises(ConfluenceCloudConfigError):
        await run(cloud)
    assert len(cloud.sent) == 2  # who is signed in, then the list whose base does not fit


async def test_the_site_is_not_asked_about_without_a_separate_api() -> None:
    cloud = Cloud(small_model())
    cloud.base_link = None
    assert ids(await checked().discover(source(cloud))) == ALL


@pytest.mark.parametrize(
    "account",
    [None, {"type": "anonymous"}, {"type": "known"}, {"type": "known", "accountId": ""}],
)
@pytest.mark.parametrize("after", [0, 2, -1])
@pytest.mark.parametrize("method", ["discover", "changes"])
async def test_an_expired_token_is_not_an_empty_site(
    account: dict[str, str] | None, after: int, method: str
) -> None:
    model = small_model()
    good = Cloud(model)
    if method == "discover":
        await checked().discover(source(good))
    else:
        await _changes(good)
    total = len(good.sent)
    cloud = Cloud(model)
    start = {0: 0, 2: 2, -1: total - 1}[after]

    async def expire(path: str) -> None:
        if len(cloud.sent) > start:
            cloud.account = account
            if method == "discover":
                cloud.model = Model(spaces=model.spaces)

    cloud.hook = expire
    run = _discover if method == "discover" else _changes
    with pytest.raises(ConnectorError):
        await run(cloud)


async def _discover(cloud: Cloud) -> Any:
    return await checked().discover(source(cloud))


async def _changes(cloud: Cloud) -> Any:
    return await checked().changes(source(cloud), None)


async def test_another_account_at_the_end_raises() -> None:
    cloud = Cloud(small_model())

    async def change(path: str) -> None:
        if path.endswith("/search"):
            cloud.account = {"type": "known", "accountId": "u-other"}

    cloud.hook = change
    with pytest.raises(ConnectorError):
        await _changes(cloud)


async def test_changes_pages_by_the_cursor_and_overlaps() -> None:
    cloud = Cloud(small_model())
    batch = await _changes(cloud)
    found = [change.external_id for change in batch.changes]
    while not batch.complete:
        batch = await checked().changes(source(cloud), batch.next_checkpoint)
        found += [change.external_id for change in batch.changes]
    assert set(found) == ALL
    assert '"cursor":null' in batch.next_checkpoint.value
    assert '"since":"2026-02-28 00:00"' in batch.next_checkpoint.value
    await checked().changes(source(cloud), batch.next_checkpoint)
    assert "lastmodified%20%3E%3D%20%222026-02-28%2000%3A00%22" in cloud.sent[-2].url


async def test_a_refused_cursor_starts_the_pass_again() -> None:
    cloud = Cloud(small_model())
    first = await _changes(cloud)
    assert not first.complete

    def tamper(path: str, query: dict[str, str], body: Any) -> Any:
        if "cursor" in query:
            return 400, (("Content-Type", "application/json"),), b"{}"
        return body

    cloud.tamper = tamper
    again = await checked().changes(source(cloud), first.next_checkpoint)
    assert [c.external_id for c in again.changes] == [c.external_id for c in first.changes]
    cloud.tamper = lambda p, q, b: (400, (), b"") if p.endswith("/search") else b
    with pytest.raises(ConfluenceCloudError):
        await _changes(cloud)


async def test_changes_leaves_out_what_discover_would() -> None:
    model = small_model()
    model.add("40", "page", "Gone", status="archived")
    model.attach("att41", "40", "under-an-archived-page.txt")
    cloud = Cloud(model)
    cloud.page_size = 100
    batch = await _changes(cloud)
    assert {c.external_id for c in batch.changes} == ALL


@pytest.mark.parametrize("value", ["{}", "x", '{"since":null,"pass_start":"x","cursor":null}'])
async def test_a_foreign_checkpoint_is_refused(value: str) -> None:
    with pytest.raises(ConfluenceCloudError):
        await checked().changes(source(Cloud(small_model())), Checkpoint(value))


@pytest.mark.parametrize("method", ["discover", "changes"])
async def test_an_account_of_another_type_is_not_signed_in(method: str) -> None:
    model = small_model()
    cloud = Cloud(Model(spaces=model.spaces))
    cloud.account = {"type": "anonymous", "accountId": "u-bot"}
    run = _discover if method == "discover" else _changes
    with pytest.raises(ConnectorError):
        await run(cloud)


@pytest.mark.parametrize("kind", ["pages", "blogposts", "search"])
async def test_an_extra_id_that_may_not_be_read_ends_the_call(kind: str) -> None:
    cloud = Cloud(small_model())
    seen: list[str] = []

    def tamper(path: str, query: dict[str, str], body: Any) -> Any:
        if not path.endswith(kind) or kind in seen:
            return body
        seen.append(kind)
        cloud.fail = {"/pages/": 403, "/blogposts/": 403, "/attachments/": 403}
        return {"results": [], "_links": body["_links"]}

    cloud.tamper = tamper
    with pytest.raises(ConfluenceCloudError):
        await _discover(cloud)


@pytest.mark.parametrize("bound", ["MAX_REQUESTS", "MAX_ENTRIES"])
async def test_a_listing_past_its_bound_raises(bound: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(listing, bound, 1)
    with pytest.raises(ConfluenceCloudError):
        await _discover(Cloud(many()))


async def test_changes_leaves_out_a_space_that_is_not_configured() -> None:
    model = small_model()
    model.space_of("OPS", "901")
    model.add("50", "page", "Other", space="OPS")
    cloud = Cloud(model)
    cloud.page_size = 100

    def tamper(path: str, query: dict[str, str], body: Any) -> Any:
        other = cloud.result("page", model.nodes["50"], True)
        return {**body, "results": [*body["results"], other]} if "cql" in query else body

    cloud.tamper = tamper
    batch = await _changes(cloud)
    assert {c.external_id for c in batch.changes} == ALL
