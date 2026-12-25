"""Which answers of OpenSearch are ``IndexBlocked`` (M12-87 criteria 2 and 4). Scripted answers to
the real client; no server.
"""

from __future__ import annotations

import json
import traceback
from collections.abc import Awaitable, Callable
from typing import Any, Final

import httpx
import pytest

from brain.config import Settings
from brain.search.bulk_calc import Action
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import (
    IndexBlocked,
    IndexOvertaken,
    IndexRejected,
    IndexUnavailable,
    SearchError,
)
from tests.search.blocked_support import CREATE, WRITE, new_index_refused, write_refused

pytestmark = pytest.mark.anyio

MARK: Final = "zz-canary-8712"
ACTIONS: Final = [Action("index", "a.0", {"body": "x"}, 5), Action("delete", "a.1", version=5)]

Call = Callable[[OpenSearchClient], Awaitable[object]]
CALLS: Final[dict[str, Call]] = {
    "create": lambda client: client.create_index("new", {}, exists_ok=False),
    "create-or-keep": lambda client: client.create_index("new", {}, exists_ok=True),
    "alias": lambda client: client.put_alias("new", "alias"),
    "switch": lambda client: client.switch_alias("new", "alias", ["old"]),
    "beside": lambda client: client.delete_beside("left", "alias", ["old"]),
    "bulk": lambda client: client.bulk("index", ACTIONS),
}


async def outcome(call: Call, answer: httpx.Response) -> object:
    """What ``call`` returns, or the class of the error that ends it."""
    client = OpenSearchClient(Settings(), httpx.MockTransport(lambda request: answer))
    failed: SearchError | None = None
    try:
        return await call(client)
    except SearchError as error:
        failed = error
    finally:
        await client.aclose()
    assert MARK not in "".join(traceback.format_exception(failed))
    return type(failed)


def refused(error: object, status: int) -> httpx.Response:
    return httpx.Response(status, json={"error": error, "status": status})


def typed(kind: str) -> dict[str, str]:
    return {"type": kind, "reason": f"index [{MARK}] blocked by: [{MARK}];"}


DEEP: Final = b'{"error":' * 100_000 + json.dumps(MARK).encode() + b"}" * 100_000

# A whole answer: the error it must come to.
WHOLE: Final[dict[str, tuple[httpx.Response, type[SearchError]]]] = {
    "create block": (refused(typed(CREATE), 403), IndexBlocked),
    "cluster block": (refused(typed(WRITE), 429), IndexBlocked),
    "the type, not the status": (refused(typed(WRITE), 400), IndexBlocked),
    "the other type and status": (refused(typed(CREATE), 429), IndexBlocked),
    "another type, 403": (refused(typed("security_exception"), 403), IndexRejected),
    "another type, 429": (refused(typed("circuit_breaking_exception"), 429), IndexRejected),
    "no type": (refused({"reason": MARK}, 429), IndexRejected),
    "no error": (httpx.Response(403, json={"status": 403}), IndexRejected),
    "a string": (refused(WRITE, 429), IndexRejected),
    "a list": (refused([typed(WRITE)], 429), IndexRejected),
    "a type that is a list": (refused({"type": [WRITE]}, 429), IndexRejected),
    "nested below": (refused({"caused_by": typed(WRITE)}, 429), IndexRejected),
    "nested deeply": (httpx.Response(429, content=DEEP), IndexRejected),
    "not JSON": (httpx.Response(429, content=f"{WRITE} {MARK}".encode()), IndexRejected),
    "unavailable": (refused(typed(WRITE), 503), IndexUnavailable),
}


@pytest.mark.parametrize("answer", WHOLE)
@pytest.mark.parametrize("call", CALLS)
async def test_a_whole_answer(call: str, answer: str) -> None:
    response, expected = WHOLE[answer]
    assert await outcome(CALLS[call], response) is expected


@pytest.mark.parametrize("call", ["create", "create-or-keep"])
async def test_the_answer_for_a_new_index_on_a_full_disk(call: str) -> None:
    assert await outcome(CALLS[call], new_index_refused()) is IndexBlocked


@pytest.mark.parametrize("call", ["alias", "switch", "beside", "bulk"])
async def test_the_answer_over_the_flood_stage(call: str) -> None:
    assert await outcome(CALLS[call], write_refused()) is IndexBlocked


async def test_an_index_that_is_there_is_still_left_as_it_is() -> None:
    there = refused(typed("resource_already_exists_exception"), 400)
    assert await outcome(CALLS["create-or-keep"], there) is None
    assert await outcome(CALLS["create"], there) is IndexRejected


Item = dict[str, Any]
GOOD: Final[Item] = {"status": 201}
FULL: Final[Item] = {"status": 429, "error": typed(WRITE)}
NEW: Final[Item] = {"status": 403, "error": typed(CREATE)}
OTHER: Final[Item] = {"status": 400, "error": typed("mapper_parsing_exception")}
LATE: Final[Item] = {"status": 409, "error": typed("version_conflict_engine_exception")}

# The two items of a bulk answer: the error they must come to.
ITEMS: Final[dict[str, tuple[Item, Item, type[SearchError]]]] = {
    "both blocked": (FULL, FULL, IndexBlocked),
    "the create block": (NEW, NEW, IndexBlocked),
    "the type, not the status": ({"status": 400, "error": typed(WRITE)}, GOOD, IndexBlocked),
    "blocked, then good": (FULL, GOOD, IndexBlocked),
    "good, then blocked": (GOOD, FULL, IndexBlocked),
    "blocked, then another reason": (FULL, OTHER, IndexRejected),
    "another reason, then blocked": (OTHER, FULL, IndexRejected),
    "blocked, then no item": (FULL, {}, IndexRejected),
    "blocked, then overtaken": (FULL, LATE, IndexOvertaken),
    "overtaken, then blocked": (LATE, FULL, IndexOvertaken),
    "another type, 403": (
        {"status": 403, "error": typed("security_exception")},
        GOOD,
        IndexRejected,
    ),
    "another type, 429": (
        {"status": 429, "error": typed("circuit_breaking_exception")},
        GOOD,
        IndexRejected,
    ),
    "no type": ({"status": 429, "error": {"reason": MARK}}, GOOD, IndexRejected),
    "a string": ({"status": 429, "error": WRITE}, GOOD, IndexRejected),
    "a list": ({"status": 429, "error": [typed(WRITE)]}, GOOD, IndexRejected),
    "a type that is a list": ({"status": 429, "error": {"type": [WRITE]}}, GOOD, IndexRejected),
    "nested below": ({"status": 429, "error": {"caused_by": typed(WRITE)}}, GOOD, IndexRejected),
}


@pytest.mark.parametrize("case", ITEMS)
async def test_the_items_of_a_bulk_answer(case: str) -> None:
    first, second, expected = ITEMS[case]
    items = [{"index": first}, {"delete": second}]
    answer = httpx.Response(200, json={"errors": True, "items": items})
    assert await outcome(CALLS["bulk"], answer) is expected


async def test_an_item_nested_deeply_is_no_answer() -> None:
    body = b'{"items":[{"index":{"status":429,"error":' + DEEP + b"}},{}]}"
    assert await outcome(CALLS["bulk"], httpx.Response(200, content=body)) is IndexRejected


def test_a_blocked_index_is_a_rejected_one_with_a_text_of_its_own() -> None:
    assert issubclass(IndexBlocked, IndexRejected)
    text = "the search index takes no writes now, usually because its disk is nearly full"
    assert str(IndexBlocked()) == text
