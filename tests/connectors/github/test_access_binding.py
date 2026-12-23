"""M05-18 criteria 1, 6 and 7: a repository revision states its access facts, and ``fetch`` and
``permissions`` of the repository item compare them with the record they read. Synthetic data."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import RevisionMismatch
from brain.connectors.github import repository_policy as repos
from brain.connectors.github import unknown_policy as fail
from brain.core.connector_api import ItemDenied, ItemGone, ItemRef, PermissionUnknown
from brain.testing.fake_fetch import Exchange, ReplayTransport
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.presence_support import mirrored
from tests.connectors.github.sync_support import (
    answer,
    collaborator,
    fixture,
    ok,
    permission_exchanges,
    record,
    repo_url,
    run,
)
from tests.connectors.github.test_thread_permissions import bound_exchanges

pytestmark = pytest.mark.anyio

ID = "repo/1001"
PRIVATE = record(1001)
PUBLIC = record(1001, visibility="public")
ACCESS: dict[str, dict[str, Any]] = {
    "owner.id": {"owner": {**PRIVATE["owner"], "id": 501}},
    "visibility": {"visibility": "internal"},
    "private": {"private": False},
    "disabled": {"disabled": True},
}
OTHERS: dict[str, dict[str, Any]] = {
    "id": {"id": 1002},
    "owner.login": {"owner": {**PRIVATE["owner"], "login": "synthetic-org-2"}},
    "name": {"name": "synthetic-other"},
    "description": {"description": "Another synthetic description"},
    "default_branch": {"default_branch": "trunk"},
    "archived": {"archived": True},
    "updated_at": {"updated_at": "2026-05-02T10:00:00Z"},
    "pushed_at": {"pushed_at": "2026-05-02T10:00:00Z"},
}


def split(record_: dict[str, Any]) -> tuple[str, str]:
    form, digest, access = repos.revision(record_).split(":")
    assert form == "state"
    assert len(digest) == len(access) == 64
    return digest, access


# --- criterion 1 -----------------------------------------------------------------------------


@pytest.mark.parametrize("change", ACCESS.values(), ids=ACCESS.keys())
def test_each_access_field_changes_the_access_digest(change: dict[str, Any]) -> None:
    changed = PRIVATE | change
    assert split(changed)[1] != split(PRIVATE)[1]
    assert not repos.states_access(repos.revision(PRIVATE), changed)
    assert not repos.states_access(repos.revision(changed), PRIVATE)
    assert repos.states_access(repos.revision(changed), changed)


@pytest.mark.parametrize("name", ACCESS)
def test_a_missing_access_field_is_null(name: str) -> None:
    missing: dict[str, Any] = {**PRIVATE, "owner": dict(PRIVATE["owner"])}
    null: dict[str, Any] = {**PRIVATE, "owner": dict(PRIVATE["owner"])}
    if name == "owner.id":
        del missing["owner"]["id"]
        null["owner"]["id"] = None
    else:
        del missing[name]
        null[name] = None
    assert split(missing) == split(null)
    assert not repos.states_access(repos.revision(missing), PRIVATE)
    assert not repos.states_access(repos.revision(PRIVATE), missing)


@pytest.mark.parametrize("change", OTHERS.values(), ids=OTHERS.keys())
def test_no_other_field_changes_the_access_digest(change: dict[str, Any]) -> None:
    changed = PRIVATE | change
    assert split(changed)[0] != split(PRIVATE)[0]
    assert split(changed)[1] == split(PRIVATE)[1]
    assert repos.states_access(repos.revision(PRIVATE), changed)


def test_every_revision_field_is_covered() -> None:
    assert {".".join(keys) for keys in repos.REVISION_FIELDS} == {*OTHERS, *ACCESS} - {"owner.id"}
    assert {".".join(keys) for keys in repos.ACCESS_FIELDS} == set(ACCESS)


DIGEST, STATED = split(PRIVATE)
NO_FACTS = [
    None,
    "",
    f"state:{DIGEST}",  # the form before M05-18
    f"state:{STATED}",
    f"state:{DIGEST}:",
    f"state:{DIGEST}:{STATED}:",
    f"state:{DIGEST}:{STATED}\n",
    f" state:{DIGEST}:{STATED}",
    f"state:{DIGEST}:{STATED.upper()}",
    f"state:{DIGEST}:{STATED[:-1]}",
    f"state:{DIGEST[:-1]}:{STATED}",
    f"state::{STATED}",
    f"git:{DIGEST}:{STATED}",
    STATED,
]


@pytest.mark.parametrize("value", NO_FACTS)
def test_another_form_states_no_facts(value: str | None) -> None:
    assert repos.states_access(f"state:{DIGEST}:{STATED}", PRIVATE)
    assert not repos.states_access(value, PRIVATE)


# --- criterion 6 -----------------------------------------------------------------------------


def held(value: dict[str, Any] | None) -> ItemRef:
    return ItemRef(ID, source_revision=None if value is None else repos.revision(value))


REFS = {"none": held(None), "other": held(PUBLIC), "old": ItemRef(ID, None, f"state:{DIGEST}")}
FIRST: dict[str, tuple[Exchange, type[Exception], str | None]] = {
    "404": (answer(repo_url(1001), 404), ItemGone, None),
    "410": (answer(repo_url(1001), 410), ItemGone, None),
    "403": (answer(repo_url(1001), 403), ItemDenied, None),
    "owner": (ok(repo_url(1001), record(1001, owner_id=9)), PermissionUnknown, fail.OUT_OF_SCOPE),
    "id": (ok(repo_url(1001), record(1002)), PermissionUnknown, fail.OTHER_REPOSITORY),
}


def fresh(exchange: Exchange) -> list[Exchange]:
    return [Exchange("GET", exchange.url, exchange.status, exchange.headers, exchange.body)]


@pytest.mark.parametrize("ref", REFS.values(), ids=REFS.keys())
@pytest.mark.parametrize("case", FIRST)
async def test_permissions_other_answers_come_first(case: str, ref: ItemRef) -> None:
    exchange, expected, message = FIRST[case]
    built = run(fresh(exchange))
    with pytest.raises(expected) as raised:
        await built.connector.permissions(built.source, ref)
    assert type(raised.value) is expected
    assert message is None or str(raised.value) == message
    assert built.urls() == [repo_url(1001)]


@pytest.mark.parametrize("ref", REFS.values(), ids=REFS.keys())
@pytest.mark.parametrize("case", [*FIRST, "name"])
async def test_fetch_other_answers_come_first(case: str, ref: ItemRef) -> None:
    unusable = ok(repo_url(1001), record(1001, "synthetic/unusable"))
    built = run(fresh(unusable if case == "name" else FIRST[case][0]))
    with pytest.raises(ItemDenied if case == "403" else ItemGone):
        await built.connector.fetch(built.source, ref)


def check_fixed(error: BaseException, text: str) -> None:
    assert error.args == (text,)
    assert error.__cause__ is None
    assert error.__context__ is None
    assert not any(part in text for part in ("1001", "500", "synthetic", "state:"))


@pytest.mark.parametrize("ref", REFS.values(), ids=REFS.keys())
async def test_permissions_mismatch_reads_no_listing(ref: ItemRef) -> None:
    built = run(permission_exchanges(1001, PRIVATE, [collaborator(7)], []))
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ref)
    check_fixed(raised.value, fail.CHANGED)
    assert built.urls() == [repo_url(1001)]  # one read of the record, and no listing


async def test_public_record_for_a_private_revision_is_unknown() -> None:
    built = run([ok(repo_url(1001), PUBLIC)])
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, held(PRIVATE))
    check_fixed(raised.value, fail.CHANGED)


@pytest.mark.parametrize("change", ACCESS.values(), ids=ACCESS.keys())
async def test_each_access_field_is_compared(change: dict[str, Any]) -> None:
    ref = held(PRIVATE | change)
    built = run([ok(repo_url(1001), PRIVATE), ok(repo_url(1001), PRIVATE)])
    with pytest.raises(PermissionUnknown):
        await built.connector.permissions(built.source, ref)
    with pytest.raises(RevisionMismatch):
        await built.connector.fetch(built.source, ref)


@pytest.mark.parametrize("name", ["other", "old"])
async def test_fetch_mismatch(name: str) -> None:
    built = run([ok(repo_url(1001), PRIVATE)])
    with pytest.raises(RevisionMismatch) as raised:
        await built.connector.fetch(built.source, REFS[name])
    check_fixed(raised.value, RevisionMismatch.text)
    assert "file" not in RevisionMismatch.text


async def test_fetch_without_revision_is_served() -> None:
    built = run([ok(repo_url(1001), PRIVATE)])
    item = await built.connector.fetch(built.source, held(None))
    assert item.source_revision == item.ref.source_revision == repos.revision(PRIVATE)


async def test_ordinary_edit_is_served_and_known() -> None:
    edited = record(1001, description="Edited", updated_at="2026-05-02T10:00:00Z")
    exchanges = [
        ok(repo_url(1001), edited),
        *permission_exchanges(1001, edited, [collaborator(7)], []),
    ]
    built = run(exchanges)
    item = await built.connector.fetch(built.source, held(PRIVATE))
    assert item.source_revision == repos.revision(edited) != repos.revision(PRIVATE)
    evidence = await built.connector.permissions(built.source, held(PRIVATE))
    assert evidence.principal_strings() == ["github:user/github.com/7"]


# --- criterion 7 -----------------------------------------------------------------------------

# M05-23: without a revision these forms get no evidence (test_denied_repository.py)
REVISIONS = ["git:" + "a" * 40, repos.revision(PUBLIC), f"state:{DIGEST}"]


@pytest.mark.usefixtures("git")
@pytest.mark.parametrize("revision", REVISIONS)
async def test_other_forms_compare_nothing(tmp_path: Path, revision: str) -> None:
    forms = [f"{ID}/file/a.md", f"{ID}/commit/{'c' * 40}", f"{ID}/tree"]
    exchanges = [exchange for _ in forms for exchange in fixture("private_repository.json")]
    built = await mirrored(tmp_path, ReplayTransport(exchanges), {1001: {b"a.md": b"a\n"}})
    for form in forms:
        built.later()  # each reads for itself (M05-22)
        ref = ItemRef(form, source_revision=revision)
        evidence = await built.connector.permissions(built.source, ref)
        assert "github:user/github.com/7" in evidence.principal_strings()
    built.transport.assert_all_used()


@pytest.mark.parametrize("revision", REVISIONS)
@pytest.mark.parametrize("kind", ["issue", "pull"])
async def test_threads_compare_nothing(kind: str, revision: str) -> None:
    exchanges, settings = bound_exchanges(kind)
    built = run(exchanges, settings=settings)
    ref = ItemRef(f"repo/101/{kind}/5", source_revision=revision)
    evidence = await built.connector.permissions(built.source, ref)
    assert "github:user/github.com/7" in evidence.principal_strings()
    built.transport.assert_all_used()
