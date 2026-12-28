"""A sync that ends in the middle, a question that fails, and what a sync costs (M12-108
criteria 4, 5, 7 and 9). Real ``git``, synthetic repositories."""

from __future__ import annotations

import logging
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import trustme

from brain.core.connector_errors import FetchFailed, MirrorFailed
from brain.core.git_calls import GitCall, GitResult
from tests.core.git_history_support import HISTORY, SYNCED, History
from tests.core.git_support import SOURCE, ca, files_under, git, subcommand  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
ROOT = Path(__file__).parents[2]
MAIN = "refs/heads/main"


@pytest.fixture
def rig(ca: trustme.CA, tmp_path: Path) -> Iterator[History]:  # noqa: F811
    with History(tmp_path).serving(ca) as served:
        yield served


async def _rewrite(rig: History) -> str:
    rig.point(rig.git("rev-parse", "main~1"))
    return (await rig.push())[0]


@pytest.mark.parametrize("when", ["before", "in", "after"])
async def test_a_killed_process(rig: History, when: str) -> None:
    await rig.build()
    tip = rig.git("rev-parse", "main")
    name = await rig.synced_name()
    before = rig.refs()
    head = await _rewrite(rig)
    command = [sys.executable, "-m", "tests.core.git_history_kill", str(rig.root), str(rig.repo)]
    done = subprocess.run([*command, when], cwd=ROOT, capture_output=True, check=False)
    assert done.returncode == -signal.SIGKILL, done.stderr
    after = rig.refs()
    if when != "after":
        assert after == before
        assert await rig.name(tip) == name
        assert await rig.name(head) is None
    else:
        (new,) = rig.names()
        assert new != name
        assert after == {MAIN: head, SYNCED: head, HISTORY + new: head}
        assert await rig.name(head) == new


async def test_an_error_after_the_transaction(rig: History) -> None:
    await rig.build()
    name = await rig.synced_name()
    head = await _rewrite(rig)

    async def fail(call: GitCall) -> GitResult | None:
        if subcommand(call) != "update-ref":
            return None
        await rig.runner.inner.run(call)
        return GitResult(1, b"", False, ("mirror", "git"))

    rig.runner.answer = fail
    with pytest.raises(MirrorFailed):
        await rig.sync()
    rig.runner.answer = None
    (new,) = rig.names()
    assert new != name
    assert rig.refs() == {MAIN: head, SYNCED: head, HISTORY + new: head}
    assert await rig.synced_name() == new


@pytest.mark.parametrize("case", ["rewrite", "push", "from_before", "branch_gone"])
async def test_every_state_between_two_ref_files(rig: History, case: str) -> None:
    """Git's files backend renames one ref file after another, so a killed ``update-ref`` can
    leave part of a transaction: the creations and updates in the order given, then the
    deletions. No such state gives an old head the new name, or a new head the old one."""
    await rig.build()
    tip = rig.git("rev-parse", "main")
    name = await rig.synced_name()
    if case == "from_before":
        rig.mirror_git("update-ref", "-d", HISTORY + name)
    if case == "rewrite":
        await _rewrite(rig)
    elif case == "branch_gone":
        rig.git("update-ref", "-d", MAIN)
    else:
        await rig.push()
    captured: list[bytes] = []

    async def capture(call: GitCall) -> GitResult | None:
        if subcommand(call) != "update-ref":
            return None
        assert call.stdin is not None
        captured.append(call.stdin)
        return GitResult(1, b"", False, ("mirror", "git"))

    rig.runner.answer = capture
    with pytest.raises(MirrorFailed):
        await rig.sync()
    rig.runner.answer = None
    lines = captured[0].decode("ascii").splitlines()[1:-2]
    ordered = [line for line in lines if not line.startswith("delete ")]
    ordered += [line for line in lines if line.startswith("delete ")]
    head = rig.git("rev-parse", "main") if case != "branch_gone" else None
    # The mirror does not have the new objects (nothing was installed): take them over.
    if head is not None:
        rig.mirror_git("fetch", "-q", "--no-write-fetch-head", str(rig.repo), head)
    for line in ordered:
        rig.mirror_git("update-ref", "--stdin", stdin=f"{line}\n".encode())
        given_old = await rig.name(tip)
        assert given_old in (None, name) or case == "from_before"
        if head is not None:
            given = await rig.name(head)
            assert given is None or (given == name) == (case == "push")
    assert await rig.name(tip) is None, "the synced head moved or went"


@pytest.mark.parametrize("case", ["status", "time", "too_long", "output"])
async def test_the_question_fails(
    rig: History, case: str, caplog: pytest.LogCaptureFixture
) -> None:
    await rig.build()
    tip = rig.git("rev-parse", "main")
    name = await rig.synced_name()
    before = rig.refs()
    objects = sorted(files_under(rig.mirror / "objects"))
    (head,) = await rig.push()

    async def fail(call: GitCall) -> GitResult | None:
        if subcommand(call) != "merge-base":
            return None
        if case == "time":
            raise FetchFailed("timeout")  # what the runner raises for a call over its time
        status = 128 if case == "status" else 0
        out = b"x\n" if case == "output" else b""
        return GitResult(status, out, case == "too_long", ("mirror", "git"))

    rig.runner.answer = fail
    with caplog.at_level(logging.DEBUG), pytest.raises(MirrorFailed) as info:
        await rig.sync()
    assert info.value.reason == "git"
    assert "update-ref" not in rig.runner.subcommands()
    assert rig.refs() == before
    assert sorted(files_under(rig.mirror / "objects")) == objects
    assert await rig.name(tip) == name
    records = [r for r in caplog.records if r.name == "brain.core.git"]
    assert [sorted(getattr(r, "fields")) for r in records] == [  # noqa: B009
        ["operation", "reason", "source_id"]
    ]
    texts = [str(info.value), *(r.getMessage() + str(vars(r)) for r in records)]
    for secret in (tip, head, name, "brain/history", "heads/main", rig.url, "r1"):
        assert not any(f"'{secret}'" in text or f" {secret}" in text for text in texts), secret
    assert str(SOURCE) in str(vars(records[0]))
    # The next sync asks again.
    rig.runner.answer = None
    assert await rig.synced_name() == name


async def test_what_a_sync_starts(rig: History) -> None:
    await rig.build()
    await rig.synced_name()
    await rig.sync()
    quiet = rig.runner.subcommands()
    assert quiet == [
        "ls-remote",
        "for-each-ref",  # the branch heads
        "for-each-ref",  # synced and the name, one process as synced alone was
        "init",
        "fetch",
        "for-each-ref",
        "count-objects",
        "rev-list",
    ]
    await rig.push()
    await rig.sync()
    pushed = rig.runner.subcommands()
    assert pushed.count("merge-base") == 1
    assert [item for item in pushed if item not in ("merge-base", "index-pack", "update-ref")] == (
        quiet
    )
    assert pushed.index("merge-base") < pushed.index("update-ref")
