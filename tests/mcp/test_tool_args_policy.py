"""The pure check of a tool call (M10-7 criteria 5 and 6). The table of decision 4, by the request
that would be sent; ``test_identity.py`` shows the same over the read API."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pydantic_core
import pytest

from brain.mcp.tool_args_policy import ApiCall, Refused, api_call

ASSET = "0b0b0b0b-1111-4222-8333-444444444444"
A, B, C = (f"00000000-0000-4000-8000-00000000000{n}" for n in "abc")
NEEDED = {"search": {"query": "x"}, "read": {"asset": ASSET}, "related": {"asset": ASSET}}


def refused(name: str, arguments: Any, header: list[str] | None = None) -> str:
    with pytest.raises(Refused) as caught:
        api_call(name, arguments, header or [])
    assert str(caught.value) == caught.value.detail
    return caught.value.detail


def query(call: ApiCall) -> dict[str, str]:
    assert len(dict(call.query)) == len(call.query)
    return dict(call.query)


@pytest.mark.parametrize(
    ("name", "arguments", "path", "sent"),
    [
        ("search", {"query": "a b", "limit": 3}, "/search", {"query": "a b", "limit": "3"}),
        ("search", {"query": ""}, "/search", {"query": ""}),
        ("read", {"asset": ASSET.upper()}, f"/read/{ASSET}", {}),
        ("read", {"asset": ASSET, "form": "extracted"}, f"/read/{ASSET}", {"form": "extracted"}),
        (
            "read",
            {"asset": ASSET, "revision": "git:1", "range": "lines=1-2", "start": 0, "limit": -1},
            f"/read/{ASSET}",
            {"revision": "git:1", "range": "lines=1-2", "start": "0", "limit": "-1"},
        ),
        (
            "related",
            {"asset": ASSET, "types": ["uses", "mentions"], "depth": 2, "limit": 9},
            f"/related/{ASSET}",
            {"types": "uses,mentions", "depth": "2", "limit": "9"},
        ),
        ("related", {"asset": ASSET, "types": []}, f"/related/{ASSET}", {"types": ""}),
    ],
)
def test_a_call_becomes_one_request(
    name: str, arguments: dict[str, Any], path: str, sent: dict[str, str]
) -> None:
    call = api_call(name, arguments, [])
    assert (call.path, query(call), call.sources) == (path, sent, None)
    assert repr(call) == "<ApiCall>"


@pytest.mark.parametrize("name", ["search", "read", "related"])
@pytest.mark.parametrize(
    "field",
    ["user", "token", "authorization", "principal", "headers", "_meta", "source", "filters", ""],
)
def test_an_unknown_field_is_refused(name: str, field: str) -> None:
    assert refused(name, {**NEEDED[name], field: "x"}) == "invalid_request"


@pytest.mark.parametrize("name", ["Search", "", "read ", "write", "/search", "__class__"])
def test_an_unknown_tool_is_refused(name: str) -> None:
    assert refused(name, {"query": "x"}) == "unknown_tool"


STRINGS = [("search", "query"), ("read", "asset"), ("read", "revision"), ("read", "range")]
NUMBERS = [
    ("search", "limit"),
    ("read", "start"),
    ("read", "limit"),
    ("related", "depth"),
    ("related", "limit"),
]
LISTS = [("related", "types"), *((name, "sources") for name in NEEDED)]


BAD_TEXTS: list[Any] = [1, None, ["x"], {}]
BAD_NUMBERS: list[Any] = ["1", True, 1.0, None, [1], 10**18, -(10**18), 10**4000]
BAD_LISTS: list[Any] = [A, None, [1], [None], [[A]], {A: 1}]
WRONG: list[tuple[str, str, Any]] = [
    *((n, f, v) for n, f in [*STRINGS, ("related", "asset")] for v in BAD_TEXTS),
    *((n, f, v) for n, f in NUMBERS for v in BAD_NUMBERS),
    *((n, f, v) for n, f in LISTS for v in BAD_LISTS),
]


@pytest.mark.parametrize(("name", "field", "value"), WRONG)
def test_a_wrong_type_is_refused(name: str, field: str, value: Any) -> None:
    assert refused(name, {**NEEDED[name], field: value}) == "invalid_request"


def test_a_number_too_long_to_write_is_refused() -> None:
    assert refused("search", {"query": "x", "limit": 10**5000}) == "invalid_request"


def test_numbers_are_told_apart_as_they_came() -> None:
    """The SDK parses with ``pydantic_core``: ``1.0`` and ``true`` do not become ``1``."""
    for text, ok in (("1", True), ("1.0", False), ("1e0", False), ("true", False)):
        arguments = pydantic_core.from_json(f'{{"query": "x", "limit": {text}}}')
        if ok:
            assert query(api_call("search", arguments, []))["limit"] == "1"
        else:
            assert refused("search", arguments) == "invalid_request"


@pytest.mark.parametrize("name", list(NEEDED))
@pytest.mark.parametrize("arguments", [None, {}])
def test_the_required_field_is_required(name: str, arguments: Any) -> None:
    assert refused(name, arguments) == "invalid_request"


@pytest.mark.parametrize("name", ["read", "related"])
@pytest.mark.parametrize(
    "asset",
    [
        "",
        "x",
        "..",
        f"../read/{ASSET}",
        f"{ASSET}/",
        f"{ASSET}/../x",
        f"{ASSET}%2f",
        f"{ASSET}?limit=1",
        f"{ASSET}#",
        f" {ASSET}",
        f"{ASSET}\n",
        ASSET.replace("-", ""),
        f"{{{ASSET}}}",
        f"urn:uuid:{ASSET}",
        "\uff10" + ASSET[1:],
    ],
)
def test_an_id_that_is_no_uuid_is_not_found(name: str, asset: str) -> None:
    assert refused(name, {"asset": asset}) == "not_found"


def test_what_cannot_be_sent_as_meant_is_refused() -> None:
    assert refused("search", {"query": json.loads('"\\ud800"')}) == "invalid_request"
    assert refused("related", {"asset": ASSET, "types": ["uses,mentions"]}) == "invalid_request"


# --- sources: the table of decision 4 ------------------------------------------------------------

HEADERS = {"none": [], "blank": [" "], "empty": [""], "a,b": [f"{A}, {B.upper()}"]}


@pytest.mark.parametrize(
    ("header", "asked", "sent"),
    [
        ("none", None, None),
        ("none", [], ""),
        ("none", [A], A),
        ("none", [C, A], f"{C},{A}"),
        ("none", [A, A], f"{A},{A}"),
        ("none", [A] * 101, ",".join([A] * 101)),  # the route refuses it
        ("blank", None, None),
        ("blank", [], ""),
        ("empty", [], ""),
        ("a,b", None, None),
        ("a,b", [], ""),
        ("a,b", [B], B),
        ("a,b", [A.upper(), B], f"{A.upper()},{B}"),
    ],
)
def test_the_sources_that_are_sent(header: str, asked: list[str] | None, sent: str | None) -> None:
    arguments = {"query": "x"} | ({} if asked is None else {"sources": asked})
    call = api_call("search", arguments, HEADERS[header])
    assert call.sources == sent
    assert query(call) == {"query": "x"}


@pytest.mark.parametrize(
    ("header", "asked"), [("blank", [A]), ("empty", [A]), ("a,b", [C]), ("a,b", [A, C])]
)
def test_a_source_outside_the_header_is_refused(header: str, asked: list[str]) -> None:
    assert refused("search", {"query": "x", "sources": asked}, HEADERS[header]) == (
        "sources_not_in_run"
    )


@pytest.mark.parametrize("entry", ["", " ", "x", f"{A},{B}", f" {A}", f"{A}\r\nx", UUID(A).hex])
def test_a_malformed_entry_is_refused(entry: str) -> None:
    for header in HEADERS.values():
        assert refused("search", {"query": "x", "sources": [entry]}, header) == "invalid_sources"


@pytest.mark.parametrize("header", [["x"], [A, A], [A, ""], [","], [",".join([A] * 101)]])
@pytest.mark.parametrize("asked", [[], [A], [C], ["x"]])
def test_a_malformed_header_goes_on_as_it_came(header: list[str], asked: list[str]) -> None:
    """The read API refuses it."""
    assert api_call("search", {"query": "x", "sources": asked}, header).sources is None
