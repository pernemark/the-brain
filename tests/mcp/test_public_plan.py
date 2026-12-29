"""M10-9: an MCP client plans against the public corpus, and every source it cites opens and says
what the plan says it says. The planner here is a script that makes no judgement: **this shows that
the way holds, not that a plan is any good.** From an empty catalog, through the five real
connectors and jobs, on real PostgreSQL, the object store, OpenSearch, Zoekt and Tika. The work
items and questions are this test's own."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from brain.evaluation.command_config import load_manifest
from tests.connectors.github.org_fake import ALPHA
from tests.connectors.github.org_git import point
from tests.evaluation.public_fakes import CORPUS
from tests.evaluation.public_world import World, public_world
from tests.evaluation.test_public_corpus_end_to_end import _named_part
from tests.mcp.planning import call as one_call
from tests.mcp.planning import check as by_hand
from tests.mcp.planning.checker import check, fold
from tests.mcp.planning.client import connected
from tests.mcp.planning.hold import SOURCES, served
from tests.mcp.planning.planner import Planned, plan

pytestmark = pytest.mark.anyio

DOWNLOADS: Final = "Make concurrent downloads into the local repository safe"
ACCESS: Final = "Svar på en anmodning om indsigt i personoplysninger"  # Danish
TRANSPORT: Final = "Add preemptive authentication to the HTTP transport"
WORK_ITEMS: Final = {
    DOWNLOADS: (
        "lock contention on metadata prefix files",
        "PartialFile",  # the class of the removed file
        "NamedLockFactorySupport doGetLock",
        "parallel builds in Maven 3",
        "busy loop without any possibility to be stopped",
    ),
    ACCESS: (
        "indsigtsret anmodning om adgang til personoplysninger",  # the web pages, in Danish
        "rett til innsyn i personopplysninger",  # the file share, in Norwegian
    ),
    TRANSPORT: (
        "preemptive authentication HTTP transport",
        "transport http should retry on failures",
        "known issues of the transporters",
    ),
}
_TYPES: Final = {
    "docs.example.test": "web",
    "files.example.test": "files",
    "github.com": "github",
    "wiki.example.test": "confluence",
    "jira.example.test": "jira",
}
_COMMIT: Final = re.compile(r"/blob/[0-9a-f]{40}/")


def _citations(planned: Planned) -> list[dict[str, Any]]:
    return [one for step in planned.data["steps"] for one in step["citations"]]


async def test_a_client_plans_and_every_citation_resolves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    links = load_manifest(CORPUS / "manifest.toml").links
    closed = _named_part(links)
    async with public_world(monkeypatch) as world:
        await world.sync(*SOURCES)
        calls: list[dict[str, Any]] = []
        async with served(world, calls.append) as url:
            plans = await _the_way_holds(world, url, calls, links)
            await _both_modes(world, url, plans[ACCESS])
            await _the_other_caller(world, url, links, closed, plans[ACCESS])
            await _by_hand(world, url, plans[ACCESS], tmp_path, capsys)
            await _an_older_revision(world, url, links, plans)


async def _the_way_holds(
    world: World, url: str, calls: list[dict[str, Any]], links: frozenset[str]
) -> dict[str, Planned]:
    plans: dict[str, Planned] = {}
    async with connected(url, world.tokens["planner"]) as call:
        for item, questions in WORK_ITEMS.items():
            before = len(calls)
            made = plans[item] = await plan(call, item, questions, "planner")
            read = {
                (one["arguments"]["asset"], one["arguments"].get("revision"))
                for one in calls[before:]
                if one["name"] == "read"
            }
            assert {(one["asset"], one["revision"]) for one in _citations(made)} <= read, item
            assert await check(made.data, call, links) == [], item

    hosts = {
        item: {urlsplit(c["link"]).hostname for c in _citations(p)} for item, p in plans.items()
    }
    assert {_TYPES[str(host)] for found in hosts.values() for host in found} == set(_TYPES.values())
    # The Nordic work item cites pages in Danish and files in Norwegian.
    assert {"docs.example.test", "files.example.test"} <= hosts[ACCESS]
    assert any("/da/" in one["link"] for one in _citations(plans[ACCESS]))
    assert any(made.from_related for made in plans.values())
    assert any(one["name"] == "read" and "start" in one["arguments"] for one in calls)
    return plans


async def _both_modes(world: World, url: str, modern: Planned) -> None:
    async with connected(url, world.tokens["planner"], "legacy") as call:
        legacy = await plan(call, ACCESS, WORK_ITEMS[ACCESS], "planner")
    assert legacy.data == modern.data


async def _by_hand(
    world: World, url: str, made: Planned, directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The commands of the hand run (decision 4) work against the served world."""
    (directory / "url").write_text(url)
    (directory / "token").write_text(world.tokens["planner"])
    (directory / "plan.json").write_text(json.dumps(made.data))
    capsys.readouterr()
    assert await one_call.main([str(directory), "tools"]) == 0
    told = capsys.readouterr().out
    assert all(f"## {name}" in told for name in ("search", "read", "related"))
    assert await one_call.main([str(directory), "search", '{"query": "medlar"}']) == 0
    assert "results" in json.loads(capsys.readouterr().out)
    assert await by_hand.main([str(directory), str(directory / "plan.json")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {"citations": len(_citations(made)), "refused": []}


async def _the_other_caller(
    world: World,
    url: str,
    links: frozenset[str],
    closed: set[str],
    of_planner: Planned,
) -> None:
    async with connected(url, world.tokens["intern"]) as call:
        of_intern = await plan(call, ACCESS, WORK_ITEMS[ACCESS], "intern")
        assert await check(of_intern.data, call, links) == []
        assert not {one["link"] for one in _citations(of_intern)} & closed
        hidden = {
            (at, number)
            for at, step in enumerate(of_planner.data["steps"])
            for number, one in enumerate(step["citations"])
            if one["link"] in closed
        }
        assert hidden
        refused = await check(of_planner.data, call, links)
        assert {(one.step, one.citation) for one in refused} == hidden
        absent = await call("read", {"asset": str(uuid4())})
        assert absent == (True, "not_found")
        assert {(one.reason, one.answer) for one in refused} == {("not_found", absent[1])}


async def _an_older_revision(
    world: World, url: str, links: frozenset[str], plans: dict[str, Planned]
) -> None:
    removed = world.git.removed
    files = [c for p in plans.values() for c in _citations(p) if "/blob/" in c["link"]]
    gone = [one for one in files if one["link"].endswith(f"/{removed}")]
    kept = [one for one in files if one not in gone]
    assert gone
    assert kept

    point(world.git.remotes.paths[ALPHA], world.git.head)
    world.git.model.touch()
    await world.sync("github")

    async with connected(url, world.tokens["planner"]) as call:
        for one in kept:
            asked = {"asset": one["asset"], "revision": one["revision"]}
            if one["anchor"] is not None:
                asked["range"] = one["anchor"]
            error, text = await call("read", asked)
            assert not error, text
            answer = json.loads(text)
            (result,) = answer["results"]
            assert (answer["status"], result["citation"]["revision"]) == ("ok", one["revision"])
            assert one["quote"] in fold(result["content"])
            # The link is the current one (M10-12): the commit id is all that may differ.
            assert _COMMIT.sub("/blob/@/", result["citation"]["link"]) == _COMMIT.sub(
                "/blob/@/", one["link"]
            )
        for one in gone:
            steps = [{"say": "Read the removed file.", "citations": [one]}]
            data = {"work_item": DOWNLOADS, "caller": "planner", "steps": steps}
            (refusal,) = await check(data, call, links)
            assert refusal.reason == "not_found"
