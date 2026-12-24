"""The two roles of ``docs/opensearch-roles.json`` are enough and not more (M08-18).

Every test loads the documented file, moves its alias to one of the test's own and makes a user with
one role; the platform's code then runs as that user alone. Synthetic data only.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from brain.api import app as app_module
from brain.api.app import create_app
from brain.config import Settings
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexRejected, IndexUnavailable, SearchError
from brain.testing.fake_embedder import FakeEmbedder
from tests.search import query_support as q
from tests.search import roles_support as roles
from tests.search.support import World, lines
from tests.search.test_secured_opensearch import (
    Secured,
    _forms,
    _log_everything,
    _run_job,
    _shown,
    secured,
)

__all__ = ["secured"]  # the fixture of the stand-in, used by name here
pytestmark = pytest.mark.anyio

ROLES = roles.documented()
WORKER, READER = "brain_index", "brain_search"
# The table of docs/work/M08-18.md. A change here is a change of what the platform's users may do.
PINNED: dict[str, dict[str, set[str]]] = {
    WORKER: {
        "cluster_permissions": {"indices:data/write/bulk"},
        "allowed_actions": {
            "indices:admin/aliases",
            "indices:admin/aliases/get",
            "indices:admin/create",
            "indices:admin/delete",
            "indices:admin/mappings/get",
            "indices:admin/refresh*",
            "indices:data/read/search",
            "indices:data/write/bulk*",
            "indices:data/write/delete",
            "indices:data/write/index",
            "indices:data/write/update",
        },
    },
    READER: {
        "cluster_permissions": {"indices:data/read/mget"},
        "allowed_actions": {
            "indices:admin/aliases/get",
            "indices:admin/mappings/get",
            "indices:data/read/mget*",
            "indices:data/read/search",
        },
    },
}


def test_the_file_is_the_table() -> None:
    assert set(ROLES) == set(PINNED)
    for name, role in ROLES.items():
        assert set(role) == {"cluster_permissions", "index_permissions"}  # nothing of a user
        (part,) = role["index_permissions"]
        assert set(part) == {"index_patterns", "allowed_actions"}
        alias = Settings().search_index
        assert part["index_patterns"] == [alias, f"{alias}-m*"]
        assert role["cluster_permissions"] == sorted(PINNED[name]["cluster_permissions"])
        assert part["allowed_actions"] == sorted(PINNED[name]["allowed_actions"])


# --- enough -----------------------------------------------------------------------------------


async def test_the_worker_role_is_enough(world: World, secured: Secured, tmp_path: Path) -> None:
    async with roles.account(secured, world.alias, ROLES[WORKER], tmp_path) as worker:
        await roles.index_flow(world, worker)


async def _ready(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> int:
    """The status of ``/readyz`` with the check ``search`` alone."""
    monkeypatch.setattr(app_module, "default_checks", lambda settings: {})
    transport = httpx.ASGITransport(app=create_app(settings))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        answer = await client.get("/readyz")
    assert list(answer.json()["checks"]) == ["search"]
    return answer.status_code


async def _indexed(world: World, secured: Secured) -> tuple[UUID, UUID]:
    """A source with one item granted to Alice, indexed with vectors; made as ``admin``."""
    source = await world.source()
    asset = await world.add(source, "a", lines("zebra crossing"))
    world.settings = world.make_settings(**secured.values())
    await world.run(source, FakeEmbedder())
    assert await secured.count(world.alias) == 1
    return source, asset


async def test_the_search_role_is_enough(
    world: World, secured: Secured, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with roles.account(secured, world.alias, ROLES[READER], tmp_path) as reader:
        settings = world.settings = reader.settings(world)
        nothing = await q.find(world, "zebra", uuid4(), embedder=FakeEmbedder())
        assert q.ids(nothing) == []
        assert await _ready(settings, monkeypatch) == 200

        source, asset = await _indexed(world, secured)
        await roles.search_flow(world, reader, source, asset)
        assert await _ready(settings, monkeypatch) == 200


# --- no permission too many -------------------------------------------------------------------


@pytest.mark.parametrize("name", list(ROLES))
async def test_no_flow_works_without_one_of_the_permissions(
    world: World, secured: Secured, tmp_path: Path, name: str
) -> None:
    """One user whose role loses each permission of the file in turn: a flow then ends with an
    error of the client, on an answer the node refused. A flow that passes names a permission
    nobody needs."""
    role = ROLES[name]
    source, asset = (await _indexed(world, secured)) if name == READER else (uuid4(), uuid4())
    needless = []
    async with roles.account(secured, world.alias, role, tmp_path) as user:
        for where, permission in roles.permissions(role):
            await user.give(roles.without(role, where, permission), world.alias)
            seen = roles.tapped(user)
            try:
                if name == WORKER:
                    await roles.index_flow(world, user, seen)
                else:
                    await roles.search_flow(world, user, source, asset, seen)
            except SearchError:
                # Readiness has a client of its own, so what it is refused is not in ``seen``.
                refused = [_refused(exchange.answer) for exchange in seen.exchanges]
                assert any(refused) or not refused
            else:
                needless.append(permission)
            if name == WORKER:
                await roles.reset(world, secured)
    assert needless == []


# --- not more ---------------------------------------------------------------------------------


def _refused(answer: dict[str, Any]) -> bool:
    """The whole request is refused with 403, or each of its items by the security plugin."""
    if "items" in answer:
        found = [next(iter(item.values())) for item in answer["items"]]
        return all(item["status"] == 403 for item in found)
    if "docs" in answer:
        found = [item.get("error", {}).get("type") for item in answer["docs"]]
        return all(kind == "security_exception" for kind in found)
    # The node's own answers have the number, those of the security API the word.
    return answer.get("status") in (403, "FORBIDDEN")


def _bulk(*lines: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(line).encode() + b"\n" for line in lines)


def _writes(index: str, doc: str) -> dict[str, tuple[Any, ...]]:
    named = {"_index": index, "_id": doc}
    return {
        "bulk index": ("POST", "/_bulk", _bulk({"index": named}, {"body": "changed"})),
        "bulk update": ("POST", "/_bulk", _bulk({"update": named}, {"doc": {"body": "changed"}})),
        "bulk delete": ("POST", "/_bulk", _bulk({"delete": named})),
        "write": ("PUT", f"/{index}/_doc/{doc}", {"body": "changed"}),
        "delete": ("DELETE", f"/{index}/_doc/{doc}"),
        "delete index": ("DELETE", f"/{index}"),
        "refresh": ("POST", f"/{index}/_refresh"),
    }


def _outside(alias: str, own: str, doc: str, foreign: str) -> dict[str, tuple[Any, ...]]:
    """What neither role may do, with the platform's index ``own`` beside ``foreign``."""
    add = {"add": {"index": foreign, "alias": alias}}
    every: dict[str, Any] = {"query": {"match_all": {}}}
    lookup = {"index": foreign, "id": "1", "path": "body"}
    hashed = {"password": "synthetic-Pw-9917-x"}
    return {
        **{f"foreign {name}": found for name, found in _writes(foreign, "1").items()},
        "foreign search": ("POST", f"/{foreign}/_search", every),
        "foreign search beside the own": ("POST", f"/{own},{foreign}/_search", every),
        "foreign terms by a search of the own": (
            "POST",
            f"/{own}/_search",
            {"query": {"terms": {"asset_id": lookup}}},
        ),
        "foreign count": ("GET", f"/{foreign}/_count"),
        "foreign get": ("GET", f"/{foreign}/_doc/1"),
        "foreign mget": ("POST", f"/{foreign}/_mget", {"docs": [{"_id": "1"}]}),
        "foreign mget by the own": (
            "POST",
            f"/{own}/_mget",
            {"docs": [{"_index": foreign, "_id": "1"}]},
        ),
        "foreign mapping": ("GET", f"/{foreign}/_mapping"),
        "foreign aliases": ("GET", f"/{foreign}/_alias"),
        "foreign alias": ("PUT", f"/{foreign}/_alias/{alias}"),
        "foreign alias by actions": ("POST", "/_aliases", {"actions": [add]}),
        "search all": ("POST", "/_search", every),
        "search all by a pattern": ("POST", "/*/_search", every),
        "aliases of all": ("GET", "/_alias"),
        "an alias of all": ("GET", f"/_alias/{alias}"),
        "create outside": ("PUT", f"/{foreign}-new", {}),
        "create by a write": ("PUT", f"/{foreign}-new/_doc/1", {"body": "changed"}),
        "copy to outside": (
            "POST",
            "/_reindex",
            {"source": {"index": own}, "dest": {"index": f"{foreign}-new"}},
        ),
        "own settings": ("PUT", f"/{own}/_settings", {"index.blocks.write": True}),
        "own settings read": ("GET", f"/{own}/_settings"),
        "own mapping": ("PUT", f"/{own}/_mapping", {"properties": {"x": {"type": "keyword"}}}),
        "own close": ("POST", f"/{own}/_close"),
        "own delete by query": ("POST", f"/{own}/_delete_by_query", every),
        "own update by query": ("POST", f"/{own}/_update_by_query", every),
        "own point in time": ("POST", f"/{own}/_search/point_in_time?keep_alive=1m"),
        "security roles": ("GET", f"{roles.SECURITY}/roles"),
        "security users": ("GET", f"{roles.SECURITY}/internalusers"),
        "security new user": ("PUT", f"{roles.SECURITY}/internalusers/{foreign}", hashed),
        "security index": ("POST", "/.opendistro_security/_search", every),
        "security index write": ("PUT", "/.opendistro_security/_doc/roles", {"roles": "x"}),
        "cluster settings": ("GET", "/_cluster/settings"),
        "cluster settings write": (
            "PUT",
            "/_cluster/settings",
            {"transient": {"action.auto_create_index": "true"}},
        ),
        "cluster health": ("GET", "/_cluster/health"),
        "snapshots": ("GET", "/_snapshot/_all"),
        "snapshot repository": (
            "PUT",
            f"/_snapshot/{foreign}",
            {"type": "fs", "settings": {"location": "x"}},
        ),
        "tasks": ("GET", "/_tasks"),
        "pipelines": ("PUT", f"/_ingest/pipeline/{foreign}", {"processors": []}),
        "templates": ("PUT", f"/_index_template/{foreign}", {"index_patterns": [f"{alias}-m*"]}),
        "delete all": ("DELETE", "/*"),
        "delete all by name": ("DELETE", "/_all"),
    }


