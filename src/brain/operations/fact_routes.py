"""The console's routes for what four commands tell and for the extraction stalls
(``docs/work/M13-20.md`` decisions 1 to 6): six ``GET`` routes, without a path parameter.

Each is one ``operator_read``: the same check, snapshot, bound and fixed 401, 403 and 503 as every
operator route. The answer is made by the functions of the commands. It tells an operator the names
and numbers of every source, whatever anybody may see, and it goes to nobody else.

- **Every refusal that depends on the query or on the catalog comes after both phases of the
  check**, in the console's envelope (``fact_query_policy``). One comes earlier: 409 ``busy``, after
  phase one and before a connection is taken.
- ``timeout_seconds`` takes the place of ``BRAIN_OPERATOR_TIMEOUT_SECONDS`` for its one read. Over
  that setting it is a long read, and one of these runs at a time in the process, so that they never
  take the pool from the page.
- The body is written by ``retire_calc.as_json``, as the commands write it: ASCII alone. It is made
  inside the read, so a failure anywhere is the fixed 503 and never a part of an answer.
- Nothing here is logged: a query holds names.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Final
from urllib.parse import parse_qsl
from uuid import UUID

from fastapi import FastAPI, Request, Response

from brain.core.catalog import source_names, stall_list
from brain.operations import (
    fact_query_policy,
    gaps,
    identity_commands,
    operator_access,
    retire_commands,
    role_check_read,
)
from brain.operations.fact_query_policy import INVALID, NOT_FOUND, Refused
from brain.operations.gap_page_calc import fitting
from brain.operations.operator_read import OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.retire_calc import as_json, iso_utc

Asked = Mapping[str, Any]
Fields = Mapping[str, object]
Finder = Callable[[Connection, Asked], Awaitable[Fields]]


def _pairs(query: bytes) -> list[tuple[str, str]] | None:
    """The query's keys and values in their order; None when it is not made of them."""
    try:
        text = query.decode("ascii")
        return parse_qsl(text, keep_blank_values=True, strict_parsing=True, errors="strict")
    except ValueError:
        return None


def _page(
    name: str, rows: list[Fields], limit: int, after: Callable[[Fields], object], more: bool
) -> Fields:
    """The rows that fit, and the ``next`` of the last one when any is left: one of ``rows``, or
    with ``more`` one that was not read."""
    head = len(as_json({name: [], "next": None}))
    count = fitting(rows, limit=limit, head=head, follows=after)
    left = more or count < len(rows)
    return {name: rows[:count], "next": after(rows[count - 1]) if left else None}


async def _name_of(conn: Connection, source_id: UUID) -> str:
    name = await source_names.name_of(conn, source_id)
    if name is None:
        raise Refused(NOT_FOUND, "source")
    return name


async def _gaps(conn: Connection, asked: Asked) -> Fields:
    try:
        return await gaps.page(
            conn,
            asked["source"],
            only_gaps=asked["only_gaps"],
            after=asked["after"],
            limit=asked["limit"],
        )
    except gaps.UnknownSource:
        raise Refused(NOT_FOUND, "source") from None
    except gaps.UnknownPlace:
        raise Refused(INVALID, "after") from None


async def _collections(conn: Connection, asked: Asked) -> Fields:
    name = await _name_of(conn, asked["source"])
    limit = asked["limit"]
    found = await retire_commands.list_collections(conn, name, asked["after"], limit)
    more = found.next_id is not None
    return _page("collections", list(found.rows), limit, lambda row: row["external_id"], more)


async def _collection(conn: Connection, asked: Asked) -> Fields:
    name = await _name_of(conn, asked["source"])
    try:
        return await retire_commands.show(conn, name, asked["collection"])
    except retire_commands.Refused:  # the source is there: this snapshot has just seen it
        raise Refused(NOT_FOUND, "collection") from None


