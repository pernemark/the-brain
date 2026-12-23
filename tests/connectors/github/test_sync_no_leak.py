"""M05-3 criterion 10: no canary leaves through a log, an error, a ``repr`` or a checkpoint.

Each place gets its own canary (unique, with letters, 15 characters or more). The canaries in a
usable login or repository name are the item's own path, title and link by design (decision 5),
so they are checked everywhere but in the ``Discovery``, ``ChangeBatch`` and fetched item that
carry them as data; every other canary (and an unusable name) is checked there too.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest

from brain.connectors.github import (
    ApiUnavailable,
    AuthFailed,
    ListingIncomplete,
    ListingInvalid,
    ListingUnavailable,
    ScopeMismatch,
)
from brain.connectors.github.sync_config_policy import parse_settings
from brain.core.connector_api import (
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    PermissionUnknown,
)
from brain.core.log import JsonFormatter
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.rest_support import Reads
from tests.connectors.github.sync_support import (
    BAD,
    Run,
    answer,
    collaborators_url,
    config,
    link,
    ok,
    org_url,
    record,
    ref,
    repo_url,
    repos_url,
    run,
    teams_url,
    tree_url,
)

pytestmark = pytest.mark.anyio
TOKEN = "LEAK-CANARY-GH-TOKEN-0001"
LOGIN = "LEAK-CANARY-GH-LOGIN"  # the owner login in records: usable, so it is the path
CONFIGURED = "leak-canary-gh-orglogin"  # the configured organisation login
MEMBER = "LEAK-CANARY-GH-MEMBER"  # a collaborator login, never read
NAME = "LEAK-CANARY-GH-REPONAME"  # usable, so it is the path
UNUSABLE = "LEAK-CANARY-GH-BADNAME\x00"
DESCRIPTION = "LEAK-CANARY-GH-DESCRIPTION"
SLUG = "LEAK-CANARY-GH-TEAMSLUG"
BODY_4XX = b'{"message":"LEAK-CANARY-GH-BODYFOURXX"}'
BODY_5XX = b"LEAK-CANARY-GH-BODYFIVEXX"
ETAG = '"LEAK-CANARY-GH-ETAGVALUE"'
DATA = (
    TOKEN,
    MEMBER,
    UNUSABLE.rstrip("\x00"),
    DESCRIPTION,
    SLUG,
    "BODYFOURXX",
    "BODYFIVEXX",
    "BADID",
)
EVERY = (*DATA, ETAG.strip('"'), LOGIN, CONFIGURED, NAME)
NEW_ERRORS = (ListingIncomplete, ListingInvalid, ListingUnavailable, ScopeMismatch)


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


def _settings() -> dict[str, Any]:
    return config(orgs=((CONFIGURED, 500),))


def _record(repository_id: int = 1001, name: str = NAME, **extra: Any) -> dict[str, Any]:
    return record(repository_id, name, owner=LOGIN, description=DESCRIPTION, **extra)


def _org() -> dict[str, Any]:
    return {"login": CONFIGURED, "id": 500, "type": "Organization", "description": DESCRIPTION}


def _team(team_id: int, parent: int | None = None) -> dict[str, Any]:
    return {
        "id": team_id,
        "slug": SLUG,
        "name": SLUG,
        "permission": "pull",
        "parent": None if parent is None else {"id": parent, "slug": SLUG},
    }


def _member(user_id: int) -> dict[str, Any]:
    return {"login": MEMBER, "id": user_id, "type": "User", "role_name": "read"}


def _etag(exchanges: list[Exchange]) -> list[Exchange]:
    for exchange in exchanges:
        exchange.headers = (*exchange.headers, ("ETag", ETAG))
    return exchanges


def _inventory(records: list[dict[str, Any]]) -> list[Exchange]:
    return [ok(org_url(CONFIGURED), _org()), ok(repos_url(CONFIGURED), records)]


def _evidence_exchanges(value: dict[str, Any]) -> list[Exchange]:
    return [
        ok(repo_url(1001), value),
        ok(collaborators_url(1001), [_member(7)]),
        ok(teams_url(1001), [_team(10)]),
        ok(org_url(CONFIGURED), _org()),
        ok(tree_url(CONFIGURED), [_team(1), _team(10, 1)]),
    ]


def _chain(error: BaseException | None) -> Iterator[BaseException]:
    seen = 0
    while error is not None and seen < 10:
        yield error
        error = error.__cause__ or error.__context__
        seen += 1


def _clean(text: str, canaries: tuple[str, ...]) -> None:
    for canary in canaries:
        assert canary not in text, canary


def _check_error(error: BaseException, canaries: tuple[str, ...] = EVERY) -> None:
    for link_ in _chain(error):
        _clean(str(link_), canaries)
        _clean(repr(link_), canaries)
        _clean(repr(link_.args), canaries)
    if isinstance(error, (*NEW_ERRORS, PermissionUnknown, ItemTooLarge)):
        assert error.__cause__ is None
        assert error.__context__ is None


async def test_success_leaks_nothing(captured: io.StringIO) -> None:
    exchanges = _etag(
        [
            # Listed disabled: no Git part (M05-4); test_files_no_leak.py covers the Git part.
            *_inventory([_record(disabled=True), _record(1002, UNUSABLE)]),
            *_inventory([_record(disabled=True), _record(1002, UNUSABLE)]),
            ok(repo_url(1001), _record()),
            *_evidence_exchanges(_record()),
        ]
    )
    built = run(exchanges, settings=_settings(), reads=Reads(token=TOKEN))
    found = await built.connector.discover(built.source)
    batch = await built.connector.changes(built.source, None)
    item = await built.connector.fetch(built.source, ref(1001))
    evidence = await built.connector.permissions(built.source, ref(1001, built))
    assert DESCRIPTION.encode() in item.content  # the content holds it, as data
    for text in (repr(found), repr(batch), repr(item), str(item.ref)):
        _clean(text, (*DATA, ETAG.strip('"'), CONFIGURED))
    for text in (
        repr(built.connector),
        str(built.connector),
        repr(parse_settings(built.source.config)),
        repr(evidence),
        repr(evidence.principal_strings()),
        batch.next_checkpoint.value,
        repr(batch.next_checkpoint),
        captured.getvalue(),
    ):
        _clean(text, EVERY)
    built.transport.assert_all_used()


def _discover(built: Run) -> Awaitable[object]:
    return built.connector.discover(built.source)


def _changes(built: Run) -> Awaitable[object]:
    return built.connector.changes(built.source, None)


def _fetch(built: Run) -> Awaitable[object]:
    return built.connector.fetch(built.source, ref(1001))


def _permissions(built: Run) -> Awaitable[object]:
    return built.connector.permissions(built.source, ref(1001, built))


def _page2(headers: tuple[tuple[str, str], ...]) -> list[Exchange]:
    first = repos_url(CONFIGURED)
    second = repos_url(CONFIGURED, page=2)
    return [
        ok(org_url(CONFIGURED), _org()),
        ok(first, [_record()], (link(second),)),
        ok(second, [_record(1002)], headers),
    ]


Call = Callable[[Run], Awaitable[object]]
FAILURES: dict[str, tuple[list[Exchange], Call]] = {
    "org-id-mismatch": ([ok(org_url(CONFIGURED), _org() | {"id": 501})], _discover),
    "entry-other-owner": (_inventory([_record(owner_id=501)]), _changes),
    "entry-invalid-id": (_inventory([_record() | {"id": "LEAK-CANARY-GH-BADID"}]), _discover),
    "incomplete": (_page2((BAD,)), _discover),
    "incomplete-changes": (_page2((link(repos_url(CONFIGURED)),)), _changes),
    "org-403": ([answer(org_url(CONFIGURED), 403, data=BODY_4XX)], _discover),
    "org-404": ([answer(org_url(CONFIGURED), 404, data=BODY_4XX)], _changes),
    "org-503": ([answer(org_url(CONFIGURED), 503, data=BODY_5XX, times=3)], _discover),
    "token-401": ([answer(org_url(CONFIGURED), 401, data=BODY_4XX, times=2)], _discover),
    "fetch-404": ([answer(repo_url(1001), 404, data=BODY_4XX)], _fetch),
    "fetch-403": ([answer(repo_url(1001), 403, data=BODY_4XX)], _fetch),
    "fetch-other-id": ([ok(repo_url(1001), _record(1002))], _fetch),
    "fetch-other-owner": ([ok(repo_url(1001), _record(owner_id=501))], _fetch),
    "fetch-unusable": ([ok(repo_url(1001), _record(name=UNUSABLE))], _fetch),
    "fetch-503": ([answer(repo_url(1001), 503, data=BODY_5XX, times=3)], _fetch),
    "permissions-record-json": (
        [Exchange("GET", repo_url(1001), 200, (("Content-Type", "application/json"),), BODY_5XX)],
        _permissions,
    ),
    "permissions-other-owner": ([ok(repo_url(1001), _record(owner_id=501))], _permissions),
    "permissions-other-id": ([ok(repo_url(1001), _record(1002))], _permissions),
    "permissions-collaborators-403": (
        [ok(repo_url(1001), _record()), answer(collaborators_url(1001), 403, data=BODY_4XX)],
        _permissions,
    ),
    "permissions-teams-incomplete": (
        [
            ok(repo_url(1001), _record()),
            ok(collaborators_url(1001), [_member(7)]),
            ok(teams_url(1001), [_team(10)], (BAD,)),
            ok(org_url(CONFIGURED), _org()),
            ok(tree_url(CONFIGURED), [_team(10)]),
        ],
        _permissions,
    ),
    "permissions-org-mismatch": (
        [*_evidence_exchanges(_record())[:3], ok(org_url(CONFIGURED), _org() | {"id": 501})],
        _permissions,
    ),
    "permissions-tree-404": (
        [*_evidence_exchanges(_record())[:4], answer(tree_url(CONFIGURED), 404, data=BODY_4XX)],
        _permissions,
    ),
    "permissions-tree-503": (
        [
            *_evidence_exchanges(_record())[:4],
            answer(tree_url(CONFIGURED), 503, data=BODY_5XX, times=3),
        ],
        _permissions,
    ),
}


EXPECTED: dict[str, type[Exception]] = {
    "org-id-mismatch": ScopeMismatch,
    "entry-other-owner": ScopeMismatch,
    "entry-invalid-id": ListingInvalid,
    "incomplete": ListingIncomplete,
    "incomplete-changes": ListingIncomplete,
    "org-403": ListingUnavailable,
    "org-404": ListingUnavailable,
    "org-503": ApiUnavailable,
    "token-401": AuthFailed,
    "fetch-404": ItemGone,
    "fetch-403": ItemDenied,
    "fetch-other-id": ItemGone,
    "fetch-other-owner": ItemGone,
    "fetch-unusable": ItemGone,
    "fetch-503": ApiUnavailable,
    "permissions-tree-503": ApiUnavailable,
}


@pytest.mark.parametrize("name", FAILURES.keys())
async def test_failure_leaks_nothing(name: str, captured: io.StringIO) -> None:
    exchanges, call = FAILURES[name]
    built = run(_etag(exchanges), settings=_settings(), reads=Reads(token=TOKEN))
    with pytest.raises(EXPECTED.get(name, PermissionUnknown)) as raised:
        await call(built)
    _check_error(raised.value)
    _clean(captured.getvalue(), EVERY)
    _clean(repr(built.connector), EVERY)


async def test_too_large_leaks_nothing(captured: io.StringIO) -> None:
    exchanges = _etag([ok(repo_url(1001), _record())])
    built = run(exchanges, settings=_settings(), reads=Reads(token=TOKEN), max_item_bytes=100)
    with pytest.raises(ItemTooLarge) as raised:
        await built.connector.fetch(built.source, ref(1001))
    _check_error(raised.value)
    _clean(captured.getvalue(), EVERY)


def test_new_errors_hold_fixed_text() -> None:
    for error_type in NEW_ERRORS:
        error = error_type()
        assert error.args == (str(error),)
        _clean(repr(error), EVERY)
        assert error.__reduce__() == (error_type, ())
