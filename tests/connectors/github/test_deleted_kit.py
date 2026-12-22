"""M05-13 criterion 4: the contract kit over deleted files (``deleted-not-present``,
``live-not-gone``), unedited.

``run_contract`` over one private repository, ``snapshot = True``: every step changes the
synthetic repository (through the real mirror store's local transport) and moves the record's
``updated_at`` in the replayed API. The steps: initial files; delete a file and a ``file-sha256``
path; add the file again; reset the branch to the head that deleted it; a final change. The full
organisation scenario is M05-6's. Synthetic data only.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.connectors.github import GitHubClient, GitHubConnector
from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import KnownItems
from brain.testing.connector_contract import Scenario, Step, run_contract
from brain.testing.fake_fetch import Exchange, ReplayTransport
from brain.testing.fake_git import add_commits
from tests.connectors.github.git_support import (
    git,  # noqa: F401
    git_run,
    git_url,
    name_of,
    repository,
    served,
)
from tests.connectors.github.sync_support import (
    Ticks,
    collaborator,
    collaborators_url,
    ok,
    record,
    teams_url,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
LONG = b"long-" + b"x" * 2100 + b".txt"  # over the id bound: a ``file-sha256`` item
READER = frozenset({"github:user/github.com/7"})
X = paths.file_id(1001, b"x.md")
A = paths.file_id(1001, b"a.md")
Z = paths.file_id(1001, b"z.md")
DIGEST = paths.digest_id(1001, LONG)


def api(step: int) -> list[Exchange]:
    """The API at ``step``: the record's ``updated_at`` moves every step."""
    value = record(1001, updated_at=f"2026-05-0{step}T10:00:00Z")
    return [
        *served(value, times=500),
        ok(collaborators_url(1001), [collaborator(7)], times=500),
        ok(teams_url(1001), [], times=500),
    ]


def _point(remote: Path, head: str) -> None:
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(remote)}
    command = ["/usr/bin/git", f"--git-dir={remote}", "update-ref", "refs/heads/main", head]
    subprocess.run(command, env=env, capture_output=True, check=True)


async def test_deleted_files_pass_kit(tmp_path: Path) -> None:
    remote = tmp_path / "1001.git"
    await repository(remote, [{b"x.md": b"x\n", b"a.md": b"a\n", LONG: b"long\n"}])
    transport = ReplayTransport(api(1))
    made: list[tuple[Callable[[Any], GitHubClient], Ticks]] = []

    def capture(client: Callable[[Any], GitHubClient], ticks: Ticks) -> GitHubConnector:
        made.append((client, ticks))
        return GitHubConnector(now=ticks, client_factory=client)

    built = git_run(
        tmp_path, transport, {git_url(name_of(1001)): remote}, connector=capture, source_id=uuid4()
    )
    client, ticks = made[0]
    deleted_head: list[str] = []

    def make() -> GitHubConnector:
        return GitHubConnector(now=ticks, client_factory=client)

    def moved(step: int) -> None:
        transport.exchanges = api(step)

    async def delete() -> None:
        moved(2)
        deleted_head.extend(await add_commits(remote, [{b"x.md": None, LONG: None}]))

    async def again() -> None:
        moved(3)
        await add_commits(remote, [{b"x.md": b"x again\n"}])

    def reset() -> None:
        moved(4)
        _point(remote, deleted_head[0])

    async def final() -> None:
        moved(5)
        await add_commits(remote, [{b"z.md": b"z\n"}])

    steps = [
        Step("initial", lambda: None, {X: "added", A: "added"}, {X: READER, A: READER}),
        Step("delete", delete, {X: "deleted", DIGEST: "deleted"}, {A: READER}),
        Step("again", again, {X: "added"}, {X: READER, A: READER}),
        Step("reset", reset, {X: "deleted"}, {A: READER}),
        Step("final", final, {Z: "added"}, {A: READER, Z: READER}),
    ]
    source = replace(built.source, known=KnownItems())  # the kit gives its own view
    report = await run_contract(make, Scenario(source, steps, snapshot=True))
    assert report.left_deleted >= 1
    assert report.fetched > 0
    assert report.evidence > 0
    assert {"added", "deleted"} <= report.kinds
