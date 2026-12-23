"""A catalog for the gap report tests (M12-3), built by the real sync and the real extract job on
the fake connector, and the command run on it. Synthetic data only; real PostgreSQL."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.config import Settings
from brain.core.connector_api import ConnectorError
from brain.core.coverage import record
from brain.core.coverage_policy import RESTORED, Step
from brain.extraction import extract_job
from brain.extraction.extractor import Extractors
from brain.operations import gaps
from brain.testing.fake_backend import FakeItem
from tests.core.engine_support import Rig
from tests.extraction.job_support import PLAIN, Adapter, document, job

SIX = ("discovered", "indexed", "stale", "denied", "skipped", "failed")
AConn = psycopg.AsyncConnection[Any]
Run = tuple[int, str, str]


class FetchBroke(ConnectorError):
    """A failure whose class name is the reason of a failed item."""


@dataclass(frozen=True)
class Item:
    ext: str
    collection: str | None
    state: str
    reason: str | None = None


def items(collection: str | None, **numbers: int) -> list[Item]:
    """So many items of the collection in each state, with the reason the sync gives there."""
    reasons = {
        "stale": "newer_revision",
        "denied": "denied",
        "skipped": "over_the_rule",
        "failed": "FetchBroke",
    }
    return [
        Item(f"{collection}-{state}-{n}", collection, state, reasons.get(state))
        for state, number in numbers.items()
        for n in range(number)
    ]


def _listed_only(rig: Rig, item: Item) -> None:
    """``discover`` lists the item as skipped; no change names it."""
    path = f"docs/{item.ext}.txt"
    rig.backend.items[item.ext] = FakeItem(path, b"x", (rig.principal("g"),), item.collection)
    assert item.reason is not None
    rig.backend.skipped[item.ext] = item.reason


async def _rediscover(rig: Rig, ext: str) -> None:
    """Put the item back to ``discovered`` with the real recorder: no sync leaves one there."""
    asset_id = (await rig.asset(ext))[0]
    async with await psycopg.AsyncConnection.connect(rig.url) as conn, conn.transaction():
        await record(conn, asset_id, [Step(RESTORED)], rig.clock())


async def seed(rig: Rig, wanted: Sequence[Item], collections: dict[str, str]) -> None:
    """Every item in its state: a reconcile for the items only a listing names, a sync for the
    others, and one more for the stale items."""
    rig.connector.media_type = PLAIN
    for external_id, name in collections.items():
        rig.backend.collection(external_id, name)
    listed = [item for item in wanted if item.state == "skipped"]
    for item in listed:
        _listed_only(rig, item)
    await rig.sync()
    await rig.reconcile()  # also gives the collections their names
    for item in wanted:
        if item in listed:
            continue
        add(rig, item.ext, item.collection)
        if item.state == "denied":
            rig.backend.denied.add(item.ext)
        elif item.state == "failed":
            rig.connector.fail_fetch[item.ext] = FetchBroke("fixed")
    await rig.sync()
    stale = [item.ext for item in wanted if item.state == "stale"]
    for ext in stale:  # the source reports newer content, and still serves the old
        rig.connector.lagging[ext] = document(ext)
        rig.backend.change(ext, document(f"{ext}-new"))
    if stale:
        await rig.sync()
    for item in wanted:
        if item.state == "discovered":
            await _rediscover(rig, item.ext)


def add(rig: Rig, ext: str, collection: str | None) -> None:
    rig.backend.add(
        ext,
        f"docs/{ext}.txt",
        document(ext),
        principals=[rig.principal("g")],
        collection=collection,
    )


async def extract(rig: Rig, *adapters: Adapter) -> None:
    handler = extract_job.build_handler(rig.env, Extractors(adapters or (Adapter(),)))
    await handler(job(rig.source_id))


async def index(rig: Rig, ext: str, reason: str | None = None) -> None:
    """The index entry of the item's current revision."""
    await rig.rows(
        "INSERT INTO search_index_entries (asset_id, source_id, revision_id, meta_digest, "
        "terms_layout, index_name, chunks, reason, indexed_at) "
        "SELECT a.id, a.source_id, a.current_revision_id, decode(repeat('00', 32), 'hex'), "
        "'v1', 'synthetic', 1, %s, now() FROM assets a WHERE a.source_id = %s "
        "AND a.external_id = %s",
        reason,
        rig.source_id,
        ext,
    )


async def name_of(rig: Rig) -> str:
    return str(await rig.one("SELECT name FROM sources WHERE id = %s", rig.source_id))


async def collection_id(rig: Rig, external_id: str) -> UUID:
    found = await rig.one(
        "SELECT id FROM collections WHERE source_id = %s AND external_id = %s",
        rig.source_id,
        external_id,
    )
    assert isinstance(found, UUID)
    return found


def expected(wanted: Sequence[Item]) -> dict[str | None, dict[str, int]]:
    """The six counts and the total of each collection, computed from the seeded items."""
    found: dict[str | None, Counter[str]] = {}
    for item in wanted:
        found.setdefault(item.collection, Counter()).update((item.state, "total"))
    return {key: {name: tally[name] for name in (*SIX, "total")} for key, tally in found.items()}


def counted(source: dict[str, Any]) -> dict[str | None, dict[str, int]]:
    """The same numbers, read out of the report."""
    return {
        each["external_id"]: {name: each[name] for name in (*SIX, "total")}
        for each in source["collections"]
    }


def collection(source: dict[str, Any], external_id: str | None) -> dict[str, Any]:
    found = [each for each in source["collections"] if each["external_id"] == external_id]
    assert len(found) == 1
    return dict(found[0])


def missing(source: dict[str, Any], external_id: str | None) -> dict[tuple[str, str | None], int]:
    """(kind, code) -> items, of the gaps of extraction and indexing."""
    gaps_ = collection(source, external_id)["gaps"]
    return {(each["kind"], each["code"]): each["items"] for each in gaps_}


def connecting(url: str, wrap: Callable[[Any], Any] | None = None) -> gaps.Connect:
    async def connect(settings: Settings) -> Any:
        conn = await psycopg.AsyncConnection.connect(url, autocommit=True)
        return conn if wrap is None else wrap(conn)

    return connect


async def run(capsys: pytest.CaptureFixture[str], url: str, *argv: str) -> Run:
    """Exit code, stdout and stderr of one command (in a thread: it runs its own event loop)."""
    capsys.readouterr()
    try:
        code = await asyncio.to_thread(gaps.main, argv, connect=connecting(url))
    except SystemExit as exit_:  # argparse
        code = int(exit_.code or 0)
    out, err = capsys.readouterr()
    return code, out, err


async def report(
    capsys: pytest.CaptureFixture[str], url: str, *argv: str
) -> dict[str, dict[str, Any]]:
    """The sources of ``--json``, by name."""
    code, out, err = await run(capsys, url, *argv, "--json")
    assert code == 0, err
    return {source["name"]: source for source in json.loads(out)["sources"]}
