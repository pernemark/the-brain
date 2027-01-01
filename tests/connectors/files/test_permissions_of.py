"""``permissions_of``, the evidence of several files at once (``docs/work/M12-73.md``): what is
decided before any I/O, the one lookup, and the same answers as ``permissions`` for a local root
(criteria 1, 2, 7 and 9). The SMB side is in ``test_smb_permissions_of*.py``. Synthetic trees only.
"""

from __future__ import annotations

import os
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, groups, local_backend
from brain.connectors.files.backend import BackendError, BackendFailure, Unreadable, Vanished
from brain.connectors.files.errors import RootUnavailable
from brain.connectors.files.local_backend import LocalBackend
from brain.core.connector_api import (
    MAX_EVIDENCE_GROUP,
    ItemRef,
    KnownItem,
    KnownItemsUnavailable,
    LocalRootRefused,
    PermissionSettingsRefused,
    PermissionUnknown,
    Source,
    no_local_roots,
)
from tests.connectors.files import support
from tests.connectors.files.acl_support import acl, acl_supported, set_acl
from tests.connectors.files.evidence_support import Built, alone, times, together
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import View, file_id, write

pytestmark = pytest.mark.anyio
HOST = "share.test"
SHA = "sha256:" + "0" * 64


def _src(root: Path, **extra: object) -> Source:
    return support.source_with(root, {"principal_host": HOST, **extra})


def _refs(root: Path, *names: str) -> tuple[ItemRef, ...]:
    return tuple(ItemRef(file_id(root / name), name) for name in names)


def test_a_group_is_as_large_as_the_core_asks_for() -> None:
    assert groups.SIZE == MAX_EVIDENCE_GROUP


# Before any I/O -----------------------------------------------------------------------------


async def test_a_configuration_without_evidence_makes_every_file_unknown(
    root: Path, recorder: OsRecorder
) -> None:
    write(root, "a").chmod(0o644)
    write(root, "b").chmod(0o644)
    refs = _refs(root, "a", "b")
    smb: dict[str, object] = {
        "backend": "smb",
        "base_url": support.BASE_URL,
        "host": "192.0.2.1",
        "share": "synthetic",
        "username_ref": "u",
        "password_ref": "p",
        "principal_host": HOST,
    }
    without_access = support.source(root)
    without_access = Source(
        without_access.id, "files", smb, without_access.secrets, without_access.limits
    )
    for src in (support.source(root), without_access):
        assert await together(src, refs) == {ref.external_id: "unknown" for ref in refs}
    # Refused settings say so, still as unknown evidence (M12-124); the core then asks file by file.
    with pytest.raises(PermissionSettingsRefused) as raised:
        await together(_src(root, base_url="file:///x/"), refs)
    assert isinstance(raised.value, PermissionUnknown)
    assert raised.value.setting == "base_url"
    assert recorder.calls == []


