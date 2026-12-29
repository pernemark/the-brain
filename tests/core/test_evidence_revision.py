"""The text a row of evidence was recorded for, and who gets an older text for it: criteria 2 and 3
of ``docs/work/M10-17.md`` through the real ``sync`` and ``reconcile`` handlers.

Real PostgreSQL, the fake connector and store; the rig's clock is stepped, never the machine's.
An older text is asked of ``brain.permissions.revision_facts``. Synthetic data only.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import psycopg
import pytest

from brain.core.connector_api import PermissionUnknown
from brain.core.content_store import ContentStoreUnavailable
from brain.permissions.permission_policy import Freshness
from brain.permissions.revision_facts import RevisionFacts, Unavailable, pinned
from brain.testing.fake_connector import revision_of
from tests.core.engine_support import Rig
from tests.core.store_refusal_support import Refusing
from tests.permissions.support import scope, user

pytestmark = pytest.mark.anyio

SECOND = timedelta(seconds=1)
ONE, TWO, THREE = b"one", b"two", b"three"
TEXTS = {revision_of(text): text.decode() for text in (ONE, TWO, THREE)}


def grant(rig: Rig, *groups: str) -> None:
    rig.backend.set_permissions("a", [rig.principal(name) for name in groups])


async def said(rig: Rig) -> list[tuple[str, str, str | None]]:
    """Every row of evidence of the item in the order it was written: the status, the groups it
    names and the text it was recorded for."""
    found = await rig.rows(
        "SELECT e.status, e.principals, r.source_revision FROM permission_evidence e "
        "JOIN assets a ON a.id = e.asset_id LEFT JOIN asset_revisions r ON r.id = e.revision_id "
        "WHERE a.external_id = 'a' ORDER BY e.xmin::text::bigint, e.recorded_at, e.read_at"
    )
    return [
        (status, "".join(sorted(p.rsplit("/", 1)[1] for p in names)), text and TEXTS[text])
        for status, names, text in found
    ]


async def readers(rig: Rig, text: bytes) -> str:
    """The groups, of ``g`` and ``h``, whose member gets this text of the item."""
    asset_id: UUID = (await rig.asset("a"))[0]
    got = ""
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        for group in "gh":
            who = user("alice", rig.principal(group))
            answer = await pinned(
                conn,
                who,
                scope(rig.source_id, principals=who),
                asset_id,
                revision_of(text),
                freshness=Freshness(30 * 86_400),
            )
            assert answer is None or isinstance(answer, (RevisionFacts, Unavailable))
            got += group if isinstance(answer, RevisionFacts) else ""
    return got


async def edited(rig: Rig, text: bytes, *groups: str) -> None:
    rig.backend.change("a", text)
    grant(rig, *groups)
    await rig.sync()


async def test_each_read_names_the_text_that_was_current(rig: Rig) -> None:
    """3: a first read, a change, a change of the rights alone and a text that comes back, each by
    its handler. Whoever is let in, or taken out, while a text is the current one gets it, or not,
    from the next change on."""
    rig.add("a", ONE, "g")
    await rig.sync()
    assert await said(rig) == [("known", "g", "one")]

    await edited(rig, TWO, "h")
    assert (await said(rig))[1:] == [("known", "h", "two")]
    assert (await readers(rig, ONE), await readers(rig, TWO)) == ("", "h")

    grant(rig, "g", "h")
    await rig.reconcile()
    assert (await said(rig))[2:] == [("known", "gh", "two")]
    assert (await readers(rig, ONE), await readers(rig, TWO)) == ("g", "gh")

    await edited(rig, ONE, "h")  # the first text comes back, for others
    assert (await said(rig))[3:] == [("known", "h", "one")]
    assert (await readers(rig, ONE), await readers(rig, TWO)) == ("h", "h")

    await edited(rig, THREE, "g", "h")
    assert (await readers(rig, ONE), await readers(rig, TWO)) == ("h", "gh")


async def test_who_is_let_in_for_one_change_does_not_get_the_text_of_before(rig: Rig) -> None:
    rig.add("a", ONE, "g")
    await rig.sync()
    await edited(rig, TWO, "g", "h")
    await edited(rig, THREE, "g", "h")
    assert [await readers(rig, text) for text in (ONE, TWO, THREE)] == ["g", "gh", "gh"]


@pytest.mark.parametrize("first_then_last", [("gh", "g"), ("g", "gh"), ("h", "g")])
async def test_two_entries_of_one_item_in_one_batch(
    rig: Rig, first_then_last: tuple[str, str]
) -> None:
    """2: both rows name the one text, and the later read counts. The rows of a batch can have one
    ``recorded_at``. Mutation: the last one is told by ``recorded_at``."""
    rig.add("a", ONE, "g")
    rig.backend.rename("a", "docs/moved.txt")
    rig.backend.at_one_moment = True  # one read for each entry (M12-104 has its own tests)
    asked: list[str] = []

    async def rights(ext: str) -> None:
        grant(rig, *first_then_last[min(len(asked), 1)])
        asked.append(ext)

    rig.connector.hooks["permissions"] = rights
    await rig.sync()
    rig.connector.hooks.clear()
    first, last = first_then_last
    assert len(asked) == 2
    assert len(await rig.runs()) == 1
    assert await said(rig) == [("known", first, "one"), ("known", last, "one")]
    await edited(rig, TWO, "g", "h")
    assert await readers(rig, ONE) == last


async def test_a_failed_read_names_the_text_and_counts_for_nothing(rig: Rig) -> None:
    """3. Mutation: a row with ``error`` is counted."""
    rig.add("a", ONE, "g")
    await rig.sync()
    failures = {"unknown": PermissionUnknown("no"), "error": RuntimeError("no")}
    for number, (status, failure) in enumerate(failures.items(), 1):
        rig.connector.fail_permissions["a"] = failure
        await rig.reconcile()
        assert (await said(rig))[number:] == [(status, "", "one")]
    rig.connector.fail_permissions.clear()
    await edited(rig, TWO, "g", "h")
    assert await readers(rig, ONE) == "g"


@pytest.mark.parametrize("reconciled", [False, True])
async def test_a_late_read_names_no_text(rig: Rig, reconciled: bool) -> None:
    """3: the clock stepped back, so the read of the second text did not become current. Its row
    names no text, and the second text is unavailable once it is replaced, unless a reconcile had
    read the rights again. Mutation: a late row names the text."""
    rig.add("a", ONE, "g")
    await rig.sync()
    at = (await rig.evidence_rows("a"))[-1][2]
    rig.clock.set(at - 60 * SECOND)
    await edited(rig, TWO, "g")
    assert await said(rig) == [("known", "g", "one"), ("known", "g", None)]
    assert await readers(rig, TWO) == "g"  # the current text needs nothing but the rights of now

    rig.clock.set(at + 60 * SECOND)
    if reconciled:
        await rig.reconcile()
        assert (await said(rig))[2:] == [("known", "g", "two")]
    await edited(rig, THREE, "g")
    assert await readers(rig, ONE) == "g"
    assert await readers(rig, TWO) == ("g" if reconciled else "")


@pytest.mark.parametrize("reconciled", [False, True])
async def test_a_narrowing_that_arrives_late_does_not_count_for_the_text(
    rig: Rig, reconciled: bool
) -> None:
    """Decision 6, accepted: its row names no text and the ``unknown`` row beside it does not
    count. Whoever it took out has nothing until he is let in again; then he gets the old text he
    could read, unless a reconcile had recorded the narrowing for it."""
    rig.add("a", ONE, "g", "h")
    await rig.sync()
    at = (await rig.evidence_rows("a"))[-1][2]
    grant(rig, "g")
    rig.clock.set(at - 60 * SECOND)
    await rig.reconcile()
    assert (await said(rig))[1:] == [("known", "g", None), ("unknown", "", "one")]
    assert await readers(rig, ONE) == ""
    rig.clock.set(at + 60 * SECOND)
    if reconciled:
        await rig.reconcile()
    await edited(rig, TWO, "g")
    assert await readers(rig, ONE) == "g"
    await edited(rig, THREE, "g", "h")
    assert await readers(rig, ONE) == ("g" if reconciled else "gh")


async def test_a_text_that_the_store_refused_is_named_by_no_read(rig: Rig) -> None:
    """3: only who lost the item is written then, for the text that is still the current one."""
    rig.add("a", ONE, "g", "h")
    await rig.sync()
    store = Refusing(rig.store)
    store.everything = True
    rig.backend.change("a", TWO)
    grant(rig, "g")
    with pytest.raises(ContentStoreUnavailable):
        await rig.sync()
    assert await said(rig) == [("known", "gh", "one"), ("known", "g", "one")]
    store.accept()
    await rig.sync()
    assert (await said(rig))[2:] == [("known", "g", "two")]
    grant(rig, "g", "h")
    await rig.reconcile()
    assert (await readers(rig, ONE), await readers(rig, TWO)) == ("g", "gh")
