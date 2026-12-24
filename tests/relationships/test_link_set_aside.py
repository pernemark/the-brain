"""M09-14 criteria 1 to 9 and 11: a revision with a blob that cannot be read now is set aside and
the job goes on. Real PostgreSQL, the fake content store, the real extract job; synthetic content
only."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.content_store import ContentStoreUnavailable, object_key
from brain.relationships import link_job, link_parse
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.relationships.link_world import HTML, MARKDOWN, XML, LinkWorld

pytestmark = pytest.mark.anyio

Doc = tuple[UUID, UUID, str]  # asset, revision, content


@pytest.fixture
def world() -> Iterator[LinkWorld]:
    with temporary_database(services.database_url()) as url:
        yield LinkWorld(url)


def pom(artifact: str, *uses: str, extra: str = "") -> str:
    dependencies = "".join(
        f"<dependency><groupId>org.example</groupId><artifactId>{name}</artifactId>"
        "<version>1</version></dependency>\n"
        for name in uses
    )
    return (
        f"<project>\n<groupId>org.example</groupId><artifactId>{artifact}</artifactId>\n"
        f"<version>1</version>\n<dependencies>\n{dependencies}</dependencies>\n{extra}</project>\n"
    )


async def add(
    world: LinkWorld, source: UUID, location: str, content: str, media_type: str = XML, **kw: Any
) -> Doc:
    asset, revision = await world.page(source, location, content, media_type=media_type, **kw)
    return asset, revision, content


async def source_hash(world: LinkWorld, revision: UUID) -> str:
    ((found,),) = await world.rows(
        "SELECT content_hash FROM asset_revisions WHERE id = %s", revision
    )
    return str(found)


async def result_hash(world: LinkWorld, revision: UUID) -> str:
    ((found,),) = await world.rows(
        "SELECT e.result_hash FROM revision_extractions l JOIN extractions e "
        "ON e.id = l.extraction_id WHERE l.revision_id = %s",
        revision,
    )
    return str(found)


async def lose_source(world: LinkWorld, revision: UUID) -> None:
    await world.store.delete(await source_hash(world, revision))


async def lose_result(world: LinkWorld, revision: UUID) -> None:
    await world.store.delete(await result_hash(world, revision))


async def bring_back(world: LinkWorld, content: str) -> None:
    await world.store.put(content.encode(), "text/plain")


def set_aside(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [
        r.__dict__["fields"] for r in caplog.records if r.getMessage() == "link_parse_set_aside"
    ]


def reasons(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [fields["reason"] for fields in set_aside(caplog)]


async def evidence(world: LinkWorld, asset: UUID) -> list[tuple[Any, ...]]:
    return await world.rows(
        "SELECT e.* FROM relationship_evidence e JOIN relationships r "
        "ON r.id = e.relationship_id WHERE r.subject_asset_id = %s ORDER BY e.id",
        asset,
    )


async def state(world: LinkWorld, asset: UUID, revision: UUID) -> list[list[tuple[Any, ...]]]:
    """Every column of the asset's evidence and of the revision's parse record."""
    record = await world.rows("SELECT * FROM relationship_links WHERE revision_id = %s", revision)
    return [await evidence(world, asset), record]


# ---- criteria 1 and 3 ----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["pom", "html"])
async def test_a_missing_source_blob_in_the_middle(
    world: LinkWorld, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    repo = await world.connector("github" if kind == "pom" else "web")
    docs: dict[str, Doc] = {}
    for name in "abc":
        others = [n for n in "abc" if n != name]
        if kind == "pom":
            docs[name] = await add(world, repo, f"o/r/{name}/pom.xml", pom(name, *others))
        else:
            body = "".join(f'<a href="{n}.html">{n}</a>' for n in others)
            docs[name] = await add(
                world,
                repo,
                f"example.org/{name}.html",
                f"<html><body><p>{name} {body}</p></body></html>\n",
                HTML,
                url=f"https://example.org/{name}.html",
            )
    first, middle, last = sorted(docs, key=lambda n: docs[n][1])
    await world.extract(repo)
    await lose_source(world, docs[middle][1])
    await world.link(repo)

    def key(name: str) -> str:
        if kind == "pom":
            return f"maven:org.example:{name}"
        return f"url:https://example.org/{name}.html"

    assert await world.target(docs[first][0], key(last)) == docs[last][0]
    assert await world.target(docs[last][0], key(first)) == docs[first][0]
    assert await world.parses(docs[first][1]) is not None
    assert await world.parses(docs[last][1]) is not None
    assert await world.parses(docs[middle][1]) is None
    assert await evidence(world, docs[middle][0]) == []
    assert reasons(caplog) == ["blob_missing"]

    # Still gone: nothing changes. Back: one run records it. Then nothing is written.
    before = await world.snapshot()
    await world.link(repo)
    assert await world.snapshot() == before
    await bring_back(world, docs[middle][2])
    await world.link(repo)
    assert await world.parses(docs[middle][1]) is not None
    assert await world.target(docs[middle][0], key(first)) == docs[first][0]
    assert await world.target(docs[first][0], key(middle)) == docs[middle][0]
    after = await world.snapshot()
    await world.link(repo)
    assert await world.snapshot() == after


# ---- criterion 2 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("damage", "reason"),
    [("row_gone", "blob_missing"), ("object_gone", "blob_missing"), ("changed", "blob_damaged")],
)
async def test_each_way_a_blob_is_missing_or_damaged(
    world: LinkWorld, caplog: pytest.LogCaptureFixture, damage: str, reason: str
) -> None:
    repo = await world.connector()
    asset, revision, _ = await add(world, repo, "o/r/pom.xml", pom("a"))
    await world.extract(repo)
    content_hash = await source_hash(world, revision)
    if damage == "row_gone":
        await world.execute("DELETE FROM content_objects WHERE content_hash = %s", content_hash)
    elif damage == "object_gone":
        del world.store._objects[object_key(content_hash)]
    else:
        world.store.overwrite(content_hash, b"other bytes")
    world.store.gets.clear()
    await world.link(repo)
    assert reasons(caplog) == [reason]
    assert await world.parses(revision) is None
    assert await evidence(world, asset) == []
    if damage == "row_gone":
        assert world.store.gets == []


# ---- criterion 4 ---------------------------------------------------------------------------


async def test_a_lost_result_keeps_the_links(
    world: LinkWorld, caplog: pytest.LogCaptureFixture
) -> None:
    repo = await world.connector()
    asset, revision, content = await add(
        world, repo, "o/r/a.md", "[x](x.md)\n\n<https://example.org/y>\n", MARKDOWN
    )
    await world.sync(repo)
    links = await world.edges(asset)
    assert len(links) == 2
    jira = await world.connector("jira")
    await world.collection(jira, "ZED")
    await lose_result(world, revision)
    await lose_source(world, revision)  # so that the extract job cannot repair the result
    before = await state(world, asset, revision)
    await world.sync(repo)
    assert await state(world, asset, revision) == before
    assert reasons(caplog) == ["result_unreadable"]

    old = await world.rows("SELECT keys_digest FROM relationship_links")
    await bring_back(world, content)
    await world.sync(repo)
    assert await world.edges(asset) == links
    assert await world.rows("SELECT keys_digest FROM relationship_links") != old


async def test_a_new_revision_that_loses_its_result_gets_its_links_later(
    world: LinkWorld, caplog: pytest.LogCaptureFixture
) -> None:
    repo = await world.connector()
    await add(world, repo, "o/r/a.md", "[x](x.md)\n", MARKDOWN)
    await world.sync(repo)
    asset, revision, content = await add(world, repo, "o/r/a.md", "[y](y.md)\n", MARKDOWN)
    await world.extract(repo)
    await lose_result(world, revision)
    await lose_source(world, revision)
    await world.sync(repo)
    assert await world.parses(revision) is None
    assert reasons(caplog) == ["result_unreadable"]
    await bring_back(world, content)
    await world.sync(repo)
    assert await world.parses(revision) is not None
    assert await world.keys(asset) == {"loc:o/r/y.md"}


async def test_a_result_that_does_not_decode_is_unreadable(
    world: LinkWorld, caplog: pytest.LogCaptureFixture
) -> None:
    repo = await world.connector()
    _, revision, _ = await add(world, repo, "o/r/a.md", "[x](x.md)\n", MARKDOWN)
    await world.extract(repo)
    garbage = await world.store.put(b"not an extraction result", "text/plain")
    await world.execute(
        "UPDATE extractions SET result_hash = %s WHERE result_hash = %s",
        garbage.content_hash,
        await result_hash(world, revision),
    )
    await world.link(repo)
    assert reasons(caplog) == ["result_unreadable"]
    assert await world.parses(revision) is None


# ---- criteria 5 and 6 ----------------------------------------------------------------------


async def test_only_what_the_parse_needs_counts(
    world: LinkWorld, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = await world.connector()
    web = await world.connector("web")
    note, note_revision, _ = await add(world, repo, "o/r/a.md", "[x](x.md)\n", MARKDOWN)
    page, page_revision, _ = await add(
        world,
        web,
        "example.org/a.html",
        '<html><body><a href="b.html">b</a></body></html>\n',
        HTML,
        url="https://example.org/a.html",
    )
    module, module_revision, _ = await add(
        world, repo, "o/r/pom.xml", pom("a", extra="<url>https://example.org/m</url>\n")
    )
    await world.extract(repo)
    await world.extract(web)
    await lose_source(world, note_revision)
    await world.link(repo)
    assert await world.keys(note) == {"loc:o/r/x.md"}
    assert await world.keys(module) == {"maven:org.example:a", "url:https://example.org/m"}
    assert reasons(caplog) == []

    await lose_result(world, page_revision)
    await world.link(web)
    assert await world.keys(page) == {"url:https://example.org/b.html"}
    assert await world.parses(page_revision) is not None

    await lose_result(world, module_revision)
    before = await state(world, module, module_revision)
    monkeypatch.setattr(
        link_job, "METHOD_VERSION", link_job.METHOD_VERSION + 1
    )  # every revision is pending again
    await world.link(repo)
    assert await state(world, module, module_revision) == before
    assert set_aside(caplog)[-1]["revision_id"] == str(module_revision)
    assert reasons(caplog) == ["result_unreadable"]


async def test_a_refused_path_is_a_record_before_any_blob(
    world: LinkWorld, caplog: pytest.LogCaptureFixture
) -> None:
    repo = await world.connector()
    _, revision = await world.page(
        repo, "o/r/a:b/pom.xml", "<project/>", media_type="application/x-unknown"
    )
    await world.extract(repo)
    await lose_source(world, revision)
    await world.link(repo)
    record = await world.parses(revision)
    assert record is not None
    assert record[:2] == ("maven", "path")
    assert reasons(caplog) == []


# ---- criterion 7 ---------------------------------------------------------------------------


@pytest.mark.parametrize("failure", ["store_source", "store_result", "db_source", "db_result"])
async def test_an_outage_or_a_database_error_still_fails_the_job(
    world: LinkWorld,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    repo = await world.connector()
    if failure.endswith("source"):
        asset, revision, _ = await add(world, repo, "o/r/pom.xml", pom("a"))
    else:
        asset, revision, _ = await add(world, repo, "o/r/a.md", "[x](x.md)\n", MARKDOWN)
    await world.sync(repo)
    before = await state(world, asset, revision)
    monkeypatch.setattr(link_job, "METHOD_VERSION", link_job.METHOD_VERSION + 1)

    async def unavailable(*args: Any) -> Any:
        raise ContentStoreUnavailable

    async def broken(*args: Any) -> Any:
        raise psycopg.OperationalError("connection lost")

    error: type[Exception] = psycopg.OperationalError
    if failure.startswith("store"):
        error = ContentStoreUnavailable
        monkeypatch.setattr(world.store, "get", unavailable)
    else:
        name = "blob_size" if failure == "db_source" else "extraction_for"
        monkeypatch.setattr(link_parse, name, broken)
    with pytest.raises(error):
        await world.link(repo)
    assert await state(world, asset, revision) == before
    assert set_aside(caplog) == []


# ---- criterion 8 ---------------------------------------------------------------------------


async def test_set_aside_revisions_do_not_hold_up_later_pages(
    world: LinkWorld, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(link_job, "PAGE", 2)
    repo = await world.connector()
    docs = [await add(world, repo, f"o/r/{n}/pom.xml", pom(f"m{n}")) for n in range(4)]
    await world.extract(repo)
    *bad, good = sorted(docs, key=lambda doc: doc[1])
    for _, revision, _ in bad:
        await lose_source(world, revision)
    await world.link(repo)
    assert await world.parses(good[1]) is not None
    assert [f["revision_id"] for f in set_aside(caplog)] == [str(doc[1]) for doc in bad]


# ---- criterion 9 ---------------------------------------------------------------------------


async def test_a_definer_in_another_source_unresolves_until_it_is_parsed(
    world: LinkWorld,
) -> None:
    app = await world.connector()
    lib = await world.connector()
    user, _, _ = await add(world, app, "o/app/pom.xml", pom("app", "lib"))
    definer, _, _ = await add(world, lib, "o/lib/pom.xml", pom("lib"))
    await world.sync(lib, app)
    assert await world.target(user, "maven:org.example:lib") == definer
    _, revision, content = await add(
        world, lib, "o/lib/pom.xml", pom("lib", extra="<name>n</name>\n")
    )
    await world.extract(lib)
    await lose_source(world, revision)
    await world.link(lib)
    assert await world.target(user, "maven:org.example:lib") is None
    await bring_back(world, content)
    await world.link(lib)
    assert await world.target(user, "maven:org.example:lib") == definer


# ---- criterion 11 --------------------------------------------------------------------------


async def test_the_log_names_ids_and_a_reason_only(
    world: LinkWorld, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    repo = await world.connector()
    _, revision, _ = await add(
        world,
        repo,
        "o/r/CANARYPATH/pom.xml",
        pom("canarycontent"),
        title="CANARYTITLE",
        url="https://example.org/CANARYURL",
    )
    await world.extract(repo)
    await lose_source(world, revision)
    caplog.clear()
    await world.link(repo)
    assert set_aside(caplog) == [
        {"source_id": str(repo), "revision_id": str(revision), "reason": "blob_missing"}
    ]
    (record,) = [r for r in caplog.records if r.getMessage() == "link_parse_set_aside"]
    assert record.levelno == logging.WARNING
    assert record.exc_info is None
    logged = " ".join(str(r.__dict__) + r.getMessage() for r in caplog.records).lower()
    assert "canary" not in logged
