"""The source configuration (M06-2 criterion 2, decision 1). Synthetic hosts under
``example.test``."""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.confluence.config import parse_config
from brain.connectors.confluence.errors import ERROR_REASONS, ConfluenceConfigError
from brain.core.connector_api import ItemRef, PermissionUnknown
from brain.testing.fake_fetch import ReplayTransport

from .server import BASE, Reads, config, connector, source

pytestmark = pytest.mark.anyio


def _with(**change: Any) -> dict[str, Any]:
    value: dict[str, Any] = config("ALPHA")
    value.update(change)
    return value


def _without(key: str) -> dict[str, Any]:
    value: dict[str, Any] = config("ALPHA")
    del value[key]
    return value


BAD: dict[str, Any] = {
    "unknown key": _with(extra="x"),
    "missing spaces": _without("spaces"),
    "spaces not a list": _with(spaces={"key": "ALPHA"}),
    "empty spaces": _with(spaces=[]),
    "1001 spaces": _with(spaces=[{"key": f"S{n}"} for n in range(1001)]),
    "duplicate key": _with(spaces=[{"key": "ALPHA"}, {"key": "ALPHA"}]),
    "space with another key": _with(spaces=[{"key": "ALPHA", "name": "x"}]),
    "space key with tilde": _with(spaces=[{"key": "~user"}]),
    "space key with quote": _with(spaces=[{"key": 'A"B'}]),
    "space key not text": _with(spaces=[{"key": 7}]),
    "user information": _with(base_url="https://u:p@wiki.example.test/confluence"),
    "query": _with(base_url=BASE + "?a=1"),
    "fragment": _with(base_url=BASE + "#x"),
    "ftp scheme": _with(base_url="ftp://wiki.example.test/confluence"),
    "non-ASCII host": _with(base_url="https://wïki.example.test/confluence"),
    "dot segment in path": _with(base_url="https://wiki.example.test/a/../b"),
    "empty segment in path": _with(base_url="https://wiki.example.test/a//b"),
    "missing token_ref": _without("token_ref"),
    "empty token_ref": _with(token_ref=""),
    "base_url not text": _with(base_url=7),
}


@pytest.mark.parametrize("name", sorted(BAD))
async def test_bad_config_refused_before_any_request(name: str) -> None:
    transport = ReplayTransport([])
    given = source(transport, raw=BAD[name])
    checked = connector(Reads())
    for call in (
        checked.discover(given),
        checked.changes(given, None),
        checked.fetch(given, ItemRef("1001", "ALPHA/x")),
    ):
        with pytest.raises(ConfluenceConfigError) as caught:
            await call
        assert str(caught.value) == ERROR_REASONS["config"]
    with pytest.raises(PermissionUnknown):
        await checked.permissions(given, ItemRef("1001", "ALPHA/x"))
    assert transport.asked == []


def test_good_config_forms() -> None:
    parsed = parse_config(config("ALPHA", "b2", base="HTTPS://Wiki.Example.Test:443/confluence/"))
    assert parsed.base_url == BASE
    assert parsed.origin == "https://wiki.example.test"
    assert parsed.context == "/confluence"
    assert parsed.spaces == ("ALPHA", "b2")
    assert "ALPHA" not in repr(parsed)
    root = parse_config(config("ALPHA", base="http://wiki.example.test:8090"))
    assert root.base_url == "http://wiki.example.test:8090"
    assert root.context == ""
