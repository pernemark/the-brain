"""Run identity and scope intersection through every surface (M03-4 criterion 5; amendments M02-9 2,
M02-11 2). ``brain.api.run_identity.resolve`` with the fake identity adapters
(``brain.testing.fake_identity``) on real PostgreSQL; service identities through
``brain.core.service_identities``. Synthetic data only."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from brain.api.run_identity import RunContext, RunIdentityConfig, resolve
from brain.core import service_identities as si
from brain.core.catalog import sources
from brain.core.identity import Caller
from brain.permissions import evaluator
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from tests.api.run_support import build, connections_to
from tests.permissions.leak.corpus import OTHER_SOURCE_CANARY, Corpus
from tests.permissions.leak.harness import (
    EMPTY_ASSET,
    EMPTY_LIST,
    NEVER,
    AConn,
    assert_no_canary,
    every_surface,
)

pytestmark = pytest.mark.anyio
HOUR = timedelta(hours=1)


class Identities:
    """A run identity configuration over the corpus: alice maps to ``readers``, nobody else."""

    def __init__(self, url: str, corpus: Corpus) -> None:
        self.tokens = FakeAuthenticator()
        self.mapping = FakeMappingProvider(direct={"alice": [corpus.rig.principal("readers")]})
        self.config = RunIdentityConfig(self.tokens, self.mapping, connections_to(url))

    def bearer(self, kind: Any, identity: str) -> list[str]:
        return [f"Bearer {self.tokens.issue(kind, identity, HOUR)}"]

    async def run(self, kind: Any, identity: str, *requested: UUID) -> RunContext:
        header = [",".join(str(s) for s in requested)] if requested else []
        return await resolve(self.config, self.bearer(kind, identity), header)


async def new_service(conn: AConn, corpus: Corpus, source_ids: list[UUID]) -> str:
    name = f"svc-{uuid4().hex[:12]}"
    await si.upsert(conn, name)
    await si.set_principals(conn, name, [corpus.rig.principal("admins")])
    await si.set_sources(conn, name, source_ids)
    return name


async def new_source(conn: AConn) -> UUID:
    made = await sources.upsert(conn, name=f"src-{uuid4()}", connector_type="fake")
    return made.id


async def disable(conn: AConn, source_id: UUID) -> None:
    await conn.execute("UPDATE sources SET enabled = false WHERE id = %s", (source_id,))


async def surfaces(conn: AConn, corpus: Corpus, ctx: RunContext) -> dict[str, str]:
    return await every_surface(conn, corpus, ctx.subject, ctx.scope)


def all_empty(outputs: dict[str, str]) -> bool:
    return all(
        text == (EMPTY_ASSET if key.startswith("get:") else EMPTY_LIST)
        for key, text in outputs.items()
    )


def summary(ctx: RunContext) -> tuple[Any, ...]:
    return (ctx.subject, ctx.scope, ctx.warnings)


async def test_a_service_with_an_empty_source_set_sees_nothing(
    leak_url: str, conn: AConn, corpus: Corpus
) -> None:
    ids = Identities(leak_url, corpus)
    name = await new_service(conn, corpus, [])
    ctx = await ids.run("service", name)
    assert ctx.scope.sources == frozenset()
    assert all_empty(await surfaces(conn, corpus, ctx))
    # Requesting the corpus source changes nothing but the warning.
    asked = await ids.run("service", name, corpus.source)
    assert asked.scope.sources == frozenset()
    assert asked.warnings == ("scope_incomplete",)
    assert all_empty(await surfaces(conn, corpus, asked))


async def test_a_user_asking_for_sources_outside_the_entitlement_sees_nothing_of_them(
    leak_url: str, conn: AConn, corpus: Corpus
) -> None:
    ids = Identities(leak_url, corpus)
    await disable(conn, corpus.other.source_id)
    off = await ids.run("user", "alice", corpus.other.source_id)
    never = await ids.run("user", "alice", NEVER)
    assert summary(off) == summary(never)
    assert off.scope.sources == frozenset()
    assert off.warnings == ("scope_incomplete",)
    off_out, never_out = await surfaces(conn, corpus, off), await surfaces(conn, corpus, never)
    assert off_out == never_out
    assert all_empty(off_out)


async def test_mapped_principals_with_dropped_sources_answer_identically(
    leak_url: str, conn: AConn, corpus: Corpus
) -> None:
    ids = Identities(leak_url, corpus)
    unentitled = await new_source(conn)  # enabled, but not in the service's set
    await disable(conn, corpus.other.source_id)
    name = await new_service(conn, corpus, [corpus.source, corpus.other.source_id])
    runs = {
        "disabled": await ids.run("service", name, corpus.source, corpus.other.source_id),
        "unentitled": await ids.run("service", name, corpus.source, unentitled),
        "never": await ids.run("service", name, corpus.source, NEVER),
    }
    for ctx in runs.values():
        assert ctx.scope.sources == {corpus.source}
        assert ctx.scope.narrowed
        assert ctx.warnings == ("scope_incomplete",)
    assert len({summary(ctx) for ctx in runs.values()}) == 1
    outputs = [await surfaces(conn, corpus, ctx) for ctx in runs.values()]
    assert outputs[0] == outputs[1] == outputs[2]
    assert_no_canary("\n".join(outputs[0].values()), corpus.invisible_canaries("indexer"))
    for planned_asset in corpus.visible("indexer"):
        assert planned_asset.canary in outputs[0]["list:main"]
    # A user: a disabled source and an id that never existed, the same way.
    user_runs = [
        await ids.run("user", "alice", corpus.source, corpus.other.source_id),
        await ids.run("user", "alice", corpus.source, NEVER),
    ]
    assert summary(user_runs[0]) == summary(user_runs[1])
    user_out = [await surfaces(conn, corpus, ctx) for ctx in user_runs]
    assert user_out[0] == user_out[1]
    assert_no_canary("\n".join(user_out[0].values()), corpus.invisible_canaries("alice"))
    for planned_asset in corpus.visible("alice"):
        assert planned_asset.canary in user_out[0]["list:main"]


async def test_an_empty_mapping_gives_an_empty_scope_and_nothing(
    leak_url: str, conn: AConn, corpus: Corpus
) -> None:
    ids = Identities(leak_url, corpus)
    ctx = await ids.run("user", "nobody")
    assert ctx.scope.sources == frozenset()
    assert ctx.scope.principals == frozenset()
    assert ctx.subject.principals == {ctx.subject.own_principal}
    outputs = await surfaces(conn, corpus, ctx)
    assert all_empty(outputs)  # the public asset a3 included
    assert_no_canary("\n".join(outputs.values()), corpus.invisible_canaries("bob"))


async def test_an_unavailable_mapping_provider_gives_503_and_no_run(
    leak_url: str, corpus: Corpus
) -> None:
    ids = Identities(leak_url, corpus)
    ids.mapping.fail()
    with pytest.raises(HTTPException) as raised:
        await ids.run("user", "alice")
    assert raised.value.status_code == 503
    assert raised.value.detail == "unavailable"


async def test_spoofed_identity_headers_change_nothing(
    leak_url: str, conn: AConn, corpus: Corpus
) -> None:
    mapping = FakeMappingProvider(
        direct={
            "alice": [corpus.rig.principal("readers")],
            "bob": [corpus.rig.principal("editors")],
        }
    )
    harness = build(leak_url, mapping=mapping)
    spoof = {"X-Brain-Identity": "alice", "X-Brain-Service": "indexer", "X-Forwarded-User": "alice"}
    response = await harness.get(
        harness.user_token("bob"), sources=str(corpus.source), headers=spoof
    )
    assert response.status_code == 200
    ctx = harness.seen[-1]
    assert ctx.subject.identity == "bob"
    outputs = await surfaces(conn, corpus, ctx)
    assert_no_canary("\n".join(outputs.values()), corpus.invisible_canaries("bob"))
    for planned_asset in corpus.visible("bob"):
        assert planned_asset.canary in outputs["list:main"]
    seen = len(harness.seen)
    refused = await harness.get(None, headers=spoof)
    assert refused.status_code == 401
    assert len(harness.seen) == seen


# --- amendment M02-9 2: disabled and deleted sources in a service's stored set ------------------


async def test_disabled_and_deleted_stored_sources_answer_like_sources_that_never_existed(
    leak_url: str, conn: AConn, corpus: Corpus
) -> None:
    ids = Identities(leak_url, corpus)
    gone = await new_source(conn)
    name = await new_service(conn, corpus, [corpus.source, corpus.other.source_id, gone])
    assert (await si.load(conn, name)).sources == {corpus.source, corpus.other.source_id, gone}
    await disable(conn, corpus.other.source_id)
    await conn.execute("DELETE FROM sources WHERE id = %s", (gone,))

    whole = await ids.run("service", name)
    assert whole.scope.sources == {corpus.source}
    assert whole.warnings == ()
    whole_out = await surfaces(conn, corpus, whole)
    assert_no_canary("\n".join(whole_out.values()), [OTHER_SOURCE_CANARY])
    assert whole_out["list:other"] == whole_out["list:never"] == EMPTY_LIST
    assert whole_out["counts:other"] == whole_out["counts:never"] == EMPTY_LIST

    runs = [
        await ids.run("service", name, corpus.other.source_id),
        await ids.run("service", name, gone),
        await ids.run("service", name, NEVER),
    ]
    assert len({summary(ctx) for ctx in runs}) == 1
    outputs = [await surfaces(conn, corpus, ctx) for ctx in runs]
    assert outputs[0] == outputs[1] == outputs[2]
    assert all_empty(outputs[0])
    for text in (str(summary(ctx)) for ctx in runs):
        assert str(corpus.other.source_id) not in text
        assert str(gone) not in text


# --- amendment M02-11 2: a refusal carries no context ------------------------------------------


def forged_caller(kind: str, identity: str) -> Caller:
    """A Caller that skipped validation, as if the authenticator let it through."""
    caller = object.__new__(Caller)
    object.__setattr__(caller, "kind", kind)
    object.__setattr__(caller, "identity", identity)
    object.__setattr__(caller, "expires_at", datetime.now(UTC) + HOUR)
    return caller


class RaisingAuthenticator:
    async def authenticate(self, credentials: str) -> Caller:
        raise RuntimeError("authenticator down")


class ForgingAuthenticator:
    def __init__(self, caller: Caller) -> None:
        self.caller = caller

    async def authenticate(self, credentials: str) -> Caller:
        return self.caller


async def raising(*args: Any, **kwargs: Any) -> Any:
    raise RuntimeError("store down")


Refusal = Callable[[Identities, AConn, Corpus, pytest.MonkeyPatch], Awaitable[RunContext]]


async def failing_authenticator(
    ids: Identities, conn: AConn, corpus: Corpus, mp: pytest.MonkeyPatch
) -> RunContext:
    config = RunIdentityConfig(RaisingAuthenticator(), ids.mapping, ids.config.connections)
    return await resolve(config, ["Bearer any-token"], [])


async def refused_user_id(
    ids: Identities, conn: AConn, corpus: Corpus, mp: pytest.MonkeyPatch
) -> RunContext:
    forged = ForgingAuthenticator(forged_caller("user", "ali ce"))
    config = RunIdentityConfig(forged, ids.mapping, ids.config.connections)
    return await resolve(config, ["Bearer any-token"], [])


async def unknown_service(
    ids: Identities, conn: AConn, corpus: Corpus, mp: pytest.MonkeyPatch
) -> RunContext:
    return await ids.run("service", "ghost")


async def malformed_sources(
    ids: Identities, conn: AConn, corpus: Corpus, mp: pytest.MonkeyPatch
) -> RunContext:
    return await resolve(ids.config, ids.bearer("user", "alice"), ["not-a-uuid"])


async def failing_mapping(
    ids: Identities, conn: AConn, corpus: Corpus, mp: pytest.MonkeyPatch
) -> RunContext:
    ids.mapping.fail()
    return await ids.run("user", "alice")


async def failing_load(
    ids: Identities, conn: AConn, corpus: Corpus, mp: pytest.MonkeyPatch
) -> RunContext:
    name = await new_service(conn, corpus, [corpus.source])
    mp.setattr(si, "load", raising)
    return await ids.run("service", name)


async def failing_service_entitlement(
    ids: Identities, conn: AConn, corpus: Corpus, mp: pytest.MonkeyPatch
) -> RunContext:
    name = await new_service(conn, corpus, [corpus.source])
    mp.setattr(evaluator, "service_entitlement", raising)
    return await ids.run("service", name)


async def failing_user_entitlement(
    ids: Identities, conn: AConn, corpus: Corpus, mp: pytest.MonkeyPatch
) -> RunContext:
    mp.setattr(evaluator, "user_entitlement", raising)
    return await ids.run("user", "alice")


REFUSALS: list[tuple[Refusal, int]] = [
    (failing_authenticator, 401),
    (refused_user_id, 401),
    (unknown_service, 403),
    (malformed_sources, 400),
    (failing_mapping, 503),
    (failing_load, 503),
    (failing_service_entitlement, 503),
    (failing_user_entitlement, 503),
]


@pytest.mark.parametrize(("refusal", "status"), REFUSALS, ids=[r[0].__name__ for r in REFUSALS])
async def test_every_refusal_leaves_no_cause_and_no_context(
    leak_url: str,
    conn: AConn,
    corpus: Corpus,
    monkeypatch: pytest.MonkeyPatch,
    refusal: Refusal,
    status: int,
) -> None:
    ids = Identities(leak_url, corpus)
    with pytest.raises(HTTPException) as raised:
        await refusal(ids, conn, corpus, monkeypatch)
    assert raised.value.status_code == status
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
