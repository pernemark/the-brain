"""M09-8 criteria 5, 6, 8, 9: what a key resolves to, in both directions, against real PostgreSQL.
Synthetic content only."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import psycopg
import pytest

from brain.connectors.github import git_path_policy, thread_policy
from brain.connectors.jira import items_policy
from brain.connectors.web import identity_policy, url_policy
from brain.core.principals import Subject
from brain.relationships import link_resolve, link_store, store, traversal
from brain.relationships.claims import RevisionRef
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.relationships.link_world import HTML, MARKDOWN, SQL, XML, YAML, LinkWorld
from tests.relationships.support import (
    ALICE,
    FRESHNESS,
    READERS,
    claim,
    delete_asset,
    grant,
    scope_for,
)

POM = (
    "<project><groupId>org.example</groupId><artifactId>{a}</artifactId>"
    "<version>1</version>{rest}</project>"
)
USES = (
    "<dependencies><dependency><groupId>org.example</groupId><artifactId>lib</artifactId>"
    "<version>1</version></dependency></dependencies>"
)
LIB = "maven:org.example:lib"
URL = "https://example.org/target"
KEY = f"url:{URL}"


pytestmark = pytest.mark.anyio


@pytest.fixture
def world() -> Iterator[LinkWorld]:
    with temporary_database(services.database_url()) as url:
        yield LinkWorld(url)


async def doc(world: LinkWorld, source: UUID, location: str, text: str, **kw: object) -> UUID:
    asset, _ = await world.page(source, location, text, media_type=MARKDOWN, **kw)  # type: ignore[arg-type]
    return asset


async def test_url_keys_resolve_across_sources(world: LinkWorld) -> None:
    repo, web = await world.connector(), await world.connector("web")
    link = await doc(world, repo, "org/repo/a.md", f"[t]({URL}) [m]({URL}/missing)\n")
    page = await doc(world, web, "example.org/target", "t\n", url=URL)
    await world.sync(web, repo)
    assert await world.target(link, KEY) == page
    assert await world.target(link, f"{KEY}/missing") is None


async def test_two_candidates_stay_unresolved(world: LinkWorld) -> None:
    repo, web = await world.connector(), await world.connector("web")
    link = await doc(world, repo, "org/repo/a.md", f"[t]({URL})\n")
    await doc(world, web, "example.org/one", "1\n", url=URL)
    await doc(world, web, "example.org/two", "2\n", url=URL)
    await world.sync(web, repo)
    assert await world.target(link, KEY) is None


async def test_deleted_candidate_resolves_the_remaining_one(world: LinkWorld) -> None:
    repo, web, other = (
        await world.connector(),
        await world.connector("web"),
        await world.connector("web"),
    )
    link = await doc(world, repo, "org/repo/a.md", f"[t]({URL})\n")
    one = await doc(world, web, "example.org/one", "1\n", url=URL)
    two = await doc(world, other, "example.org/two", "2\n", url=URL)
    await world.sync(web, other, repo)
    assert await world.target(link, KEY) is None
    await delete_asset_of(world, two)
    await world.link(other)
    assert await world.target(link, KEY) == one


async def delete_asset_of(world: LinkWorld, asset: UUID) -> None:
    async with await psycopg.AsyncConnection.connect(world.connect.url, autocommit=True) as conn:
        await delete_asset(conn, asset)


async def test_path_keys_match_ancestors_only(world: LinkWorld) -> None:
    repo = await world.connector()
    here, there = await world.collection(repo, "here"), await world.collection(repo, "there")
    subject = await doc(
        world,
        repo,
        "org/repo/docs/a.md",
        "`src/exact.py` `src/up.py` `src/two.py` `src/away.py` `src/coll.py`\n",
        collection=here,
    )
    exact = await doc(world, repo, "src/exact.py", "1\n", collection=here)
    await doc(world, repo, "org/repo/src/exact.py", "1\n", collection=here)
    up = await doc(world, repo, "org/src/up.py", "2\n", collection=here)
    await doc(world, repo, "org/src/two.py", "3\n", collection=here)
    await doc(world, repo, "org/repo/src/two.py", "3\n", collection=here)
    await doc(world, repo, "other/src/away.py", "4\n", collection=here)
    await doc(world, repo, "org/repo/src/coll.py", "5\n", collection=there)
    await world.sync(repo)
    assert await world.target(subject, "path:src/exact.py") == exact
    assert await world.target(subject, "path:src/up.py") == up
    for name in ("two", "away", "coll"):
        assert await world.target(subject, f"path:src/{name}.py") is None


async def test_loc_keys_match_exactly(world: LinkWorld) -> None:
    repo = await world.connector()
    one, two = await world.collection(repo, "one"), await world.collection(repo, "two")
    text = "[x](docs/x.md)\n"
    first = await doc(world, repo, "org/repo/a.md", text, collection=one)
    second = await doc(world, repo, "org/repo/a.md", text, collection=two, external_id="second")
    mine = await doc(world, repo, "org/repo/docs/x.md", "1\n", collection=one)
    theirs = await doc(
        world, repo, "org/repo/docs/x.md", "2\n", collection=two, external_id="theirs"
    )
    climbing = await doc(world, repo, "org/repo/b.md", "[x](../../x)\n", collection=one)
    await doc(world, repo, "org/repo/x", "3\n", collection=one)
    await world.sync(repo)
    assert await world.target(first, "loc:org/repo/docs/x.md") == mine
    assert await world.target(second, "loc:org/repo/docs/x.md") == theirs
    assert await world.target(climbing, "loc:x") is None


async def test_openapi_and_wiki_keys(world: LinkWorld) -> None:
    repo = await world.connector()
    here, there = await world.collection(repo, "here"), await world.collection(repo, "there")
    api = "openapi: 3.0.0\npaths:\n  /a:\n    get:\n      responses:\n        '200':\n"
    spec, _ = await world.page(
        repo,
        "org/repo/api.yaml",
        api + "          $ref: 'common.yaml#/components/responses/R'\n"
        "        '201':\n          $ref: '#/components/responses/S'\n",
        media_type=YAML,
        collection=here,
    )
    common = await doc(world, repo, "org/repo/common.yaml", "x: 1\n", collection=here)
    wiki = await doc(world, repo, "org/repo/w.md", "[[Release plan]] [[Away]]\n", collection=here)
    plan = await doc(world, repo, "org/repo/p.md", "1\n", title="Release plan", collection=here)
    await doc(world, repo, "org/repo/q.md", "2\n", title="Away", collection=there)
    await world.sync(repo)
    assert (
        await world.target(spec, "openapi:org/repo/common.yaml#/components/responses/R") == common
    )
    assert await world.target(spec, "openapi:org/repo/api.yaml#/components/responses/S") is None
    assert await world.target(wiki, "wiki:Release plan") == plan
    assert await world.target(wiki, "wiki:Away") is None


async def test_tracker_keys_with_the_connectors_conventions(world: LinkWorld) -> None:
    repo, jira, hub = (
        await world.connector(),
        await world.connector("jira"),
        await world.connector(),
    )
    await world.collection(jira, "ABC")
    note = await doc(
        world, repo, "org/repo/a.md", "ABC-7 and Octo/Repo#3, octo/repo#4, octo/repo#5\n"
    )
    full = "Octo/Repo"
    issue = await doc(world, jira, items_policy.issue_path("ABC", "ABC-7"), "i\n")
    three = await doc(
        world, hub, thread_policy.path(full, thread_policy.ThreadId("issue", 1, 3)), "3\n"
    )
    four = await doc(
        world, hub, thread_policy.path(full, thread_policy.ThreadId("pull", 1, 4)), "4\n"
    )
    await world.sync(repo)
    # The trackers are synced after the note: their own runs resolve it (step c).
    await world.sync(jira, hub)
    assert await world.target(note, "issue:ABC-7") == issue
    assert await world.target(note, "github:octo/repo#3") == three
    assert await world.target(note, "github:octo/repo#4") == four
    assert await world.target(note, "github:octo/repo#5") is None
    path = git_path_policy.file_path(full, b"docs/a b.md")
    linked = await doc(world, hub, f"{full}/README.md", "[a](docs/a%20b.md)\n")
    target = await doc(world, hub, path, "a\n")
    await world.sync(hub)
    assert await world.target(linked, f"loc:{path}") == target


async def test_web_links_with_the_connectors_conventions(world: LinkWorld) -> None:
    web = await world.connector("web")
    page_url = url_policy.normalise("https://example.org/docs/")
    there = url_policy.normalise("https://example.org/docs/other.html")
    assert isinstance(page_url, url_policy.WebUrl)
    assert isinstance(there, url_policy.WebUrl)
    origin, _ = identity_policy.collection_of(page_url)
    group = await world.collection(web, origin)
    made: list[UUID] = []
    for url, body in ((page_url, '<a href="other.html">o</a>'), (there, "o")):
        asset, _ = await world.page(
            web,
            identity_policy.item_path(url),
            body,
            media_type=HTML,
            url=identity_policy.canonical_link(url),
            collection=group,
        )
        made.append(asset)
    await world.sync(web)
    assert await world.target(made[0], f"url:{identity_policy.canonical_link(there)}") == made[1]


async def test_maven_keys_need_one_current_definer(world: LinkWorld) -> None:
    repo, other = await world.connector(), await world.connector()
    user = await doc(world, repo, "org/repo/n.md", "n\n")
    user, _ = await world.page(
        repo, "org/repo/app/pom.xml", POM.format(a="app", rest=USES), media_type=XML
    )
    lib, _ = await world.page(
        other, "org/lib/pom.xml", POM.format(a="lib", rest=""), media_type=XML
    )
    await world.sync(repo, other)
    assert await world.target(user, LIB) == lib
    await world.page(repo, "org/repo/copy/pom.xml", POM.format(a="lib", rest=""), media_type=XML)
    await world.sync(repo)
    assert await world.target(user, LIB) is None
    # The second definer drops the artifact: its new revision no longer defines the key.
    await world.page(repo, "org/repo/copy/pom.xml", POM.format(a="copy", rest=""), media_type=XML)
    await world.sync(repo)
    assert await world.target(user, LIB) == lib
    # The only definer's new revision has no artifact: unresolved.
    await world.page(other, "org/lib/pom.xml", POM.format(a="gone", rest=""), media_type=XML)
    await world.sync(other, repo)
    assert await world.target(user, LIB) is None


async def test_stale_definer_evidence_does_not_count(world: LinkWorld) -> None:
    repo, other = await world.connector(), await world.connector()
    user, _ = await world.page(
        repo, "org/repo/app/pom.xml", POM.format(a="app", rest=USES), media_type=XML
    )
    lib, _ = await world.page(
        other, "org/lib/pom.xml", POM.format(a="lib", rest=""), media_type=XML
    )
    await world.sync(other, repo)
    assert await world.target(user, LIB) == lib
    # A new revision that no run has parsed yet leaves the old evidence stale.
    await world.page(other, "org/lib/pom.xml", POM.format(a="lib", rest=" "), media_type=XML)
    await world.link(repo)
    assert await world.target(user, LIB) is None


async def test_sql_keys_have_one_definer_in_their_collection(world: LinkWorld) -> None:
    repo = await world.connector()
    here, there = await world.collection(repo, "here"), await world.collection(repo, "there")
    create, _ = await world.page(
        repo, "db/1.sql", "CREATE TABLE a (id int);\n", media_type=SQL, collection=here
    )
    use, _ = await world.page(
        repo,
        "db/2.sql",
        "INSERT INTO a (id) VALUES (1);\nINSERT INTO b (id) VALUES (1);\n",
        media_type=SQL,
        collection=here,
    )
    await world.page(
        repo, "db/3.sql", "CREATE TABLE a2 (id int);\n", media_type=SQL, collection=here
    )
    await world.page(
        repo, "x/1.sql", "CREATE TABLE b (id int);\n", media_type=SQL, collection=there
    )
    await world.sync(repo)
    assert await world.target(use, "sql:public.a") == create
    assert await world.target(use, "sql:public.b") is None
    await world.page(
        repo,
        "db/3.sql",
        "DROP TABLE a;\nCREATE TABLE a (id int);\n",
        media_type=SQL,
        collection=here,
    )
    await world.sync(repo)
    assert await world.target(use, "sql:public.a") is None
    assert await world.target(create, "sql:public.a") is None  # ``defines`` is never resolved


async def test_bad_candidates_are_never_chosen(world: LinkWorld) -> None:
    repo, web = await world.connector(), await world.connector("web")
    base = "https://example.org"
    link = await doc(
        world,
        repo,
        "org/repo/a.md",
        f"[d]({base}/deleted) [f]({base}/failed) [s]({base}/self) [r](../../../../x)\n",
        url=f"{base}/self",
    )
    gone = await doc(world, web, "g", "g\n", url=f"{base}/deleted")
    await world.page(web, "f", url=f"{base}/failed", status="failed")
    await delete_asset_of(world, gone)
    await doc(world, repo, "org/repo/n.md", "[t](tomb.md)\n")
    await world.delete(repo, "org/repo/tomb.md")
    await world.sync(web, repo)
    for key in (f"url:{base}/deleted", f"url:{base}/failed", f"url:{base}/self"):
        assert await world.target(link, key) is None
    assert await world.target(link, "rel:../../../../x") is None
    ((tombed,),) = await world.rows(
        "SELECT subject_asset_id FROM relationships WHERE object_key = 'loc:org/repo/tomb.md'"
    )
    assert await world.target(tombed, "loc:org/repo/tomb.md") is None


async def test_scip_keys_resolve_and_api_keys_never_do(world: LinkWorld) -> None:
    repo, other = await world.connector(), await world.connector()
    user, user_rev = await world.page(repo, "org/repo/A.java", "a\n")
    definer, definer_rev = await world.page(other, "org/lib/B.java", "b\n")
    async with await psycopg.AsyncConnection.connect(world.connect.url, autocommit=True) as conn:
        await store.record(
            conn,
            RevisionRef(definer, definer_rev),
            frozenset({"scip", "openapi"}),
            [
                claim(definer, "scip:s . B", predicate="defines", method="scip"),
                claim(definer, "api:GET /a", predicate="defines", method="openapi"),
            ],
        )
        await store.record(
            conn,
            RevisionRef(user, user_rev),
            frozenset({"scip"}),
            [
                claim(user, "scip:s . B", predicate="uses", method="scip"),
                claim(user, "api:GET /a", predicate="uses", method="scip", line=2),
            ],
        )
        await link_resolve.resolve_source(conn, repo)
    assert await world.target(user, "scip:s . B") == definer
    assert await world.target(user, "api:GET /a") is None


async def test_the_pending_query_reads_a_page_url_for_web_sources_only(world: LinkWorld) -> None:
    files, web = await world.connector("files"), await world.connector("web")
    for source in (files, web):
        await world.page(source, "a/b", url=URL)
    async with world.connect() as conn:
        for source, base in ((files, None), (web, URL)):
            (pending,) = await link_store.pending_page(
                conn, source, None, keys_digest="0" * 64, method_version=1, limit=5
            )
            assert pending.base == base


async def test_keys_of_other_methods_are_left_alone(world: LinkWorld) -> None:
    repo = await world.connector()
    other = await doc(world, repo, "org/repo/b.md", "b\n")
    subject, revision = await world.page(repo, "org/repo/a.md", "a\n", media_type=MARKDOWN)
    async with await psycopg.AsyncConnection.connect(world.connect.url, autocommit=True) as conn:
        await store.record(
            conn,
            RevisionRef(subject, revision),
            frozenset({"co_reference"}),
            [
                claim(
                    subject,
                    f"asset:{other}",
                    predicate="related_to",
                    method="co_reference",
                    obj=other,
                )
            ],
        )
    await world.sync(repo)
    assert await world.target(subject, f"asset:{other}") == other


async def test_resolution_follows_the_target_source(world: LinkWorld) -> None:
    repo, web = await world.connector(), await world.connector("web")
    link = await doc(world, repo, "org/repo/a.md", f"[t]({URL})\n")
    await world.sync(repo)
    assert await world.target(link, KEY) is None
    page = await doc(world, web, "example.org/target", "t\n", url=URL)
    await world.sync(web)
    assert await world.target(link, KEY) == page
    await delete_asset_of(world, page)
    await world.link(web)
    assert await world.target(link, KEY) is None


async def test_a_target_that_moves_or_changes_url_unresolves(world: LinkWorld) -> None:
    repo, web = await world.connector(), await world.connector("web")
    link = await doc(world, repo, "org/repo/a.md", f"[t]({URL}) [b](b.md) [c](c.md)\n")
    page = await doc(world, web, "example.org/target", "t\n", url=URL)
    moved = await doc(world, repo, "org/repo/b.md", "b\n")
    await world.sync(web, repo)
    assert await world.target(link, "loc:org/repo/b.md") == moved
    await world.execute("UPDATE assets SET path = 'org/repo/c.md' WHERE id = %s", moved)
    await world.link(repo)
    assert await world.target(link, "loc:org/repo/b.md") is None
    assert await world.target(link, "loc:org/repo/c.md") == moved
    # The stored object is in the web source; only step (b) finds it once its URL changes.
    await world.execute(
        "UPDATE assets SET canonical_url = 'https://example.org/elsewhere' WHERE id = %s", page
    )
    await world.link(web)
    assert await world.target(link, KEY) is None


@pytest.mark.parametrize("sees_target", [True, False])
async def test_a_resolved_link_through_related(world: LinkWorld, sees_target: bool) -> None:
    repo, web = await world.connector(), await world.connector("web")
    link = await doc(world, repo, "org/repo/a.md", f"[t]({URL})\n")
    page = await doc(world, web, "example.org/target", "t\n", url=URL)
    await world.sync(web, repo)
    subject: Subject = ALICE
    async with await psycopg.AsyncConnection.connect(world.connect.url, autocommit=True) as conn:
        await grant(conn, link, READERS)
        if sees_target:
            await grant(conn, page, READERS)
        found = await traversal.related(
            conn,
            subject,
            scope_for(subject, repo, web),
            link,
            predicates=None,
            depth=1,
            limit=10,
            freshness=FRESHNESS,
        )
    ((edge),) = found.edges
    assert edge.object_key == KEY
    assert edge.object_asset_id == (page if sees_target else None)
    assert [e.method for e in edge.evidence] == ["link"]
    assert await world.rows("SELECT 1 FROM relationships WHERE object_key LIKE 'asset:%%'") == []
