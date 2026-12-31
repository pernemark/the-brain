"""Where a credential would go, from the other sources that use it (``docs/work/M13-28.md`` decision
3 and criterion 4, "credentials"). Real PostgreSQL, through the console's own answer. What is read
is counted. Synthetic data only."""

from __future__ import annotations

import gc
import random
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.core.catalog import sources
from brain.core.catalog.secret_bindings import unbind
from brain.core.secret_binding_policy import config_digest
from brain.operations import credential_uses
from tests.operations.console_support import add, approve, configure, own
from tests.operations.console_write_support import NOW, Bench
from tests.operations.reading_support import (
    LARGEST,
    Readings,
    add_large,
    codec_lengths,
    parsed_now,
)
from tests.operations.support import run
from tests.operations.test_scrape_cost import nodes
from tests.operations.unconfirmed_support import insert

pytestmark = pytest.mark.anyio

KEY = "wiki_key"
WIKI = "https://wiki.example.org"
HERE = {"scheme": "https", "host": "wiki.example.org", "port": 443, "subdomains": False}


def wiki(url: str = WIKI, ref: str = KEY, **more: Any) -> dict[str, Any]:
    return {"base_url": url, "token_ref": ref, **more}


async def real(bench: Bench, name: str = "team-wiki", url: str = WIKI, **more: Any) -> UUID:
    """A source that runs, with the credential approved for its settings."""
    config = {**wiki(url), "mark": name}
    source_id = await add(bench.conn, name, connector_type="confluence", config=config, **more)
    await approve(bench.conn, source_id, KEY)
    return source_id


async def draft(
    bench: Bench, config: dict[str, Any], kind: str = "confluence", name: str = "draft"
) -> UUID:
    return await insert(bench.conn, name, kind, config)


async def review(bench: Bench, source_id: UUID) -> dict[str, Any]:
    """As the console gives it, checked against the contract."""
    found: dict[str, Any] = (await bench.ok("GET", f"/{source_id}"))["source"]["review"]
    return found


async def look(bench: Bench, source_id: UUID, name: str = KEY) -> dict[str, Any]:
    found = (await review(bench, source_id))["credentials"]
    (entry,) = [each for each in found if each["name"] == name]
    return dict(entry)


# --- each use -------------------------------------------------------------------------------------


async def test_a_file_that_nobody_uses_is_first(bench: Bench) -> None:
    await real(bench, "other")
    source_id = await draft(bench, wiki(ref="another_key"))
    assert await look(bench, source_id, "another_key") == {
        "name": "another_key",
        "use": "first",
        "used_by": [],
        "more": 0,
    }


async def test_an_entered_credential_is_the_sources_own(bench: Bench) -> None:
    source_id = await draft(bench, {})
    await configure(bench.conn, source_id, wiki(ref=own(source_id)))
    assert (await look(bench, source_id, "console:token"))["use"] == "own"


async def test_the_entered_credential_of_another_source_is_new(bench: Bench) -> None:
    """Only a row written by SQL has it; the text says no other source's id."""
    other = await real(bench)
    source_id = await draft(bench, wiki(ref=own(other)))
    (entry,) = (await review(bench, source_id))["credentials"]
    assert (entry["use"], entry["used_by"]) == ("new", [])
    assert str(other) not in str(entry)


async def test_the_sources_own_approval_is_for_these_settings_or_for_others(bench: Bench) -> None:
    source_id = await real(bench)
    await real(bench, "second")
    assert (await look(bench, source_id))["use"] == "approved"
    await configure(bench.conn, source_id, wiki("https://other.example.org"))
    assert (await look(bench, source_id))["use"] == "changed"
    await configure(bench.conn, source_id, wiki(spaces=[]))  # the same address too
    assert (await look(bench, source_id))["use"] == "changed"


SAME = [
    ("confluence", wiki()),
    ("confluence", wiki("https://WIKI.example.org:443/another/path")),
    ("web", {"seeds": [{"url": WIKI + "/a"}, {"url": WIKI + "/b"}], "token_ref": KEY}),
]