class _Counting(View):
    """A view that keeps what each lookup asked for."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[tuple[str, ...]] = []

    async def lookup(self, external_ids: tuple[str, ...]) -> dict[str, KnownItem]:
        self.asked.append(external_ids)
        return await super().lookup(external_ids)


async def test_refs_without_a_path_take_one_lookup(root: Path) -> None:
    """And a ref that is refused, unknown or deleted is unknown for itself alone."""
    support.needs_known_evidence()
    for name in ("d/a", "d/b", "c", "e", "deleted", "unheld"):
        write(root, name).chmod(0o644)
    view = _Counting()
    src = support.with_view(_src(root), view)
    ids = {name: file_id(root / name) for name in ("d/a", "d/b", "c", "e", "deleted", "unheld")}
    for name in ("d/a", "c"):
        view.put(KnownItem(ids[name], name, False, SHA, None))
    view.put(KnownItem(ids["deleted"], "deleted", True, SHA, None))
    view.put(KnownItem("fid:4", "%2E%2E/c", False, SHA, None))
    refs = (
        ItemRef("fid:4"),  # its known path is refused
        ItemRef(ids["c"]),
        ItemRef("x:1"),  # no id of this connector: not looked up
        ItemRef(ids["d/b"], "d/b"),
        ItemRef(ids["unheld"]),
        ItemRef(ids["d/a"]),
        ItemRef(ids["deleted"]),
        ItemRef("fid:07", "c"),  # a leading zero
        ItemRef(ids["e"], "%2E%2E"),  # decodes to ".."
    )
    found = await together(src, refs)
    assert view.asked == [("fid:4", ids["c"], ids["unheld"], ids["d/a"], ids["deleted"])]
    known = {ids["c"], ids["d/a"], ids["d/b"]}
    assert {item for item, value in found.items() if value != "unknown"} == known
    assert found == await alone(src, refs)


async def test_a_view_that_cannot_answer_ends_the_call(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It says nothing about any file. Nothing is opened."""
    write(root, "a")
    write(root, "b")
    a, b = _refs(root, "a", "b")

    def opened(*_: object) -> Any:
        raise AssertionError("a backend was opened")

    monkeypatch.setattr(local_backend, "open_local", opened)
    with pytest.raises(KnownItemsUnavailable):
        await FileShareConnector().permissions_of(
            support.bare(_src(root)), (a, ItemRef(b.external_id))
        )


# The same evidence (criterion 2) ------------------------------------------------------------


def _generated(root: Path, seed: int) -> tuple[ItemRef, ...]:
    """Files at depth 0 to 4 under directories and with modes and ACLs of every kind the evidence
    tells apart, and refs of files that are gone, in another place, replaced or never there."""
    chosen = random.Random(seed)
    directories = [""]
    for number in range(8):
        above = chosen.choice([d for d in directories if d.count("/") < 4])
        directories.append(f"{above}d{number}/")
        (root / directories[-1]).mkdir()
    names = [f"{chosen.choice(directories)}f{number}" for number in range(24)]
    with_acl = acl_supported(root)
    for name in names:
        path = write(root, name)
        path.chmod(chosen.choice([0o644, 0o644, 0o640, 0o600, 0o604, 0o000]))
        if with_acl and chosen.random() < 0.3:
            named = chosen.randrange(5001, 5004)
            set_acl(path, acl(6, 4, 4, mask=4, users=[(named, chosen.choice([0, 4]))]))
    refs = [*_refs(root, *names), ItemRef("fid:999999999999", "never")]
    os.unlink(root / names[0])
    os.rename(root / names[1], root / "moved")
    os.rename(root / names[2], root / names[3])  # another file at the path of the third
    for directory in directories[1:]:
        (root / directory).chmod(chosen.choice([0o755, 0o755, 0o750, 0o711, 0o700, 0o000]))
    chosen.shuffle(refs)
    return tuple(refs)


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
async def test_a_local_root_gives_what_permissions_gives(open_root: Path, seed: int) -> None:
    support.needs_known_evidence()
    refs = _generated(open_root, seed)
    src = _src(open_root)
    expected = await alone(src, refs)
    assert "unknown" in expected.values()
    assert len(set(expected.values())) > 2
    half = len(refs) // 2
    for order in (refs, refs[::-1], refs[half:] + refs[:half]):
        assert await together(src, order) == expected
        checked = await support.checked_connector().permissions_of(src, order)
        assert {
            item: frozenset(given.principals) if given.status == "known" else given.status
            for item, given in checked.answers.items()
        } == expected


# One root, its own time, one failure (criteria 5, 7 and 9) ----------------------------------


