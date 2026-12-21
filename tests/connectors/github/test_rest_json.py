"""M05-2 criterion 6: strict, bounded JSON decoding."""

from __future__ import annotations

import time

import pytest

from brain.connectors.github import MAX_PAGE_BYTES, ApiError, ApiObject
from brain.connectors.github.json_policy import MAX_DEPTH, decode
from brain.core.connector_api import ResponseTooLarge
from brain.testing.fake_fetch import Exchange

from .rest_support import API, JSON, rig

pytestmark = pytest.mark.anyio
REPO = f"{API}/repositories/1001"
EXACT_TYPES = (dict, list, str, int, float, bool, type(None))


def nested(depth: int) -> bytes:
    return ('{"a":' * depth + "1" + "}" * depth).encode()


def exact_types(value: object) -> bool:
    if type(value) not in EXACT_TYPES:
        return False
    if type(value) is dict:
        return all(type(k) is str and exact_types(v) for k, v in value.items())
    if type(value) is list:
        return all(exact_types(item) for item in value)
    return True


def test_depth_64_is_accepted() -> None:
    value = decode(nested(MAX_DEPTH))
    for _ in range(MAX_DEPTH):
        assert type(value) is dict
        value = value["a"]
    assert value == 1
    assert decode(("[" * MAX_DEPTH + "]" * MAX_DEPTH).encode()) is not None


def test_brackets_in_strings_do_not_count() -> None:
    assert decode(b'{"a":"[[[[[[' + b"[" * 100 + b'","b":"\\"[["}') == {
        "a": "[" * 106,
        "b": '"[[',
    }


@pytest.mark.parametrize(
    "data",
    [
        nested(MAX_DEPTH + 1),
        ("[" * (MAX_DEPTH + 1) + "]" * (MAX_DEPTH + 1)).encode(),
        b'{"a":1,"a":2}',
        b'[{"x":{"k":1,"k":1}}]',
        b"NaN",
        b"[NaN]",
        b"Infinity",
        b"-Infinity",
        b'{"a":Infinity}',
        str(2**63).encode(),
        str(-(2**63)).encode(),
        b"[" + str(2**63).encode() + b"]",
        b"1" * 5000,
        b"[-" + b"9" * 5000 + b"]",
        b"1e999",
        b"-1e999",
        b"[1e400]",
        b'{"a":"\xff"}',
        b'"\xed\xa0\x80"',
        b"\xef\xbb\xbf{}",
        b"",
        b"   ",
        b"{} {}",
        b"[1]x",
        b"{'a':1}",
        b'{"a":1,}',
        b'"a\x01b"',
    ],
)
def test_refused(data: bytes) -> None:
    with pytest.raises(ApiError) as raised:
        decode(data)
    assert raised.value.reason == "json"
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_deep_brackets_bounded_without_recursion_error() -> None:
    for data in (b"[" * 100_000, b"[" * 100_000 + b"]" * 100_000, b'{"a":' * 100_000):
        started = time.monotonic()
        with pytest.raises(ApiError):
            decode(data)
        assert time.monotonic() - started < 2


def test_limits_of_integers_and_floats() -> None:
    assert decode(str(2**63 - 1).encode()) == 2**63 - 1
    assert decode(str(-(2**63) + 1).encode()) == -(2**63) + 1
    assert decode(b"1.5e300") == 1.5e300
    assert decode(b"0") == 0
    assert type(decode(b"0")) is int


def test_decoded_types_are_exact() -> None:
    value = decode(
        b'{"d":{"x":[1,2.5,"s",true,false,null,{"y":[]}]},"n":null,"f":-0.0,"i":-7,"b":true}'
    )
    assert exact_types(value)


def test_escaped_lone_surrogate_is_kept() -> None:
    assert decode(b'"\\ud800"') == "\ud800"
    assert decode(b'{"login":"a\\udfffb"}') == {"login": "a\udfffb"}


async def test_body_over_the_page_bound_is_stopped_by_the_layer() -> None:
    big = b'["' + b"a" * MAX_PAGE_BYTES + b'"]'
    built = rig([Exchange("GET", REPO, 200, JSON, big)])
    with pytest.raises(ResponseTooLarge):
        await built.client.get_object(("repositories", 1001))


async def test_lower_item_limit_is_passed_as_max_bytes() -> None:
    built = rig(
        [Exchange("GET", REPO, 200, JSON, b'{"a":"' + b"b" * 2000 + b'"}')], max_item_bytes=1024
    )
    with pytest.raises(ResponseTooLarge):
        await built.client.get_object(("repositories", 1001))


async def test_client_refuses_bad_json() -> None:
    built = rig([Exchange("GET", REPO, 200, JSON, b'{"id":1,"id":2}')])
    with pytest.raises(ApiError) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.reason == "json"


async def test_client_returns_exact_types() -> None:
    built = rig([Exchange("GET", REPO, 200, JSON, b'{"id":1001,"o":{"l":[1.5,null,"\\ud800"]}}')])
    found = await built.client.get_object(("repositories", 1001))
    assert isinstance(found, ApiObject)
    assert exact_types(found.data)
    assert found.data == {"id": 1001, "o": {"l": [1.5, None, "\ud800"]}}


def test_depth_bound_is_64() -> None:
    assert MAX_DEPTH == 64
