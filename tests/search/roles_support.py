"""Users of the secured OpenSearch with the roles of ``docs/opensearch-roles.json`` (M08-18), and
the flows of the platform that they run. Synthetic data only."""

from __future__ import annotations

import copy
import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final
from uuid import UUID, uuid4

import httpx

from brain.config import Settings
from brain.core import fetch_transport
from brain.search import index_job, index_purge, index_rebuild
from brain.search import index_mapping_policy as mapping
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_credential import SEARCH_PASSWORD_SECRET
from brain.search.search_readiness import search_checks
from brain.testing.fake_embedder import FakeEmbedder
from tests.search import query_support as q
from tests.search import rebuild_support, reindex_support
from tests.search.support import BOB, World, lines
from tests.search.test_secured_opensearch import Secured

ROLES_FILE: Final = Path(__file__).parents[2] / "docs" / "opensearch-roles.json"
DOCUMENTED_ALIAS: Final = "brain-documents"
SECURITY: Final = "/_plugins/_security/api"
Role = dict[str, Any]


def documented() -> dict[str, Role]:
    """The roles as an operator loads them."""
    found: dict[str, Role] = json.loads(ROLES_FILE.read_text())
    return found


def permissions(role: Role) -> list[tuple[str, str]]:
    """Every permission of ``role``, with the list that has it."""
    named = [("cluster_permissions", name) for name in role["cluster_permissions"]]
    for part in role["index_permissions"]:
        named += [("allowed_actions", name) for name in part["allowed_actions"]]
    return named


def without(role: Role, where: str, permission: str) -> Role:
    """``role`` less one permission."""
    found = copy.deepcopy(role)
    for part in [found] if where == "cluster_permissions" else found["index_permissions"]:
        part[where] = [name for name in part[where] if name != permission]
    assert len(permissions(found)) < len(permissions(role))
    return found


@dataclass
class Account:
    """One user of the node with one role."""

    secured: Secured
    name: str
    role: str
    password: str = field(repr=False)
    secrets_dir: Path

    def settings(self, world: World) -> Settings:
        return world.make_settings(
            **self.secured.values(search_username=self.name, secrets_dir=self.secrets_dir)
        )

    async def give(self, role: Role, alias: str) -> None:
        """Make ``role``, its patterns moved to ``alias``, all that this user may do."""
        moved = copy.deepcopy(role)
        for part in moved["index_permissions"]:
            part["index_patterns"] = [
                pattern.replace(DOCUMENTED_ALIAS, alias) for pattern in part["index_patterns"]
            ]
        answer = await self.secured.call("PUT", f"{SECURITY}/roles/{self.role}", moved)
        assert answer.status_code in (200, 201), answer.text

    async def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        """One request as this user; ``bytes`` are sent as the lines of a bulk body."""
        content = body if isinstance(body, bytes) else None
        headers = {} if content is None else {"Content-Type": "application/x-ndjson"}
        async with httpx.AsyncClient(
            base_url=self.secured.url,
            auth=(self.name, self.password),
            verify=fetch_transport.tls_context(self.secured.ca_file),
            trust_env=False,
            timeout=60,
        ) as client:
            return await client.request(
                method,
                path,
                content=content,
                json=None if content is not None else body,
                headers=headers,
            )


@asynccontextmanager
async def account(
    secured: Secured, alias: str, role: Role, directory: Path
) -> AsyncIterator[Account]:
    """A user with a random password and only ``role``, its patterns moved to ``alias``."""
    suffix = uuid4().hex[:12]
    names = f"t-role-{suffix}", f"t-user-{suffix}"
    secrets_dir = directory / suffix
    secrets_dir.mkdir()
    made = Account(secured, names[1], names[0], f"Pw-7{secrets.token_urlsafe(24)}", secrets_dir)
    (secrets_dir / SEARCH_PASSWORD_SECRET).write_text(made.password)
    user = {"password": made.password, "opendistro_security_roles": [made.role]}
    role_path, user_path = f"{SECURITY}/roles/{made.role}", f"{SECURITY}/internalusers/{made.name}"
    try:
        await made.give(role, alias)
        answer = await secured.call("PUT", user_path, user)
        assert answer.status_code == 201, answer.text
        shown = (await made.call("GET", "/_plugins/_security/authinfo")).json()
        assert (shown["user_name"], shown["roles"]) == (made.name, [made.role])
        yield made
    finally:
        for path in (user_path, role_path):
            await secured.call("DELETE", path)


def tapped(account: Account) -> q.Tapped:
    """A transport that trusts the stand-in and keeps what the node answered."""
    found = q.Tapped()
    context = fetch_transport.tls_context(account.secured.ca_file)
    found.inner = httpx.AsyncHTTPTransport(verify=context)
    return found