async def _state(secured: Secured, *indexes: str) -> list[Any]:
    """The documents, aliases, settings and mapping of ``indexes``, as ``admin`` reads them."""
    found: list[Any] = []
    for index in indexes:
        refreshed = await secured.call("POST", f"/{index}/_refresh")
        assert refreshed.status_code == 200
        described = (await secured.call("GET", f"/{index}")).json()
        documents = (await secured.call("GET", f"/{index}/_search?size=100")).json()
        assert documents["hits"]["total"]["value"] == 1
        found += [described, documents["hits"]["hits"]]
    return found


@pytest.fixture
async def foreign(secured: Secured) -> AsyncIterator[str]:
    """An index that is not the platform's, with one document."""
    name = f"f-{uuid4().hex[:16]}"
    path = f"/{name}/_doc/1?refresh=true"
    try:
        made = await secured.call("PUT", path, {"body": "foreign words"})
        assert made.status_code == 201, made.text
        yield name
    finally:
        for index in (name, f"{name}-new"):
            await secured.call("DELETE", f"/{index}")


async def _assert_refused(account: roles.Account, requests: dict[str, tuple[Any, ...]]) -> None:
    allowed = {}
    for label, request in requests.items():
        answer = await account.call(*request)
        if not _refused(answer.json()):
            allowed[label] = (answer.status_code, answer.text)
    assert allowed == {}


