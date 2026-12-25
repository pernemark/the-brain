"""Entry point: ``python -m brain.core.content_check``, the check of the bucket against the content
ledger (``docs/work/M12-32.md``; ``docs/developer-commands.md``, "Checking the bucket").

An object without a ``content_objects`` row gets one, which lets a later purge delete it. A row
whose object is gone is deleted, which lets an extraction result be made again. No object is ever
deleted here.

The first pass only counts, and writes nothing when it refuses (``content_check_calc``). The second
acts on what it finds itself and stops at the same limits. Each row is one transaction, and the
listing only chooses candidates: the store is asked again about that hash before anything is kept.
An error of the store or the database ends the run; it never reads as "not there".

It decides nothing about who may see content (ADR 0003). The result goes to stdout, log records to
stderr; both hold counts, fixed texts and class names only, never a hash or a key. Exit codes: 0
done; 1 the store or the database failed, or a limit was reached (a new run starts over); 2 usage
or settings; 3 refused.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import psycopg
from psycopg.pq import TransactionStatus
from pydantic import ValidationError

from brain.config import MissingSecret, Settings
from brain.core import content_ledger
from brain.core import log as core_log
from brain.core.content_check_calc import UNKNOWN_LIMIT, Counts, refusals, row_limit
from brain.core.content_purge import blob_cutoff, lock_old_blob
from brain.core.content_store import ContentStore, ContentStoreUnavailable, StoredBlob
from brain.core.db import connection_kwargs
from brain.core.s3_content_store import S3ContentStore

CHECK_PAGE: Final = 1000
DONE, STOPPED, USAGE, REFUSED = 0, 1, 2, 3
Conn = psycopg.AsyncConnection[Any]
logger = logging.getLogger("brain.core.content_check")


class LimitReached(Exception):
    """The second pass found more to change than the first pass allows; it stops there."""

    def __init__(self) -> None:
        super().__init__("the bucket or the ledger changed during the check")


@dataclass(frozen=True)
class Report:
    counts: Counts
    refused: tuple[str, ...] = ()


async def check(
    conn: Conn,
    store: ContentStore,
    *,
    dry_run: bool = False,
    allow_missing: bool = False,
    allow_unknown: bool = False,
) -> Report:
    """Count, then act unless refused or ``dry_run``. ``conn`` must not be in a transaction."""
    if conn.info.transaction_status is not TransactionStatus.IDLE:
        raise ValueError("the bucket check needs a connection outside a transaction")
    async with conn.transaction():
        row = await (await conn.execute("SELECT now()")).fetchone()
    assert row is not None
    before = blob_cutoff(row[0])
    first = await _count(conn, store, before)
    refused = refusals(first, allow_missing=allow_missing, allow_unknown=allow_unknown)
    if refused or dry_run:
        return Report(first, refused)
    return Report(
        await _act(
            conn,
            store,
            before,
            most_lost=None if allow_missing else row_limit(first.old_rows),
            most_adopted=None if allow_unknown else UNKNOWN_LIMIT,
        )
    )


async def _objects(store: ContentStore, counts: Counts) -> AsyncIterator[StoredBlob]:
    after = ""
    while True:
        page = await store.stored(after, CHECK_PAGE)
        counts.foreign += page.foreign
        for blob in page.blobs:
            yield blob
        if len(page.blobs) < CHECK_PAGE:
            return
        after = page.blobs[-1].content_hash


async def _rows(conn: Conn, before: datetime) -> AsyncIterator[tuple[str, bool]]:
    after = ""
    while True:
        async with conn.transaction():
            page = await content_ledger.ledger_page(conn, before, after, CHECK_PAGE)
        for row in page:
            yield row
        if len(page) < CHECK_PAGE:
            return
        after = page[-1][0]


async def _merged(
    conn: Conn, store: ContentStore, before: datetime, counts: Counts
) -> AsyncIterator[tuple[str, StoredBlob | None, bool | None]]:
    """Both sides in hash order, a page of each at a time: the hash, its object if the listing
    has one, and whether its row is old if it has one. Counts what it passes."""
    objects, rows = _objects(store, counts), _rows(conn, before)
    blob, row = await anext(objects, None), await anext(rows, None)
    while blob is not None or row is not None:
        heads = [] if blob is None else [blob.content_hash]
        content_hash = min(heads if row is None else [*heads, row[0]])
        here = blob if blob is not None and blob.content_hash == content_hash else None
        old = row[1] if row is not None and row[0] == content_hash else None
        counts.objects += here is not None
        counts.rows += old is not None
        counts.old_rows += old is True
        counts.known += here is not None and old is not None
        yield content_hash, here, old
        if here is not None:
            blob = await anext(objects, None)
        if old is not None:
            row = await anext(rows, None)


async def _count(conn: Conn, store: ContentStore, before: datetime) -> Counts:
    """The first pass: it reads and writes nothing."""
    counts = Counts()
    async for content_hash, blob, old in _merged(conn, store, before, counts):
        if old is None:
            counts.adopted += 1
        elif blob is None and old:
            async with conn.transaction():
                counts.add_lost(*await content_ledger.named_by(conn, content_hash))
    return counts


async def _act(
    conn: Conn,
    store: ContentStore,
    before: datetime,
    *,
    most_lost: int | None,
    most_adopted: int | None,
) -> Counts:
    """The second pass. ``None``: a flag lifted the limit."""
    counts = Counts()
    async for content_hash, blob, old in _merged(conn, store, before, counts):
        if old is None and blob is not None:
            full = most_adopted is not None and counts.adopted >= most_adopted
            counts.adopted += await _adopt(conn, store, blob, full=full)
        elif blob is None and old:
            full = most_lost is not None and counts.lost >= most_lost
            await _drop(conn, store, content_hash, before, counts, full=full)
    return counts


async def _adopt(conn: Conn, store: ContentStore, blob: StoredBlob, *, full: bool) -> bool:
    """Give the object a row; not when it has one by now, or is gone (a purge had it)."""
    added = False
    async with conn.transaction():
        if await content_ledger.adopt(conn, blob.content_hash, blob.size):
            # Asked after the insert: a purge can no longer delete this object unseen.
            if not await store.exists(blob.content_hash):
                raise psycopg.Rollback
            if full:
                raise LimitReached
            added = True
    return added


async def _drop(
    conn: Conn,
    store: ContentStore,
    content_hash: str,
    before: datetime,
    counts: Counts,
    *,
    full: bool,
) -> None:
    """Delete the row of a lost object, under its lock: not when it was put meanwhile."""
    async with conn.transaction():
        if not await lock_old_blob(conn, content_hash, before):
            return
        if await store.exists(content_hash):
            return
        if full:
            raise LimitReached
        named = await content_ledger.named_by(conn, content_hash)
        await content_ledger.forget(_no_connection, content_hash, conn)
    counts.add_lost(*named)  # after the commit


def _no_connection() -> Any:
    """The check never puts or deletes, so its store needs no ledger connection of its own."""
    raise ContentStoreUnavailable


def parser() -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(
        prog="python -m brain.core.content_check",
        description="Check the bucket against the content ledger. No object is deleted, but the "
        "next purge deletes every adopted object that nothing in this database refers to.",
        allow_abbrev=False,
    )
    made.add_argument("--dry-run", action="store_true", help="count, change nothing")
    made.add_argument("--json", action="store_true", help="print one JSON object")
    made.add_argument(
        "--allow-missing",
        action="store_true",
        help="delete the rows of missing objects although they are many; check the settings of "
        "bucket and database first",
    )
    made.add_argument(
        "--allow-unknown",
        action="store_true",
        help="give rows to unknown objects although they are many: the next purge deletes, for "
        "good, those that nothing refers to. First check the settings of bucket and database",
    )
    return made


async def execute(
    settings: Settings, *, dry_run: bool, allow_missing: bool, allow_unknown: bool
) -> Report:
    """One run. The caller says each of the three: no default lifts a limit."""
    store = S3ContentStore(settings, _no_connection)
    made = await psycopg.AsyncConnection.connect(**connection_kwargs(settings), autocommit=True)
    async with made as conn:
        return await check(
            conn,
            store,
            dry_run=dry_run,
            allow_missing=allow_missing,
            allow_unknown=allow_unknown,
        )


def _shown(report: Report, *, as_json: bool) -> str:
    counts: dict[str, object] = dict(report.counts.shown())
    if as_json:
        if report.refused:
            counts["refused"] = list(report.refused)
        return json.dumps(counts)
    lines = [f"{name}: {number}" for name, number in counts.items()]
    return "\n".join(lines + [f"refused: {reason}" for reason in report.refused])


def _run(arguments: argparse.Namespace) -> tuple[int, str]:
    """The exit code and what goes to stdout."""
    options = {name: value for name, value in vars(arguments).items() if name != "json"}
    try:
        settings = Settings()
    except ValidationError:
        print("content_check: invalid settings", file=sys.stderr)  # its text may hold a value
        return USAGE, ""
    core_log.configure(settings)
    try:
        report = asyncio.run(execute(settings, **options))
    except MissingSecret as error:
        print(f"content_check: {error}", file=sys.stderr)  # names the file only
        return USAGE, ""
    except Exception as error:
        print(f"content_check: {type(error).__name__}", file=sys.stderr)  # its text may hold data
        return STOPPED, ""
    for reason in report.refused:
        logger.info("content_check_refused", extra={"fields": {"reason": reason}})
    return REFUSED if report.refused else DONE, _shown(report, as_json=arguments.json)


def main(argv: Sequence[str] | None = None) -> int:
    """The process entry; the exit code."""
    arguments = parser().parse_args(argv)  # exits 2 on a usage error
    out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):  # the JSON log handler writes to sys.stdout
        code, text = _run(arguments)
    if text:
        print(text, file=out)
    return code


if __name__ == "__main__":
    sys.exit(main())
