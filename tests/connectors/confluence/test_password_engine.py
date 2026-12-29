"""A refused password, and a Confluence older than 9.1, in the real sync and reconcile on
PostgreSQL (M06-18 criteria 1 and 2). Synthetic."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import psycopg
import pytest

from brain.core.catalog import sources
from brain.operations import credential_uses

from .engine_support import USERNAME, SiteRig, site_rig
from .model import ALL_ITEMS, Model, small_site
from .password_site import PARAMETER
from .server import TOKEN, group, user

pytestmark = pytest.mark.anyio


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SiteRig]:
    async with site_rig(engine_url, tmp_path, monkeypatch, password=True) as made:
        yield made


async def _state(rig: SiteRig) -> list[tuple[object, ...]]:
    return await rig.rows(
        "SELECT external_id, deleted_at IS NULL, current_revision_id FROM assets ORDER BY 1"
    )


async def _job_after_refusal(rig: SiteRig, refused_at: str) -> None:
    """Runs one reconcile with ``refused_at`` answering 401; the refused request is its last."""
    rig.transport.fail[refused_at] = 401
    asked = len(rig.transport.asked)
    try:
        await rig.reconcile()
    finally:
        urls = [hop.url.text for hop in rig.transport.asked[asked:]]
        assert [refused_at in url for url in urls].index(True) == len(urls) - 1


@pytest.mark.parametrize("refused_at", ["/rest/api/space/BETA", "/content/search?"])
async def test_a_password_refused_in_the_listing_deletes_nothing(
    rig: SiteRig, refused_at: str
) -> None:
    await rig.sync()
    await rig.reconcile()
    before = await _state(rig)
    assert await rig.visible("1101", group("staff"))
    rig.model.trash("1005")  # would be deleted by a reconcile that could list
    with pytest.raises(Exception, match=r"."):
        await _job_after_refusal(rig, refused_at)
    assert (await rig.runs())[-1][1] == "failed"
    assert await _state(rig) == before


async def test_a_password_refused_at_the_permissions_leaves_the_evidence_unknown(
    rig: SiteRig,
) -> None:
    """One request for the whole job, though the engine goes on to the next item."""
    await rig.sync()
    await rig.reconcile()
    before = await _state(rig)
    await _job_after_refusal(rig, "/restriction/")
    assert await _state(rig) == before
    for ident in ("1001", "1101", "att2001"):
        assert await rig.current_evidence(ident) == ("unknown", [])
        assert not await rig.visible(ident, group("staff")), ident


async def test_the_review_of_the_source_holds_neither_name_nor_password(rig: SiteRig) -> None:
    """``TOKEN`` is the text of the password's secret file."""
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        stored = await sources.get(conn, rig.source_id)
        assert stored is not None
        assert stored.config["username"] == USERNAME
        found = await credential_uses.review(conn, stored.id, "confluence", stored.config)
    assert [each["where"] for each in found["addresses"]] == ["settings.base_url"]
    seen = json.dumps(found)
    assert USERNAME not in seen
    assert TOKEN not in seen


def _older(stamp: object) -> Model:
    """What the 7.4 reference has: no space has a list of who may view it (that answers 404);
    restrictions name groups and users, and members of groups are read."""
    model = small_site(stamp)  # type: ignore[arg-type]
    model.restrict("1002", users=["u-dan"], groups=["devs"])
    model.restrict("1005", groups=["staff"])
    assert not model.viewers
    return model


@pytest.fixture
async def older(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SiteRig]:
    async with site_rig(
        engine_url, tmp_path, monkeypatch, _older, documented=True, password=True
    ) as made:
        yield made


async def test_an_older_version_is_synced_and_seen_by_nobody(older: SiteRig) -> None:
    """M06-18 criterion 2. Mutation: a missing list of grants taken as open."""
    await older.sync()
    await older.reconcile()
    stored = {str(row[0]) for row in await _state(older) if row[1]}
    assert set(ALL_ITEMS) <= stored
    assert any(PARAMETER in hop.url.text for hop in older.transport.asked)
    assert any("/space/ALPHA/permissions" in hop.url.text for hop in older.transport.asked)
    everybody = [group(n) for n in ("devs", "staff", "leads")]
    everybody += [user(f"u-{n}") for n in ("ann", "bob", "cat", "dan", "eve")]
    for ident in ALL_ITEMS:
        assert await older.current_evidence(ident) == ("unknown", []), ident
        for principal in everybody:
            assert not await older.visible(ident, principal), (ident, principal)