async def test_the_search_role_changes_nothing(
    world: World, secured: Secured, tmp_path: Path
) -> None:
    _, asset = await _indexed(world, secured)
    ((own, _),) = (await secured.call("GET", f"/_alias/{world.alias}")).json().items()
    before = await _state(secured, own)
    remove = {"remove": {"index": own, "alias": world.alias}}
    requests = {
        **_writes(own, f"{asset}:0"),
        "create": ("PUT", f"/{world.alias}-m1-new", {}),
        "set the alias": ("PUT", f"/{own}/_alias/{world.alias}"),
        "another alias": ("PUT", f"/{own}/_alias/{world.alias}-m1-other"),
        "remove the alias": ("DELETE", f"/{own}/_alias/{world.alias}"),
        "remove by actions": ("POST", "/_aliases", {"actions": [remove]}),
    }
    async with roles.account(secured, world.alias, ROLES[READER], tmp_path) as reader:
        await _assert_refused(reader, requests)
    assert await _state(secured, own) == before


@pytest.mark.parametrize("name", list(ROLES))
async def test_neither_role_reaches_beyond_the_index(
    world: World, secured: Secured, foreign: str, tmp_path: Path, name: str
) -> None:
    _, asset = await _indexed(world, secured)
    ((own, _),) = (await secured.call("GET", f"/_alias/{world.alias}")).json().items()
    before = await _state(secured, own, foreign)
    async with roles.account(secured, world.alias, ROLES[name], tmp_path) as user:
        assert (await user.call("POST", f"/{own}/_search", {})).status_code == 200
        await _assert_refused(user, _outside(world.alias, own, f"{asset}:0", foreign))
    assert await _state(secured, own, foreign) == before
    assert (await secured.call("GET", f"/{foreign}-new")).status_code == 404


