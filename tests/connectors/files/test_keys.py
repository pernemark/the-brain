"""Keys over a real tree (``docs/work/M04-8.md`` criterion 4, decision 4): the ``fs2`` form check
on the view's ``change_key`` and the same-page rule. The engine cases (a) to (d) are
``test_engine_keys.py``; the pure rules are ``test_key_calc.py``. Synthetic trees only.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from brain.connectors.files import key_calc
from brain.connectors.files.backend import Entry, ItemAccess
from brain.connectors.files.local_backend import LocalBackend
from brain.core.connector_api import KnownItem
from tests.connectors.files import support
from tests.connectors.files.support import Clock, Passes, file_id, write

pytestmark = pytest.mark.anyio
HOST = "share.test"


def _variants(state: str, link: str) -> dict[str, str]:
    return {
        "a prefix before fs2": f"gone:fs2:{state}:{link}",
        "the deletion form": f"fs2d:{state}",
        "no link": f"fs2:{state}",
        "a suffix": f"fs2:{state}:{link}:x",
        "a reconcile prefix": f"reconcile:fs2:{state}:{link}",
        "a truncated link": f"fs2:{state}:{link[:-1]}",
        "an empty link": f"fs2:{state}:",
    }


async def test_only_an_exact_fs2_key_marks_a_file_unchanged(root: Path, clock: Clock) -> None:
    write(root, "f.txt")
    write(root, "g.txt")
    passes = Passes(support.source_with(root, {"principal_host": HOST}), clock)
    first = {c.path: c for c in await passes.run()}
    assert await passes.run() == []
    change = first["f.txt"]
    state = key_calc.state_of(change.change_key)
    assert state is not None
    link = key_calc.link_digest("an earlier key")
    view = support.view_of(passes.src)
    for name, key in _variants(state, link).items():
        assert state in key
        view.put(KnownItem(change.external_id, "f.txt", False, change.source_revision, key))
        found = await passes.run()
        assert [(c.kind, c.path) for c in found] == [("changed", "f.txt")], name
        assert found[0].change_key == key_calc.change_key(state, key), name
        assert await passes.run() == [], name  # reported once: the view now holds an fs2 key
    exact = f"fs2:{state}:{link}"
    view.put(KnownItem(change.external_id, "f.txt", False, change.source_revision, exact))
    assert await passes.run() == []


async def test_a_file_seen_twice_in_one_page_is_reported_both_times(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A seam lists ``b.txt`` a second time under ``a.txt`` (first in walk order) and answers the
    access read of ``a.txt`` with ``b.txt``'s facts. The second sighting, ``b.txt``, has exactly
    the known item's path, revision, ``ctime_ns`` and access, so its ``<state>`` equals the
    view's: only the same-page rule reports it, chained to the first sighting's key."""
    write(root, "b.txt", b"seen twice")
    passes = Passes(support.source_with(root, {"principal_host": HOST}), clock)
    (known,) = await passes.run()
    assert await passes.run() == []
    original_list, original_access = LocalBackend.list_directory, LocalBackend.access

    async def listed(self: LocalBackend, path: tuple[str, ...]) -> tuple[Entry, ...]:
        entries = await original_list(self, path)
        if path == ():
            (entry,) = entries
            return (*entries, dataclasses.replace(entry, name="a.txt"))
        return entries

    async def access(self: LocalBackend, path: tuple[str, ...], fid: int) -> ItemAccess:
        return await original_access(self, ("b.txt",) if path == ("a.txt",) else path, fid)

    monkeypatch.setattr(LocalBackend, "list_directory", listed)
    monkeypatch.setattr(LocalBackend, "access", access)
    found = await passes.run(guard=False)
    assert [(c.kind, c.path, c.external_id) for c in found] == [
        ("renamed", "a.txt", known.external_id),
        ("renamed", "b.txt", known.external_id),
    ]
    first, second = found
    assert key_calc.state_of(second.change_key) == key_calc.state_of(known.change_key)
    assert len({known.change_key, first.change_key, second.change_key}) == 3
    assert second.change_key == key_calc.change_key(
        str(key_calc.state_of(known.change_key)), first.change_key
    )
    assert support.view_of(passes.src).items()[known.external_id].path == "b.txt"


async def test_every_event_has_its_own_key(root: Path, clock: Clock) -> None:
    """Every reported event of one file (mode closed, opened, closed, opened) has a new key."""
    path = write(root, "f.txt")
    passes = Passes(support.source_with(root, {"principal_host": HOST}), clock)
    keys = [c.change_key for c in await passes.run()]
    for mode in (0o600, 0o644, 0o600, 0o644):
        path.chmod(mode)
        (change,) = await passes.run()
        keys.append(change.change_key)
    assert len(set(keys)) == len(keys)
    assert file_id(path) == change.external_id
