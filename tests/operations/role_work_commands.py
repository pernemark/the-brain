"""The work of the commands' two roles, ``operator`` and ``purge`` (M12-36 criteria 3 and 4). Each
command runs through its own ``main``, with the settings of a process. Synthetic data only."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg

from brain.core import connector_api, content_check, operator_requests
from brain.core.connector_api import Source
from brain.core.content_store import object_key
from brain.core.s3_content_store import S3ContentStore
from brain.operations import (
    decisions,
    gaps,
    operator_identity,
    purge,
    retire,
    revisions,
    service_identity,
)
from brain.operations.database_grants_policy import Role
from brain.testing import services
from brain.testing.fake_connector import FakeBackend
from brain.worker import onboard, rebuild_index, reindex
from tests.core.operator_request_support import put
from tests.core.retired_support import HOLD_SRC
from tests.operations.onboard_support import DeskConnector, toml
from tests.operations.purge_support import CANARY, bucket_of_its_own, purge_world
from tests.operations.role_work import Place, Work, object_store
from tests.operations.runner_support import BUCKET, CHECK, PURGE, Site, repair
from tests.operations.unconfirmed_support import insert
from tests.search.code_support import SPOOL_DIR, CodeWorld
from tests.search.support import World
from tests.worker.support import database_fields, restored_logging, store_secrets

Main = Callable[[Sequence[str]], int]


@contextmanager
def process_environment(fields: Mapping[str, Any]) -> Iterator[None]:
    """The variables of a process with these settings, and no other setting."""
    before = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("BRAIN_")]:
        if not name.startswith("BRAIN_TEST_"):
            del os.environ[name]
    os.environ.update({f"BRAIN_{name.upper()}": str(value) for name, value in fields.items()})
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(before)


async def command(main: Main, *argv: str, code: int = 0) -> str:
    """What the command prints. It runs in a thread: it has an event loop of its own."""
    out, err = io.StringIO(), io.StringIO()
    with restored_logging(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        found = await asyncio.to_thread(main, argv)
    assert found == code, (argv, found, out.getvalue(), err.getvalue())
    return out.getvalue()


async def fields_of(main: Main, *argv: str) -> dict[str, Any]:
    found = json.loads((await command(main, *argv, "--json")).splitlines()[-1])
    assert isinstance(found, dict)
    return found


def connector_asking_what_is_known(name: str) -> tuple[FakeBackend, DeskConnector]:
    """A connector of a type of its own that reads the known items of its source, as the ones of
    the platform do."""
    backend = FakeBackend()
    connector = DeskConnector(backend, name)

    async def ask(source: Source) -> None:
        for item in await source.known.live_after(None, 10):
            assert item.source_revision is not None
            assert item.change_key is not None
            assert item.evidence_digest is not None
        await source.known.lookup(["known"])

    connector.hook = ask
    connector_api.register(name, lambda: connector)
    return backend, connector


@asynccontextmanager
async def operator_work(place: Place) -> AsyncIterator[Work]:
    """Every command of a person, once: onboard, operator identity, retire, gaps, reindex and
    rebuild index."""
    kind = f"work{uuid4().hex[:8]}"
    backend, _ = connector_asking_what_is_known(kind)
    backend.add("item", "docs/item.txt", b"text", principals=[f"{kind}:group/g"])
    stack = contextlib.ExitStack()
    _, bucket = stack.enter_context(bucket_of_its_own())
    world = World(place.url)
    world.store = S3ContentStore(  # type: ignore[assignment]
        place.settings(Role.WORKER, **object_store(bucket)), world.connect
    )
    source = await world.source()
    ((name,),) = await world.rows("SELECT name FROM sources WHERE id = %s", source)
    collection = await world.collection(source)
    ((external,),) = await world.rows("SELECT external_id FROM collections")
    await world.add(source, "known", collection=collection)
    await world.add(source, "failed", collection=collection, link="failed")
    secrets = place.tmp / "operator-secrets"
    fields = {
        **database_fields(place.as_role(Role.OPERATOR), secrets),
        "operator_identities": '["operator"]',
        "search_url": world.url,
        "search_index": world.alias,
        "search_index_replicas": 0,
        **object_store(bucket),
    }
    store_secrets(
        secrets,
        services.require(services.S3_ACCESS_KEY),
        services.require(services.S3_SECRET_KEY),
    )
    (secrets / "synthetic_token").write_text("synthetic-value\n")

    def onboarding(argv: Sequence[str]) -> int:
        return onboard.main(argv, connectors=())

    def definition(title: str, **config: str) -> str:
        path = place.tmp / f"{uuid4().hex}.toml"
        listed = {"name": title, "connector_type": kind, "config": config}
        path.write_text("".join(f"{key} = {toml(value)}\n" for key, value in listed.items()))
        return str(path)

    async def onboarded() -> None:
        title = f"wiki-{uuid4().hex}"
        config = {"credential_ref": "synthetic_token"}
        added = await fields_of(onboarding, "add", definition(title, **config))
        bind = ("bind", title, "--secret", "synthetic_token", "--digest")
        await command(onboarding, *bind, str(added["digest"]))
        updated = await fields_of(
            onboarding, "update", title, definition(title, page="2", **config)
        )
        await command(onboarding, *bind, str(updated["digest"]))
        await fields_of(onboarding, "show", title)
        # Its known items, as a job of the source would have made them.
        other = await world.rows("SELECT id FROM sources WHERE name = %s", title)
        await world.add(other[0][0], "known")
        assert (await fields_of(onboarding, "dry-run", title))["passed"] is True
        await command(onboarding, "enable", title)
        await about_to_undo(other[0][0])
        assert (await fields_of(onboarding, "disable", title))["changed"] is True
        ((on,),) = await world.rows("SELECT enabled FROM sources WHERE name = %s", title)
        assert on is False
        await command(onboarding, "unbind", title)

    async def about_to_undo(source_id: Any = None) -> None:
        """A request that a switching off ends: without one nothing is written (M13-38)."""
        about = {} if source_id is None else {"source_id": source_id}
        async with world.connect() as owner:
            await put(owner, "queued", steps=[{"action": "enable"}], **about)

    async def unconfirmed() -> None:
        """A source that a client added (M13-28): shown with what to look at, and confirmed."""
        title = f"client-{uuid4().hex}"
        async with await psycopg.AsyncConnection.connect(place.url, autocommit=True) as conn:
            await insert(conn, title, kind, {"page": "1"})
        shown = await fields_of(onboarding, "show", title)
        assert shown["unconfirmed"] is True
        given = ("--digest", str(shown["digest"]))
        assert (await fields_of(onboarding, "dry-run", title, *given))["passed"] is True
        await command(onboarding, "enable", title, *given)
        assert "unconfirmed" not in await fields_of(onboarding, "show", title)

    async def reading_identity(source_name: str) -> None:
        """The commands for a service identity that reads content (M12-85)."""
        reader = f"reader-{uuid4().hex[:8]}"
        command_of = service_identity.main
        await command(command_of, "add", reader)
        await command(command_of, "set-sources", reader, "--source", source_name)
        await command(command_of, "set-principals", reader, "--principal", "fake:group/a")
        digest = (await fields_of(command_of, "show", reader))["digest"]
        await command(command_of, "enable", reader, "--expected", str(digest))
        await command(command_of, "list")
        await command(command_of, "set-principals", reader)
        await command(command_of, "set-sources", reader)
        await command(command_of, "disable", reader)

    async def work() -> None:
        await onboarded()
        await unconfirmed()
        identity = operator_identity.main
        # A round without a right of `disable` leaves it off (M13-38).
        await world.rows("UPDATE service_identities SET enabled = true RETURNING 1")
        await command(identity, "add", "operator")
        await about_to_undo()
        await command(identity, "disable", "operator")
        await command(identity, "enable", "operator")
        await command(identity, "show", "operator")
        await reading_identity(name)
        await command(decisions.main, "save")
        for step in ("retire", "show", "reinstate"):
            await command(retire.main, step, name, external)
        await command(retire.main, "list", name)
        await command(revisions.main, "count", "--source", name, "--item", "known")
        report = json.loads(await command(gaps.main, name, "--json"))
        (shown,) = (s for s in report["sources"] if s["name"] == name)
        assert "failed" in str(shown)
        await command(reindex.main, "--source", name)
        await world.run(source)  # the worker's own part, as the owner
        await world.rows(
            "UPDATE search_index_entries SET indexed_at = now() - interval '1 day' RETURNING 1"
        )
        await command(rebuild_index.main, "rebuild", "--grace-seconds", "0")
        await world.refresh()
        await command(rebuild_index.main, "check")
        await restored()

    async def restored() -> None:
        """The queue of a restored database is emptied (M13-21)."""
        async with world.connect() as owner:
            await put(owner, "queued", performer="runner", steps=[{"action": "purge"}])
        async with await psycopg.AsyncConnection.connect(
            place.as_role(Role.OPERATOR), autocommit=True
        ) as conn:
            assert await operator_requests.abandon_queued(conn) >= 1

    try:
        with process_environment(fields):
            yield work
    finally:
        await world.drop_indexes()
        stack.close()


@asynccontextmanager
async def purge_work(place: Place) -> AsyncIterator[Work]:
    """The purge of a deleted item, a retired collection and a removed source from every store, its
    record, and the bucket check; then what an operator asks of the request runner (M13-22)."""
    spool = services.require(SPOOL_DIR)
    code_directory = place.tmp / "code"
    code_directory.mkdir()
    more = {
        "zoekt_url": services.require(services.ZOEKT_URL).rstrip("/"),
        "zoekt_spool_dir": spool,
        "git_mirror_dir": code_directory / "mirrors",
    }
    async with purge_world(place.url, place.tmp, **more) as world:
        code = CodeWorld(place.url, code_directory, Path(spool))
        code.store = world.env.store  # type: ignore[assignment]
        secrets = place.tmp / "purge-secrets"
        fields = {**world.fields, **database_fields(place.as_role(Role.PURGE), secrets)}
        store_secrets(
            secrets,
            services.require(services.S3_ACCESS_KEY),
            services.require(services.S3_SECRET_KEY),
        )

        async def seeded() -> None:
            await world.rows(
                "UPDATE sources SET enabled = true, removed_at = NULL WHERE name = 'other-src'"
            )
            await world.rows("UPDATE collections SET retired_at = NULL")
            mark = uuid4().hex[:8]
            world.put_canary(f"gone-{mark}")
            world.put_canary(f"held-{mark}", collection="A")
            world.put(
                f"kept-{mark}", f"[a link](https://docs.example.org/docs/{CANARY}-gone-{mark}.md)"
            )
            world.put(f"other-{mark}", "text of the other source", other=True)
            await world.settle()
            world.hold.rig.backend.delete(f"gone-{mark}")
            await world.hold.rig.sync()
            await world.rows("UPDATE collections SET retired_at = now() WHERE external_id = 'A'")
            await world.remove_source(other=True)

        async def repository(*, enabled: bool) -> None:
            source = await code.source()
            await code.repository(source, 1, {b"kept.txt": b"kept", b"gone.txt": b"gone"})
            await code.index(source)
            await code.delete(source, 1, b"gone.txt")
            if not enabled:
                await code.execute("UPDATE sources SET enabled = false WHERE id = %s", source)

        async def work() -> None:
            await seeded()
            await repository(enabled=True)
            await repository(enabled=False)
            await world.expire()
            await command(purge.main, "--dry-run")
            found = json.loads(await command(purge.main, "--json"))
            assert found["deleted"] >= 2, found
            assert found["retired"] >= 1, found
            assert found["removed"] >= 1, found
            # Each is asked to be removed, and its last manifest goes with the rows of its files.
            assert found["repositories"] >= 2, found
            manifests = (
                "SELECT 1 FROM code_index_snapshots UNION ALL SELECT 1 FROM code_index_files"
            )
            assert await world.rows(manifests) == []
            stray = uuid4().bytes
            key = object_key(hashlib.sha256(stray).hexdigest())
            world.client.put_object(Bucket=world.bucket, Key=key, Body=stray)
            await world.rows(
                "INSERT INTO content_objects (content_hash, size, media_type, stored_at) "
                "VALUES (%s, 1, 'text/plain', now() - interval '2 days')",
                hashlib.sha256(stray + b"lost").hexdigest(),
            )
            checked = json.loads(await command(content_check.main, "--json"))
            # More than one after a run that was refused half-way (``role_minimum``).
            assert checked["adopted"] >= 1, checked
            assert checked["lost_unused"] >= 1, checked
            ledger = "SELECT content_hash FROM content_objects WHERE content_hash = ANY(%s)"
            wanted = [hashlib.sha256(each).hexdigest() for each in (stray, stray + b"lost")]
            assert await world.rows(ledger, wanted) == [(wanted[0],)]
            await earlier()
            await requested()

        async def earlier() -> None:
            """An earlier revision is counted and removed (M12-111), with everything that can
            point at one: extraction, relationship and code index rows."""
            mark = uuid4().hex[:8]
            item = f"changed-{mark}"
            link = f"[a link](https://docs.example.org/docs/kept-{mark}.md)"
            world.put(f"kept-{mark}", "kept")
            world.put(item, f"The first text of {mark}.\n\n{link}\n")
            await world.settle()
            world.put(item, f"The second text of {mark}.\n")
            await world.settle()
            await world.expire()
            of = ("--source", HOLD_SRC, "--item", item, "--json")
            listed = json.loads(await command(revisions.main, "count", *of))
            removal = ("remove", *of, "--all-earlier", "--expected", listed["digest"])
            done = json.loads(await command(revisions.main, *removal))
            assert (len(done["removed"]), done["unfinished"]) == (1, []), done
            counted.update(source=str(world.source()), item=item)

        counted: dict[str, str] = {}

        async def requested() -> None:
            """Each action, and one that is refused."""
            site = Site(place.url, place.as_role(Role.PURGE), secrets, fields)
            await site.identities()
            await site.counted()
            (refused,) = await site.carried(await site.ask(PURGE, needs_person=False))
            assert refused.failed_code == "not_confirmed"
            asked = [await site.ask(step) for step in (PURGE, CHECK, repair(), BUCKET)]
            asked.append(
                await site.ask({"action": "count_revisions", **counted}, needs_person=False)
            )
            again = {"revisions": None, "expected_digest": "0" * 64}
            asked.append(await site.ask({"action": "remove_revisions", **counted, **again}))
            for found in await site.carried(*asked):
                assert found.state == "done", found.result

        try:
            with process_environment(fields):
                yield work
        finally:
            await code.remove_shards()