# --- what the roles still allow: docs/developer-commands.md says so -----------------------------


async def test_the_worker_role_can_join_the_alias_of_another_application(
    world: World, secured: Secured, foreign: str, tmp_path: Path
) -> None:
    """Accepted by the node: only the index of an alias action is checked, not the alias. If this
    turns red with a new version, correct the documentation."""
    taken = f"{foreign}-alias"
    assert (await secured.call("PUT", f"/{foreign}/_alias/{taken}")).status_code == 200
    own = f"{world.alias}-m1-own"
    async with roles.account(secured, world.alias, ROLES[WORKER], tmp_path) as worker:
        assert (await worker.call("PUT", f"/{own}", {})).status_code == 200
        add = {"add": {"index": own, "alias": taken, "is_write_index": True}}
        joined = await worker.call("POST", "/_aliases", {"actions": [add]})
        assert joined.status_code == 200, joined.text
        # The other application's next write through its alias is the platform's to read ...
        written = await secured.call("PUT", f"/{taken}/_doc/2?refresh=true", {"body": "next"})
        assert (written.status_code, written.json()["_index"]) == (201, own)
        read = (await worker.call("POST", f"/{own}/_search", {})).json()["hits"]["hits"]
        assert [hit["_source"] for hit in read] == [{"body": "next"}]
        # ... and its search finds what is in the platform's index.
        found = (await secured.call("GET", f"/{taken}/_search")).json()["hits"]["hits"]
        assert {hit["_index"] for hit in found} == {foreign, own}
        # Its index itself stays closed, by its name and by the alias.
        for name in (foreign, taken):
            assert _refused((await worker.call("POST", f"/{name}/_search", {})).json())


@pytest.mark.parametrize("name", list(ROLES))
async def test_either_role_can_open_a_scroll_and_not_close_it(
    world: World, secured: Secured, tmp_path: Path, name: str
) -> None:
    own = f"{world.alias}-m1-own"
    assert (await secured.call("PUT", f"/{own}/_doc/1?refresh=true", {})).status_code == 201
    async with roles.account(secured, world.alias, ROLES[name], tmp_path) as user:
        opened = await user.call("POST", f"/{own}/_search?scroll=1m", {})
        assert opened.status_code == 200
        held = {"scroll_id": opened.json()["_scroll_id"]}
        assert _refused((await user.call("DELETE", "/_search/scroll", held)).json())
    assert (await secured.call("DELETE", "/_search/scroll", held)).status_code == 200


# --- the changed request ----------------------------------------------------------------------


@pytest.fixture(params=["plain", "secured"])
def stand_in(request: pytest.FixtureRequest) -> Secured | None:
    """The secured node, or ``None`` for the plain one."""
    return request.getfixturevalue("secured") if request.param == "secured" else None


async def test_the_alias_is_read_as_before(
    world: World, stand_in: Secured | None, tmp_path: Path
) -> None:
    """``GET /<alias>/_alias/<alias>`` as ``brain_index`` finds what ``GET /_alias/<alias>``
    finds as ``admin``, whatever the alias is."""
    if stand_in is None:
        await _assert_read_as_before(world, world.call)
        return
    async with roles.account(stand_in, world.alias, ROLES[WORKER], tmp_path) as worker:
        world.settings = worker.settings(world)
        await _assert_read_as_before(world, stand_in.call)


