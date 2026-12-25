"""The operator's command for the document index (``docs/work/M08-9.md`` 9).

``python -m brain.worker.rebuild_index rebuild [--lock-wait-seconds N] [--grace-seconds N]`` and
``... check``. It reads ``Settings()``, builds what the worker builds and calls
``brain.search.index_rebuild``; it serves no port. Log events go to stdout as the worker's do,
then one report line.

Exit codes: ``0`` success (``check``: the index is ok); ``1`` a failure (the error's class name
on stderr, never its text); ``2`` usage or settings; ``3`` another rebuild or check runs, or
index jobs kept the index for too long; ``4`` ``check`` found the index not ok.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass

from pydantic import ValidationError

from brain.config import Settings
from brain.core import db, job_types
from brain.core import log as core_log
from brain.core.content_store import ContentStore
from brain.core.embeddings import Embedder
from brain.core.engine_env import Env
from brain.core.http_embedder import HttpEmbedder
from brain.core.s3_content_store import S3ContentStore
from brain.search import index_rebuild
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexBusy, RebuildBusy
from brain.worker.command_output import say, settings_error

OK, FAILED, USAGE, BUSY, NOT_OK = 0, 1, 2, 3, 4
# Its own connection, an index job's and the content store's.
POOL_NEEDED = 3
DEFAULT_LOCK_WAIT = 600
MAX_LOCK_WAIT = 86_400
MAX_GRACE = 3_600
# The requests a search makes, each bounded by the time-out: the grace by default.
SEARCH_REQUESTS = 4


def _bounded(low: int, high: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        value = int(text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be from {low} to {high}")
        return value

    parse.__name__ = "integer"
    return parse


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m brain.worker.rebuild_index",
        description="Rebuild or check the document index. Settings come from BRAIN_* variables.",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    rebuild = commands.add_parser(
        "rebuild", help="build a new index from the catalog and switch to it", allow_abbrev=False
    )
    rebuild.add_argument(
        "--lock-wait-seconds",
        type=_bounded(1, MAX_LOCK_WAIT),
        default=DEFAULT_LOCK_WAIT,
        help="how long to wait for running index jobs",
    )
    rebuild.add_argument(
        "--grace-seconds",
        type=_bounded(0, MAX_GRACE),
        help="how long the replaced index is kept (default: four search time-outs)",
    )
    commands.add_parser(
        "check", help="compare the index with the catalog, changing nothing", allow_abbrev=False
    )
    return parser


def _rebuilt_line(report: index_rebuild.RebuildReport) -> str:
    return (
        f"rebuilt {report.index} (replaced: {', '.join(report.replaced) or 'none'}): "
        f"{report.sources} sources, {report.items} items, {report.documents} documents"
    )


def _checked_line(report: index_rebuild.CheckReport) -> str:
    if report.state == index_rebuild.OK:
        return f"ok {report.index} {report.documents} documents"
    detail = {
        index_rebuild.NO_INDEX: "no index behind the alias; run rebuild",
        index_rebuild.STALE: "the alias does not name a current index; run rebuild",
        index_rebuild.PENDING: f"{report.pending} assets; the next index job of each source "
        "clears this",
        index_rebuild.COUNT: f"{report.indexed} documents in the index, {report.documents} in "
        "the ledger; run rebuild",
    }[report.state]
    return f"not ok {report.state}: {detail}"


@dataclass(frozen=True)
class Parts:
    """What a rebuild and a check work with."""

    env: Env
    embedder: Embedder | None
    client: OpenSearchClient


_Built = tuple[db.Database, ContentStore, HttpEmbedder | None, OpenSearchClient]


def _built(settings: Settings, pool: int) -> _Built:
    """Reads the secret files; nothing is connected yet."""
    least = min(settings.database_pool_min, pool)
    database = db.Database(
        settings.model_copy(update={"database_pool_max": pool, "database_pool_min": least})
    )
    embedder = None if settings.embeddings_endpoint is None else HttpEmbedder(settings)
    store = S3ContentStore(settings, database.connection)
    return database, store, embedder, OpenSearchClient(settings)


async def _close(database: db.Database) -> None:
    """To its end, also when this is cancelled meanwhile: a pool whose closing is cut leaves its
    connections open. It is bounded itself."""
    closing = asyncio.create_task(database.close())
    try:
        await asyncio.shield(closing)
    except asyncio.CancelledError:
        await asyncio.wait({closing})
        if not closing.cancelled():
            closing.exception()  # looked at, so that the event loop does not log it with its text
        raise


async def _here(build: Callable[[], _Built]) -> _Built:
    return build()


@contextlib.asynccontextmanager
async def opened(
    settings: Settings,
    pool: int,
    *,
    build: Callable[[Callable[[], _Built]], Awaitable[_Built]] = _here,
) -> AsyncIterator[Parts]:
    """The parts, with a pool of their own of at most ``pool`` connections; closed at the end.
    ``build`` runs what reads the secret files: a process that does other work too has it done
    beside its event loop."""
    async with contextlib.AsyncExitStack() as resources:
        database, store, embedder, client = await build(lambda: _built(settings, pool))
        resources.push_async_callback(client.aclose)
        if embedder is not None:
            resources.push_async_callback(embedder.aclose)
        resources.push_async_callback(_close, database)
        await database.open()
        env = Env(settings, database.connection, store, job_types.utc_now)
        yield Parts(env, embedder, client)


async def check(parts: Parts) -> index_rebuild.CheckReport:
    return await index_rebuild.check(parts.env, parts.embedder, parts.client)


async def rebuild(
    parts: Parts, *, lock_wait: float, grace: float | None
) -> index_rebuild.RebuildReport:
    """``grace`` None: four search time-outs."""
    if grace is None:
        grace = SEARCH_REQUESTS * parts.env.settings.search_timeout_seconds
    return await index_rebuild.rebuild(
        parts.env, parts.embedder, parts.client, lock_wait=lock_wait, grace=grace
    )


async def _run(settings: Settings, arguments: argparse.Namespace) -> int:
    async with opened(settings, max(settings.database_pool_max, POOL_NEEDED)) as parts:
        if arguments.command == "check":
            checked = await check(parts)
            print(_checked_line(checked))
            return OK if checked.state == index_rebuild.OK else NOT_OK
        report = await rebuild(
            parts, lock_wait=arguments.lock_wait_seconds, grace=arguments.grace_seconds
        )
        print(_rebuilt_line(report))
        if report.catch_up_failed:
            say(f"rebuild_index: the catch-up failed for {report.catch_up_failed} sources")
            return FAILED
        return OK


def main(argv: Sequence[str] | None = None) -> int:
    """The process entry; the exit code."""
    arguments = _parser().parse_args(argv)  # exits 2 on a usage error
    try:
        settings = Settings()
    except ValidationError as error:
        say(settings_error("rebuild_index", error))
        return USAGE
    core_log.configure(settings)
    try:
        return asyncio.run(_run(settings, arguments))
    except (RebuildBusy, IndexBusy) as error:
        say(f"rebuild_index: {type(error).__name__}")
        return BUSY
    except Exception as error:
        say(f"rebuild_index: {type(error).__name__}")
        return FAILED


if __name__ == "__main__":
    sys.exit(main())
