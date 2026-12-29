"""The head a mirror's last sync installed, ``refs/brain/synced`` and ``Mirror.synced`` (M05-14).

Synthetic repositories, real ``git`` and the real store through the local transport; the remote
behind the URL is switched by building a second store over the same root."""

from __future__ import annotations

import random
import subprocess
from pathlib import Path

import pytest

from brain.core.connector_errors import ConnectorError, MirrorFailed, ResponseTooLarge
from brain.core.git_calls import GitCall, GitResult
from brain.core.git_mirror import MirrorStore
from brain.core.git_trace_policy import synced_ref
from brain.testing.fake_git import Commit, add_commits, local_mirrors, make_repository
from tests.core.git_support import GIT, SOURCE, RecordingRunner, git, subcommand  # noqa: F401

pytestmark = pytest.mark.usefixtures("git")
URL = "https://git.test/org/repo.git"
SYNCED = "refs/brain/synced"
HISTORY = "refs/brain/history/"
A, B = "refs/heads/a", "refs/heads/b"
ZERO = "0" * 40
related = pytest.mark.parametrize("related", [False, True], ids=["default", "require_related"])


def _git(repo: Path, *args: str, stdin: bytes = b"") -> str:
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    command = [str(GIT), f"--git-dir={repo}", *args]
    done = subprocess.run(command, input=stdin, capture_output=True, env=env, check=True)
    return done.stdout.decode("ascii").strip()


class Mirrors:
    """One root whose URL serves a repository with branches ``a`` and ``b`` (``b`` is a fork of
    ``a``'s first commit, so the two are related)."""

    def __init__(self, tmp_path: Path) -> None:
        self.repo = tmp_path / "repo.git"
        self.root = tmp_path / "mirrors"
        self.root.mkdir()
        self.runner = RecordingRunner()
        self.a = self.b = ""

    async def build(self) -> Mirrors:
        first, self.a = await make_repository(self.repo, [{b"f": b"1"}, {b"a": b"1"}], branch="a")
        _git(self.repo, "update-ref", B, first)
        (self.b,) = await add_commits(self.repo, [{b"b": b"1"}], branch="b")
        return self

    def store(self, repo: Path | None = None, **settings: object) -> MirrorStore:
        remotes = {URL: repo or self.repo}
        return local_mirrors(SOURCE, self.root, remotes, runner=self.runner, **settings)

    async def sync(self, *branches: str, related: bool = False) -> dict[str, str | None]:
        self.runner.calls.clear()
        return await self.store().sync("r1", URL, branches=branches, require_related=related)

    async def synced(self) -> str | None:
        mirror = await self.store().open("r1")
        assert mirror is not None
        return await mirror.synced()

    @property
    def path(self) -> Path:
        return self.root / str(SOURCE) / "r1.git"

    def refs(self) -> dict[str, str]:
        out = _git(self.path, "for-each-ref", "--format=%(refname) %(objectname)")
        refs = dict(line.split(" ") for line in out.splitlines())
        # The history's name has tests of its own (test_git_history.py, M12-108).
        return {ref: sha for ref, sha in refs.items() if not ref.startswith(HISTORY)}

    def transactions(self) -> list[list[str]]:
        """The commands of every ``update-ref`` of the last sync, without the transaction's own."""
        found = []
        for call in self.runner.calls:
            if subcommand(call) == "update-ref":
                assert call.argv[-1] == "--stdin"
                assert call.stdin is not None
                lines = call.stdin.decode("ascii").splitlines()
                assert (lines[0], lines[-2:]) == ("start", ["prepare", "commit"])
                found.append([line for line in lines[1:-2] if HISTORY not in line])
        return found


@pytest.fixture
async def mirrors(tmp_path: Path) -> Mirrors:
    return await Mirrors(tmp_path).build()


@pytest.mark.anyio
@related
async def test_one_branch(mirrors: Mirrors, related: bool) -> None:
    a, b = mirrors.a, mirrors.b
    assert await mirrors.sync("a", related=related) == {"a": a}
    assert await mirrors.synced() == a
    assert mirrors.refs() == {SYNCED: a, A: a}
    # One transaction for both refs of a first sync: a first sync has no old value.
    await mirrors.store().remove("r1")
    await mirrors.sync("a", related=related)
    assert mirrors.transactions() == [[f"create {A} {a}", f"update {SYNCED} {a} {ZERO}"]]

    assert await mirrors.sync("b", related=related) == {"b": b}
    assert mirrors.transactions() == [[f"create {B} {b}", f"update {SYNCED} {b} {a}"]]
    assert await mirrors.synced() == b
    assert mirrors.refs() == {SYNCED: b, A: a, B: b}

    # Back to A, which has not moved: only the synced line.
    assert await mirrors.sync("a", related=related) == {"a": a}
    assert mirrors.transactions() == [[f"update {SYNCED} {a} {b}"]]
    assert await mirrors.synced() == a
    assert mirrors.refs() == {SYNCED: a, A: a, B: b}

    # Nothing changed at all: no transaction.
    assert await mirrors.sync("a", related=related) == {"a": a}
    assert mirrors.transactions() == []
    assert mirrors.refs() == {SYNCED: a, A: a, B: b}

    (moved,) = await add_commits(mirrors.repo, [{b"a": b"2"}], branch="a")
    assert await mirrors.sync("a", related=related) == {"a": moved}
    assert mirrors.transactions() == [[f"update {A} {moved} {a}", f"update {SYNCED} {moved} {a}"]]
    assert await mirrors.synced() == moved

    _git(mirrors.repo, "update-ref", "-d", A)
    assert await mirrors.sync("a", related=related) == {"a": None}
    assert mirrors.transactions() == [[f"delete {A} {moved}", f"delete {SYNCED} {moved}"]]
    assert await mirrors.synced() is None
    assert mirrors.refs() == {B: b}
    # A branch neither side has, with no synced head: no transaction.
    assert await mirrors.sync("a", related=related) == {"a": None}
    assert mirrors.transactions() == []


