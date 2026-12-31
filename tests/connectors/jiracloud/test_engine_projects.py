"""A project of three that is not read here, or cannot be, through the real sync and reconcile on
PostgreSQL (M06-22 criteria 2 and 3). Synthetic.

Visibility is decided only through ``brain.permissions``.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.jiracloud.errors import JiraCloudConfigError

from .engine_support import SiteRig, site_rig
from .site import Comment, G, Issue, Space, group_holder

pytestmark = pytest.mark.anyio

STAFF, DEVS, OPS = G("g-staff"), G("g-devs"), G("g-ops")
ISSUES_AND_COMMENTS = (
    "20001",
    "20002",
    "20003",
    "20004",
    "comment:30001",
    "comment:30002",
    "comment:30003",
    "comment:30004",
)
OTHERS = (("project:10001", STAFF), ("21001", STAFF), ("project:10002", OPS), ("22001", OPS))
THREE = ("ALPHA", "BETA", "GAMMA")
COVERED = ("indexed", None)


def _add_gamma(rig: SiteRig) -> None:
    rig.model.groups["g-ops"] = ["100000:bob"]
    rig.model.projects["10002"] = Space("GAMMA", [group_holder("g-ops")])
    rig.model.issues["22001"] = Issue("GAMMA-1", "10002", comments={"32001": Comment()})


@pytest.fixture
def keys() -> tuple[str, ...]:
    return THREE


@pytest.fixture
async def three(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keys: tuple[str, ...]
) -> AsyncIterator[SiteRig]:
    async with site_rig(engine_url, tmp_path, monkeypatch, keys) as made:
        _add_gamma(made)
        yield made


async def _coverage(rig: SiteRig, ext: str) -> tuple[Any, ...]:
    found = await rig.rows(
        "SELECT c.state, c.reason FROM coverage_items c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        ext,
    )
    return found[0]


async def _others_are_seen(rig: SiteRig) -> None:
    for item, who in OTHERS:
        assert await rig.visible(item, who), item


async def _left_out(rig: SiteRig) -> None:
    for item in (*ISSUES_AND_COMMENTS, "project:10000"):
        for who in (STAFF, DEVS, G("g-testers")):
            assert not await rig.visible(item, who), item
    for item in ISSUES_AND_COMMENTS:
        assert (await rig.asset(item))[2], item  # deleted
    assert not (await rig.asset("project:10000"))[2]
    assert await _coverage(rig, "project:10000") == ("skipped", "project_not_read")
    await _others_are_seen(rig)


@pytest.mark.parametrize(
    "more",
    [{"style": "next-gen"}, {"archived": True}, {"projectTypeKey": "service_desk"}],
    ids=["team-managed", "archived", "service"],
)
async def test_one_project_is_not_read(three: SiteRig, more: dict[str, object]) -> None:
    rig = three
    await rig.sync()
    await rig.reconcile()
    assert await rig.visible("20001", DEVS)
    assert await rig.visible("project:10000", STAFF)
    await _others_are_seen(rig)

    for turn in (1, 2):  # the second time over a project that was read again
        rig.model.projects["10000"].more = more
        new = f"2100{turn + 1}"
        rig.model.issues[new] = Issue(f"BETA-{turn + 1}", "10001")
        await rig.sync()
        assert await rig.visible(new, STAFF)
        await rig.reconcile()
        await _left_out(rig)
        await rig.reconcile()  # and it stays so
        await rig.sync()
        await _left_out(rig)
        assert {status for _, status, _ in await rig.runs()} == {"succeeded"}

        rig.model.projects["10000"].more = {}
        await rig.reconcile()
        for item in (*ISSUES_AND_COMMENTS, "project:10000"):
            assert not (await rig.asset(item))[2], item
        for item in ("project:10000", "20001", "20004", "comment:30001"):
            assert await rig.visible(item, DEVS), item
        assert await _coverage(rig, "project:10000") == COVERED
        assert (await rig.current_revision("project:10000"))[1] == "fetched"
        await _others_are_seen(rig)


ERRORS = ("404", "410", "unknown", "none_readable")


def _break(rig: SiteRig, case: str) -> None:
    if case in ("404", "410"):
        rig.model.override = {"/project/ALPHA": (int(case), {})}
    elif case == "unknown":
        rig.model.projects["10000"].more = {"style": "other"}
    else:
        for space in rig.model.projects.values():
            space.more = {"archived": True}


@pytest.mark.parametrize("keys", [THREE, ("ALPHA",)], ids=["three", "one"])
@pytest.mark.parametrize("case", ERRORS)
async def test_an_error_deletes_and_renews_nothing(
    three: SiteRig, case: str, keys: tuple[str, ...]
) -> None:
    rig = three
    await rig.sync()
    await rig.reconcile()
    items = ("project:10000", "20001", "comment:30001")
    before = {item: (await rig.asset(item), await rig.evidence_rows(item)) for item in items}
    checkpoint = await rig.checkpoint()
    _break(rig, case)
    for run in (rig.sync, rig.reconcile):
        with pytest.raises(JiraCloudConfigError):
            await run()
        assert (await rig.runs())[-1][1] == "failed"
    assert {
        item: (await rig.asset(item), await rig.evidence_rows(item)) for item in items
    } == before
    assert await rig.checkpoint() == checkpoint
    for item in items:
        assert await rig.visible(item, DEVS)
        assert not await rig.visible(item, DEVS, later=timedelta(days=31))


@pytest.mark.parametrize("keys", [("ALPHA",)], ids=["one"])
async def test_a_fetch_with_an_unknown_answer_leaves_the_item(three: SiteRig) -> None:
    """The site's answer turns unknown between the listing and the fetch: the item is recorded as
    failed, not as gone."""
    rig = three
    await rig.sync()
    issue = rig.model.issues["20001"]
    issue.updated, issue.description = "2026-03-01T10:00:00.000+0000", "edited"

    async def unknown_from_the_fetch_on(url: str) -> None:
        if "/issue/20001?" in url:
            rig.model.projects["10000"].more = {"style": "other"}

    rig.wire.hook = unknown_from_the_fetch_on
    with contextlib.suppress(Exception):  # the run may fail: what matters is what it leaves
        await rig.sync()
    assert rig.model.projects["10000"].more  # the fetch was reached
    assert not (await rig.asset("20001"))[2]
    assert await rig.changes("20001", "deleted") == []
    assert (await rig.current_revision("20001"))[1] == "failed"
