"""The link of content that is fetched again, the check of a listed link and a replayed reconcile
(``docs/work/M12-106.md`` criteria 4 to 7).

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and store.
Synthetic data only.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.connector_api import ConnectorError, Discovery, ItemRef
from tests.core.engine_support import HookedConnector, Rig, make_rig
from tests.core.listed_link_support import MOVED, links, lists_links, revision_links, usual
from tests.mcp.older_support import BEFORE, extract, readers

pytestmark = pytest.mark.anyio

SECRET = "LINK-CANARY-9b1d"
COMMIT_A, COMMIT_B, COMMIT_C = "a" * 40, "b" * 40, "c" * 40


def at(repo: str, commit: str) -> str:
    return f"https://git.example.invalid/owner/{repo}/blob/{commit}/docs/a.txt"


class Tampered(HookedConnector):
    """A listed item's link is set after the item was built, as a connector can."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.tamper: dict[str, object] = {}

    async def discover(self, source: Any) -> Discovery:
        found: Discovery = await super().discover(source)
        for item in found.items:
            if item.ref.external_id in self.tamper:
                object.__setattr__(item, "canonical_url", self.tamper[item.ref.external_id])
        return found


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=Tampered) as made:
        yield made


async def state(rig: Rig) -> tuple[Any, ...]:
    (found,) = await rig.rows(
        "SELECT r.crawl_status, r.content_hash, r.fetched_at, r.evidence_id "
        "FROM assets a JOIN asset_revisions r ON r.id = a.current_revision_id "
        "WHERE a.source_id = %s",
        rig.source_id,
    )
    return found


async def cited(rig: Rig, revision: str) -> str:
    """The link of the citation of ``revision``, over HTTP and MCP."""
    await extract(rig)
    async with readers(rig, [rig.principal("g")], []) as seen:
        body = await seen.body(BEFORE, "a", revision)
    found = body.split(b'"link":"', 1)[1].split(b'"', 1)[0]
    return found.decode()


@pytest.mark.parametrize("run", ["sync", "reconcile"])
async def test_content_fetched_again_takes_the_link_of_that_fetch(rig: Rig, run: str) -> None:
    """Red on: decision 5 is left out."""
    rig.backend.links["a"] = at("first", COMMIT_A)
    rig.add("a", b"one", "g")
    await rig.sync()
    await rig.reconcile()
    if run == "reconcile":  # its coverage says failed, so the next reconcile fetches it again
        rig.backend.change("a", b"one")
        rig.connector.fail_fetch["a"] = ConnectorError("a passing error")
        await rig.sync()
        del rig.connector.fail_fetch["a"]
    before = await state(rig)
    rig.backend.links["a"] = at("renamed", COMMIT_B)
    if run == "sync":
        rig.backend.change("a", b"one")  # an event on the same content
        await rig.sync()
    else:
        await rig.reconcile()
    assert (await links(rig, "a"))[1] == at("renamed", COMMIT_B)
    assert await state(rig) == before
    older = (await rig.current_revision("a"))[0]
    rig.backend.links["a"] = at("renamed", COMMIT_C)
    rig.backend.change("a", b"two")
    await rig.sync()
    # the commit of that fetch, at the place the item has now
    assert await cited(rig, older) == at("renamed", COMMIT_B)


async def test_older_revisions_keep_the_link_they_had(rig: Rig) -> None:
    lists_links(rig)
    rig.backend.links["a"] = at("first", COMMIT_A)
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.links["a"] = at("first", COMMIT_B)
    rig.backend.change("a", b"two")
    await rig.sync()
    rig.backend.links["a"] = at("renamed", COMMIT_C)
    await rig.reconcile()
    assert [found[1] for found in await revision_links(rig, "a")] == [
        at("first", COMMIT_A),
        at("renamed", COMMIT_C),
    ]


@pytest.mark.parametrize(
    "link",
    [
        7,
        f"https://example.invalid/{SECRET}\n",
        f"https://user:{SECRET}@example.invalid/a",
        f"ftp://example.invalid/{SECRET}",
        f"https://example.invalid/{SECRET}" + "x" * 3000,
    ],
    ids=["not text", "control character", "credentials", "scheme", "too long"],
)
async def test_an_entry_whose_link_fails_is_refused_and_the_rest_counts(
    rig: Rig, link: object, caplog: pytest.LogCaptureFixture
) -> None:
    """Red on: the check is left out."""
    lists_links(rig)
    for ext in ("a", "b"):
        rig.add(ext, f"text of {ext}".encode(), "g")
    await rig.sync()
    rig.backend.links = {ext: MOVED + ext for ext in ("a", "b")}
    assert isinstance(rig.connector, Tampered)
    rig.connector.tamper = {"a": link}
    with caplog.at_level(logging.DEBUG):
        await rig.reconcile()
    assert await links(rig, "a") == (usual("a"), usual("a"))
    assert await links(rig, "b") == (MOVED + "b", MOVED + "b")
    assert (await rig.current_evidence("a"))[0] == "error"
    assert not await rig.sees("a")
    assert await rig.sees("b")
    said = " ".join(f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in caplog.records)
    assert SECRET not in said


def test_a_listed_link_is_not_in_the_repr() -> None:
    from brain.core.connector_api import DiscoveredItem

    item = DiscoveredItem(
        ItemRef("a", "a.txt", "r1"), None, "available", canonical_url=f"https://x.invalid/{SECRET}"
    )
    assert SECRET not in repr(item)


@pytest.mark.parametrize("ended", ["after the write", "before the write"])
async def test_a_replayed_reconcile_writes_the_link_once(
    rig: Rig, ended: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.core import reconcile

    lists_links(rig)
    rig.add("a", b"one", "g")
    await rig.sync()
    await rig.reconcile()
    rig.backend.links["a"] = MOVED
    real = getattr(reconcile, "_pass_note" if ended == "after the write" else "_write")

    async def fails(*args: Any) -> None:
        raise ConnectorError("the attempt ends here")

    monkeypatch.setattr(reconcile, real.__name__, fails)
    with pytest.raises(ConnectorError):
        await rig.reconcile("job-1")
    assert (await links(rig, "a"))[1] == (MOVED if ended == "after the write" else usual("a"))
    monkeypatch.undo()
    await rig.reconcile("job-1")
    assert await links(rig, "a") == (MOVED, MOVED)
    assert len(await rig.revisions("a")) == 1
