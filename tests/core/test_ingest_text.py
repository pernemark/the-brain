"""A sync with connector text the one predicate refuses (``docs/work/M02-15.md`` 4 a, b, d, 5, 6).

Per entry, never the whole batch: the run ends ``succeeded``, its checkpoint moves, every other
change is applied, a refused ``deleted`` is still a deletion, any other refused change is hidden
through the failure record (``contract_violation``, ``error`` evidence), and only a refused
``external_id`` writes nothing. A replay writes nothing new. Real PostgreSQL, the fake connector
and store. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import pytest

from brain.core import connector_text, text_policy
from brain.core.connector_api import Change, ChangeBatch, Checkpoint, ContractViolation
from brain.core.text_policy import replacement_key
from brain.testing.fake_connector import revision_of
from tests.core.coverage_support import states
from tests.core.engine_support import Rig
from tests.core.text_support import (
    CANARY,
    NUL,
    SURROGATE,
    Scripted,
    no_canary_in_any_row,
    outcomes,
    over,
    scripted_rig,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def srig(engine_url: str) -> AsyncIterator[tuple[Rig, Scripted]]:
    async with scripted_rig(engine_url) as made:
        yield made


def changed(ext: str, key: str, **fields: Any) -> Change:
    values: dict[str, Any] = {"path": f"docs/{ext}.txt", "source_revision": f"r-{ext}-2"}
    values.update(fields)
    return Change("changed", ext, key, **values)


async def stored(rig: Rig, *exts: str) -> None:
    for ext in exts:
        rig.add(ext, f"content {ext}".encode(), "g")
    await rig.sync()
    for ext in exts:
        assert await rig.sees(ext)


async def count(rig: Rig, table: str) -> int:
    return int(await rig.one(f"SELECT count(*) FROM {table}"))


def big_batch(rig: Rig) -> ChangeBatch:
    w_revision = revision_of(b"content w")
    return ChangeBatch(
        [
            Change("deleted", "x", "x-del"),
            changed("w", "w-rev", source_revision=w_revision, path="docs/w.txt"),
            changed("y", "y-1", title=NUL),
            changed("z", "z-1", title=SURROGATE),
            changed("v", "v-1", title=over(text_policy.MAX_TITLE_BYTES)),
            Change("added", NUL, "bad-1", "docs/bad.txt", "r-bad"),
            Change("deleted", "k1", NUL),
            changed("k2", SURROGATE),
            changed("k3", over(text_policy.MAX_KEY_BYTES)),
        ],
        Checkpoint("9"),
        True,
    )


async def test_one_batch_with_refused_text_applies_every_deletion_and_hides_the_rest(
    srig: tuple[Rig, Scripted],
) -> None:
    rig, connector = srig
    await stored(rig, "x", "w", "y", "z", "v", "k1", "k2", "k3")
    rig.backend.set_permissions("w", [rig.principal("h")])  # the revocation of w's grant g
    batch = big_batch(rig)
    connector.script = lambda: batch
    await rig.sync()

    _, status, counts = (await rig.runs())[-1]
    assert status == "succeeded"
    assert await rig.checkpoint() == "9"
    assert outcomes(counts) == len(batch.changes)  # every entry counted exactly once
    assert (counts["deleted"], counts["failed"], counts["refused"]) == (2, 5, 1)
    for ext in ("x", "k1"):
        assert (await rig.asset(ext))[2] is True  # deleted (D13)
    k1_key = replacement_key("deleted", NUL, "9", 6)
    assert await rig.changes("k1", "deleted") == [("deleted", k1_key)]
    for position, ext in ((7, "k2"), (8, "k3")):
        refused_key = batch.changes[position].change_key
        key = replacement_key("changed", refused_key, "9", position)
        assert key.startswith("refused:")
        assert await rig.changes(ext, "failed") == [("failed", key)]
        assert await rig.current_evidence(ext) == ("error", [])
        assert not await rig.sees(ext)  # the grant g is no longer current
    assert await rig.current_evidence("w") == ("known", [rig.principal("h")])
    assert not await rig.sees("w")
    coverage = await states(rig)
    for ext in ("y", "z", "v"):
        assert await rig.changes(ext, "failed") == [("failed", f"{ext}-1")]
        assert (f"r-{ext}-2", "failed", "contract_violation") in await rig.revisions(ext)
        assert await rig.current_evidence(ext) == ("error", [])
        assert not await rig.sees(ext)
        assert coverage[ext] == ("failed", "contract_violation")
        assert (
            await rig.one(
                "SELECT title FROM assets WHERE source_id = %s AND external_id = %s",
                rig.source_id,
                ext,
            )
        ) is None  # never the refused title, and no old one beside a new revision (M12-118)
    assert coverage["k2"] == ("failed", "contract_violation")
    assert "k1" not in coverage
    assert "x" not in coverage
    assert await count(rig, "assets") == 8  # nothing for the refused id
    await no_canary_in_any_row(rig)

    tables = ("asset_changes", "asset_revisions", "permission_evidence", "assets", "coverage_items")
    before = [await count(rig, table) for table in tables]
    await rig.sync()  # the same batch again: a replay, and never a failure
    _, status, counts = (await rig.runs())[-1]
    assert status == "succeeded"
    assert (counts["replayed"], counts["refused"]) == (8, 1)
    assert outcomes(counts) == len(batch.changes)
    assert [await count(rig, table) for table in tables] == before  # nothing new for k1, k2, k3


async def test_a_bad_key_reused_for_a_deleted_still_deletes(srig: tuple[Rig, Scripted]) -> None:
    """PR #140 review: the kind is in the replacement key's digest, so a ``deleted`` reusing the
    bad key of an earlier ``changed`` of the item is no replay. Mutation: drop the kind."""
    rig, connector = srig
    await stored(rig, "q")
    connector.script = lambda: ChangeBatch([changed("q", NUL)], Checkpoint("2"), True)
    await rig.sync()
    assert await rig.current_evidence("q") == ("error", [])
    connector.script = lambda: ChangeBatch([Change("deleted", "q", NUL)], Checkpoint("3"), True)
    await rig.sync()
    assert (await rig.asset("q"))[2] is True
    assert [kind for kind, _ in await rig.changes("q")][-2:] == ["failed", "deleted"]


async def test_a_refused_checkpoint_fails_the_batch_closed_with_nothing_written(
    srig: tuple[Rig, Scripted],
) -> None:
    """PR #140 reviews: a refused ``Checkpoint.value`` refuses the whole batch on every attempt
    (the kit's ``text-value`` catches it first); nothing of the batch is written."""
    rig, connector = srig
    await stored(rig, "a")

    def script() -> ChangeBatch:
        checkpoint = Checkpoint("2")
        object.__setattr__(checkpoint, "value", NUL)
        return ChangeBatch([Change("deleted", "a", "a-del")], checkpoint, True)

    connector.script = script
    tables = ("asset_changes", "permission_evidence", "assets", "coverage_items")
    before = [await count(rig, table) for table in tables]
    with pytest.raises(ContractViolation):
        await rig.sync()
    _, status, counts = (await rig.runs())[-1]
    assert (status, counts["error_class"]) == ("failed", "ContractViolation")
    assert await rig.checkpoint() == "1"
    assert (await rig.asset("a"))[2] is False
    assert [await count(rig, table) for table in tables] == before
    await no_canary_in_any_row(rig)


async def test_a_refused_collection_id_writes_no_collection(srig: tuple[Rig, Scripted]) -> None:
    """Mutation (15): pass a refused collection id to ``collection_of``."""
    rig, connector = srig
    rig.backend.collection("c1", "Docs")
    rig.backend.add("a", "docs/a.txt", b"alpha", principals=[rig.principal("g")], collection="c1")
    await rig.sync()
    collections = await count(rig, "collections")
    connector.script = lambda: ChangeBatch(
        [
            changed("a", "a-2", collection_id=NUL),
            Change("added", "n", "n-1", "docs/n.txt", "r-n", collection_id=over(2048)),
        ],
        Checkpoint("2"),
        True,
    )
    await rig.sync()
    assert (await rig.runs())[-1][1] == "succeeded"
    assert await count(rig, "collections") == collections
    assert await rig.current_evidence("a") == ("error", [])
    assert not await rig.sees("a")
    new = await rig.one(
        "SELECT collection_id FROM assets WHERE source_id = %s AND external_id = 'n'",
        rig.source_id,
    )
    assert new is None  # the failure record has no collection
    assert await rig.changes("n") == [("failed", "n-1")]


async def test_a_new_item_with_a_refused_path_gets_no_asset(srig: tuple[Rig, Scripted]) -> None:
    rig, connector = srig
    stale = Change("added", "n", "n-1", "docs/n.txt", "r-n")
    object.__setattr__(stale, "path", NUL)
    connector.script = lambda: ChangeBatch([stale], Checkpoint("1"), True)
    await rig.sync()
    _, status, counts = (await rig.runs())[-1]
    assert (status, counts["refused"]) == ("succeeded", 1)
    assert await count(rig, "assets") == 0


async def test_a_stored_item_with_a_refused_path_keeps_its_path(
    srig: tuple[Rig, Scripted],
) -> None:
    rig, connector = srig
    await stored(rig, "a")
    change = changed("a", "a-2")
    object.__setattr__(change, "path", SURROGATE)
    connector.script = lambda: ChangeBatch([change], Checkpoint("2"), True)
    await rig.sync()
    assert (await rig.asset("a"))[1] == "docs/a.txt"
    assert await rig.current_evidence("a") == ("error", [])


async def test_a_fetched_item_with_a_nul_title_is_never_put(
    srig: tuple[Rig, Scripted], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 4 d. Mutation (6): with the check after the write, the content is put."""
    rig, connector = srig
    await stored(rig, "a")
    puts: list[bytes] = []
    original = rig.store.put

    async def recording(data: bytes, media_type: str) -> Any:
        puts.append(data)
        return await original(data, media_type)

    monkeypatch.setattr(rig.store, "put", recording)

    def nul_title(item: Any) -> Any:
        object.__setattr__(item, "title", NUL)
        return item

    connector.edit_fetched = nul_title
    rig.backend.change("a", b"second")
    await rig.sync()
    assert puts == []
    assert (await rig.current_revision("a")) == (revision_of(b"second"), "failed")
    assert (revision_of(b"second"), "failed", "contract_violation") in await rig.revisions("a")
    assert (await rig.runs())[-1][1] == "succeeded"
    await no_canary_in_any_row(rig)


# --- every field of criterion 2, one at a time ------------------------------------------------

CHANGE_FIELDS = [name for name, _, _ in connector_text.TEXT_FIELDS[Change]]


def bad(field: str, which: str) -> str:
    bound = {name: b for name, b, _ in connector_text.TEXT_FIELDS[Change]}[field]
    return {"nul": NUL, "surrogate": SURROGATE, "over": over(bound)}[which]


@pytest.mark.parametrize("which", ["nul", "surrogate", "over"])
@pytest.mark.parametrize("field", CHANGE_FIELDS)
async def test_each_change_field_refuses_its_entry_and_the_run_goes_on(
    srig: tuple[Rig, Scripted], field: str, which: str
) -> None:
    """Mutation (1), one per field: drop the field's check and its case writes the bad value
    (a database error fails the run) or keeps the grant current."""
    rig, connector = srig
    await stored(rig, "a", "gone")
    value = bad(field, which)
    change = changed("a", "a-2", title="fine", collection_id=None)
    try:
        change = dataclasses.replace(change, **{field: value})  # type: ignore[arg-type]
    except ValueError:
        object.__setattr__(change, field, value)
    connector.script = lambda: ChangeBatch(
        [change, Change("deleted", "gone", "gone-del")], Checkpoint("3"), True
    )
    await rig.sync()
    _, status, counts = (await rig.runs())[-1]
    assert status == "succeeded"
    assert await rig.checkpoint() == "3"
    assert (await rig.asset("gone"))[2] is True  # the deletion of the same batch ran
    assert outcomes(counts) == 2
    if field == "external_id":
        assert counts["refused"] == 1  # (b): nothing written for it
        assert await rig.sees("a")
    else:
        assert counts["failed"] == 1  # (a): hidden through the failure record
        assert await rig.current_evidence("a") == ("error", [])
        assert not await rig.sees("a")
        [(_, key)] = await rig.changes("a", "failed")
        assert key.startswith("refused:") == (field == "change_key")
    await no_canary_in_any_row(rig)


# --- logs (criterion 6) -------------------------------------------------------------------------


class Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def logged_text(records: list[logging.LogRecord]) -> str:
    from brain.core.log import JsonFormatter

    formatter = JsonFormatter()
    return "\n".join(
        formatter.format(record) + repr(record.__dict__) + repr(record.args) for record in records
    )


@pytest.fixture
def collected() -> Iterator[Callable[[], str]]:
    handler = Collect()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    yield lambda: logged_text(handler.records)
    root.removeHandler(handler)
    root.setLevel(level)


async def test_no_log_record_or_row_holds_refused_text_or_a_refused_entrys_id(
    srig: tuple[Rig, Scripted], collected: Callable[[], str]
) -> None:
    """Mutation (7): log the refused text or the entry's external id once."""
    from tests.core.test_engine import enqueue, wait_for, working

    rig, connector = srig
    await stored(rig, "x", "w", "y", "z", "v", "k1", "k2", "k3")
    batch = big_batch(rig)
    connector.script = lambda: batch
    job_id = await enqueue(rig, "sync", "sync:canary")
    async with working(rig):
        job = await wait_for(rig, job_id, ("succeeded", "failed", "dead"))
    assert job.state == "succeeded"
    text = collected()
    assert "connector entries refused" in text
    assert CANARY not in text
    for ext in ("y", "z", "v", "k1", "k2", "k3"):
        assert f"'{ext}'" not in text  # no refused entry's id
        assert f'"{ext}"' not in text
    await no_canary_in_any_row(rig)


async def test_hide_item_logs_the_error_class_only(
    srig: tuple[Rig, Scripted], collected: Callable[[], str]
) -> None:
    """PR #50 Security note S1. Mutation (12): ``hide_item`` logs ``str(error)``."""
    from brain.core.item_writes import hide_item

    rig, _ = srig

    class Boom(Exception):
        pass

    def connect() -> Any:
        raise Boom(CANARY)

    await hide_item(connect, rig.clock, rig.source_id, "a")
    text = collected()
    assert "item not hidden" in text
    assert "Boom" in text
    assert CANARY not in text
