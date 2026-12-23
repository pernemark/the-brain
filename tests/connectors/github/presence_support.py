"""Helpers of the M05-13 tests: a replayed API over mirrors that already hold synthetic
repositories, for ``permissions`` of file items (``docs/work/M05-13.md`` decision 2).

Synthetic data only: repositories built with ``make_repository`` and synced straight into
``r<id>`` (no post-sync check runs: these tests read permissions, which never sync).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from brain.core.connector_api import ItemRef, Mirror, MirrorStore
from brain.testing.fake_fetch import Exchange, ReplayTransport
from brain.testing.fake_git import Content
from tests.connectors.github.git_support import GitRig, git_run, git_url, name_of, repository
from tests.connectors.github.sync_support import LISTED

Spy = list[str]


async def mirrored(
    tmp_path: Path,
    exchanges: list[Exchange] | ReplayTransport,
    files: Mapping[int, Mapping[bytes, Content]],
    *,
    branch: str = "main",
    **extra: Any,
) -> GitRig:
    """A rig whose mirror ``r<id>`` holds one commit of ``files[id]`` on ``branch``."""
    remotes: dict[str, Path] = {}
    for repository_id, snapshot in files.items():
        path = tmp_path / f"{repository_id}.git"
        await repository(path, [snapshot], branch=branch)
        remotes[git_url(name_of(repository_id))] = path
    built = git_run(tmp_path, exchanges, remotes, **extra)
    for repository_id in files:
        url = git_url(name_of(repository_id))
        await built.store.sync(f"r{repository_id}", url, branches=[branch])
    return built


def spy_store(monkeypatch: Any, allowed: frozenset[str] = frozenset()) -> Spy:
    """Record every public call on :class:`MirrorStore` and :class:`Mirror`; a call not in
    ``allowed`` fails the test (raised as ``AssertionError``, which no layer catches)."""
    touched: Spy = []
    for cls in (MirrorStore, Mirror):
        for name in [n for n in vars(cls) if not n.startswith("_")]:
            original = getattr(cls, name)
            if not callable(original):
                continue

            def spy(*args: Any, _name: str = name, _original: Any = original, **kwargs: Any) -> Any:
                touched.append(_name)
                if _name not in allowed:
                    raise AssertionError(f"permissions called {_name}")
                return _original(*args, **kwargs)

            monkeypatch.setattr(cls, name, spy)
    return touched


def file_ref(path: str, repository_id: int = 1001) -> ItemRef:
    return ItemRef(f"repo/{repository_id}/file/{path}", source_revision=LISTED)
