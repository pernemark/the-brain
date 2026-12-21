"""A SYNTHETIC scenario shared by the count, cache and surface tests (M09-11): a part whose only
evidence is on one asset H. The condition is H's grant: ``READERS`` (off, ``s`` sees it) or
``OTHERS`` (on, only ``OLGA`` sees it). The removal deletes the hidden rows, then the hidden
relationships, each statement's row count exact and not 0.
"""

from __future__ import annotations

from uuid import UUID

from brain.core.catalog import evidence
from brain.permissions.scope_policy import EffectiveScope
from tests.relationships.leak.graph_corpus import OTHERS, READERS, Graph
from tests.relationships.support import Doc


class OnH:
    def __init__(self, graph: Graph, root: Doc, h: Doc) -> None:
        self.graph, self.root, self.h = graph, root, h
        self.rels: list[UUID] = []  # deleted with all their rows
        self.rows: list[UUID] = []  # rows on H of relationships that stay

    @property
    def scope_on(self) -> EffectiveScope:
        return self.graph.scope()

    @property
    def scope_off(self) -> EffectiveScope:
        return self.graph.scope()

    async def grant(self, principal: str) -> None:
        conn, graph = self.graph.conn, self.graph
        await evidence.record(conn, self.h.asset_id, "known", [principal], graph.read_at())

    async def switch_on(self) -> None:
        await self.grant(OTHERS)

    async def switch_off(self) -> None:
        await self.grant(READERS)

    async def hide(self, subject: Doc, key: str, hop: int) -> UUID:
        """Mark the relationship ``(subject, key)`` and its rows hidden at ``hop``."""
        rel = await self.graph.rel(subject, key)
        self.rels.append(rel)
        self.graph.part.rels.append((rel, hop))
        self.graph.part.rows += [(row, hop) for row in await self.graph.rows(rel)]
        return rel

    async def hide_row(self, subject: Doc, key: str, hop: int) -> UUID:
        """Mark the row on H of the relationship ``(subject, key)`` hidden at ``hop``."""
        (row,) = await self.graph.rows(await self.graph.rel(subject, key), self.h)
        self.rows.append(row)
        self.graph.part.rows.append((row, hop))
        return row

    async def remove(self) -> None:
        assert self.rels or self.rows
        conn = self.graph.conn
        if self.rows:
            cursor = await conn.execute(
                "DELETE FROM relationship_evidence WHERE id = ANY(%s)", (self.rows,)
            )
            assert cursor.rowcount == len(self.rows)
        if self.rels:
            cursor = await conn.execute(
                "SELECT count(*) FROM relationship_evidence WHERE relationship_id = ANY(%s) "
                "GROUP BY relationship_id",
                (self.rels,),
            )
            assert [row[0] for row in await cursor.fetchall()] == [1] * len(self.rels)
            cursor = await conn.execute(
                "DELETE FROM relationship_evidence WHERE relationship_id = ANY(%s)", (self.rels,)
            )
            assert cursor.rowcount == len(self.rels)  # one row each
            cursor = await conn.execute(
                "DELETE FROM relationships WHERE id = ANY(%s)", (self.rels,)
            )
            assert cursor.rowcount == len(self.rels)
