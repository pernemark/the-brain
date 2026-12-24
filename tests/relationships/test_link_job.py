"""M09-8 criteria 3, 4, 6, 7, 9: parsing, recording, refusals and level triggering, against real
PostgreSQL, with the real extract job. Synthetic content only."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.config import Settings
from brain.core.engine_env import Env
from brain.permissions import collection_states
from brain.references import MAX_SQL_BYTES, Parsed, text_scan
from brain.relationships import (
    link_job,
    link_parse,
    link_store,
    link_targets,
    store,
    vocabulary_policy,
)
from brain.relationships.claims import RevisionRef
from brain.testing import services
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.postgres import temporary_database
from brain.worker import registry
from tests.relationships.link_world import HTML, MARKDOWN, SQL, XML, YAML, LinkWorld, line
from tests.relationships.support import claim

POM = """<project>
  <groupId>org.example</groupId>
  <artifactId>{artifact}</artifactId>
  <version>1.0</version>
  {rest}
</project>
"""
PARENT = """<parent>
    <groupId>org.example</groupId><artifactId>root</artifactId><version>1.0</version>
  </parent>"""


pytestmark = pytest.mark.anyio


@pytest.fixture
def world() -> Iterator[LinkWorld]:
    with temporary_database(services.database_url()) as url:
        yield LinkWorld(url)


async def test_a_repository_gives_exactly_its_relationships(world: LinkWorld) -> None:
    jira = await world.connector("jira")
    await world.collection(jira, "ABC")
    repo = await world.connector()
    modules = "<modules><module>core</module><module>app</module></modules>"
    root, _ = await world.page(
        repo, "org/repo/pom.xml", POM.format(artifact="root", rest=modules), media_type=XML
    )
    app_rest = (
        PARENT + "\n<dependencies><dependency><groupId>org.example</groupId>"
        "<artifactId>core</artifactId><version>1.0</version></dependency></dependencies>"
    )
    app, _ = await world.page(
        repo, "org/repo/app/pom.xml", POM.format(artifact="app", rest=app_rest), media_type=XML
    )
    readme, _ = await world.page(
        repo,
        "org/repo/README.md",
        "See https://example.org/x and [docs](docs/b.md).\n\nCode in `src/x.py` for ABC-12.\n",
        media_type=MARKDOWN,
    )
    await world.sync(repo)

    def edge(predicate: str, key: str, q: str | None, at: str, method: str) -> tuple[Any, ...]:
        return (predicate, key, q, at, method, "explicit")

    assert await world.edges(readme) == {
        edge("links_to", "url:https://example.org/x", None, line(1), "link"),
        edge("links_to", "loc:org/repo/docs/b.md", None, line(1), "link"),
        edge("links_to", "path:src/x.py", None, line(3), "link"),
        edge("mentions", "issue:ABC-12", None, line(3), "issue_key"),
    }
    assert await world.edges(root) == {
        edge("defines", "maven:org.example:root", "1.0", line(3), "maven_pom"),
        edge("has_module", "path:org/repo/core/pom.xml", None, line(5), "maven_pom"),
        edge("has_module", "path:org/repo/app/pom.xml", None, line(5), "maven_pom"),
    }
    assert await world.edges(app) == {
        edge("defines", "maven:org.example:app", "1.0", line(3), "maven_pom"),
        edge("has_parent", "maven:org.example:root", "1.0", line(5, 7), "maven_pom"),
        edge("depends_on", "maven:org.example:core", "1.0", line(8), "maven_pom"),
    }
    assert await world.target(app, "maven:org.example:root") == root
    assert await world.target(root, "path:org/repo/app/pom.xml") == app


async def test_without_a_tracker_an_issue_key_is_text(world: LinkWorld) -> None:
    repo = await world.connector()
    page, _ = await world.page(repo, "org/repo/a.txt", "see ABC-12\n")
    await world.sync(repo)
    assert await world.edges(page) == set()


async def test_openapi_and_migrations(world: LinkWorld) -> None:
    repo = await world.connector()
    api, _ = await world.page(
        repo,
        "org/repo/api.yaml",
        "openapi: 3.0.0\n"
        "paths:\n"
        "  /a:\n"
        "    get:\n"
        "      responses:\n"
        "        '200':\n"
        "          $ref: '#/components/responses/R'\n"
        "        '404':\n"
        "          $ref: 'other.yaml#/components/responses/N'\n",
        media_type=YAML,
    )
    create, _ = await world.page(
        repo,
        "org/repo/db/1.sql",
        "CREATE TABLE parent (id int PRIMARY KEY);\n"
        "CREATE TABLE child (p int REFERENCES parent (id));\n",
        media_type=SQL,
    )
    await world.sync(repo)

    def edge(
        predicate: str, key: str, at: str, method: str, q: str | None = None
    ) -> tuple[Any, ...]:
        return (predicate, key, q, at, method, "explicit")

    ref = "openapi:org/repo/{}#/components/responses/{}"
    assert await world.edges(api) == {
        edge("defines", "api:GET /a", line(4, 9), "openapi"),
        edge("uses", ref.format("api.yaml", "R"), line(7), "openapi"),
        edge("uses", ref.format("other.yaml", "N"), line(9), "openapi"),
    }
    sql = "sql_migration"
    assert await world.edges(create) == {
        edge("defines", "sql:public.parent", line(1), sql),
        edge("defines", "sql:public.parent.id", line(1), sql, "INT"),
        edge("defines", "sql:public.child", line(2), sql),
        edge("defines", "sql:public.child.p", line(2), sql, "INT"),
        edge("depends_on", "sql:public.parent", line(2), sql),
        edge("uses", "sql:public.parent.id", line(2), sql),
    }


async def test_html_links_come_from_raw_source(world: LinkWorld) -> None:
    web = await world.connector("web")
    body = (
        "<html><body>\n"
        '<p><a href="other.html">o</a> <a href="https://example.org/x">x</a></p>\n'
        "\n"
        '<p><a href="p?a=1&amp;b=2">q</a> <a href="r?c=3&#38;d=4">r</a></p>\n'
        '<p><a href="a&NewLine;b">bad</a></p>\n'
        "</body></html>\n"
    )
    page, _ = await world.page(
        web,
        "example.org/docs",
        body,
        media_type=HTML,
        url="https://example.org/docs/",
    )
    await world.sync(web)
    got = {(row[1], row[3]) for row in await world.edges(page)}
    assert got == {
        ("url:https://example.org/docs/other.html", line(1, 2)),
        ("url:https://example.org/x", line(1, 2)),
        ("url:https://example.org/docs/p?a=1&b=2", line(4, 6)),
        ("url:https://example.org/docs/r?c=3&d=4", line(4, 6)),
    }


@pytest.mark.parametrize("extraction", ["no_extractor", "failed"])
async def test_a_revision_without_a_document_keeps_its_file_parser(
    world: LinkWorld, extraction: str
) -> None:
    repo = await world.connector()
    content = POM.format(artifact="root", rest="")
    if extraction == "failed":
        page, revision = await world.page(repo, "org/repo/pom.xml", content, media_type=XML)
        await world.extract(repo)
        await world.execute(
            "UPDATE revision_extractions SET outcome = 'failed', extraction_id = "
            "(SELECT id FROM extractions LIMIT 1) WHERE revision_id = %s",
            revision,
        )
        await world.link(repo)
    else:
        page, revision = await world.page(
            repo, "org/repo/pom.xml", content, media_type="application/x-unknown"
        )
        await world.sync(repo)
    assert await world.keys(page) == {"maven:org.example:root"}


async def test_refused_files_are_records(world: LinkWorld) -> None:
    repo = await world.connector()
    dtd, dtd_rev = await world.page(
        repo, "org/repo/pom.xml", "<!DOCTYPE project []><project/>", media_type=XML
    )
    plain, plain_rev = await world.page(repo, "org/repo/x.yaml", "a: 1\n", media_type=YAML)
    big_text = "-- " + "x" * MAX_SQL_BYTES + "\n"
    big, big_rev = await world.page(repo, "org/repo/big.sql", big_text, media_type=SQL)
    odd, odd_rev = await world.page(repo, "org/repo/a:b/pom.xml", "<project/>", media_type=XML)
    await world.extract(repo)
    world.store.gets.clear()
    await world.link(repo)
    for revision, parser, reason in (
        (dtd_rev, "maven", "dtd"),
        (plain_rev, "openapi", "not_openapi"),
        (big_rev, "sql", "too_large"),
        (odd_rev, "maven", "path"),
    ):
        record = await world.parses(revision)
        assert record is not None
        assert record[:2] == (parser, reason)
    assert await world.keys(dtd) | await world.keys(plain) == set()
    assert await world.keys(big) | await world.keys(odd) == set()
    # Only the two bounded-and-valid files were read as source bytes.
    hashes = {hashlib.sha256(t).hexdigest() for t in (big_text.encode(), b"<project/>")}
    assert not hashes & set(world.store.gets)


async def test_claims_over_the_bound_are_cut(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vocabulary_policy, "MAX_CLAIMS", 3)
    repo = await world.connector()
    rest = "<modules><module>m</module></modules>"
    page, _ = await world.page(
        repo, "org/repo/pom.xml", POM.format(artifact="root", rest=rest), media_type=XML
    )
    await world.page(
        repo,
        "org/repo/pom.xml",
        POM.format(
            artifact="root",
            rest=rest + "\n<url>https://example.org/1 https://example.org/2</url>",
        ),
        media_type=XML,
    )
    await world.sync(repo)
    assert await world.keys(page) == {
        "maven:org.example:root",
        "path:org/repo/m/pom.xml",
        "url:https://example.org/1",
    }
    ((truncated,),) = await world.rows("SELECT truncated FROM relationship_links")
    assert truncated


async def test_parsers_run_off_the_event_loop(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    await world.page(repo, "org/repo/pom.xml", "<project/>", media_type=XML)
    await world.extract(repo)
    ticks: list[float] = []
    during: list[int] = []

    def slow(data: bytes, *, path: str) -> Parsed:
        before = len(ticks)
        time.sleep(0.3)
        during.append(len(ticks) - before)
        return Parsed(())

    async def tick() -> None:
        while True:
            ticks.append(time.monotonic())
            await asyncio.sleep(0.01)

    monkeypatch.setattr(link_parse, "parse_pom", slow)
    ticker = asyncio.create_task(tick())
    try:
        await world.link(repo)
    finally:
        ticker.cancel()
    assert during
    assert during[0] >= 5


async def test_a_second_run_writes_nothing(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    await world.page(repo, "org/repo/a.md", "[b](b.md)\n", media_type=MARKDOWN)
    await world.page(repo, "org/repo/b.md", media_type=MARKDOWN)
    await world.sync(repo)
    before = await world.snapshot()
    calls: list[object] = []
    real = store.record

    async def counted(*args: Any) -> Any:
        calls.append(args)
        return await real(*args)

    monkeypatch.setattr(store, "record", counted)
    await world.link(repo)
    assert calls == []
    assert await world.snapshot() == before


async def test_what_makes_a_revision_pending(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    one, one_rev = await world.page(repo, "org/repo/a.md", "see ABC-1\n", media_type=MARKDOWN)
    two, two_rev = await world.page(repo, "org/repo/b.md", "two\n", media_type=MARKDOWN)
    await world.sync(repo)
    parsed: list[UUID] = []
    real = link_parse.parse_revision

    async def counted(env: Any, conn: Any, pending: Any, keys: Any) -> Any:
        parsed.append(pending.revision_id)
        return await real(env, conn, pending, keys)

    monkeypatch.setattr(link_parse, "parse_revision", counted)

    async def pending() -> set[UUID]:
        parsed.clear()
        await world.link(repo)
        return set(parsed)

    assert await pending() == set()
    # A new revision of one item.
    _, two_rev = await world.page(repo, "org/repo/b.md", "three\n", media_type=MARKDOWN)
    await world.extract(repo)
    assert await pending() == {two_rev}
    # A new extraction of the same revision.
    await world.execute(
        "UPDATE revision_extractions SET extraction_id = (SELECT l.extraction_id "
        "FROM revision_extractions l WHERE l.revision_id = %s) WHERE revision_id = %s",
        two_rev,
        one_rev,
    )
    assert await pending() == {one_rev}
    # A changed location of the same revision.
    await world.execute("UPDATE assets SET path = 'org/repo/c.md' WHERE id = %s", two)
    assert await pending() == {two_rev}
    ((digest,),) = await world.rows(
        "SELECT location_digest FROM relationship_links WHERE revision_id = %s", two_rev
    )
    assert digest == hashlib.sha256(b"org/repo/c.md").hexdigest()
    # A new Jira project re-parses every revision, and its keys are then found.
    jira = await world.connector("jira")
    await world.collection(jira, "ZED")
    await world.collection(jira, "ABC")
    await world.collection(jira, "not-a-key")
    assert await pending() == {one_rev, two_rev}
    keys_digests = await world.rows(
        "SELECT DISTINCT l.keys_digest FROM relationship_links l "
        "JOIN assets a ON a.current_revision_id = l.revision_id"
    )
    assert keys_digests == [(hashlib.sha256(b"ABC\nZED").hexdigest(),)]
    # (The extraction of ``one`` was pointed at ``two``'s document above.)
    assert await world.keys(one) == set()
    monkeypatch.setattr(link_job, "METHOD_VERSION", link_job.METHOD_VERSION + 1)
    assert await pending() == {one_rev, two_rev}


async def test_namespace_links_of_an_earlier_version_are_removed(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    rest = (
        "<dependencies><dependency><groupId>org.example</groupId>"
        "<artifactId>core</artifactId><version>1.0</version></dependency></dependencies>"
    )
    name = "http://maven.apache.org/POM/4.0.0"  # the parser reads no other namespace
    head = f'<project xmlns="{name}">'
    text = POM.format(artifact="app", rest=rest).replace("<project>", head)
    pom, _ = await world.page(repo, "org/repo/pom.xml", text, media_type=XML)
    with monkeypatch.context() as earlier:  # version 1: no namespace value was recognised
        earlier.setattr(link_job, "METHOD_VERSION", 1)
        earlier.setattr(text_scan, "namespace_spans", lambda _: ([], []))
        await world.sync(repo)
    namespace = f"url:{name}"
    before = await world.edges(pom)
    assert namespace in {edge[1] for edge in before}
    depends = {edge for edge in before if edge[0] == "depends_on"}
    assert depends

    await world.link(repo)
    assert await world.edges(pom) == {edge for edge in before if edge[1] != namespace}
    assert {edge for edge in await world.edges(pom) if edge[0] == "depends_on"} == depends

    async def refuse(*args: Any) -> Any:
        raise AssertionError("a second run parses nothing")

    monkeypatch.setattr(link_parse, "parse_revision", refuse)
    await world.link(repo)


async def test_a_link_an_earlier_version_lost_is_found(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    link = "https://real.example.test/page"
    text = f'Write xmlns=" first, then see {link} and "more".\n'
    page, _ = await world.page(repo, "org/repo/a.md", text, media_type=MARKDOWN)
    with monkeypatch.context() as earlier:  # version 2: the value ran to the next quote
        earlier.setattr(link_job, "METHOD_VERSION", 2)
        earlier.setattr(
            text_scan,
            "namespace_spans",
            lambda scanned: ([scanned.index('="') + 2], [scanned.index('"more')]),
        )
        await world.sync(repo)
    lost = f"url:{link}"
    assert lost not in {edge[1] for edge in await world.edges(page)}

    await world.link(repo)
    assert lost in {edge[1] for edge in await world.edges(page)}

    async def refuse(*args: Any) -> Any:
        raise AssertionError("a second run parses nothing")

    monkeypatch.setattr(link_parse, "parse_revision", refuse)
    await world.link(repo)


async def test_an_unquoted_link_missed_at_version_3_is_found(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    text = "<p><a href=page.html>next</a></p>\n"
    page, _ = await world.page(repo, "org/repo/a.html", text, media_type="text/html")
    with monkeypatch.context() as earlier:  # version 3: only quoted values were read
        earlier.setattr(link_job, "METHOD_VERSION", 3)
        earlier.setattr(text_scan, "unquoted_values", lambda _: iter(()))
        earlier.setattr(link_targets, "unquoted_values", lambda _: iter(()))
        await world.sync(repo)
    assert await world.keys(page) == set()

    await world.link(repo)
    assert await world.keys(page) == {"loc:org/repo/page.html"}


async def test_retired_tracker_collection_changes_nothing(world: LinkWorld) -> None:
    jira = await world.connector("jira")
    collection = await world.collection(jira, "ABC")
    issue, _ = await world.page(jira, "ABC/ABC-12", "i\n", collection=collection)
    repo = await world.connector()
    page, _ = await world.page(repo, "org/repo/a.md", "see ABC-12\n", media_type=MARKDOWN)
    await world.sync(jira, repo)
    assert await world.target(page, "issue:ABC-12") == issue

    async def keys() -> tuple[frozenset[str], str]:
        async with world.connect() as conn:
            return await link_store.tracker_keys(conn)

    before, keys_before = await world.snapshot(), await keys()
    async with world.connect() as conn:
        assert await collection_states.retire(conn, collection) is not None
    assert await keys() == keys_before
    assert keys_before[0] == {"ABC"}
    async with world.connect() as conn:
        pending = await link_store.pending_page(
            conn,
            repo,
            None,
            keys_digest=keys_before[1],
            method_version=link_job.METHOD_VERSION,
            limit=5,
        )
    assert pending == []
    await world.link(repo)
    assert await world.snapshot() == before
    newer, _ = await world.page(repo, "org/repo/b.md", "see ABC-13\n", media_type=MARKDOWN)
    await world.sync(repo)
    assert await world.keys(newer) == {"issue:ABC-13"}


async def test_content_that_goes_back_keeps_its_links(world: LinkWorld) -> None:
    repo = await world.connector()

    async def show(revision: str, text: str) -> tuple[UUID, UUID]:
        made = await world.page(
            repo, "org/repo/a.md", text, media_type=MARKDOWN, source_revision=revision
        )
        await world.sync(repo)
        return made

    page, first = await show("a", "[x](x.md)\n")
    _, second = await show("b", "[y](y.md)\n")
    assert await world.keys(page) == {"loc:org/repo/y.md"}
    _, again = await show("a", "[x](x.md)\n")
    assert again == first  # the catalog reuses the revision row
    assert await world.keys(page) == {"loc:org/repo/x.md"}
    assert await world.parses(second) is None
    await show("b", "[y](y.md)\n")
    assert await world.keys(page) == {"loc:org/repo/y.md"}


async def test_evidence_and_parse_record_are_written_together(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    await world.page(repo, "org/repo/a.md", "[x](x.md)\n", media_type=MARKDOWN)
    await world.sync(repo)
    await world.page(repo, "org/repo/a.md", "[y](y.md)\n", media_type=MARKDOWN)
    await world.extract(repo)
    before = await world.snapshot()

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise OSError("stopped between the two writes")

    monkeypatch.setattr(link_store, "put_link", broken)
    with pytest.raises(OSError, match="between"):
        await world.link(repo)
    assert await world.snapshot() == before


async def test_a_stale_revision_writes_no_row(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    page, first = await world.page(repo, "org/repo/a.md", "[x](x.md)\n", media_type=MARKDOWN)
    await world.extract(repo)
    real = link_parse.parse_revision
    later: list[UUID] = []

    async def racing(env: Any, conn: Any, pending: Any, keys: Any) -> Any:
        found = await real(env, conn, pending, keys)
        if not later:
            later.append(
                (await world.page(repo, "org/repo/a.md", "[y](y.md)\n", media_type=MARKDOWN))[1]
            )
        return found

    monkeypatch.setattr(link_parse, "parse_revision", racing)
    await world.link(repo)
    assert await world.parses(first) is None
    assert await world.keys(page) == set()
    await world.sync(repo)
    assert await world.keys(page) == {"loc:org/repo/y.md"}


async def test_only_the_revisions_own_blobs_are_read(world: LinkWorld) -> None:
    repo = await world.connector()
    await world.page(
        repo, "org/repo/a.md", "[x](https://example.net/never) <x>\n", media_type=MARKDOWN
    )
    await world.page(repo, "org/repo/pom.xml", "<project/>", media_type=XML)
    await world.extract(repo)
    world.store.gets.clear()
    await world.link(repo)
    allowed = {r[0] for r in await world.rows("SELECT content_hash FROM asset_revisions")}
    allowed |= {r[0] for r in await world.rows("SELECT result_hash FROM extractions")}
    assert world.store.gets
    assert set(world.store.gets) <= allowed


async def test_scip_evidence_survives_a_run(world: LinkWorld) -> None:
    repo = await world.connector()
    page, revision = await world.page(repo, "org/repo/a.md", "[x](x.md)\n", media_type=MARKDOWN)
    async with await psycopg.AsyncConnection.connect(world.connect.url, autocommit=True) as conn:
        await store.record(
            conn,
            RevisionRef(page, revision),
            frozenset({"scip"}),
            [claim(page, "scip:a . b", predicate="uses", method="scip")],
        )
    await world.sync(repo)
    assert await world.keys(page) == {"scip:a . b", "loc:org/repo/x.md"}


async def test_a_store_error_fails_the_job_and_keeps_the_evidence(world: LinkWorld) -> None:
    repo = await world.connector()
    page, _ = await world.page(repo, "org/repo/a.md", "[x](x.md)\n", media_type=MARKDOWN)
    await world.sync(repo)
    await world.page(repo, "org/repo/a.md", "[y](y.md)\n", media_type=MARKDOWN)
    await world.extract(repo)
    before = await world.edges(page)

    async def broken(content_hash: str) -> bytes:
        raise OSError("LEAK-CANARY")

    world.store.get = broken  # type: ignore[method-assign]
    with pytest.raises(OSError, match="LEAK-CANARY"):
        await world.link(repo)
    assert await world.edges(page) == before


@pytest.mark.parametrize("state", ["disabled", "unknown"])
async def test_a_disabled_or_unknown_source_has_nothing_to_do(world: LinkWorld, state: str) -> None:
    repo = await world.connector(enabled=False)
    await world.page(repo, "org/repo/a.md", "[x](x.md)\n", media_type=MARKDOWN)
    source = repo if state == "disabled" else UUID(int=1)
    await world.link(source)
    assert await world.rows("SELECT count(*) FROM relationship_links") == [(0,)]


async def test_at_most_two_connections(world: LinkWorld) -> None:
    repo = await world.connector()
    await world.page(repo, "org/repo/pom.xml", "<project/>", media_type=XML)
    await world.extract(repo)
    world.connect.peak = 0
    await world.link(repo)
    assert 1 <= world.connect.peak <= 2


async def test_a_resolution_page_and_a_record_do_not_deadlock(
    world: LinkWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    a, a_rev = await world.page(repo, "org/repo/a.md", "[b](b.md)\n", media_type=MARKDOWN)
    await world.page(repo, "org/repo/b.md", "[a](a.md)\n", media_type=MARKDOWN)
    await world.sync(repo)
    await world.execute("UPDATE relationships SET object_asset_id = NULL")
    locked, go = asyncio.Event(), asyncio.Event()
    url = world.connect.url

    @contextlib.asynccontextmanager
    async def paused() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(url) as conn:
            real = conn.execute

            async def execute(query: Any, params: Any = None, **kw: Any) -> Any:
                cursor = await real(query, params, **kw)
                if "FOR UPDATE" in str(query) and not locked.is_set():
                    locked.set()
                    await go.wait()
                return cursor

            conn.execute = execute  # type: ignore[method-assign]
            yield conn

    async def record() -> None:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            await store.record(
                conn,
                RevisionRef(a, a_rev),
                frozenset({"link"}),
                [claim(a, "loc:org/repo/b.md", line=1), claim(a, "loc:org/repo/c.md", line=2)],
            )

    async with paused() as conn:
        from brain.relationships import link_resolve

        ids = [r[0] for r in await world.rows("SELECT id FROM relationships ORDER BY id")]
        resolving = asyncio.create_task(link_resolve.resolve_page(conn, ids))
        await locked.wait()
        writing = asyncio.create_task(record())
        await asyncio.sleep(0.2)
        assert not writing.done()
        go.set()
        assert await asyncio.wait_for(resolving, 30) == 2
        await asyncio.wait_for(writing, 30)


async def test_the_handler_is_registered_after_extract() -> None:
    def refuse() -> Any:
        raise AssertionError("building a handler opens no connection")

    env = Env(Settings(), refuse, FakeContentStore(refuse), lambda: datetime.now(UTC))
    async with contextlib.AsyncExitStack() as resources:
        handlers = await registry.job_handlers(env, resources)
    (entry,) = [h for h in handlers if h.kind == "link_relationships"]
    assert entry.after == "extract" == link_job.JOB_AFTER