async def orphan(world: World, secured: Secured, index: str, asset: UUID) -> str:
    """A document of the source of ``asset`` that no ledger entry describes; its id."""
    found = await secured.call("GET", f"/{index}/_doc/{asset}:0")
    never = uuid4()
    path = f"/{index}/_doc/{never}:0"
    made = await secured.call("PUT", path, {**found.json()["_source"], "asset_id": str(never)})
    assert made.status_code == 201, made.text
    return path


async def index_flow(world: World, worker: Account, transport: q.Tapped | None = None) -> None:
    """All that the worker and ``rebuild_index`` do, as ``worker``, from no index and no alias."""
    world.settings = worker.settings(world)
    secured, embedder = worker.secured, FakeEmbedder()
    source = await world.source()
    kept, gone = [await world.add(source, name, lines(f"{name} words")) for name in ("a", "b")]
    await world.run(source, embedder, transport)
    assert await secured.count(world.alias) == 2

    await world.add(source, "a", lines("changed words", "more"), kind="changed")
    await world.run(source, embedder, transport)
    await world.grant(kept, (BOB,))
    await world.run(source, embedder, transport)
    await world.delete(source, "b")
    await world.run(source, embedder, transport)
    assert set(await world.entries()) == {kept}
    ((old, _),) = (await secured.call("GET", f"/_alias/{world.alias}")).json().items()
    assert len((await secured.call("GET", f"/{old}/_doc/{kept}:0")).json()["_source"]["vector"])
    assert (await secured.call("GET", f"/{old}/_doc/{gone}:0")).status_code == 404

    client = OpenSearchClient(world.settings, transport)
    abandoned = index_job.new_generation(world.env, embedder.space)
    try:
        await client.create_index(abandoned, mapping.index_body(embedder.space, 0), exists_ok=False)
        report = await index_rebuild.rebuild(
            world.env, embedder, client, lock_wait=5, grace=0, sleep=rebuild_support.no_sleep
        )
        assert (report.replaced, report.catch_up_failed) == ((old,), 0)
        listed = await secured.call("GET", f"/_cat/indices/{world.alias}*?format=json")
        assert [row["index"] for row in listed.json()] == [report.index]

        path = await orphan(world, secured, report.index, kept)
        await reindex_support.reindex(world, source, embedder, transport)
        assert (await secured.call("GET", path)).status_code == 404
        assert await secured.count(world.alias) == await indexed_chunks(world)
        checked = await index_rebuild.check(world.env, embedder, client)
        assert (checked.state, checked.index) == (index_rebuild.OK, report.index)
        await _purge(world, client, embedder, source, kept)
    finally:
        await client.aclose()


async def _purge(
    world: World, client: OpenSearchClient, embedder: FakeEmbedder, source: UUID, asset: UUID
) -> None:
    """What the purge command does to the index: an unused index and the documents of ``asset``."""
    space = embedder.space
    named = {
        "embeddings_endpoint": "http://127.0.0.1:9/never-called",
        "embeddings_model": space.model,
        "embeddings_model_version": space.version,
        "embeddings_dimension": space.dimension,
    }
    env = replace(world.env, settings=world.settings.model_copy(update=named))
    unused = index_job.new_generation(env, space)
    await client.create_index(unused, mapping.index_body(space, 0), exists_ok=False)
    async with world.connect() as conn:
        await conn.set_autocommit(True)
        assert await index_purge.purge_replaced(env, conn, client) == 1
        async with index_purge.source_documents(env, conn, client, source, "fake") as writer:
            assert writer is not None
            await index_purge.remove(writer, [asset])
    await client.refresh(world.alias)
    assert await client.count(world.alias) == 0


async def reset(world: World, secured: Secured) -> None:
    """The empty node and the empty catalog again."""
    listed = await secured.call("GET", f"/_cat/indices/{world.alias}*?format=json")
    for row in listed.json():
        await secured.call("DELETE", f"/{row['index']}")
    await world.execute("TRUNCATE sources CASCADE")


async def indexed_chunks(world: World) -> int:
    return sum(entry["chunks"] for entry in (await world.entries()).values())


async def search_flow(
    world: World, reader: Account, source: UUID, asset: UUID, transport: q.Tapped | None = None
) -> None:
    """The readiness check, and a search by words and by vector for the subject with a grant and
    for another, as ``reader``. ``asset`` is indexed with the text ``zebra crossing``."""
    world.settings = reader.settings(world)
    seen = transport or tapped(reader)
    embedder = FakeEmbedder()
    assert await search_checks(world.settings)["search"]()
    results = await q.find(world, "zebra", source, embedder=embedder, transport=seen)
    assert q.ids(results) == [asset]
    assert "zebra" in results.hits[0].passages[0].snippet
    assert len(seen.vector_searches) == 1
    assert len(seen.searches) == 2
    nothing = await q.find(world, "zebra", source, who=q.bob(), embedder=embedder)
    assert q.ids(nothing) == []
