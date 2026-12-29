"""A reconcile with ``permissions_of`` ends as one without it (``docs/work/M12-72.md`` criterion 2).

Two connectors, one with the call and one without, reconcile the same generated sources, each in a
database of its own; then every row a reconcile writes is compared, but for ids, times and
sequence numbers. The seeds are fixed. Real PostgreSQL through the real handlers; synthetic data
only.

The first reconcile of a source meets a limit after a budget of reads, and its next attempt goes on.
Later the order may differ inside a group: the core dates an ``unknown`` or an ``error`` after the
call. So the last limit is met before any read, where the order cannot show.
"""

from __future__ import annotations

import dataclasses
import random
import re
from collections import Counter
from functools import partial
from typing import Any
from uuid import UUID

import pytest

from brain.core.connector_api import (
    ConnectorError,
    Discovery,
    ItemDenied,
    ItemGone,
    PermissionUnknown,
)
from brain.permissions import evaluator
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.group_support import Grouped
from tests.core.limit_support import SourceLimit, batch_size
from tests.core.retired_support import FRESHNESS, HoldRig, hold_rig
from tests.core.test_reconcile_order import Reconcile
from tests.core.text_support import TABLES, Scripted
from tests.permissions.support import scope

pytestmark = pytest.mark.anyio

SEEDS = range(8)
NAMES = [f"i{n:02d}" for n in range(40)]
GROUPS = [("g",), ("h",), ("g", "h"), ("k",), ("public",)]
ACTS = ["nothing"] * 8 + ["rights"] * 5 + ["content", "move", "refused", "skipped", "removed"]
FAILS = {
    "unknown": PermissionUnknown("unknown"),
    "error": ConnectorError("no answer"),
    "gone": ItemGone("gone"),
    "denied": ItemDenied("denied"),
}
CONTENT = {"content fails": "error", "content gone": "gone", "content denied": "denied"}
ACTS += [
    *FAILS,
    "content fails",
    "content gone",
    "content denied",
    "unconfirmed",
    "nobody",
    "foreign principal",
]
UUIDS = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
TIMES = re.compile(r"(?<=\"seq\":)\d+|\d{4}-\d\d-\d\dT[0-9:.]+(?:[+-]\d\d:\d\d|Z)")


async def state(hold: HoldRig) -> Counter[str]:
    """Every row, with names for ids, and what each subject sees by ``brain.permissions``; the
    connector's type is random, and part of a principal."""
    names = {str(hold.rig.source_id): "the source"}
    for table in ("assets", "collections"):
        for row in await hold.rig.rows(f"SELECT id, external_id FROM {table}"):
            names[str(row[0])] = row[1]
    found: Counter[str] = Counter()
    for table in (*TABLES, "coverage_sources"):
        rows = [r[0] for r in await hold.rig.rows(f"SELECT row_to_json(t)::text FROM {table} t")]
        texts = [UUIDS.sub(lambda m: names.get(m[0], "id"), TIMES.sub("time", r)) for r in rows]
        found.update(f"{table} {t.replace(hold.rig.connector_type, 'TYPE')}" for t in texts)
    assets = {UUID(i): name for i, name in names.items() if i != str(hold.rig.source_id)}
    async with await hold.connect() as conn:
        for who in hold.subjects:
            within = scope(hold.rig.source_id, principals=who)
            seen = await evaluator.visible(conn, who, within, list(assets), freshness=FRESHNESS)
            found.update(f"{who.identity} sees {assets[i]}" for i in seen)
    return found


def happen(hold: HoldRig, name: str, act: str, groups: tuple[str, ...]) -> None:
    item = hold.rig.backend.items[name]
    if act in FAILS:
        hold.connector.fail_permissions[name] = FAILS[act]
    elif act == "rights":
        item.principals = tuple(g if g == "public" else hold.rig.principal(g) for g in groups)
    elif act == "nobody":
        item.principals = ()
    elif act == "foreign principal":
        item.principals = ("web:group/g",)
    elif act == "content":
        hold.quietly(partial(hold.edit, name, f"edited {groups}"))
    elif act in CONTENT:
        hold.quietly(partial(hold.edit, name, f"edited {groups}"))
        hold.connector.fail_fetch[name] = FAILS[CONTENT[act]]
    elif act == "unconfirmed":
        hold.connector.without_revision.add(name)
    elif act == "move":
        hold.relist(name, "C" if item.collection == "B" else "B")
    elif act == "removed":
        hold.quietly(partial(hold.rig.backend.remove, name))