async def _database_roles(conn: Connection, asked: Asked) -> Fields:
    prefix = asked["prefix"]
    if not role_check_read.is_prefix(prefix):
        raise Refused(INVALID, "prefix")
    found = await role_check_read.differences(conn, prefix)
    if found is None:
        raise Refused(fact_query_policy.OLD_SERVER)
    head = len(as_json({"prefix": prefix, "differences": [], "total": len(found)}))
    count = fitting(found, limit=len(found), head=head, follows=lambda _: None)
    return {"prefix": prefix, "differences": found[:count], "total": len(found)}


async def _stalls(conn: Connection, asked: Asked) -> Fields:
    source_id, limit = asked["source"], asked["limit"]
    if source_id is not None:
        await _name_of(conn, source_id)
    found = await stall_list.stalls(
        conn, source_id=source_id, after=asked["after"], limit=limit + 1
    )
    rows: list[Fields] = [
        {
            "source": {"id": str(each.source_id), "name": each.source_name},
            "revision_id": str(each.revision_id),
            "reason": each.reason,
            "extractor": each.extractor,
            "attempts": each.attempts,
            "first_at": iso_utc(each.first_at),
            "last_at": iso_utc(each.last_at),
        }
        for each in found
    ]
    return _page("stalls", rows, limit, lambda row: row["revision_id"], False)


class FactRoutes:
    """What the six routes need; built once per app. Holds no caller and no part of an answer."""

    def __init__(self, reads: OperatorReads) -> None:
        self._reads = reads
        self._long = False
        self.finders: Final[Mapping[str, Finder]] = {
            fact_query_policy.GAPS: _gaps,
            fact_query_policy.COLLECTIONS: _collections,
            fact_query_policy.COLLECTION: _collection,
            fact_query_policy.OPERATOR: self._operator,
            fact_query_policy.DATABASE_ROLES: _database_roles,
            fact_query_policy.STALLS: _stalls,
        }

    def __repr__(self) -> str:
        return "<FactRoutes>"

    async def _operator(self, conn: Connection, asked: Asked) -> Fields:
        try:
            return await identity_commands.show(conn, asked["name"], self._reads.operators)
        except identity_commands.Refused:
            raise Refused(NOT_FOUND, "name") from None

    @contextmanager
    def _one_long(self, seconds: int | None) -> Iterator[None]:
        """Around the whole read, a cancelled one too. Nothing waits: the second is refused, also
        while the server may work on a statement that the first has left there."""
        if seconds is None or seconds <= self._reads.timeout:
            yield
            return
        lost = sum(each.count(over=self._reads.timeout) for each in self._reads.lost.values())
        if self._long or lost:
            raise Refused(fact_query_policy.BUSY)
        self._long = True
        try:
            yield
        finally:
            self._long = False

    async def answer(self, route: str, request: Request) -> Response:
        operator = await self._reads.authenticate(
            request.headers.getlist("authorization"), operator_access.door_of(request.scope)
        )
        refused: Refused | None = None
        asked: Asked = {}
        try:
            asked = fact_query_policy.checked(route, _pairs(request.scope["query_string"]))
        except Refused as exc:
            refused = exc

        async def read(conn: Connection) -> tuple[int, str]:
            try:
                if refused is not None:  # not before the whole check has passed
                    raise refused
                return 200, as_json(await self.finders[route](conn, asked))
            except Refused as exc:
                return _refusal(exc)

        seconds = asked.get("timeout_seconds")
        try:
            with self._one_long(seconds):
                status, body = await self._reads.read_as(operator, read, timeout_seconds=seconds)
        except Refused as exc:
            status, body = _refusal(exc)
        return Response(body, status_code=status, media_type="application/json")


def _refusal(refused: Refused) -> tuple[int, str]:
    status, body = refused.answer()
    return status, as_json(body)


def add_fact_routes(app: FastAPI, reads: OperatorReads) -> None:
    facts = FactRoutes(reads)

    def add(route: str) -> None:
        @app.get(route)
        async def fact(request: Request) -> Response:
            return await facts.answer(route, request)

    for route in facts.finders:
        add(route)