@pytest.mark.anyio
@related
async def test_branch_moves_after_it_was_listed(mirrors: Mirrors, related: bool) -> None:
    """The ref takes its id from what the fetch brought into the checked quarantine, not from the
    ``ls-remote`` answer."""
    await mirrors.sync("a", related=related)
    (listed,) = await add_commits(mirrors.repo, [{b"a": b"2"}], branch="a")
    moved: list[str] = []

    async def move(call: GitCall) -> GitResult | None:
        if subcommand(call) == "fetch" and not moved:
            moved.extend(await add_commits(mirrors.repo, [{b"a": b"3"}], branch="a"))
        return None

    mirrors.runner.answer = move
    found = await mirrors.sync("a", related=related)
    assert len(moved) == 1
    assert moved[0] != listed
    assert found == {"a": moved[0]}
    assert mirrors.refs()[SYNCED] == moved[0]
    assert await mirrors.synced() == moved[0]


@pytest.mark.anyio
async def test_previous_refs_as_before(mirrors: Mirrors) -> None:
    """The transaction that empties the key keeps its heads and ends with the synced line."""
    a = mirrors.a
    await mirrors.sync("a", related=True)
    _git(mirrors.repo, "update-ref", "-d", A)
    await mirrors.sync("a", related=True)
    previous = "refs/brain/previous/0"
    assert mirrors.transactions() == [
        [f"delete {A} {a}", f"create {previous} {a}", f"delete {SYNCED} {a}"]
    ]
    assert mirrors.refs() == {previous: a}
    assert await mirrors.synced() is None
    _git(mirrors.repo, "update-ref", A, a)
    await mirrors.sync("a", related=True)
    assert mirrors.transactions() == [
        [f"create {A} {a}", f"delete {previous} {a}", f"update {SYNCED} {a} {ZERO}"]
    ]
    assert mirrors.refs() == {SYNCED: a, A: a}


@pytest.mark.anyio
@related
async def test_several_branches(mirrors: Mirrors, related: bool) -> None:
    a, b = mirrors.a, mirrors.b
    await mirrors.sync("a", "b", related=related)
    assert mirrors.transactions() == [[f"create {A} {a}", f"create {B} {b}"]]
    assert await mirrors.synced() is None
    await mirrors.sync("a", related=related)
    assert await mirrors.synced() == a
    await mirrors.sync("a", "b", related=related)
    assert mirrors.transactions() == [[f"delete {SYNCED} {a}"]]
    assert await mirrors.synced() is None
    assert mirrors.refs() == {A: a, B: b}
    # One of two named branches exists: still no last synced head.
    await mirrors.sync("a", related=related)
    await mirrors.sync("a", "gone", related=related)
    assert mirrors.refs() == {A: a, B: b}


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["create", "move", "synced_only", "delete", "several"])
async def test_failed_transaction_changes_nothing(mirrors: Mirrors, case: str) -> None:
    await mirrors.sync("b")
    await mirrors.sync("a" if case != "create" else "b")
    names = {"synced_only": ("b",), "several": ("a", "b")}.get(case, ("a",))
    if case == "move":
        await add_commits(mirrors.repo, [{b"a": b"2"}], branch="a")
    if case == "delete":
        _git(mirrors.repo, "update-ref", "-d", A)
    before = mirrors.refs()
    assert before[SYNCED] == (mirrors.b if case == "create" else mirrors.a)

    async def fail(call: GitCall) -> GitResult | None:
        if subcommand(call) != "update-ref":
            return None
        return GitResult(1, b"", False, ("mirror", "git"))

    mirrors.runner.answer = fail
    with pytest.raises(MirrorFailed) as info:
        await mirrors.sync(*names)
    assert info.value.reason == "git"
    assert len(mirrors.transactions()) == 1
    assert mirrors.refs() == before
    mirrors.runner.answer = None
    await mirrors.sync(*names)
    assert len(mirrors.transactions()) == 1
    assert mirrors.refs() != before