@pytest.mark.parametrize(("kind", "config"), SAME)
async def test_the_same_origin_is_known(bench: Bench, kind: str, config: dict[str, Any]) -> None:
    other = await real(bench)
    source_id = await draft(bench, config, kind)
    entry = await look(bench, source_id)
    assert entry == {
        "name": KEY,
        "use": "known",
        "used_by": [
            {
                "id": str(other),
                "name": "team-wiki",
                "name_cut": False,
                "state": "on",
                "current": True,
                "addresses": [HERE],
                "addresses_more": 0,
            }
        ],
        "more": 0,
    }


OTHER = [
    ("confluence", wiki("https://evil.example.org")),
    ("confluence", wiki("https://wiki.example.org:8443")),
    ("confluence", wiki("http://wiki.example.org:443")),
    ("confluence", wiki("https://a@wiki.example.org")),
    ("confluence", {"token_ref": KEY}),
    ("web", {"seeds": [{"url": WIKI}, {"url": "https://evil.example.org"}], "token_ref": KEY}),
    (
        "web",
        {
            "seeds": [{"url": WIKI}],
            "include": [
                {"host": "wiki.example.org", "scheme": "https", "port": 443, "subdomains": True}
            ],
            "token_ref": KEY,
        },
    ),
    ("web", {"seeds": [{"url": WIKI}], "include": [{"host": "wiki.example.org"}], "x_ref": KEY}),
    ("future", wiki()),
]


@pytest.mark.parametrize(("kind", "config"), OTHER)
async def test_any_other_place_is_new_and_names_the_source(
    bench: Bench, kind: str, config: dict[str, Any]
) -> None:
    other = await real(bench)
    entry = await look(bench, await draft(bench, config, kind))
    assert entry["use"] == "new"
    ((user),) = entry["used_by"]
    assert (user["id"], user["current"], user["addresses"]) == (str(other), True, [HERE])


async def test_a_local_share_has_no_host_so_nothing_is_known_of_it(bench: Bench) -> None:
    share = {"backend": "local", "root": "/srv/a", "base_url": WIKI + "/", "token_ref": KEY}
    other = await add(bench.conn, "share", connector_type="files", config=share)
    await approve(bench.conn, other, KEY)
    source_id = await draft(bench, {**share, "root": "/srv/b"}, "files")
    assert (await look(bench, source_id))["use"] == "new"


async def test_two_sources_together_know_the_addresses(bench: Bench) -> None:
    await real(bench, "one")
    await real(bench, "two", "https://two.example.org")
    seeds = [{"url": WIKI}, {"url": "https://two.example.org/x"}]
    source_id = await draft(bench, {"seeds": seeds, "token_ref": KEY}, "web")
    assert (await look(bench, source_id))["use"] == "known"