class Backend:
    """The local backend's calls in order; ``fails`` raises for a path, ``root`` for the root."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.opened = 0
        self.calls: list[tuple[str, datetime]] = []
        self.fails: dict[str, type[BackendError]] = {}
        self.root: type[BackendError] | None = None
        opening = local_backend.open_local
        access, root_access = LocalBackend.access, LocalBackend.root_access

        def open_local(*args: Any) -> Any:
            self.opened += 1
            return opening(*args)

        async def one(share: LocalBackend, path: tuple[str, ...], number: int) -> Any:
            name = "/".join(path)
            self.calls.append((name, datetime.now(UTC)))
            if name in self.fails:
                raise self.fails[name]()
            return await access(share, path, number)

        async def root(share: LocalBackend) -> Any:
            self.calls.append(("", datetime.now(UTC)))
            if self.root is not None:
                raise self.root()
            return await root_access(share)

        monkeypatch.setattr(local_backend, "open_local", open_local)
        monkeypatch.setattr(LocalBackend, "access", one)
        monkeypatch.setattr(LocalBackend, "root_access", root)


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> Backend:
    return Backend(monkeypatch)


async def test_the_root_is_opened_once_and_each_file_has_its_own_time(
    root: Path, backend: Backend
) -> None:
    support.needs_known_evidence()
    names = ("d/b", "z", "d/a", "a", "d/e/c")
    for name in names:
        write(root, name).chmod(0o644)
    refs = _refs(root, *names)
    batch = await FileShareConnector().permissions_of(_src(root), refs)
    read_at = times(batch)
    assert backend.opened == 1
    assert [name for name, _ in backend.calls] == ["a", "z", "d/a", "d/b", "d/e/c"]
    before = datetime.min.replace(tzinfo=UTC)
    for name, asked in backend.calls:
        assert before <= read_at[file_id(root / name)] <= asked
        before = asked


@pytest.mark.parametrize("error", [BackendFailure, Unreadable, Vanished])
async def test_a_file_that_fails_is_unknown_while_the_root_answers(
    root: Path, backend: Backend, error: type[BackendError]
) -> None:
    support.needs_known_evidence()
    for name in ("a", "b", "c"):
        write(root, name).chmod(0o644)
    refs = _refs(root, "a", "b", "c")
    backend.fails["b"] = error
    found = await together(_src(root), refs)
    assert [found[ref.external_id] == "unknown" for ref in refs] == [False, True, False]
    assert [name for name, _ in backend.calls] == ["a", "b", "c", ""]
    for lost in (BackendFailure, Unreadable, Vanished):
        backend.root = lost
        with pytest.raises(RootUnavailable) as raised:
            await together(_src(root), refs)
        assert raised.value.__context__ is None


async def test_evidence_that_cannot_be_computed_asks_for_no_root(
    root: Path, backend: Backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    support.other_mechanism(monkeypatch)
    write(root, "a").chmod(0o644)
    refs = _refs(root, "a")
    assert await together(_src(root), refs) == {refs[0].external_id: "unknown"}
    assert [name for name, _ in backend.calls] == ["a"]


async def test_a_root_that_cannot_be_opened_answers_for_nobody(root: Path) -> None:
    write(root, "a").chmod(0o644)
    refs = _refs(root, "a")
    src = _src(root)
    refused = support.source_with(root, {"principal_host": HOST}, roots=no_local_roots())
    with pytest.raises(LocalRootRefused):
        await together(refused, refs)
    os.rename(root, root.parent / "aside")
    with pytest.raises(RootUnavailable):
        await together(src, refs)


@pytest.mark.parametrize("confirmed", [True, False])
async def test_the_loop_gets_its_turns(
    root: Path, monkeypatch: pytest.MonkeyPatch, confirmed: bool
) -> None:
    support.needs_known_evidence()
    names = [f"f{number}" for number in range(40)]
    for name in names:
        write(root, name).chmod(0o644)
    if not confirmed:

        async def end_group(_share: LocalBackend, confirm: bool = True) -> bool:
            return False

        monkeypatch.setattr(LocalBackend, "end_group", end_group)
    built = Built(monkeypatch)
    found = await built.watched(_src(root), _refs(root, *names))
    assert "unknown" not in found.values()
    assert len(built.at) == (len(names) if confirmed else 2 * len(names))
    assert built.most_in_a_turn() <= 2
    if not confirmed:  # nothing of the first try is held during the second
        assert built.alive_before[len(names)] == 0
