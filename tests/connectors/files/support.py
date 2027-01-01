"""Helpers for the file-share connector tests: sources, kit checks, a fake clock, fixture trees.

Every tree is synthetic and lives in a test's own temporary directory. Every source carries a
known-items view (:class:`View`, the contract kit's ``KitView``, ``docs/work/M04-15.md``) that
:func:`changes` feeds with the changes of each page after the page is read, as the engine commits
a batch; :func:`view_of` gives a test the view of its source. Every ``Discovery``,
``ChangeBatch`` and ``FetchedItem`` obtained through :func:`discover`, :func:`changes` and
:func:`fetch` passes the kit's value rules (``value-type`` and ``text-value``) and, run again
through a test-local ``Registry``/``CheckedConnector``, has no refused entry
(``docs/work/M04-6.md`` criterion 14, decision 10).
"""

from __future__ import annotations

import os
import stat
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from brain.connectors.files import (
    FileShareConnector,
    access_calc,
    local_access,
    local_backend,
    names_policy,
)
from brain.core import local_roots_policy
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    CheckedConnector,
    Checkpoint,
    Discovery,
    FetchedItem,
    ItemRef,
    KnownItem,
    KnownItems,
    LocalRoots,
    Registry,
    SecretReader,
    Source,
    SourceLimits,
    no_local_roots,
)
from brain.testing import connector_contract_values as kit
from brain.testing.connector_contract_known import KitView
from brain.testing.local_roots import local_roots_for

BASE_URL = "https://files.example.test/share/"
OUTSIDE_CANARY = b"LEAK-CANARY-OUT-CONTENT"
OUTSIDE_NAME = "LEAK-CANARY-OUT-0"
MARGIN = local_backend.CLOCK_MARGIN_NS
MAX_PAGES = 10_000
OVERFLOW_USER = (
    "this test needs known evidence, and the suite runs as the kernel's overflow user or group: "
    "access_calc never maps that id to a principal, so the evidence of every file made here is "
    "unknown by design; run it as another unprivileged user"
)


def _no_secret(name: str) -> str:
    raise AssertionError("the file-share connector reads no secret")


class View(KitView):
    """The kit's view, which a test can also seed or read directly."""

    def items(self) -> dict[str, KnownItem]:
        return dict(self._items)

    def put(self, item: KnownItem) -> None:
        self._items[item.external_id] = item


_VIEWS: dict[uuid.UUID, View] = {}
_ROOTS: dict[uuid.UUID, LocalRoots] = {}  # the unbound local roots each source was built with


def _unbound_roots(src: Source) -> LocalRoots:
    """The local roots ``src`` was built with here, unbound, so a copy under a new id gets them."""
    return _ROOTS.get(src.id, no_local_roots())


def view_of(src: Source) -> View:
    return _VIEWS[src.id]


def new_view(source_id: uuid.UUID) -> KnownItems:
    """A new empty view registered for ``source_id`` (a source built elsewhere, e.g. SMB)."""
    _VIEWS[source_id] = View()
    return KnownItems(source_id, _VIEWS[source_id])


def with_view(src: Source, view: View | None = None) -> Source:
    """``src`` under a new id with ``view`` (a new empty one by default)."""
    new_id = uuid.uuid4()
    _VIEWS[new_id] = view if view is not None else View()
    roots = _unbound_roots(src)
    _ROOTS[new_id] = roots
    return Source(
        new_id,
        src.connector_type,
        src.config,
        src.secrets,
        src.limits,
        known=KnownItems(new_id, _VIEWS[new_id]),
        local_roots=roots,
    )


def source(share_root: Path | str, /, limit: int | None = None, **extra: object) -> Source:
    return source_with(share_root, extra, limit)


def roots_for(share_root: Path | str) -> LocalRoots:
    """The operator's local roots for a test share: the share root itself when it is canonical
    (``docs/work/M04-10.md`` criterion 1), none otherwise (such a root is refused anyway)."""
    text = os.fspath(share_root)
    return local_roots_for(text) if local_roots_policy.canonical(text) else no_local_roots()