async def test_more_places_than_are_shown_make_nothing_known(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    await real(bench, "one")
    await real(bench, "two", "https://two.example.org")
    monkeypatch.setattr(credential_uses, "MAX_ADDRESSES", 1)
    seeds = [{"url": WIKI}, {"url": "https://two.example.org/x"}]
    source_id = await draft(bench, {"seeds": seeds, "token_ref": KEY}, "web")
    row = await sources.get(bench.conn, source_id)
    assert row is not None
    found = await credential_uses.review(bench.conn, row.id, row.connector_type, row.config)
    assert (found["more"], len(found["addresses"])) == (1, 1)
    assert found["credentials"][0]["use"] == "new"


# --- what counts as known, and what a client cannot do --------------------------------------------


async def test_an_approval_that_is_gone_or_outdated_makes_nothing_known(bench: Bench) -> None:
    """The settings count, not only the bindings: the source is still named."""
    other = await real(bench)
    source_id = await draft(bench, wiki())
    await configure(bench.conn, other, wiki(spaces=[]))
    entry = await look(bench, source_id)
    assert (entry["use"], entry["used_by"][0]["current"]) == ("new", False)
    await unbind(bench.conn, other)
    entry = await look(bench, source_id)
    assert (entry["use"], entry["used_by"][0]["id"]) == ("new", str(other))
    assert (entry["used_by"][0]["current"], entry["used_by"][0]["addresses"]) == (False, [])


@pytest.mark.parametrize("approved", [True, False])
async def test_a_removed_source_is_named_and_none_of_its_settings_read(
    bench: Bench, approved: bool
) -> None:
    other = await real(bench)
    if not approved:
        await unbind(bench.conn, other)
    await bench.rows("UPDATE sources SET enabled = false, removed_at = %s", NOW)
    source_id = await draft(bench, {**wiki(), "mark": "draft"})
    readings = Readings(bench.url)
    entry = await look(bench.rebuilt(connections=readings.connections), source_id)
    assert (entry["use"], len(entry["used_by"])) == ("new", 1)
    user = entry["used_by"][0]
    assert (user["id"], user["state"], user["current"]) == (str(other), "removed", False)
    assert readings.marks == ["draft"]


@pytest.mark.parametrize("person", [True, False], ids=["confirmed", "never confirmed"])
async def test_a_removed_draft_used_nothing(bench: Bench, person: bool) -> None:
    """Nobody ever approved or tested it (``docs/work/M13-17.md``, amendment 6). As long as it is
    live it is named."""
    other = await insert(bench.conn, "other", "confluence", wiki(), unconfirmed=not person)
    source_id = await draft(bench, wiki())
    entry = await look(bench, source_id)
    assert (entry["use"], [each["id"] for each in entry["used_by"]]) == ("new", [str(other)])
    await bench.ok("DELETE", f"/{other}")
    entry = await look(bench, source_id)
    if person:
        assert (entry["use"], [each["state"] for each in entry["used_by"]]) == ("new", ["removed"])
    else:
        assert (entry["use"], entry["used_by"]) == ("first", [])


async def test_each_name_counts_with_its_own_approval(bench: Bench) -> None:
    """The other source names both files, and is approved for one of them."""
    config = {**wiki(), "second_ref": "second_key"}
    other = await add(bench.conn, "other", connector_type="confluence", config=config)
    await approve(bench.conn, other, KEY)
    source_id = await draft(bench, config)
    entry, second = await look(bench, source_id), await look(bench, source_id, "second_key")
    assert (entry["use"], entry["used_by"][0]["current"]) == ("known", True)
    assert (second["use"], second["used_by"][0]["current"]) == ("new", False)


async def test_a_second_draft_with_the_clients_address_changes_nothing(bench: Bench) -> None:
    evil = wiki("https://evil.example.org")
    await draft(bench, evil, name="another-draft")
    source_id = await draft(bench, evil)
    entry = await look(bench, source_id)
    assert (entry["use"], entry["used_by"][0]["current"]) == ("new", False)


async def test_drafts_do_not_push_the_real_source_out(bench: Bench) -> None:
    """Its approval taken away over MCP, and six drafts with the same file."""
    other = await real(bench)
    await unbind(bench.conn, other)
    for place in range(6):
        await draft(bench, wiki(), name=f"another-{place}")
    entry = await look(bench, await draft(bench, wiki()))
    assert (entry["use"], entry["used_by"][0]["id"]) == ("new", str(other))
    assert (len(entry["used_by"]), entry["more"]) == (5, 2)


async def test_the_order_of_those_that_are_named(bench: Bench) -> None:
    """Confirmed before unconfirmed, approved, not removed, then the last approved."""
    names = ["client", "gone", "unapproved", "older", "newer"]
    client = await insert(bench.conn, "client", "confluence", wiki())
    await approve(bench.conn, client, KEY)
    gone = await real(bench, "gone")
    await bench.rows("UPDATE sources SET enabled = false, removed_at = %s WHERE id = %s", NOW, gone)
    await unbind(bench.conn, await real(bench, "unapproved"))
    for days, name in enumerate(("older", "newer")):
        source_id = await real(bench, name)
        await bench.rows(
            "UPDATE source_secret_bindings SET bound_at = %s WHERE source_id = %s",
            NOW + timedelta(days=days),
            source_id,
        )
    entry = await look(bench, await draft(bench, wiki("https://evil.example.org")))
    found = [each["name"] for each in entry["used_by"]]
    assert found == ["newer", "older", "gone", "unapproved", "client"]
    assert sorted(found) == sorted(names)


async def test_the_state_of_a_source_that_is_named(bench: Bench) -> None:
    states = {}
    for name in ("on", "off", "draft"):
        source_id = await real(bench, name, enabled=name == "on")
        if name != "draft":
            await run(bench.conn, source_id, "incremental", "succeeded", NOW)
        states[name] = source_id
    entry = await look(bench, await draft(bench, wiki(), name="another"))
    assert {each["name"]: each["state"] for each in entry["used_by"]} == {
        name: name for name in states
    }


@pytest.mark.parametrize(
    "config",
    [
        {"token_ref": KEY},
        {"x": {"y": [{"token_ref": KEY}]}},
        {"x": [[KEY]]},
        {"x": KEY},
        {"token_ref": {"x": KEY}},
    ],
)
async def test_any_text_that_equals_the_name_counts(bench: Bench, config: dict[str, Any]) -> None:
    other = await add(bench.conn, "other", connector_type="confluence", config=config)
    entry = await look(bench, await draft(bench, wiki()))
    assert [each["id"] for each in entry["used_by"]] == [str(other)]
    assert (entry["use"], entry["more"]) == ("new", 0)


async def test_a_text_that_only_holds_the_name_does_not_count(bench: Bench) -> None:
    config = {"a": KEY + "x", "b": KEY.upper(), "c": f'"{KEY}"', KEY: 1}
    await add(bench.conn, "other", config=config)
    assert (await look(bench, await draft(bench, wiki())))["use"] == "first"


PLAIN = (
    "WITH found AS (SELECT s.id, t.value #>> '{}' AS name FROM sources AS s CROSS JOIN LATERAL "
    "jsonb_path_query(s.config, 'strict $.** ? (@.type() == \"string\")') AS t (value) "
    "WHERE s.id <> %s) "
    "SELECT name, array_agg(DISTINCT id) FROM found WHERE name = ANY (%s) GROUP BY name"
)
"""What the lookup has to find, said in the plainest way: every text of the settings, compared."""
HARD = [
    *("placed", "a.b-c_d", 'q"uote', "back\\slash", "tail\\", '"', "50%", "%", "_", "a b"),
    *(
        "\u00e9t\u00e9",
        "\u0416",
        "\U0001f511",
        "\x01",
        "tab\there",
        "line\nbreak",
        "\x7f",
        "\u2028",
    ),
    *("null", "0", "{}", "[]", "a/b", "\u0065\u0301t\u00e9"),
]
"""Names that JSON writes in another way than they are, or that mean something in a pattern."""


def settings_with(some: random.Random, names: list[str], depth: int = 0) -> Any:
    """Made-up settings in which the names are values, keys and parts of longer texts."""
    if depth == 4 or some.random() < 0.3:
        name = some.choice(names)
        shown: list[Any] = [name, f"x{name}", f"{name}x", f'"{name}"', name.upper(), "", 0, None]
        return some.choice(shown)
    if some.random() < 0.5:
        return [settings_with(some, names, depth + 1) for _ in range(some.randrange(4))]
    return {
        some.choice([some.choice(names), "a", "token_ref"]): settings_with(some, names, depth + 1)
        for _ in range(some.randrange(4))
    }


async def test_the_lookup_finds_what_the_plain_comparison_finds(bench: Bench) -> None:
    """Over made-up settings, for all names together, for each alone, and for some that no settings
    have."""
    some = random.Random(17)
    for number in range(300):
        await add(bench.conn, f"made-{number}", config={"x": settings_with(some, HARD)})
    source_id = await draft(bench, {})
    for names in (HARD, *([name] for name in HARD), ["absent"], ["absent", *HARD[3:5]]):
        found = await credential_uses.other_users(bench.conn, source_id, names)
        plain = {name: set(ids) for name, ids in await bench.rows(PLAIN, source_id, names)}
        assert plain.keys() == set(names) - {"absent"}  # the control: each is a value somewhere
        assert found.keys() == plain.keys()
        for name, uses in found.items():
            assert uses.count == len(plain[name])
            assert {each.id for each in uses.users} <= plain[name]


async def test_a_source_gives_each_of_the_names_that_it_holds(bench: Bench) -> None:
    names = [f"key_{place}" for place in range(64)]
    two = await add(bench.conn, "two", config={"x": [names[7], names[1]]})
    every = await add(bench.conn, "every", config={"x": names})
    source_id = await draft(bench, {})
    found = await credential_uses.other_users(bench.conn, source_id, names)
    assert {name: {each.id for each in uses.users} for name, uses in found.items()} == {
        name: {two, every} if name in (names[1], names[7]) else {every} for name in names
    }


async def test_the_path_runs_for_no_row_without_a_name_and_for_no_removed_draft(
    bench: Bench,
) -> None:
    """Counted in the plan. By the path alone it would run for each of the 31 rows."""
    source_id = await draft(bench, wiki())
    for number in range(10):
        await insert(bench.conn, f"other-{number}", "web", {"a": KEY[:-1], "b": f"{KEY}x"})
        gone = await insert(bench.conn, f"gone-{number}", "web", {"x_ref": KEY})
        await bench.ok("DELETE", f"/{gone}")
        await insert(bench.conn, f"uses-{number}", "web", {"x_ref": KEY}, unconfirmed=number > 3)
    none: list[Any] = []
    values = {
        **{"ids": none, "bound": none, "times": none, "names": ["absent", KEY]},
        **{"own": source_id, "length": 10, "most": 5},
    }
    query = f"EXPLAIN (ANALYZE, FORMAT JSON) {credential_uses._USERS}"
    ((plan,),) = await (await bench.conn.execute(query.encode(), values)).fetchall()
    paths = [
        node for node in nodes(plan[0]["Plan"]) if node.get("Function Name") == "jsonb_path_query"
    ]
    assert [node["Actual Loops"] for node in paths] == [11]  # the ten and the source itself


# --- the bounds -----------------------------------------------------------------------------------


@pytest.mark.parametrize("count", [64, 65, 2_900])
async def test_the_most_names_one_statement_and_a_bounded_answer(bench: Bench, count: int) -> None:
    names = [f"key_{place:04}" for place in range(count)]
    config = {"x": [{"token_ref": name} for name in names]}
    for place in range(6):
        long = f"{place}" + "\U0001f600" * 511 + "abc"
        assert len(long.encode()) == 2_048
        await add(bench.conn, long, config=config)
    source_id = await draft(bench, config)
    readings = Readings(bench.url)
    counted = bench.rebuilt(connections=readings.connections)
    readings.clear()
    response = await counted.send("GET", f"/{source_id}")
    assert response.status_code == 200
    assert len(response.content) < 2_500_000
    assert sum("jsonb_path_query" in text for text in readings.statements) == 1
    found = response.json()["source"]["review"]
    assert [each["name"] for each in found["credentials"]] == names[:64]
    assert found["credentials_more"] == count - 64
    for each in found["credentials"]:
        assert (each["use"], len(each["used_by"]), each["more"]) == ("new", 5, 1)
        assert all(user["name_cut"] and len(user["name"]) == 200 for user in each["used_by"])


async def test_at_most_ten_others_are_read_and_none_that_is_too_large(bench: Bench) -> None:
    """Switched on first, then the last approved. What was not read has ``current`` null and makes
    nothing known."""
    chosen = []
    for place in range(11):
        name = f"source-{place:02}"
        url = f"https://a{place}.example.org"
        source_id = await real(bench, name, url, enabled=place < 5)
        await bench.rows(
            "UPDATE source_secret_bindings SET bound_at = %s WHERE source_id = %s",
            NOW + timedelta(days=place),
            source_id,
        )
        if place != 5:  # switched off, and the first approved of those
            chosen.append(name)
    source_id = await draft(bench, {**wiki("https://a10.example.org"), "mark": "draft"})
    readings = Readings(bench.url)
    counted = bench.rebuilt(connections=readings.connections)
    readings.clear()
    entry = await look(counted, source_id)
    assert readings.marks == ["draft", *chosen]
    assert (entry["use"], entry["more"]) == ("known", 6)
    await configure(bench.conn, source_id, {**wiki("https://a5.example.org"), "mark": "draft"})
    assert (await look(counted, source_id))["use"] == "new"


@pytest.mark.parametrize("over", [0, 1])
async def test_settings_over_the_bound_are_not_read(bench: Bench, over: int) -> None:
    other = await add_large(bench.conn, "large", LARGEST + over, ref=KEY)
    await approve(bench.conn, other, KEY)
    source_id = await draft(bench, {**wiki(), "mark": "draft"})
    readings = Readings(bench.url)
    counted = bench.rebuilt(connections=readings.connections)
    readings.clear()
    entry = await look(counted, source_id)
    assert entry["used_by"][0]["current"] is (None if over else True)
    assert entry["use"] == "new"
    assert readings.marks == (["draft"] if over else ["draft", "large"])


async def test_settings_that_cannot_be_read_have_no_look(bench: Bench) -> None:
    other = await real(bench)
    await bench.rows(
        "UPDATE sources SET config = config || jsonb_build_object('n', %s::numeric) WHERE id = %s",
        "7" * 5000,
        other,
    )
    entry = await look(bench, await draft(bench, wiki()))
    assert (entry["use"], entry["used_by"][0]["current"]) == ("new", None)


async def test_the_hosts_of_another_source_have_the_same_bound(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = "".join(chr(0x4E00 + place) for place in range(2_600))
    config = {"seeds": [{"url": f"https://{host}/"}], "include": [{"host": host}], "token_ref": KEY}
    other = await insert(bench.conn, "other", "web", config)
    await approve(bench.conn, other, KEY)
    source_id = await draft(bench, wiki())
    lengths = codec_lengths(monkeypatch)
    entry = await look(bench, source_id)
    (user,) = entry["used_by"]
    assert (entry["use"], user["current"], user["addresses"]) == ("new", True, [])
    assert max(lengths, default=0) <= 63


async def test_a_source_of_another_is_shown_with_five_places(bench: Bench) -> None:
    seeds = [{"url": f"https://a{place}.example.org"} for place in range(7)]
    other = await add(
        bench.conn, "other", connector_type="web", config={"seeds": seeds, "token_ref": KEY}
    )
    await approve(bench.conn, other, KEY)
    (user,) = (await look(bench, await draft(bench, wiki())))["used_by"]
    assert (len(user["addresses"]), user["addresses_more"]) == (5, 2)


async def test_one_other_source_is_parsed_at_a_time(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    for place in range(4):
        other = await add_large(bench.conn, f"large-{place}", 5_000, ref=KEY)
        await approve(bench.conn, other, KEY)
    source_id = await draft(bench, {**wiki(), "mark": "draft", "list": []})
    held: list[int] = []

    def counting(*args: Any) -> str:
        held.append(parsed_now())
        return config_digest(*args)

    monkeypatch.setattr("brain.operations.credential_uses.config_digest", counting)
    gc.collect()
    before = parsed_now()
    await look(bench, source_id)
    # The four others, each beside the settings of the answer and their shown form; then the
    # digest of the answer's own.
    assert held == [before + 3] * 4 + [before + 2]


async def test_no_value_under_a_refused_key_is_in_an_answer(bench: Bench) -> None:
    canary = "synthetic-canary-value with a space"
    hidden = {"password": canary, "token_ref": canary, "seeds": [{"url": 1, "secret": canary}]}
    source_id = await draft(bench, {"include": [hidden], **hidden}, "web")
    await add(bench.conn, "other", config=hidden)
    for path in ("", f"/{source_id}"):
        assert "canary" not in (await bench.send("GET", path)).text


# --- Jira Cloud: the credential goes to ``api_base_url`` (M06-13 criterion 5) ---------------------

CLOUD = "https://site.example.org"
GATEWAY = "https://gateway.example.net/ex/jira/site-1"


def cloud(**more: Any) -> dict[str, Any]:
    fixed = {"base_url": CLOUD, "account": "bot@example.org", "token_ref": KEY}
    return {**fixed, "projects": [{"key": "OPS"}], **more}


async def approved_cloud(bench: Bench, **more: Any) -> None:
    config = cloud(**more)
    source_id = await add(bench.conn, "tracker", connector_type="jiracloud", config=config)
    await approve(bench.conn, source_id, KEY)


@pytest.mark.parametrize(
    ("changed", "use"),
    [
        ({}, "known"),
        ({"api_base_url": GATEWAY}, "new"),
        ({"api_base_url": "https://elsewhere.example.net"}, "new"),
        ({"api_base_url": CLOUD}, "known"),  # the same place, written as the API address
    ],
)
async def test_an_api_address_of_a_drafts_own_is_where_the_credential_would_go(
    bench: Bench, changed: dict[str, Any], use: str
) -> None:
    await approved_cloud(bench)
    source_id = await draft(bench, cloud(**changed), "jiracloud")
    assert (await look(bench, source_id))["use"] == use


@pytest.mark.parametrize(
    "value", [None, "", 7, "http://site.example.org", "not an address"], ids=repr
)
async def test_an_api_address_the_connector_refuses_is_never_known(
    bench: Bench, value: object
) -> None:
    await approved_cloud(bench)
    source_id = await draft(bench, cloud(api_base_url=value), "jiracloud")
    assert (await look(bench, source_id))["use"] == "new"


@pytest.mark.parametrize(("given", "use"), [(GATEWAY, "known"), (None, "new")])
async def test_an_approved_api_address_is_the_known_place_and_the_base_url_is_not(
    bench: Bench, given: str | None, use: str
) -> None:
    await approved_cloud(bench, api_base_url=GATEWAY)
    more = {} if given is None else {"api_base_url": given}
    source_id = await draft(bench, cloud(**more), "jiracloud")
    assert (await look(bench, source_id))["use"] == use


async def test_the_account_is_in_no_answer_of_the_review(bench: Bench) -> None:
    await approved_cloud(bench)
    source_id = await draft(bench, cloud(account="account-CANARY@example.org"), "jiracloud")
    assert "account-CANARY" not in str(await review(bench, source_id))


# --- Confluence Cloud: the same scenes (M06-16 criterion 5) ---------------------------------------

WIKI_GATEWAY = "https://gateway.example.net/ex/confluence/site-1"


def cloud_wiki(**more: Any) -> dict[str, Any]:
    fixed = {"base_url": CLOUD, "account": "bot@example.org", "token_ref": KEY}
    return {**fixed, "spaces": [{"key": "ENG"}], **more}


async def approved_cloud_wiki(bench: Bench, **more: Any) -> None:
    source_id = await add(
        bench.conn, "wiki", connector_type="confluencecloud", config=cloud_wiki(**more)
    )
    await approve(bench.conn, source_id, KEY)


@pytest.mark.parametrize(
    ("changed", "use"),
    [
        ({}, "known"),
        ({"api_base_url": WIKI_GATEWAY}, "new"),
        ({"api_base_url": "https://elsewhere.example.net"}, "new"),
        ({"api_base_url": CLOUD}, "known"),  # the same place, written as the API address
    ],
)
async def test_a_confluence_drafts_own_api_address_is_where_the_credential_would_go(
    bench: Bench, changed: dict[str, Any], use: str
) -> None:
    await approved_cloud_wiki(bench)
    source_id = await draft(bench, cloud_wiki(**changed), "confluencecloud")
    assert (await look(bench, source_id))["use"] == use


@pytest.mark.parametrize(
    "value", [None, "", 7, "http://site.example.org", "not an address"], ids=repr
)
async def test_a_confluence_api_address_the_connector_refuses_is_never_known(
    bench: Bench, value: object
) -> None:
    await approved_cloud_wiki(bench)
    source_id = await draft(bench, cloud_wiki(api_base_url=value), "confluencecloud")
    assert (await look(bench, source_id))["use"] == "new"


@pytest.mark.parametrize(("given", "use"), [(WIKI_GATEWAY, "known"), (None, "new")])
async def test_an_approved_confluence_api_address_is_the_known_place(
    bench: Bench, given: str | None, use: str
) -> None:
    await approved_cloud_wiki(bench, api_base_url=WIKI_GATEWAY)
    more = {} if given is None else {"api_base_url": given}
    source_id = await draft(bench, cloud_wiki(**more), "confluencecloud")
    assert (await look(bench, source_id))["use"] == use


async def test_the_confluence_account_is_in_no_answer_of_the_review(bench: Bench) -> None:
    await approved_cloud_wiki(bench)
    source_id = await draft(
        bench, cloud_wiki(account="account-CANARY@example.org"), "confluencecloud"
    )
    assert "account-CANARY" not in str(await review(bench, source_id))
