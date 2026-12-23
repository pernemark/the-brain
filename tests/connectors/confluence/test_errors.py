"""Statuses and errors of every contract method (M06-2 criterion 5, decision 6). Synthetic site
under ``example.test``."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from brain.connectors.confluence.errors import ConfluenceError, ConfluenceTransient
from brain.core.connector_api import (
    FetchFailed,
    FetchRefused,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionUnknown,
    RateLimited,
    ResponseTooLarge,
)
from brain.testing.fake_fetch import Exchange

from .server import (
    CONTAINER_READ,
    JSON,
    PAGE_FETCH,
    PAGE_READ,
    RESTRICTION_EXPAND,
    TOKEN,
    FakeSite,
    Reads,
    api,
    basic_site,
    changes_cql,
    connector,
    discover_cql,
    faulty,
    restriction,
    search_url,
    source,
    status,
)

pytestmark = pytest.mark.anyio
Answer = Callable[[str], tuple[dict[str, Exception], list[Exchange]]]


def _restriction_url(ident: str) -> str:
    return api(
        "content", ident, "restriction", "byOperation", query=[("expand", RESTRICTION_EXPAND)]
    )


TARGETS = {
    "discover": search_url(discover_cql("ALPHA", "page"), 0),
    "discover space": api("space", "ALPHA"),
    "changes": search_url(changes_cql(["ALPHA"]), 0),
    "fetch": api("content", "1001", query=[("expand", PAGE_FETCH)]),
    "permissions item": api("content", "1002", query=[("expand", PAGE_READ)]),
    "permissions container": api("content", "1002", query=[("expand", CONTAINER_READ)]),
    "permissions ancestor restriction": _restriction_url("1001"),
    "permissions restriction": _restriction_url("1002"),
    "permissions space": api("space", "ALPHA"),
    "permissions member": api("group", "team", "member", query=[("start", "0"), ("limit", "200")]),
}


def _site() -> FakeSite:
    site = basic_site()
    site.restrictions["1002"] = restriction(groups=["team"])
    site.groups = {"team": ["u1"], "staff": ["u1", "u2"]}
    return site


def _status(code: int) -> Answer:
    def answer(url: str) -> tuple[dict[str, Exception], list[Exchange]]:
        return {}, [status(url, code)]

    return answer


def _wrong_media(url: str) -> tuple[dict[str, Exception], list[Exchange]]:
    body = json.dumps({"CONF-CANARY-60": 1}).encode()
    return {}, [Exchange("GET", url, 200, (("Content-Type", "text/html"),), body, (), 100)]


def _waiting(url: str) -> tuple[dict[str, Exception], list[Exchange]]:
    """Only a 429 is a limit (M06-9 decision 1): this wait is not read."""
    headers = (("Content-Type", "text/html"), ("Retry-After", "1"))
    return {}, [Exchange("GET", url, 503, headers, b"<html></html>", (), 100)]


def _raise(error: Exception) -> Answer:
    def answer(url: str) -> tuple[dict[str, Exception], list[Exchange]]:
        return {url: error}, []

    return answer


ANSWERS: dict[str, Answer] = {
    "304": _status(304),
    "401": _status(401),
    "403": _status(403),
    "404": _status(404),
    "410": _status(410),
    "429": _status(429),
    "500": _status(500),
    "503": _status(503),
    "503 with a wait": _waiting,
    "media": _wrong_media,
    "failed": _raise(FetchFailed("connect")),
    "refused": _raise(FetchRefused("address")),
    "too large": _raise(ResponseTooLarge()),
}


def _expected(target: str, answer: str) -> type[Exception]:
    """The class decision 6 names for ``answer`` on ``target``."""
    method = target.split()[0]
    own_item = target in ("fetch", "permissions item")
    if answer == "429":
        return RateLimited
    if own_item and answer in ("404", "410"):
        return ItemGone
    if own_item and answer in ("401", "403"):
        return ItemDenied
    if method == "permissions":
        return PermissionUnknown
    if method == "fetch" and answer == "too large":
        return ItemTooLarge
    if answer in ("500", "503", "503 with a wait"):
        return ConfluenceTransient
    if target == "discover space" and answer in ("404", "410"):
        from brain.connectors.confluence.errors import ConfluenceConfigError

        return ConfluenceConfigError
    return ConfluenceError


async def _call(
    target: str, site: FakeSite, faults: dict[str, Exception], extra: list[Exchange]
) -> Any:
    transport = faulty(site, faults, *extra)
    given = source(transport, "ALPHA")
    checked = connector(Reads())
    if target.startswith("discover"):
        return await checked.discover(given)
    if target == "changes":
        return await checked.changes(given, None)
    if target == "fetch":
        return await checked.fetch(given, ItemRef("1001", "ALPHA/x"))
    ident = "att2001" if target == "permissions container" else "1002"
    return await checked.permissions(given, ItemRef(ident, "ALPHA/x"))


@pytest.mark.parametrize("target", list(TARGETS))
async def test_status_mapping_baseline(target: str) -> None:
    """Without a fault every call succeeds, so each fault below is what makes it raise."""
    assert await _call(target, _site(), {}, []) is not None


@pytest.mark.parametrize("answer", list(ANSWERS))
@pytest.mark.parametrize("target", list(TARGETS))
async def test_status_mapping(target: str, answer: str) -> None:
    faults, extra = ANSWERS[answer](TARGETS[target])
    expected = _expected(target, answer)
    with pytest.raises(Exception) as caught:  # noqa: PT011 - the exact class is checked below
        await _call(target, _site(), faults, extra)
    error = caught.value
    assert type(error) is expected, (target, answer, type(error))
    assert error.__cause__ is None
    assert error.__context__ is None


async def test_too_large_only_from_fetch() -> None:
    """``ItemTooLarge`` comes only from ``fetch``: from a response over the limit, and from a
    page body or an attachment over ``max_item_bytes``."""
    site = _site()
    for target in ("discover", "changes", "permissions item", "permissions restriction"):
        url = TARGETS[target]
        with pytest.raises((ConfluenceError, PermissionUnknown)) as caught:
            await _call(target, site, {url: ResponseTooLarge()}, [])
        assert not isinstance(caught.value, ItemTooLarge)
    transport = faulty(site, {})
    small = source(transport, "ALPHA", limit=10)
    with pytest.raises(ItemTooLarge):
        await connector().fetch(small, ItemRef("1001", "ALPHA/x"))
    with pytest.raises(ItemTooLarge):
        await connector().fetch(small, ItemRef("att2001", "ALPHA/x"))
    found = await connector(Reads()).permissions(small, ItemRef("1001", "ALPHA/x"))
    assert found.principals


CANARY = "CONF-CANARY-61"


def _leaky(url: str) -> list[Exchange]:
    headers = (("Content-Type", "text/html"), ("X-Note", CANARY))
    body = f"<html>{CANARY} {TOKEN}</html>".encode()
    return [Exchange("GET", url, code, headers, body, (), 100) for code in (404,)]


@pytest.mark.parametrize("target", list(TARGETS))
@pytest.mark.parametrize("kind", ["status", "malformed", "failed"])
async def test_errors_carry_no_text(target: str, kind: str) -> None:
    """Canaries in the URL, body and headers never appear in ``str``, ``repr``, ``args``,
    ``__notes__``, ``__cause__`` or ``__context__`` of the raised error."""
    url = TARGETS[target]
    faults: dict[str, Exception] = {}
    if kind == "status":
        extra = _leaky(url)
    elif kind == "malformed":
        body = b'{"a": 1, "a": "' + CANARY.encode() + b'"}'
        extra = [Exchange("GET", url, 200, (*JSON, ("X-Note", CANARY)), body, (), 100)]
    else:
        faults = {url: FetchFailed("connect")}
        extra = []
    with pytest.raises(Exception) as caught:  # noqa: PT011 - checked below
        await _call(target, _site(), faults, extra)
    error = caught.value
    assert isinstance(error, (ConfluenceError, ItemGone, ItemDenied, PermissionUnknown))
    shown = f"{error} {error!r} {error.args} {getattr(error, '__notes__', '')}"
    for secret in (CANARY, TOKEN, "CONF-CANARY", "example.test", "ALPHA", "1001", "1002"):
        assert secret not in shown, (target, kind)
    assert error.__cause__ is None
    assert error.__context__ is None
