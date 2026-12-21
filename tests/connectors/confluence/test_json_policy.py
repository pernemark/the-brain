"""The JSON rules of Confluence responses (M06-2 criterion 6, decision 8). Synthetic inputs."""

from __future__ import annotations

import pytest

from brain.connectors.confluence.errors import ConfluenceError, ConfluenceTransient
from brain.connectors.confluence.json_policy import MAX_DEPTH, JsonRefused, depth, parse_json
from brain.core.connector_api import PermissionUnknown
from brain.testing.fake_fetch import Exchange

from .server import JSON
from .test_errors import TARGETS, _call, _site

REFUSED = {
    "duplicate key": b'{"read": {"a": 1}, "read": {"b": 2}}',
    "NaN": b'{"a": NaN}',
    "Infinity": b'{"a": -Infinity}',
    "overflowing float": b'{"a": 1e999}',
    "depth 65": b"[" * 65 + b"]" * 65,
    "31 digits": b'{"a": ' + b"1" * 31 + b"}",
    "31 digits negative": b'{"a": -' + b"1" * 31 + b"}",
    "invalid UTF-8": b'{"a": "\xff"}',
    "lone surrogate bytes": b'{"a": "\xed\xa0\x80"}',
    "BOM": b'\xef\xbb\xbf{"a": 1}',
    "not JSON": b"<html>CONF-CANARY-70</html>",
    "trailing text": b'{"a": 1} x',
    "empty": b"",
}


@pytest.mark.parametrize("name", list(REFUSED))
def test_refused_inputs(name: str) -> None:
    with pytest.raises(JsonRefused) as caught:
        parse_json(REFUSED[name])
    assert "CONF-CANARY" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_accepted_bounds() -> None:
    assert MAX_DEPTH == 64
    assert parse_json(b"[" * 64 + b"]" * 64) is not None
    assert parse_json(b'{"a": ' + b"9" * 30 + b"}") == {"a": int("9" * 30)}
    assert parse_json(b'{"a": -' + b"9" * 30 + b"}") == {"a": -int("9" * 30)}
    assert parse_json('{"a": "\u00e5"}'.encode()) == {"a": "\u00e5"}
    assert parse_json(b'{"a": 1.5}') == {"a": 1.5}


def test_depth_ignores_brackets_in_strings() -> None:
    nested = b'{"a": "' + b"[" * 200 + b'\\" {{{{"}'
    assert parse_json(nested) == {"a": "[" * 200 + '" {{{{'}
    assert depth('["\\\\", ["]"]]') == 2
    assert depth('"[[[["') == 0
    wrapped = b"[" * 64 + b'"]]]]"' + b"]" * 64
    assert parse_json(wrapped) is not None


def _expected(target: str) -> type[Exception]:
    return PermissionUnknown if target.startswith("permissions") else ConfluenceError


@pytest.mark.anyio
@pytest.mark.parametrize(
    "name", ["duplicate key", "NaN", "depth 65", "31 digits", "invalid UTF-8", "BOM"]
)
@pytest.mark.parametrize("target", list(TARGETS))
async def test_malformed_in_every_method(target: str, name: str) -> None:
    """Each refused input on any read is a malformed response: the connector's own error, or
    ``PermissionUnknown`` in ``permissions``."""
    extra = [Exchange("GET", TARGETS[target], 200, JSON, REFUSED[name], (), 100)]
    with pytest.raises(Exception) as caught:  # noqa: PT011 - the exact class is checked below
        await _call(target, _site(), {}, extra)
    error = caught.value
    assert type(error) is _expected(target), (target, name, type(error))
    assert not isinstance(error, ConfluenceTransient)
    if isinstance(error, ConfluenceError):
        assert error.reason == "malformed"
