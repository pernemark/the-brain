"""The name of a source that a client adds (``docs/work/M13-17.md``, amendment 7): over the door
``mcp`` a new one in which something cannot be seen is refused. Real PostgreSQL for the tools.
Synthetic data only."""

from __future__ import annotations

import json
import unicodedata

import pytest

from brain.operations.draft_name_policy import check_new_name, seen_whole
from brain.operations.onboard_source import INVALID, Refused
from tests.operations.console_write_support import Bench
from tests.operations.mcp_write_support import doors
from tests.operations.unconfirmed_support import insert

pytestmark = pytest.mark.anyio

CATEGORIES = {
    "Cc": "\n\t\x1b\x7f\x85",
    "Cf": "\u00ad\u061c\u200b\u200d\u200e\u202e\u2066\ufeff\U000e0041",
    "Cs": "\ud800",
    "Co": "\ue000",
    "Cn": "\u0378\uffff",
    "Zl": "\u2028",
    "Zp": "\u2029",
    "Zs": "\u00a0\u1680\u2003\u202f\u3000",
}
SHOWS_NOTHING = (
    "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180e\u180f\u2800\u3164\ufe00\ufe0f\uffa0"
    "\U000e0100\U000e01ef"
)
ACCEPTED = (
    "Wiki",
    "a",
    "Team wiki 2",
    "caf\u00e9",
    "\u0412\u0438\u043a\u0438",
    "\u0648\u064a\u0643\u064a",
    "\u0935\u093f\u0915\u0940",
    "\u7ef4\u57fa",
    "\U0001f4da",
    "Wiki <b>&amp;%s\\n",
)
REFUSED = (
    "Wiki ",
    " Wiki",
    "Team  wiki",
    "cafe\u0301",
    "\U0001f468\u200d\U0001f4bb",
    "\u2764\ufe0f",
    "Wiki\n",
    "\u202eikiW",
    "Wi\u200bki",
    "\u3164",
)


@pytest.mark.parametrize("category", CATEGORIES)
def test_a_character_of_a_category_that_is_not_seen(category: str) -> None:
    for char in CATEGORIES[category]:
        assert unicodedata.category(char) == category
        assert [seen_whole(name) for name in placed(char)] == [False] * 4, ascii(char)


def placed(char: str) -> tuple[str, ...]:
    """At the beginning, in the middle, at the end, and alone."""
    return f"{char}Wiki", f"Wi{char}ki", f"Wiki{char}", char


@pytest.mark.parametrize("char", SHOWS_NOTHING, ids=lambda char: f"{ord(char):04X}")
def test_a_letter_or_a_mark_that_shows_nothing(char: str) -> None:
    assert [seen_whole(name) for name in placed(char)] == [False] * 4


@pytest.mark.parametrize("name", ACCEPTED, ids=ascii)
def test_an_honest_name(name: str) -> None:
    check_new_name(name)


@pytest.mark.parametrize("name", REFUSED, ids=ascii)
def test_a_name_that_looks_like_another(name: str) -> None:
    with pytest.raises(Refused) as caught:
        check_new_name(name)
    assert (caught.value.code, caught.value.field) == (INVALID, "name")
    assert name not in str(caught.value)


async def test_a_client_cannot_add_it_and_a_person_can(bench: Bench) -> None:
    async with doors(bench) as both:
        await both.bench.add("Wiki")
        texts = set()
        for name in REFUSED:
            for tool in ("add_source", "check_source"):
                arguments = bench.definition(name)
                assert await both.refused(tool, **arguments) == "invalid", ascii(name)
                error = json.loads((await both.call(tool, **arguments)).text)["error"]
                assert error["field"] == "name"
                texts.add(error["message"])
        (text,) = texts  # a fixed one
        assert "control" in text
        for name in ACCEPTED[1:]:
            await both.ok("check_source", **bench.definition(name))
            await both.add(name)
        for name in REFUSED:
            await both.bench.ok("POST", "/check", bench.definition(name))
            await both.bench.add(name)


async def test_a_refused_name_takes_no_place(bench: Bench) -> None:
    async with doors(bench) as both:
        for number in range(19):
            await insert(bench.conn, f"draft{number}", bench.type, {})
        for _ in range(3):
            assert await both.refused("add_source", **bench.definition("Wiki ")) == "invalid"
        await both.add("last")


async def test_a_source_that_has_such_a_name_stays_usable(bench: Bench) -> None:
    async with doors(bench) as both:
        for number, name in enumerate(REFUSED):
            source_id = await insert(bench.conn, name, bench.type, {"a": 1})
            found = await both.one("get_source", {"id": str(source_id)})
            assert found["source"]["name"] == name
            checked = await both.ok("check_source", **bench.definition(name, {"a": 2}))
            assert checked["exists"] is True
            told = await both.edit(found["source"], {"a": number + 2})
            assert not told.error, told.text
            assert await both.refused("add_source", **bench.definition(name)) == "invalid"
