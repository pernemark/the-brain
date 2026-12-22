"""The differential oracle of M09-11 decision 2, with controls on both states.

Four calls on one autocommit connection, which also carries every write of the case, each with
the same subject, scope (except where the condition is the scope), clock, depth ``MAX_DEPTH``
and limit, and a new ``DecisionCache``:

1. ctl1: the condition off on the built state; it shows every canary and id of the hidden part
   that lies within ``MAX_DEPTH``;
2. out1: the condition on;
3. out2: the hidden part taken out of the store (each statement's row count exact, none 0);
4. ctl2: the condition off again; it shows none of the removed part, and differs from ctl1.

``public_view(out1) == public_view(out2)`` byte for byte, and none of out1, out2 or ctl2 holds a
canary or a hidden id in any form. A removal that did nothing leaves ctl2 equal to ctl1.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from brain.core.principals import Subject
from brain.permissions.scope_policy import EffectiveScope
from brain.relationships import traversal
from brain.relationships.related_types import Related
from tests.relationships.leak.graph_corpus import SAM, Graph, full_text, leaks, public_view
from tests.relationships.support import Doc


class Scenario(Protocol):
    graph: Graph
    root: Doc

    @property
    def scope_on(self) -> EffectiveScope: ...

    @property
    def scope_off(self) -> EffectiveScope: ...

    async def switch_on(self) -> None: ...

    async def remove(self) -> None: ...

    async def switch_off(self) -> None: ...


@dataclass
class Outputs:
    ctl1: Related
    out1: Related
    out2: Related
    ctl2: Related


Extra = Callable[[Related], Awaitable[None]]


async def differential(
    case: Scenario,
    *,
    subject: Subject = SAM,
    limit: int = 100,
    depth: int = traversal.MAX_DEPTH,
    while_on: Extra | None = None,
    complete_control: bool = True,
) -> Outputs:
    """Run the four calls and assert decision 2. ``while_on`` runs after out1, before removal."""
    graph = case.graph

    async def call(scope: EffectiveScope) -> Related:
        return await graph.call(
            case.root.asset_id, subject=subject, scope=scope, limit=limit, depth=depth
        )

    ctl1 = await call(case.scope_off)
    await case.switch_on()
    out1 = await call(case.scope_on)
    if while_on is not None:
        await while_on(out1)
    await case.remove()
    out2 = await call(case.scope_on)
    await case.switch_off()
    ctl2 = await call(case.scope_off)
    outputs = Outputs(ctl1, out1, out2, ctl2)
    await check(graph, outputs, depth if complete_control else 0)
    return outputs


async def check(graph: Graph, outputs: Outputs, depth: int) -> None:
    """``depth`` 0: ctl1 need not show the whole part (a ``limit`` below it)."""
    canaries, ids = graph.part.all_canaries(), await graph.hidden_ids()
    assert canaries or ids, "a case without a hidden part proves nothing"
    shown_texts, shown_ids = graph.part.shown_by_control(depth)
    control = full_text(outputs.ctl1)
    assert [text for text in shown_texts if text not in control] == []
    assert [str(value) for value in shown_ids if str(value) not in control] == []
    for name in ("out1", "out2", "ctl2"):
        found = leaks(full_text(getattr(outputs, name)), canaries, ids)
        assert found == [], f"{name} holds {found}"
    assert public_view(outputs.out1) == public_view(outputs.out2)
    assert public_view(outputs.ctl2) != public_view(outputs.ctl1)