@pytest.mark.anyio
@pytest.mark.parametrize("gone", [False, True], ids=["update", "delete"])
async def test_ref_changed_after_the_read_refuses_both(mirrors: Mirrors, gone: bool) -> None:
    """The line carries the old value read under the lock, so Git refuses the whole transaction."""
    await mirrors.sync("b")
    await mirrors.sync("a")
    if gone:
        _git(mirrors.repo, "update-ref", "-d", A)
    else:
        await add_commits(mirrors.repo, [{b"a": b"2"}], branch="a")

    async def interfere(call: GitCall) -> GitResult | None:
        if subcommand(call) == "update-ref":
            _git(mirrors.path, "update-ref", SYNCED, mirrors.b)
        return None

    mirrors.runner.answer = interfere
    with pytest.raises(MirrorFailed):
        await mirrors.sync("a")
    assert mirrors.refs() == {SYNCED: mirrors.b, A: mirrors.a, B: mirrors.b}


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["unrelated", "corrupt", "too_large", "not_found"])
async def test_refused_sync_leaves_it(mirrors: Mirrors, tmp_path: Path, case: str) -> None:
    await mirrors.sync("b")
    await mirrors.sync("a")
    before = mirrors.refs()
    assert before == {SYNCED: mirrors.a, A: mirrors.a, B: mirrors.b}
    other = tmp_path / "other.git"
    settings: dict[str, object] = {}
    expected: type[ConnectorError] = MirrorFailed
    if case == "unrelated":
        await make_repository(other, [{b"x": b"1"}], branch="b")
    elif case == "corrupt":
        raw = b"tree " + b"1" * 40 + b"\nauthor broken\n\nx\n"
        await make_repository(other, [Commit(raw=raw)], branch="b")
    elif case == "too_large":
        # Seeded random bytes, so the pack does not compress below the bound.
        big = random.Random(1).randbytes(3_000_000)
        await make_repository(other, [{b"x": big}], branch="b")
        settings = {"git_max_mirror_bytes": 1024 * 1024}
        expected = ResponseTooLarge
    mirrors.runner.calls.clear()
    with pytest.raises(expected) as info:
        await mirrors.store(other, **settings).sync(
            "r1", URL, branches=["b"], require_related=case == "unrelated"
        )
    if case in ("unrelated", "not_found"):
        assert getattr(info.value, "reason", None) == case
    # Every case but the missing remote is refused after the fetch.
    assert ("fetch" in mirrors.runner.subcommands()) == (case != "not_found")
    assert mirrors.transactions() == []
    assert mirrors.refs() == before
    assert await mirrors.synced() == mirrors.a


@pytest.mark.anyio
async def test_ref_to_a_blob(mirrors: Mirrors) -> None:
    await mirrors.sync("a")
    blob = _git(mirrors.path, "hash-object", "-w", "--stdin", stdin=b"synthetic")
    _git(mirrors.path, "update-ref", SYNCED, blob)
    assert mirrors.refs()[SYNCED] == blob
    assert await mirrors.synced() is None
    # The next sync replaces it, or deletes it, like any other old value.
    await mirrors.sync("a")
    assert mirrors.transactions() == [[f"update {SYNCED} {mirrors.a} {blob}"]]
    assert await mirrors.synced() == mirrors.a
    _git(mirrors.path, "update-ref", SYNCED, blob)
    await mirrors.sync("a", "b")
    assert mirrors.transactions() == [[f"create {B} {mirrors.b}", f"delete {SYNCED} {blob}"]]
    assert SYNCED not in mirrors.refs()


@pytest.mark.anyio
async def test_ref_below_the_name_is_refused(mirrors: Mirrors) -> None:
    await mirrors.sync("a", "b")
    _git(mirrors.path, "update-ref", f"{SYNCED}/x", mirrors.a)
    before = mirrors.refs()
    with pytest.raises(MirrorFailed) as info:
        await mirrors.synced()
    assert info.value.reason == "integrity"
    with pytest.raises(MirrorFailed) as info:
        await mirrors.sync("a")
    assert info.value.reason == "integrity"
    assert "fetch" not in mirrors.runner.subcommands()
    assert mirrors.refs() == before


@pytest.mark.parametrize("sha", ["a1" * 20, "0f" * 32])
def test_parser(sha: str) -> None:
    good = f"{sha} {SYNCED}\n".encode()
    assert synced_ref(b"", False) is None
    assert synced_ref(good, False) == sha
    for bad in (
        good[:-1],
        good + b"\n",
        good + good,
        b"\n",
        b"\n" + good,
        good.replace(b"\n", b"\r\n"),
        good[1:],
        b"a" + good,
        good.upper(),
        f"{sha.upper()} {SYNCED}\n".encode(),
        f"{sha}\t{SYNCED}\n".encode(),
        f"{sha}  {SYNCED}\n".encode(),
        f"{sha} {SYNCED}/x\n".encode(),
        f"{sha} {SYNCED}x\n".encode(),
        f"{sha} refs/heads/synced\n".encode(),
        f"{'g' * len(sha)} {SYNCED}\n".encode(),
        f"{sha}\n".encode(),
    ):
        with pytest.raises(MirrorFailed) as info:
            synced_ref(bad, False)
        assert info.value.reason == "integrity", bad
    for output in (b"", good):
        with pytest.raises(MirrorFailed) as info:
            synced_ref(output, True)
        assert info.value.reason == "integrity"
