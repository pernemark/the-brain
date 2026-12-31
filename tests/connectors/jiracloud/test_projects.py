"""A configured project that is not read here, an answer that is unknown, and the last page of a
pass (M06-22 criteria 1, 3 to 7). No service: the synthetic site alone."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from brain.connectors.jiracloud import changes as change_listing
from brain.connectors.jiracloud.checkpoint_policy import CheckpointRefused, parse
from brain.connectors.jiracloud.errors import JiraCloudConfigError, JiraCloudError
from brain.connectors.jiracloud.project_policy import NotReadProject, ProjectInfo, checked_project
from brain.connectors.jiracloud.reads_policy import issue_read
from brain.core.connector_api import Checkpoint, ItemGone, ItemRef, PermissionUnknown

from .site import NOW, Issue, Json, Site, config, connector, small_site, source, transport

pytestmark = pytest.mark.anyio

LIVE = {"id": "10000", "key": "ALPHA", "projectTypeKey": "software", "style": "classic"}
NOT_READ: list[dict[str, object]] = [
    {"archived": True},
    {"deleted": True},
    {"style": "next-gen"},
    {"projectTypeKey": "service_desk"},
    {"projectTypeKey": "product_discovery"},
]
UNKNOWN: list[dict[str, object]] = [
    {"style": None},
    {"style": "other"},
    {"projectTypeKey": None},
    {"projectTypeKey": "other"},
    {"archived": None},
    {"archived": 1},
    {"archived": "true"},
    {"deleted": 0},
    {"deleted": "false"},
]


def _together() -> list[dict[str, object]]:
    return [a | b for n, a in enumerate(NOT_READ) for b in NOT_READ[n + 1 :]]


# --- criterion 1: the rule ---------------------------------------------------------------


@pytest.mark.parametrize(
    "more", [{}, {"archived": False, "deleted": False}, {"projectTypeKey": "business"}]
)
def test_a_readable_project(more: dict[str, object]) -> None:
    assert type(checked_project(LIVE | more, "ALPHA")) is ProjectInfo


@pytest.mark.parametrize("more", NOT_READ + _together())
def test_a_project_that_is_not_read(more: dict[str, object]) -> None:
    assert type(checked_project(LIVE | more, "ALPHA")) is NotReadProject


@pytest.mark.parametrize("unknown", UNKNOWN)
def test_an_unknown_word(unknown: dict[str, object]) -> None:
    """Alone, and beside every plain word of a project that is not read."""
    assert checked_project(LIVE | unknown, "ALPHA") is None
    for more in NOT_READ:
        if not set(more) & set(unknown):
            assert checked_project(LIVE | more | unknown, "ALPHA") is None


@pytest.mark.parametrize("field", ["style", "projectTypeKey"])
def test_a_missing_style_or_type_is_unknown(field: str) -> None:
    body = {k: v for k, v in (LIVE | {"archived": True}).items() if k != field}
    assert checked_project(body, "ALPHA") is None


@pytest.mark.parametrize(
    "more",
    [{"key": "OTHER"}, {"key": ""}, {"key": None}, {"id": "10001"}, {"id": "x"}, {"id": None}],
)
def test_another_key_or_id_is_unknown(more: dict[str, object]) -> None:
    for base in (LIVE, LIVE | {"archived": True}):
        assert checked_project(base | more, "ALPHA", "10000") is None


def test_what_is_no_object_is_unknown() -> None:
    assert checked_project([LIVE], "ALPHA") is None


# --- criteria 3 and 4: discover, changes and fetch --------------------------------------


def _three(site: Site) -> None:
    site.projects["10002"] = type(site.projects["10000"])("GAMMA")


def _src(site: Site, *keys: str) -> Any:
    return source(transport(site), config(*keys))


@pytest.mark.parametrize("more", NOT_READ)
async def test_a_project_that_is_not_read_in_a_listing(
    more: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    site = small_site()
    site.projects["10000"].more = more
    wire = transport(site)
    src = source(wire, config("ALPHA", "BETA"))
    with caplog.at_level(logging.INFO):
        found = await connector().discover(src)
    assert {c.external_id for c in found.collections} == {"ALPHA", "BETA"}
    mine = [i for i in found.items if i.collection_id == "ALPHA"]
    assert [(i.ref.external_id, i.status, i.reason) for i in mine] == [
        ("project:10000", "skipped", "project_not_read")
    ]
    assert "21001" in {i.ref.external_id for i in found.items}
    searches = [u for u in wire.urls_asked() if "/search/jql" in u]
    assert searches
    assert not [u for u in searches if "10000" in u]
    (record,) = [r for r in caplog.records if r.getMessage() == "jiracloud discover"]
    fields = record.fields  # type: ignore[attr-defined]
    assert fields["projects_not_read"] == 1
    assert not [w for w in ("ALPHA", "10000", "CANARY") if w in json.dumps(fields)]

    wire.asked.clear()
    batch = await connector().changes(src, None)
    assert {c.external_id for c in batch.changes} == {"21001"}
    assert not [u for u in wire.urls_asked() if "/search/jql" in u and "10000" in u]


ERRORS: dict[str, Any] = {
    "404": (404, {}),
    "410": (410, {}),
    "unknown": {"style": None},
    "none_readable": {"archived": True},
}


@pytest.mark.parametrize("keys", [("ALPHA", "BETA", "GAMMA"), ("ALPHA",)], ids=["three", "one"])
@pytest.mark.parametrize("case", ERRORS)
async def test_an_error_for_the_whole_source(case: str, keys: tuple[str, ...]) -> None:
    site = small_site()
    _three(site)
    if case in ("404", "410"):
        site.override = {"/project/ALPHA": ERRORS[case]}
    elif case == "unknown":
        site.projects["10000"].more = ERRORS[case]
    else:
        for space in site.projects.values():
            space.more = ERRORS[case]
    for method in ("discover", "changes"):
        jira, src = connector(), _src(site, *keys)
        with pytest.raises(JiraCloudConfigError) as raised:
            await (jira.discover(src) if method == "discover" else jira.changes(src, None))
        assert not [w for w in ("ALPHA", "10000", "CANARY") if w in str(raised.value)]


ISSUE = ItemRef("20001", "ALPHA/ALPHA-1")
REFS = [
    ItemRef("project:10000", "ALPHA"),
    ISSUE,
    ItemRef("comment:30001", "ALPHA/ALPHA-1/comment-30001"),
]


@pytest.mark.parametrize("ref", REFS, ids=["project", "issue", "comment"])
async def test_a_fetch_of_a_project_that_is_not_read(ref: ItemRef) -> None:
    for more in NOT_READ:
        site = small_site()
        site.projects["10000"].more = more
        with pytest.raises(ItemGone):
            await connector().fetch(_src(site, "ALPHA"), ref)


@pytest.mark.parametrize("ref", REFS, ids=["project", "issue", "comment"])
async def test_a_fetch_with_an_unknown_answer_is_an_error(ref: ItemRef) -> None:
    """Never gone: ``ItemGone`` is no ``JiraCloudError``."""
    other_id: dict[str, object] = {"id": "999"}
    for more in [*UNKNOWN, other_id]:
        site = small_site()
        site.projects["10000"].more = more
        if "id" in more and ref.external_id != "project:10000":
            continue  # asked by key: the answer's id is not asked
        with pytest.raises(JiraCloudError):
            await connector().fetch(_src(site, "ALPHA"), ref)


async def test_permissions_of_the_item_of_a_project_that_is_not_read() -> None:
    for more in NOT_READ:
        site = small_site()
        site.projects["10000"].more = more
        with pytest.raises(PermissionUnknown):
            await connector().permissions(_src(site, "ALPHA"), REFS[0])


# --- criterion 6 --------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, 0, 1, "true", []])
def test_a_malformed_archived_of_an_issue_is_refused_by_the_reads(value: object) -> None:
    fields = {"project": {"id": "10000"}, "security": None, "archived": value}
    with pytest.raises(PermissionUnknown, match="archived"):
        issue_read({"id": "20001", "fields": fields}, None, {}, NOW)


# --- criterion 5: pages -------------------------------------------------------------------


def _searches(site: Site, answer: Any) -> list[str | None]:
    """Answer each search with ``answer(token)``; returns the tokens asked."""
    asked: list[str | None] = []

    def search(query: dict[str, str]) -> tuple[int, Json]:
        asked.append(query.get("nextPageToken"))
        found: tuple[int, Json] = answer(asked[-1])
        return found

    site._search = search  # type: ignore[method-assign]
    return asked


def _more(token: str) -> tuple[int, Json]:
    return 200, {"isLast": False, "issues": [], "nextPageToken": token}


async def _until_it_raises(site: Site, *keys: str) -> tuple[int, str]:
    """The calls of one pass that returned a batch, and the checkpoint the pass stays at."""
    jira, src = connector(), _src(site, *keys)
    checkpoint: Checkpoint | None = None
    calls = 0

    async def run_the_pass() -> None:
        nonlocal calls, checkpoint
        while calls < 50:
            batch = await jira.changes(src, checkpoint)
            assert not batch.complete
            checkpoint = batch.next_checkpoint
            calls += 1

    with pytest.raises(JiraCloudError) as raised:
        await run_the_pass()
    assert raised.value.reason == "listing"
    assert checkpoint is not None
    with pytest.raises(JiraCloudError, match="read to its end"):  # the checkpoint stays
        await jira.changes(src, checkpoint)
    return calls, checkpoint.value


@pytest.mark.parametrize("period", [2, 5])
async def test_tokens_that_go_round(period: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_listing, "MAX_REQUESTS", 6)
    site = small_site()
    asked = _searches(
        site, lambda token: _more(f"t{0 if token is None else (int(token[1:]) + 1) % period}")
    )
    calls, checkpoint = await _until_it_raises(site, "ALPHA", "BETA")
    assert (calls, len(asked)) == (12, 12)  # the call over the bound asks for no page
    assert parse(checkpoint).pages == 12


async def test_a_token_refused_and_given_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_listing, "MAX_REQUESTS", 6)
    site = small_site()
    asked = _searches(site, lambda token: _more("t1") if token is None else (400, {}))
    calls, checkpoint = await _until_it_raises(site, "ALPHA", "BETA")
    assert (calls, len(asked)) == (12, 23)  # one page, then two requests a call
    assert parse(checkpoint).pages == 12


async def test_the_bound_counts_the_projects_that_are_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(change_listing, "MAX_REQUESTS", 6)
    site = small_site()
    site.projects["10001"].more = {"archived": True}
    _searches(site, lambda token: _more("t1" if token == "t0" else "t0"))
    calls, _ = await _until_it_raises(site, "ALPHA", "BETA")
    assert calls == 6


@pytest.mark.parametrize("issues", [12, 13])
async def test_a_pass_at_the_bound(issues: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_listing, "MAX_REQUESTS", 6)
    site = small_site()
    site.issues = {str(20000 + n): Issue(f"ALPHA-{n}", "10000") for n in range(issues)}
    site.page = 1
    jira, src = connector(), _src(site, "ALPHA", "BETA")
    checkpoint: Checkpoint | None = None
    for _ in range(12):
        batch = await jira.changes(src, checkpoint)
        checkpoint = batch.next_checkpoint
    assert batch.complete is (issues == 12)
    assert checkpoint is not None
    if issues == 12:
        assert parse(checkpoint.value).pages == 0  # the next pass counts anew
    else:
        with pytest.raises(JiraCloudError, match="read to its end"):
            await jira.changes(src, checkpoint)


async def test_a_checkpoint_without_a_count_is_read() -> None:
    old = '{"pass_start":"2026-01-01T00:00:00+00:00","since":null,"token":"t1"}'
    assert parse(old).pages == 0
    site = small_site()
    site.page = 1
    batch = await connector().changes(_src(site, "ALPHA"), Checkpoint(old))
    assert parse(batch.next_checkpoint.value).pages == 1


@pytest.mark.parametrize("pages", [-1, 1.5, "1", True, None])
def test_a_count_of_another_form(pages: object) -> None:
    value = {"since": None, "pass_start": "2026-01-01T00:00:00+00:00", "token": None}
    with pytest.raises(CheckpointRefused):
        parse(json.dumps(value | {"pages": pages}))