def list_as(hold: HoldRig, refused: list[str], skipped: list[str]) -> None:
    hold.refuse_listing(*refused)
    refuse = hold.connector.edit_discovery
    assert refuse is not None

    def edit(found: Discovery) -> Discovery:
        items = [
            dataclasses.replace(i, status="skipped", reason="too large")
            if i.ref.external_id in skipped
            else i
            for i in found.items
        ]
        return refuse(Discovery(found.collections, items))

    hold.connector.edit_discovery = edit


async def play(hold: HoldRig, seed: int) -> list[tuple[Counter[str], Any]]:
    """The rows after the sync and after each attempt of three reconciles."""
    rng = random.Random(seed)
    hold.rig.backend.collection("C", "Collection C")
    for name in NAMES:
        hold.add(name, rng.choice("BC"), *rng.choice(GROUPS))
    await hold.rig.sync()
    batch_size(hold, rng.choice([7, 16, 1000]))
    limit = SourceLimit(hold)
    states: list[tuple[Counter[str], Any]] = [(await state(hold), None)]
    retired = rng.randrange(6)
    for number in range(3):
        hold.connector.fail_permissions.clear()
        hold.connector.fail_fetch.clear()
        hold.connector.without_revision.clear()
        for name in (f"n{number}{n}" for n in range(3)):
            hold.quietly(partial(hold.add, name, rng.choice("BC"), *rng.choice(GROUPS)))
        drawn = [(name, rng.choice(ACTS), rng.choice(GROUPS)) for name in NAMES]
        acts = [act for act in drawn if act[0] in hold.rig.backend.items]
        for name, act, groups in acts:
            happen(hold, name, act, groups)
        list_as(
            hold, *([n for n, act, _ in acts if act == want] for want in ("refused", "skipped"))
        )
        if number == retired:
            await hold.retire("C")
        budgets = [rng.choice([0, 1, 9, 25, 38]), None] if number == 0 else [None]
        job = Reconcile(hold, limit)
        for budget in budgets:
            await job.attempt(budget)
            asked = limit.answered if len(states) == 1 else sorted(limit.answered)
            states.append((await state(hold), (limit.met, list(asked))))
    hold.connector.fail_permissions.clear()
    hold.connector.fail_fetch.clear()
    hold.connector.without_revision.clear()
    # a deleted item listed ``skipped`` stays deleted and uncovered (M12-100 amendment 7)
    hold.connector.edit_discovery = None
    for name in hold.rig.backend.items:
        happen(hold, name, "rights", ("g",))
    job = Reconcile(hold, limit)
    for budget in (None, 0):  # the second one is met at a covered item
        counts = await job.attempt(budget, fails=False)
        states.append((await state(hold), counts))
    return states


@pytest.mark.parametrize("seed", SEEDS)
async def test_everything_written_is_the_same_with_the_call_and_without_it(seed: int) -> None:
    played = []
    for connector_cls in (Scripted, Grouped):
        with temporary_database(services.database_url()) as url:
            async with hold_rig(url, connector_cls) as hold:
                played.append(await play(hold, seed))
                if isinstance(hold.connector, Grouped):
                    assert max(len(ids) for ids in hold.connector.groups) > 1
    alone, together = played
    assert len(alone) == len(together)
    for number, (one, other) in enumerate(zip(alone, together, strict=True)):
        rows, more = one
        others, more_there = other
        assert (rows - others, others - rows) == (Counter(), Counter()), f"attempt {number}"
        assert more == more_there, f"attempt {number}"
        assert sum(" sees " in row for row in rows) > 20