async def _assert_read_as_before(
    world: World, admin: Callable[..., Awaitable[httpx.Response]]
) -> None:
    alias = world.alias
    names = first, second, other = f"{alias}-m1-a", f"{alias}-m1-b", f"{alias}-other"
    client = OpenSearchClient(world.settings)

    async def assert_found(*expected: str) -> None:
        old = await admin("GET", f"/_alias/{alias}")
        assert (sorted(old.json()) if old.status_code == 200 else []) == list(expected)
        assert old.status_code == (200 if expected else 404)
        assert await client.alias_targets(alias) == list(expected)

    async def point(*to: str) -> None:
        actions = [{"remove": {"index": f"{alias}-*", "alias": alias, "must_exist": False}}]
        actions += [{"add": {"index": name, "alias": alias}} for name in to]
        assert (await admin("POST", "/_aliases", {"actions": actions})).status_code == 200

    try:
        await assert_found()
        for name in names:
            body = {"settings": {"number_of_replicas": 0, "number_of_shards": 1}}
            assert (await admin("PUT", f"/{name}", body)).status_code == 200
        await assert_found()  # indexes, but no alias
        await point(first)
        await assert_found(first)
        await point(first, second)
        await assert_found(first, second)
        await point(other)  # not one of the platform's
        await assert_found(other)
        for name in names:
            await admin("DELETE", f"/{name}")
        await assert_found()
        assert (await admin("PUT", f"/{alias}", {})).status_code == 200
        await assert_found()  # an index of the alias's name is no alias
    finally:
        await client.aclose()


# --- a missing permission is not silent -------------------------------------------------------

# Each pair: the node refuses the whole request, or answers 200 with an error for each item.
MISSING = [
    (WORKER, "cluster_permissions", "indices:data/write/bulk", IndexRejected),
    (WORKER, "allowed_actions", "indices:data/write/index", IndexRejected),
    (READER, "cluster_permissions", "indices:data/read/mget", IndexRejected),
    (READER, "allowed_actions", "indices:data/read/mget*", IndexUnavailable),
]


@pytest.mark.parametrize(("name", "where", "permission", "kind"), MISSING)
async def test_a_missing_permission_is_a_fixed_error(
    world: World,
    secured: Secured,
    tmp_path: Path,
    name: str,
    where: str,
    permission: str,
    kind: type[SearchError],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    source, asset = await _indexed(world, secured)
    ((own, _),) = (await secured.call("GET", f"/_alias/{world.alias}")).json().items()
    stored = ""
    error: BaseException
    less = roles.without(ROLES[name], where, permission)
    async with roles.account(secured, world.alias, less, tmp_path) as user:
        settings = world.settings = user.settings(world)
        caplog.clear()  # the setup, as another user, logs the name of the index it makes
        _log_everything(caplog, monkeypatch)
        if name == WORKER:
            await world.add(source, "b", lines("other words"))
            embedder = FakeEmbedder()
            error, stored = await _run_job(world, settings, embedder)
        else:
            with pytest.raises(SearchError) as caught:
                await q.find(world, "zebra", source, embedder=FakeEmbedder())
            error = caught.value
        records = list(caplog.records)
    assert type(error) is kind
    assert str(error) == kind.text
    assert any(record.name.startswith("httpcore") for record in records)
    assert set(await world.entries()) == {asset}

    everything = stored + _shown(records, [])
    # The words of the node's answer, and what they name; ``httpx`` logs the path of a request,
    # so the index is looked for in the platform's own records and in the error.
    told = ("no permissions for", "security_exception", permission.rstrip("*"), user.name)
    for form in (*told, user.role, *_forms(user.name, user.password)):
        assert form not in everything
    own_records = [record for record in records if record.name.split(".")[0] == "brain"]
    said = stored + _shown(own_records, []) + f"{error} {error!r} {error.args}"
    for form in (*told, own, world.alias, *_forms(user.name, user.password)):
        assert form not in said