def source_with(
    share_root: Path | str,
    extra: dict[str, object],
    limit: int | None = None,
    roots: LocalRoots | None = None,
) -> Source:
    """A source of ``share_root``; its local roots are ``roots``, by default :func:`roots_for`."""
    config: dict[str, object] = {"backend": "local", "root": str(share_root), "base_url": BASE_URL}
    config.update(extra)
    limits = SourceLimits() if limit is None else SourceLimits(max_item_bytes=limit)
    allowed = roots_for(share_root) if roots is None else roots
    first = Source(uuid.uuid4(), "files", config, SecretReader(_no_secret), limits)
    _ROOTS[first.id] = allowed
    return with_view(first)


def bare(src: Source) -> Source:
    """``src`` without a known-items view (every read raises ``KnownItemsUnavailable``)."""
    return Source(
        src.id,
        src.connector_type,
        src.config,
        src.secrets,
        src.limits,
        local_roots=src.local_roots,
    )  # the same id: the bound view is kept


def checked_connector() -> CheckedConnector:
    registry = Registry()
    registry.register("files", FileShareConnector)
    return registry.get("files")()


def check_discovery(result: Discovery) -> None:
    kit.discovery(result)
    kit.discovery_text(result)


def check_batch(batch: ChangeBatch) -> None:
    changes, checkpoint, _ = kit.change_batch(batch)
    kit.batch_text(changes, checkpoint)
    assert not any(c.change_key.startswith("refused:") for c in changes)


def check_fetched(item: FetchedItem) -> None:
    kit.fetched(item)
    kit.fetched_text(item)


async def discover(src: Source, guard: bool = True) -> Discovery:
    result = await FileShareConnector().discover(src)
    check_discovery(result)
    if guard:
        checked = await checked_connector().discover(src)
        assert checked.refused_items == ()
        assert checked.refused_collections == ()
    return result


async def changes(
    src: Source, checkpoint: Checkpoint | None, guard: bool = True, apply: bool = True
) -> ChangeBatch:
    """One page; with ``apply`` its changes then go to the source's view (the engine's commit)."""
    batch = await FileShareConnector().changes(src, checkpoint)
    check_batch(batch)
    if guard:
        checked = await checked_connector().changes(src, checkpoint)
        assert checked.refused == ()
        assert [e.change_key for e in checked.entries] == [c.change_key for c in batch.changes]
    if apply and src.id in _VIEWS:
        _VIEWS[src.id].apply(batch.changes)
    return batch


async def fetch(src: Source, ref: ItemRef, guard: bool = True) -> FetchedItem:
    item = await FileShareConnector().fetch(src, ref)
    check_fetched(item)
    if guard:
        again = await checked_connector().fetch(src, ref)
        assert again.content == item.content
    return item


async def full_pass(
    src: Source, checkpoint: Checkpoint | None = None, guard: bool = True
) -> tuple[list[Change], list[Checkpoint], Checkpoint]:
    """Every change of one pass, the checkpoint each call started from, and the final one."""
    found: list[Change] = []
    starts: list[Checkpoint | None] = []
    current = checkpoint
    for _ in range(MAX_PAGES):
        starts.append(current)
        batch = await changes(src, current, guard)
        found.extend(batch.changes)
        assert batch.next_checkpoint != current, "the checkpoint did not move"
        current = batch.next_checkpoint
        if batch.complete:
            return found, [s for s in starts if s is not None], current
    raise AssertionError("the pass did not complete")


class Clock:
    """The backend clock as tests set it; ``None`` reads the platform clock."""

    def __init__(self) -> None:
        self.value: int | None = None

    async def now_ns(self, _backend: object) -> int:
        return time.time_ns() if self.value is None else self.value


class Passes:
    """Complete passes of one source, each starting after timestamps settled, each from the
    checkpoint the previous one ended with (the view is fed by every page)."""

    def __init__(self, src: Source, clock: Clock) -> None:
        self.src = src
        self.clock = clock
        self.checkpoint: Checkpoint | None = None

    async def run(self, guard: bool = True) -> list[Change]:
        self.clock.value = settle() + MARGIN
        found, _, self.checkpoint = await full_pass(self.src, self.checkpoint, guard)
        return found

    async def by_path(self, guard: bool = True) -> dict[str | None, Change]:
        found = await self.run(guard)
        return {c.path if c.kind != "deleted" else c.external_id: c for c in found}


