"""For the tests of how code search selects repositories (M08-26): repositories of made-up files
written at once, and connections that keep the statements of the selection. Synthetic data only."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from tests.permissions.set_support import Item, add
from tests.search import code_support as c
from tests.search.code_support import CodeWorld
from tests.search.support import ALICE, BOB

OLD, NEW = "a" * 64, "b" * 64
FIRST_FILES, SETS, MANIFESTS = "first files", "sets", "manifests"
# The statements of every selection, whatever the sources hold.
SELECTION = [FIRST_FILES, SETS, MANIFESTS, SETS]

_SNAPSHOTS = (
    "INSERT INTO code_index_snapshots (source_id, repo_key, snapshot, created_at, files) "
    "SELECT %s, repo, snapshot, now() - CASE snapshot WHEN %s THEN interval '1 hour' "
    "ELSE interval '0' END, files "
    "FROM unnest(%s::text[], %s::text[], %s::int[]) AS g (repo, snapshot, files)"
)
_ROWS = (
    "INSERT INTO code_index_files (source_id, repo_key, snapshot, path, asset_id, revision_id) "
    "SELECT %s, g.repo, g.snapshot, g.path, g.asset, r.id "
    "FROM unnest(%s::text[], %s::text[], %s::text[], %s::uuid[]) AS g (repo, snapshot, path, asset)"
    " JOIN asset_revisions r ON r.asset_id = g.asset"
)
Manifests = Mapping[tuple[int, str], Mapping[str, UUID]]


def item(source: UUID, principal: str = ALICE) -> Item:
    """A file as the catalog holds it, granted to ``principal`` a moment ago."""
    return Item(source, (principal,), read_at=datetime.now(UTC) - timedelta(seconds=5))


async def keep(conn: Any, source: UUID, kept: Manifests) -> None:
    """Write the manifests: by repository and snapshot, the asset at each path."""
    held = [(f"r{repo}", snapshot, files) for (repo, snapshot), files in kept.items()]
    snapshots = [list(column) for column in zip(*((r, s, len(f)) for r, s, f in held), strict=True)]
    await conn.execute(_SNAPSHOTS.encode(), (source, OLD, *snapshots))
    rows = [(r, s, path, asset) for r, s, files in held for path, asset in files.items()]
    await conn.execute(_ROWS.encode(), (source, *[list(one) for one in zip(*rows, strict=True)]))


def paths(files: int) -> list[str]:
    return [f"f{number:03d}.txt" for number in range(files)]


@dataclass(frozen=True)
class Repository:
    """A repository of ``files`` files in each of two snapshots, which differ in their last one.
    Its assets by path."""

    name: str
    assets: dict[str, UUID]

    @property
    def first(self) -> UUID:
        return self.assets[min(self.assets)]


async def repository(
    code: CodeWorld, source: UUID, repo: int, files: int, hidden: Collection[int] = ()
) -> Repository:
    """The two snapshots share all but the last path of each. The files at the places ``hidden``
    are granted to bob, the others to alice."""
    names = paths(files + 1)
    items = {
        path: item(source, BOB if place in hidden else ALICE) for place, path in enumerate(names)
    }
    assets = {path: one.id for path, one in items.items()}
    old, new = [*names[:-2], names[-2]], [*names[:-2], names[-1]]
    async with code.connect() as conn:
        await add(conn, list(items.values()))
        await keep(
            conn,
            source,
            {
                (repo, OLD): {path: assets[path] for path in old},
                (repo, NEW): {path: assets[path] for path in new},
            },
        )
    return Repository(c.repository_name(source, repo), assets)


def kind(text: str) -> str | None:
    """Which statement of the selection this is, if any."""
    if "unnest(%b::int[], %b::uuid[])" in text:
        return SETS
    if "code_index_files" in text and "array_agg" in text:
        return MANIFESTS
    if "code_index_files" in text and "LATERAL" in text:
        return FIRST_FILES
    return None


@dataclass(frozen=True)
class Sent:
    query: bytes
    params: Any

    @property
    def kind(self) -> str | None:
        return kind(self.query.decode())

    @property
    def assets(self) -> list[UUID]:
        """Every id a set read asks about."""
        return list(self.params[1]) if self.kind == SETS else []

    @property
    def repositories(self) -> set[tuple[UUID, str]]:
        """The repositories a manifest read names."""
        return set(zip(*self.params[:2], strict=True)) if self.kind == MANIFESTS else set()


@dataclass
class Watched:
    """Autocommit connections in place of ``CodeWorld.connect``: they keep each statement, and run
    ``before``, by the place among those of the selection, ahead of it."""

    url: str
    sent: list[Sent] = field(default_factory=list)
    before: dict[int, Callable[[], Awaitable[None]]] = field(default_factory=dict)

    @property
    def selection(self) -> list[Sent]:
        return [one for one in self.sent if one.kind is not None]

    @contextlib.asynccontextmanager
    async def __call__(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        watched = self

        class Cursor(psycopg.AsyncCursor[Any]):
            async def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
                one = Sent(query if isinstance(query, bytes) else str(query).encode(), params)
                act = watched.before.pop(len(watched.selection), None) if one.kind else None
                if act is not None:
                    await act()
                watched.sent.append(one)
                return await super().execute(query, params, **options)

        async with await psycopg.AsyncConnection.connect(
            self.url, autocommit=True, cursor_factory=Cursor
        ) as conn:
            yield conn


def watch(code: CodeWorld) -> Watched:
    """From here on, ``code.find`` sends its statements through the answer."""
    watched = Watched(code.connect.url)
    code.connect = watched  # type: ignore[assignment]
    return watched
