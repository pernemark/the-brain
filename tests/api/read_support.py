"""Test harness for ``read_in_run`` (M10-1). Synthetic data only.

The app is ``create_app`` with the fake identity adapters. With settings from :func:`pool_settings`
and no ``connections``, runs borrow from the app's own pool (``brain.core.db.Database``), opened by
entering ``app.router.lifespan_context(app)``. The test-only routes below are mounted here, never in
``create_app``; each ``read`` also returns the backend pid and the transaction settings it saw, so a
test can tell which connection and which snapshot served it.

- ``GET /_test/asset/{asset_id}``: ``views.get_asset``; ``None`` and an unparsable id are
  ``not_found()``.
- ``GET /_test/assets?source=<id>&limit=<int>``: ``views.visible_assets`` (``limit`` passed as is,
  1000 by default) and ``views.visible_counts``, yielding to the event loop between the two.
- ``GET /_test/twice/{asset_id}?source=<id>``: the asset and the counts, then ``Reads.gate``
  (an awaitable the test controls), then both again.
- ``GET /_test/raise``: a ``read`` that raises ``HTTPException(404, <canary>)``.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from psycopg.conninfo import conninfo_to_dict

from brain.api.app import create_app
from brain.api.refusals import not_found
from brain.api.run_headers import path_id
from brain.api.run_identity import ConnectionFactory, RunContext, RunIdentityConfig, install
from brain.api.run_reads import RunSnapshot, read_in_run
from brain.api.snapshot import Connection
from brain.config import Settings
from brain.core.identity import CallerAuthenticator, MappingProvider
from brain.permissions import views
from brain.testing.fake_identity import FakeAuthenticator
from tests.api.run_support import HOUR, REQUEST_ID, CountingAuthenticator

CANARY = "LEAK-CANARY-M10-1"
ASSET = "/_test/asset/{}"
ASSETS = "/_test/assets"
TWICE = "/_test/twice/{}"
RAISE = "/_test/raise"
NOT_FOUND_BODY = b'{"detail":"not_found"}'
INVALID_REQUEST_BODY = b'{"detail":"invalid_request"}'
_PROBE = (
    b"SELECT pg_backend_pid(), pg_current_xact_id_if_assigned()::text, "
    b"current_setting('transaction_isolation'), current_setting('transaction_read_only')"
)


# The widest rate limits the settings allow: these suites send hundreds of requests from one test
# client to test isolation and leaks, not the limiter (its own tests are M12-10's).
WIDE_LIMITS: dict[str, Any] = {
    "api_rate_limit_per_second": 10_000,
    "api_rate_limit_burst": 100_000,
    "api_auth_failure_per_second": 100,
    "api_auth_failure_burst": 10_000,
}


def pool_settings(url: str, secrets_dir: Path, **overrides: Any) -> Settings:
    """Settings for the database at ``url`` (a test fixture URL), its password in a secret file,
    a pool of one connection and :data:`WIDE_LIMITS` unless ``overrides`` say otherwise."""
    parts = conninfo_to_dict(url)
    (secrets_dir / "database_password").write_text(str(parts["password"]))
    values: dict[str, Any] = {
        "secrets_dir": secrets_dir,
        "database_host": str(parts["host"]),
        "database_port": int(str(parts["port"])),
        "database_name": str(parts["dbname"]),
        "database_user": str(parts["user"]),
        "database_pool_min": 1,
        "database_pool_max": 1,
        **WIDE_LIMITS,
        **overrides,
    }
    return Settings(**values)


def query_text(query: Any) -> bytes:
    """The text of a statement as psycopg was given it (``bytes`` or ``str``)."""
    return bytes(query) if isinstance(query, (bytes, bytearray)) else str(query).encode()


async def probe(conn: Connection) -> dict[str, Any]:
    cursor = await conn.execute(_PROBE)
    row = await cursor.fetchone()
    assert row is not None
    pid, xact, isolation, read_only = row
    return {"pid": pid, "xact": xact, "isolation": isolation, "read_only": read_only}


class CountingFactory:
    """A ``ConnectionFactory`` around another that counts the connections open right now."""

    def __init__(self, inner: ConnectionFactory) -> None:
        self.inner = inner
        self.open = 0
        self.borrowed = 0

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[Connection]:
        self.borrowed += 1
        self.open += 1
        try:
            async with self.inner() as conn:
                yield conn
        finally:
            self.open -= 1


async def _no_gate() -> None:
    return None


@dataclass
class Reads:
    app: FastAPI
    fake: FakeAuthenticator
    authenticator: CountingAuthenticator
    seen: list[RunContext] = field(default_factory=list)
    gate: Callable[[], Awaitable[None]] = _no_gate

    def token(self, kind: Any, identity: str) -> str:
        return self.fake.issue(kind, identity, HOUR)

    @property
    def config(self) -> RunIdentityConfig:
        config = self.app.state.run_identity
        assert type(config) is RunIdentityConfig
        return config

    def configure(self, **changes: Any) -> None:
        install(self.app, dataclasses.replace(self.config, **changes))

    async def get(
        self,
        path: str,
        token: str | None = None,
        *,
        sources: str | None = None,
        params: Mapping[str, str] | None = None,
        headers: list[tuple[str, str]] | None = None,
    ) -> httpx.Response:
        sent: list[tuple[str, str]] = [("X-Request-ID", REQUEST_ID)]
        if token is not None:
            sent.append(("Authorization", f"Bearer {token}"))
        if sources is not None:
            sent.append(("X-Brain-Sources", sources))
        sent.extend(headers or [])
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(path, headers=sent, params=params)


def reads_app(
    settings: Settings,
    *,
    mapping: MappingProvider | None,
    connections: ConnectionFactory | None = None,
    authenticator: CallerAuthenticator | None = None,
) -> Reads:
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake if authenticator is None else authenticator)
    app = create_app(
        settings, {}, authenticator=counting, mapping_provider=mapping, connections=connections
    )
    reads = Reads(app, fake, counting)
    _mount(reads)
    return reads


def _mount(reads: Reads) -> None:
    app = reads.app

    async def get_one(run: RunSnapshot, asset_id: Any) -> views.VisibleAsset | None:
        ctx = run.context
        return await views.get_asset(
            run.conn, ctx.subject, ctx.scope, asset_id, freshness=run.freshness, cache=run.cache
        )

    async def counts(run: RunSnapshot, source: Any) -> list[views.VisibleCounts]:
        ctx = run.context
        return await views.visible_counts(
            run.conn, ctx.subject, ctx.scope, source, freshness=run.freshness, cache=run.cache
        )

    async def test_asset(asset_id: str, request: Request, response: Response) -> dict[str, Any]:
        wanted = path_id(asset_id)
        if wanted is None:
            raise not_found()

        async def read(run: RunSnapshot) -> tuple[views.VisibleAsset | None, dict[str, Any]]:
            reads.seen.append(run.context)
            return await get_one(run, wanted), await probe(run.conn)

        found, seen = await read_in_run(request, response, read)
        if found is None:
            raise not_found()
        return {"asset": found, **seen}

    async def test_assets(
        request: Request, response: Response, source: str, limit: int = views.MAX_LIMIT
    ) -> dict[str, Any]:
        wanted = path_id(source)
        if wanted is None:
            raise not_found()

        async def read(run: RunSnapshot) -> dict[str, Any]:
            reads.seen.append(run.context)
            ctx = run.context
            listed = await views.visible_assets(
                run.conn,
                ctx.subject,
                ctx.scope,
                wanted,
                limit=limit,
                freshness=run.freshness,
                cache=run.cache,
            )
            await asyncio.sleep(0)  # let another request's run interleave here
            return {"assets": listed, "counts": await counts(run, wanted), **await probe(run.conn)}

        return await read_in_run(request, response, read)

    async def test_twice(
        asset_id: str, source: str, request: Request, response: Response
    ) -> dict[str, Any]:
        wanted, of = path_id(asset_id), path_id(source)
        if wanted is None or of is None:
            raise not_found()

        async def read(run: RunSnapshot) -> dict[str, Any]:
            reads.seen.append(run.context)
            first = {"asset": await get_one(run, wanted), "counts": await counts(run, of)}
            await reads.gate()
            second = {"asset": await get_one(run, wanted), "counts": await counts(run, of)}
            return {"first": first, "second": second, **await probe(run.conn)}

        return await read_in_run(request, response, read)

    async def test_raise(request: Request, response: Response) -> dict[str, Any]:
        async def read(run: RunSnapshot) -> dict[str, Any]:
            raise HTTPException(404, f"missing {CANARY}")

        return await read_in_run(request, response, read)

    app.add_api_route("/_test/asset/{asset_id}", test_asset, methods=["GET"])
    app.add_api_route(ASSETS, test_assets, methods=["GET"])
    app.add_api_route("/_test/twice/{asset_id}", test_twice, methods=["GET"])
    app.add_api_route(RAISE, test_raise, methods=["GET"])