def settle() -> int:
    """Wait past the kernel's coarse timestamp tick and return the platform time."""
    time.sleep(0.05)
    now = time.time_ns()
    time.sleep(0.05)
    return now


def write(root: Path, rel: str, data: bytes = b"synthetic") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


def ids(result: Discovery) -> dict[str, tuple[str, str, str | None]]:
    """path -> (external_id, status, reason) of every discovered item."""
    return {str(i.ref.path): (i.ref.external_id, i.status, i.reason) for i in result.items}


def file_id(path: Path) -> str:
    return f"fid:{os.lstat(path).st_ino}"


def open_evidence(host: str, path: Path) -> frozenset[str]:
    """The evidence of ``path`` when it and every directory above it grant their owner, group and
    others access (``access_calc`` decision 4): ``other`` plus the owner and group of every node
    from ``/`` down to ``path``. The directories above a test share belong to whoever made them
    (``root`` on a CI runner), so they are read, never assumed to be the test user's."""
    found = {f"fs:other/{host}"}
    for node in (path, *path.parents):
        status = os.stat(node)
        found |= {f"fs:uid/{host}/{status.st_uid}", f"fs:gid/{host}/{status.st_gid}"}
    return frozenset(found)


@contextmanager
def umask_zero() -> Iterator[None]:
    old = os.umask(0)
    try:
        yield
    finally:
        os.umask(old)


def is_root() -> bool:
    """True when this process reads a file whatever its mode (root, or ``CAP_DAC_OVERRIDE``)."""
    with tempfile.TemporaryDirectory() as directory:
        probe = Path(directory) / "probe"
        probe.write_bytes(b"")
        probe.chmod(0)
        try:
            os.close(os.open(probe, os.O_RDONLY))
        except PermissionError:
            return False
        return True


def runs_as_overflow(uid: int, gid: int) -> bool:
    """Whether the evidence of a file owned by ``uid`` and ``gid`` is unknown by design
    (``docs/work/M04-7.md`` decision 5)."""
    kernel = {
        int(Path(f"/proc/sys/fs/{name}").read_text(encoding="ascii"))
        for name in ("overflowuid", "overflowgid")
    }
    return bool({uid, gid} & (kernel | {access_calc.DEFAULT_OVERFLOW}))


def needs_known_evidence() -> None:
    """Fail, never skip, with one message when this process cannot make a file whose evidence is
    known (``docs/work/M04-23.md`` decision 6). Called first by every test that needs one."""
    if runs_as_overflow(os.geteuid(), os.getegid()):
        pytest.fail(OVERFLOW_USER, pytrace=False)


def mount_id_of(path: Path) -> int:
    """The real mount id of ``path``, read here (never through a patched ``local_proc``)."""
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    try:
        lines = Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="ascii").splitlines()
    finally:
        os.close(fd)
    (found,) = (line for line in lines if line.startswith("mnt_id:"))
    return int(found.split()[1])


def other_mechanism(
    monkeypatch: pytest.MonkeyPatch, active: Callable[[], bool] = lambda: True
) -> None:
    """While ``active``, every regular file carries ``user.NTACL`` (another access-control
    mechanism, ``docs/work/M04-7.md`` decision 5), with its times unchanged: unknown evidence."""
    real = local_access.list_attributes

    def list_attributes(link: str) -> list[str]:
        names = real(link)
        if active() and stat.S_ISREG(os.stat(link).st_mode):
            return [*names, "user.NTACL"]
        return names

    monkeypatch.setattr(local_access, "list_attributes", list_attributes)


def title_of_path(path: str) -> str:
    """The file share's title is the leaf name, and its path holds that name escaped: path settles
    title, so no step changes a title alone (kit rule ``ref-names``)."""
    segment = path.rsplit("/", 1)[-1]
    name = names_policy.decode(segment)
    return segment if name is None else names_policy.title(name)
