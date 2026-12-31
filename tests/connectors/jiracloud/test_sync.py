"""Site check, expired token, listings and ``GET`` only (M06-12 criteria 3, 4, 5 and 9).
Synthetic."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from brain.connectors.jiracloud.checkpoint_policy import parse
from brain.connectors.jiracloud.errors import (
    JiraCloudConfigError,
    JiraCloudError,
    JiraCloudTransient,
)
from brain.core.connector_api import (
    Checkpoint,
    ConnectorError,
    ItemDenied,
    ItemGone,
    ItemRef,
    PermissionUnknown,
    Source,
)

from .site import (
    BASE,
    GATEWAY,
    Comment,
    Issue,
    Site,
    config,
    connector,
    small_site,
    source,
    transport,
    values,
)

pytestmark = pytest.mark.anyio

ALL = {
    "project:10000",
    "project:10001",
    "20001",
    "20002",
    "20003",
    "20004",
    "21001",
    "comment:30001",
    "comment:30002",
    "comment:30003",
    "comment:30004",
}
CHANGED = {i for i in ALL if not i.startswith("project:")}


def _both(site: Site, **more: object) -> tuple[Any, Source]:
    return connector(), source(transport(site), config("ALPHA", "BETA", **more))


async def _discovered(site: Site, **more: object) -> set[str]:
    jira, src = _both(site, **more)
    return {item.ref.external_id for item in (await jira.discover(src)).items}


async def _changed(site: Site, checkpoint: Checkpoint | None = None) -> tuple[set[str], list[Any]]:
    """Every batch of one pass."""
    jira, src = _both(site)
    found: set[str] = set()
    batches: list[Any] = []
    while not batches or not batches[-1].complete:
        batch = await jira.changes(src, checkpoint)
        checkpoint = batch.next_checkpoint
        batches.append(batch)
        found |= {change.external_id for change in batch.changes}
        assert len(batches) < 50
    return found, batches


# --- criterion 3: the site -------------------------------------------------------------


async def test_gateway_of_the_configured_site() -> None:
    site = small_site()
    site.api, site.base_url = GATEWAY, BASE + "/"
    jira, src = _both(site, api_base_url=GATEWAY)
    wire_items = await jira.discover(src)
    assert {i.ref.external_id for i in wire_items.items} == ALL


@pytest.mark.parametrize(
    "other",
    ["https://other-site.example.test", "http://jira-cloud.example.test", None, 7, "x"],
)
async def test_gateway_of_another_site(other: object) -> None:
    site = small_site()
    site.api = GATEWAY
    site.base_url = other  # type: ignore[assignment]
    wire = transport(site)
    jira, src = connector(), source(wire, config(api_base_url=GATEWAY))
    ref = ItemRef("20001", "ALPHA/ALPHA-1")
    with pytest.raises(JiraCloudConfigError):
        await jira.discover(src)
    with pytest.raises(JiraCloudConfigError):
        await jira.changes(src, None)
    with pytest.raises(JiraCloudConfigError):
        await jira.fetch(src, ref)
    with pytest.raises(PermissionUnknown):
        await jira.permissions(src, ref)
    assert [hop.url for hop in wire.sent] == [f"{GATEWAY}/rest/api/2/serverInfo"] * 4


async def test_no_server_info_without_a_gateway() -> None:
    wire = transport(small_site())
    jira, src = connector(), source(wire)
    await jira.discover(src)
    await jira.permissions(src, ItemRef("20001", "ALPHA/ALPHA-1"))
    assert not [u for u in wire.urls_asked() if "serverInfo" in u]


# --- criterion 4: a token that expires ----------------------------------------------------


async def test_expired_token_never_gives_a_listing() -> None:
    """From every request on: discover raises, also when the search answers 200 and nothing."""
    good = small_site()
    await _discovered(good)
    for after in range(good.requests):
        site = small_site()
        site.expired_after = after
        with pytest.raises(ConnectorError):
            await _discovered(site)


async def test_expired_before_the_last_check() -> None:
    good = small_site()
    await _discovered(good)
    site = small_site()
    site.expired_after = good.requests - 1  # everything listed, only the last /myself fails
    with pytest.raises(JiraCloudError, match="did not accept"):
        await _discovered(site)


async def test_another_account_at_the_end() -> None:
    site = small_site()
    wire = transport(site)

    async def hook(url: str) -> None:
        if "/search/jql" in url:
            site.myself = "100000:other"

    wire.hook = hook
    jira, src = connector(), source(wire)
    with pytest.raises(JiraCloudError, match="did not accept"):
        await jira.discover(src)


async def test_expired_token_in_changes() -> None:
    good = small_site()
    await _changed(good)
    for after in range(good.requests):
        site = small_site()
        site.expired_after = after
        with pytest.raises(ConnectorError):
            await _changed(site)


@pytest.mark.parametrize("call", ["fetch", "permissions"])
async def test_expired_token_is_never_an_item_gone(call: str) -> None:
    ref = ItemRef("20001", "ALPHA/ALPHA-1")
    good = small_site()
    jira, src = _both(good)
    await getattr(jira, call)(src, ref)
    for after in range(good.requests):
        site = small_site()
        site.expired_after = after
        jira, src = _both(site)
        expected = PermissionUnknown if call == "permissions" else ConnectorError
        with pytest.raises(expected) as found:
            await getattr(jira, call)(src, ref)
        assert type(found.value).__name__ not in ("ItemGone", "ItemDenied"), after


# --- criterion 5: listings --------------------------------------------------------------


@pytest.mark.parametrize("page", [1, 2, 100])
async def test_several_pages(page: int) -> None:
    site = small_site()
    site.page = page
    assert await _discovered(site) == ALL
    assert (await _changed(site))[0] == CHANGED


async def test_an_id_only_the_second_listing_has() -> None:
    site = small_site()
    site.hidden_from_first = {"20001"}
    assert await _discovered(site) == ALL


@pytest.mark.parametrize(
    "body",
    [
        {"isLast": True, "issues": [], "warnings": ["w"]},
        {"isLast": False, "issues": []},
        {"isLast": False, "issues": [], "nextPageToken": ""},
        {"isLast": False, "issues": [], "nextPageToken": "x" * 3000},
        {"isLast": True, "issues": [], "nextPageToken": "x"},
        {"isLast": "true", "issues": []},
        {"issues": []},
        {"isLast": True},
        {"isLast": False, "issues": [], "nextPageToken": "same"},
    ],
    ids=["warnings", "no_token", "empty", "long", "last_with", "text", "no_flag", "no_list", "rep"],
)
@pytest.mark.parametrize("call", ["discover", "changes"])
async def test_a_search_page_that_cannot_be_trusted(body: dict[str, object], call: str) -> None:
    site = small_site()
    site.override = {"/search/jql": (200, body)}
    jira, src = _both(site)
    with pytest.raises(JiraCloudError):
        await _both_pages(jira, src, call)


async def _both_pages(jira: Any, src: Source, call: str) -> None:
    if call == "discover":
        await jira.discover(src)
        return
    batch = await jira.changes(src, None)
    await jira.changes(src, batch.next_checkpoint)


async def test_one_id_with_two_keys() -> None:
    site = small_site()
    wire = transport(site)

    async def hook(url: str) -> None:
        if "fields=id&" in url or url.endswith("fields=id"):
            site.issues["20001"].key = "ALPHA-99"

    wire.hook = hook
    jira, src = connector(), source(wire)
    with pytest.raises(JiraCloudError, match="listing"):
        await jira.discover(src)


async def test_refused_token_restarts_the_pass_from_the_same_since() -> None:
    site = small_site()
    jira, src = _both(site)
    first = await jira.changes(src, None)
    while not first.complete:
        first = await jira.changes(src, first.next_checkpoint)
    site.page = 2
    second = await jira.changes(src, first.next_checkpoint)  # holds a token and a since
    assert not second.complete
    site.override = {"nextPageToken=": (400, {})}
    wire = transport(site)
    again = await connector().changes(source(wire, config("ALPHA", "BETA")), second.next_checkpoint)
    assert [c.external_id for c in again.changes] == [c.external_id for c in second.changes]
    before, after = parse(second.next_checkpoint.value), parse(again.next_checkpoint.value)
    assert after == replace(before, pages=before.pages + 1)  # a restart goes on counting
    searches = [u for u in wire.urls_asked() if "/search/jql" in u]
    assert len(searches) == 2
    assert "nextPageToken" not in searches[1]
    assert searches[0].split("jql=")[1].split("&")[0] == searches[1].split("jql=")[1].split("&")[0]
    assert "updated" in searches[1]


async def test_400_without_a_token_raises() -> None:
    site = small_site()
    site.override = {"/search/jql": (400, {})}
    with pytest.raises(JiraCloudError):
        await _changed(site)


async def test_offset_pages_of_comments_and_members() -> None:
    """Pages that give fewer than asked are read to the end: comments, groups, level members."""
    results = []
    for page in (100, 1):
        site = small_site()
        site.page = page
        site.issues["20004"].comments.update({"30005": Comment(), "30006": Comment()})
        jira, src = _both(site)
        found = await jira.discover(src)
        results.append(
            {i.ref.external_id: values(await jira.permissions(src, i.ref)) for i in found.items}
        )
    assert results[0] == results[1]
    assert "comment:30006" in results[1]
    assert results[1]["comment:30002"]


async def test_skipped_and_left_out() -> None:
    site = small_site()
    site.projects["10002"] = type(site.projects["10000"])("OTHER")
    site.issues["29000"] = Issue("OTHER-1", "10002")
    assert await _discovered(site) == ALL


@pytest.mark.parametrize("more", [{"style": None}, {"projectTypeKey": "other"}])
async def test_a_project_answer_that_is_unknown(more: dict[str, object]) -> None:
    site = small_site()
    site.projects["10001"].more = more
    with pytest.raises(JiraCloudConfigError):
        await _discovered(site)


async def test_a_server_error_is_transient() -> None:
    site = small_site()
    site.override = {"/search/jql": (503, {}, (("Retry-After", "5"),))}
    with pytest.raises(JiraCloudTransient):
        await _discovered(site)


# --- criterion 9: only GET --------------------------------------------------------------


async def test_only_get_leaves_the_package() -> None:
    site = small_site()
    wire = transport(site)
    jira, src = connector(), source(wire, config("ALPHA", "BETA"))
    for item in (await jira.discover(src)).items:
        await jira.fetch(src, item.ref)
        await jira.permissions(src, item.ref)
    await jira.changes(src, None)
    assert wire.sent
    assert {hop.method for hop in wire.sent} == {"GET"}
    assert not [hop for hop in wire.sent if hop.body]


# --- checkpoints and statuses ---------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "{}",
        '{"since":null,"pass_start":"2026-01-01T00:00:00","token":null}',
        '{"since":"yesterday","pass_start":"2026-01-01T00:00:00+00:00","token":null}',
        '{"since":null,"pass_start":"2026-01-01T00:00:00+00:00","token":""}',
        '{"since":null,"pass_start":"2026-01-01T00:00:00+00:00","token":null,"x":1}',
    ],
)
async def test_a_checkpoint_of_another_form(value: str) -> None:
    wire = transport(small_site())
    jira, src = connector(), source(wire)
    with pytest.raises(JiraCloudError, match=r"Jira"):
        await jira.changes(src, Checkpoint(value))
    assert wire.asked == []


async def test_the_status_of_the_item_and_of_a_project() -> None:
    ref = ItemRef("20001", "ALPHA/ALPHA-1")
    site = small_site()
    site.override = {"/issue/20001?": (403, {})}
    jira, src = _both(site)
    with pytest.raises(ItemDenied):
        await jira.fetch(src, ref)
    with pytest.raises(ItemDenied):
        await jira.permissions(src, ref)
    site.override = {"/issue/20001?": (404, {})}
    with pytest.raises(ItemGone):
        await jira.permissions(src, ref)
    site.override = {"/project/ALPHA": (404, {})}
    with pytest.raises(JiraCloudConfigError):
        await jira.discover(src)
