"""``permissions`` (``docs/work/M04-7.md`` criteria 2 and 7; D5).

Criterion 2: without ``principal_host``, with an invalid configuration, a ref without a path, a
malformed id or an undecodable path, ``PermissionUnknown`` and no system call. Criterion 7: on the
real filesystem, evidence equal to ``access_calc`` of a fresh ``access``, through a test-local
``Registry``/``CheckedConnector`` as well. Every tree is synthetic, every host under ``.test``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from brain.connectors.files import (
    FileShareConnector,
    access_calc,
    local_access,
    local_proc,
    mount_calc,
)
from brain.connectors.files.backend import ItemAccess, open_backend
from brain.core.connector_api import ItemRef, PermissionEvidence, PermissionUnknown, Source
from tests.connectors.files import support
from tests.connectors.files.acl_support import acl, acl_supported, set_acl
from tests.connectors.files.backend_conformance import posix
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id, is_root, umask_zero, write

pytestmark = pytest.mark.anyio
HOST = "share.test"
UNKNOWN_TEXT = "the file share connector reports no permission evidence"


def _src(root: Path, **extra: object) -> Source:
    return support.source_with(root, {"principal_host": HOST, **extra})


async def _unknown(src: Source, ref: ItemRef) -> None:
    with pytest.raises(PermissionUnknown) as raised:
        await FileShareConnector().permissions(src, ref)
    assert str(raised.value) == UNKNOWN_TEXT
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    with pytest.raises(PermissionUnknown):
        await support.checked_connector().permissions(src, ref)


async def _evidence(src: Source, ref: ItemRef) -> PermissionEvidence:
    evidence = await FileShareConnector().permissions(src, ref)
    checked = await support.checked_connector().permissions(src, ref)  # the namespace guard
    assert checked.principals == evidence.principals
    return evidence


async def _fresh(src: Source, ref: ItemRef) -> ItemAccess:
    names = tuple(str(ref.path).split("/"))
    async with open_backend(src) as backend:
        return posix(await backend.access(names, int(ref.external_id[4:])))


def _strings(evidence: PermissionEvidence) -> frozenset[str]:
    return frozenset(evidence.principal_strings())


def _ref(root: Path, rel: str) -> ItemRef:
    return ItemRef(file_id(root / rel), rel)


# --- criterion 2 --------------------------------------------------------------------------


async def test_no_evidence_without_io(root: Path, recorder: OsRecorder) -> None:
    support.needs_known_evidence()
    readable = write(root, "readable.txt")
    world = write(root, "world.txt")
    world.chmod(0o644)
    root.chmod(0o755)
    refs = [
        ItemRef(file_id(readable), "readable.txt"),
        ItemRef(file_id(world), "world.txt"),
        ItemRef(file_id(world)),
        ItemRef("fid:999999999", "missing.txt"),
        ItemRef("not-an-id", "x"),
    ]
    without_host = [support.source(root), support.source(root, backend="smb")]
    for src in without_host:
        for ref in refs:
            await _unknown(src, ref)
    invalid = [
        _src(root, backend="smb"),
        _src(root, base_url="file:///x/"),
        support.source(root, principal_host="Share.test"),
        support.source(root, principal_host=""),
        support.source_with(root, {"root": "relative", "principal_host": HOST}),
    ]
    for src in invalid:
        await _unknown(src, refs[1])
    with_host = _src(root)
    for ref in [
        ItemRef(file_id(world)),  # no path
        ItemRef("fid:0123", "world.txt"),  # a leading zero
        ItemRef("fid:x", "world.txt"),
        ItemRef(file_id(world), "%2E%2E"),  # decodes to ".."
        ItemRef(file_id(world), "%u0041"),  # not the encoder's form
        ItemRef(file_id(world), "a%2Fb"),  # decodes to a name holding "/"
        ItemRef(file_id(world), "a%00b"),  # decodes to a name holding NUL
    ]:
        await _unknown(with_host, ref)
    assert recorder.calls == []
    assert recorder.violations == []
    # The same recorder sees a valid ref read (so the empty list above means something).
    await _evidence(with_host, refs[1])
    assert recorder.calls != []
    assert recorder.violations == []


# --- criterion 7 --------------------------------------------------------------------------


def _ids(path: Path) -> tuple[int, int]:
    status = os.stat(path)
    return status.st_uid, status.st_gid


def _file_grants(access: ItemAccess) -> frozenset[str] | None:
    refused = access_calc.refused_ids(access)
    return access_calc.node_grants(access.nodes[-1], access_calc.READ, HOST, refused)


async def _check(src: Source, ref: ItemRef) -> tuple[PermissionEvidence, ItemAccess]:
    evidence = await _evidence(src, ref)
    access = await _fresh(src, ref)
    names = str(ref.path).split("/")
    assert _strings(evidence) == access_calc.evidence(access, HOST, len(names) + 1)
    return evidence, access


@pytest.fixture
def tree(root: Path) -> Path:
    if not acl_supported(root):
        pytest.fail("the test filesystem stores no POSIX ACLs (criterion 7 needs them)")
    with umask_zero():
        root.chmod(0o711)
        for directory, mode in (("owner", 0o700), ("owner/d", 0o700), ("open", 0o711)):
            (root / directory).mkdir(mode)
        for directory in ("acl", "closed", "masked", "plain", "locked"):
            (root / directory).mkdir(0o700 if directory == "closed" else 0o711)
        write(root, "owner/d/f600").chmod(0o600)
        write(root, "acl/f640").chmod(0o640)
        set_acl(root / "acl/f640", acl(6, 4, 0, mask=4, groups=[(5001, 4)]))
        write(root, "open/f644").chmod(0o644)
        write(root, "closed/f644").chmod(0o644)
        write(root, "masked/f").chmod(0o640)
        set_acl(root / "masked/f", acl(6, 4, 0, mask=0, groups=[(5001, 4)]))
        write(root, "plain/f044").chmod(0o044)
        write(root, "locked/f").chmod(0o644)
    return root


async def test_the_fixture_tree(tree: Path) -> None:
    support.needs_known_evidence()
    uid, gid = _ids(tree / "open/f644")
    me, group, everyone = f"fs:uid/{HOST}/{uid}", f"fs:gid/{HOST}/{gid}", f"fs:other/{HOST}"
    src = _src(tree)
    expected_file = {
        "owner/d/f600": {me},
        "acl/f640": {me, group, f"fs:gid/{HOST}/5001"},
        "open/f644": {me, group, everyone},
        "closed/f644": {me, group, everyone},
        "masked/f": {me},
    }
    results = {}
    for rel, wanted in expected_file.items():
        evidence, access = await _check(src, _ref(tree, rel))
        assert _file_grants(access) == frozenset(wanted), rel
        assert _strings(evidence) <= {me, group, everyone, f"fs:gid/{HOST}/5001"} | {
            f"fs:uid/{HOST}/0",
            f"fs:gid/{HOST}/0",
        }
        assert me in _strings(evidence), rel  # pytest's own directories are the test user's
        results[rel] = _strings(evidence)
    # Under the 0o700 directory only the owner's principal passes; under 0o711 the file's own
    # set is cut only by the ancestors.
    assert results["closed/f644"] <= {me, f"fs:uid/{HOST}/0", f"fs:gid/{HOST}/0"}
    assert f"fs:gid/{HOST}/5001" not in results["masked/f"]
    await _unknown(src, _ref(tree, "plain/f044"))


async def test_a_directory_without_search(tree: Path) -> None:
    ref = ItemRef(file_id(tree / "locked/f"), "locked/f")
    (tree / "locked").chmod(0o000)
    src = _src(tree)
    try:
        if is_root():  # the backend's open succeeds; nobody may search the directory
            evidence = await _evidence(src, ref)
            assert evidence.principals == frozenset()
        else:
            await _unknown(src, ref)
    finally:
        (tree / "locked").chmod(0o711)


async def test_targets_that_are_not_one_regular_file(root: Path, outside: Path) -> None:
    support.needs_known_evidence()
    write(root, "f.txt")
    os.symlink(root / "f.txt", root / "link")
    os.mkfifo(root / "pipe")
    write(root, "pair.txt")
    os.link(root / "pair.txt", root / "pair2.txt")
    (root / "dir").mkdir()
    os.symlink(outside / support.OUTSIDE_NAME, root / "out")
    src = _src(root)
    for rel in ("link", "pipe", "pair.txt", "pair2.txt", "dir", "out"):
        await _unknown(src, ItemRef(f"fid:{os.lstat(root / rel).st_ino}", rel))
    await _unknown(src, ItemRef(file_id(root / "f.txt"), "link"))
    await _evidence(src, _ref(root, "f.txt"))


async def test_discover_changes_and_fetch_refs(root: Path) -> None:
    support.needs_known_evidence()
    write(root, "d/a.txt").chmod(0o640)
    src = _src(root)
    discovered = [i.ref for i in (await support.discover(src)).items]
    changed = [c.ref for c in (await support.changes(src, None)).changes]
    fetched = (await support.fetch(src, discovered[0])).ref
    assert discovered
    assert changed
    for ref in (*discovered, *changed, fetched):
        await _check(src, ref)


async def test_a_rename_after_discover_is_unknown(root: Path) -> None:
    write(root, "old.txt")
    src = _src(root)
    (item,) = (await support.discover(src)).items
    os.rename(root / "old.txt", root / "new.txt")
    await _unknown(src, item.ref)


async def test_an_acl_change_after_discover_gives_the_new_evidence(root: Path) -> None:
    support.needs_known_evidence()
    if not acl_supported(root):
        pytest.fail("the test filesystem stores no POSIX ACLs")
    path = write(root, "f.txt")
    path.chmod(0o640)
    root.chmod(0o711)
    src = _src(root)
    (item,) = (await support.discover(src)).items
    before = _strings(await _evidence(src, item.ref))
    set_acl(path, acl(6, 4, 0, mask=4, groups=[(5002, 4)]))
    evidence, access = await _check(src, item.ref)
    assert f"fs:gid/{HOST}/5002" in (_file_grants(access) or set())
    assert f"fs:gid/{HOST}/5002" not in before
    assert _strings(evidence) == access_calc.evidence(access, HOST, 2)


async def test_read_at_is_after_the_backend_call(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    support.needs_known_evidence()
    write(root, "f.txt")
    src = _src(root)
    done: list[datetime] = []
    original = local_access.access

    def timed(*args: object) -> ItemAccess:
        result = original(*args)  # type: ignore[arg-type]
        done.append(datetime.now(UTC))
        return result

    monkeypatch.setattr(local_access, "access", timed)
    evidence = await FileShareConnector().permissions(src, _ref(root, "f.txt"))
    assert type(evidence.read_at) is datetime
    assert evidence.read_at.tzinfo is UTC
    assert done[0] <= evidence.read_at <= datetime.now(UTC)


async def test_the_real_mount_and_maps(root: Path) -> None:
    """The real run reads the identity map, a non-idmapped mount, and a trusted type (asserted, so
    a CI or local run on an unlisted type is visible rather than vacuous)."""
    write(root, "f.txt")
    access = await _fresh(_src(root), _ref(root, "f.txt"))
    assert mount_calc.identity_map(access.uid_map)
    assert mount_calc.identity_map(access.gid_map)
    table = mount_calc.mounts(access.mountinfo)
    assert table is not None
    for node in access.nodes:
        mount = mount_calc.mount_of(table, node.mount_id)
        assert mount is not None
        assert not mount.idmapped
    file_mount = mount_calc.mount_of(table, access.nodes[-1].mount_id)
    assert file_mount is not None
    assert file_mount.fstype in mount_calc.TRUSTED_TYPES, file_mount.fstype
    assert type(access.overflow_uid) is int
    assert type(access.overflow_gid) is int


# --- patched /proc and attribute reads ------------------------------------------------------


def _granting(root: Path) -> tuple[Source, ItemRef]:
    write(root, "f.txt").chmod(0o644)
    return _src(root), _ref(root, "f.txt")


async def test_a_shifted_uid_map(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    support.needs_known_evidence()
    src, ref = _granting(root)
    await _evidence(src, ref)
    monkeypatch.setattr(local_proc, "uid_map", lambda: "         0     100000      65536\n")
    await _unknown(src, ref)


async def test_a_shifted_gid_map(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src, ref = _granting(root)
    monkeypatch.setattr(local_proc, "gid_map", lambda: "         0     100000      65536\n")
    await _unknown(src, ref)


SYNTHETIC_ID = 999_999


def _line(mount_id: int, fstype: str, options: str = "rw,relatime") -> str:
    return f"{mount_id} 1 0:99 / /synthetic {options} - {fstype} synthetic rw\n"


def _file_mount(monkeypatch: pytest.MonkeyPatch, root: Path, extra_line: str | None) -> None:
    """Every descriptor on the root's mount reports the mount :data:`SYNTHETIC_ID`, so the share
    is one mount still (``docs/work/M04-21.md``); ``extra_line`` is added to the
    real ``mountinfo`` (``None``: no line carries it)."""
    real_mount_id, real_mountinfo = local_proc.mount_id, local_proc.mountinfo
    root_mount = support.mount_id_of(root)

    def mount_id(fd: int) -> int | None:
        found = real_mount_id(fd)
        return SYNTHETIC_ID if found == root_mount else found

    def mountinfo() -> str | None:
        text = real_mountinfo()
        return None if text is None else text + (extra_line or "")

    monkeypatch.setattr(local_proc, "mount_id", mount_id)
    monkeypatch.setattr(local_proc, "mountinfo", mountinfo)


@pytest.mark.parametrize(
    "line",
    [
        _line(SYNTHETIC_ID, "ext4", "rw,idmapped"),
        _line(SYNTHETIC_ID, "cifs"),
        _line(SYNTHETIC_ID, "fuse.sshfs"),
        _line(SYNTHETIC_ID, "nfs4"),
        None,
    ],
    ids=["idmapped", "cifs", "fuse.sshfs", "nfs4", "no line"],
)
async def test_the_file_on_another_mount(
    root: Path, monkeypatch: pytest.MonkeyPatch, line: str | None
) -> None:
    src, ref = _granting(root)
    _file_mount(monkeypatch, root, line)
    await _unknown(src, ref)


async def test_the_file_on_another_trusted_mount(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same patch with an ``ext4`` line without ``idmapped`` (or with ``noidmapped-x``) gives
    evidence, so the cases above are refused for their line, not for the patch."""
    support.needs_known_evidence()
    src, ref = _granting(root)
    _file_mount(monkeypatch, root, _line(SYNTHETIC_ID, "ext4", "rw,noidmapped-x"))
    await _evidence(src, ref)


@pytest.mark.parametrize("fstype", ["cifs", "fuse.sshfs", "nfs4"])
async def test_the_share_mount_line_retyped(
    root: Path, monkeypatch: pytest.MonkeyPatch, fstype: str
) -> None:
    src, ref = _granting(root)
    access = await _fresh(src, ref)
    share_mount = access.nodes[-1].mount_id
    real = local_proc.mountinfo

    def retyped() -> str | None:
        text = real()
        assert text is not None
        lines = []
        for line in text.splitlines(keepends=True):
            fields = line.split(" ")
            if fields[0] == str(share_mount):
                at = fields.index("-")
                fields[at + 1] = fstype
            lines.append(" ".join(fields))
        return "".join(lines)

    monkeypatch.setattr(local_proc, "mountinfo", retyped)
    await _unknown(src, ref)


async def test_mountinfo_unreadable(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src, ref = _granting(root)
    monkeypatch.setattr(local_proc, "mountinfo", lambda: None)
    await _unknown(src, ref)


async def test_a_user_ntacl_attribute(root: Path) -> None:
    support.needs_known_evidence()
    src, ref = _granting(root)
    await _evidence(src, ref)
    os.setxattr(root / "f.txt", "user.NTACL", b"synthetic")
    await _unknown(src, ref)


async def test_a_security_ntacl_attribute(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    support.needs_known_evidence()
    src, ref = _granting(root)
    await _evidence(src, ref)
    real = False
    if is_root():
        try:
            os.setxattr(root / "f.txt", "security.NTACL", b"synthetic")
            real = True
        except OSError:
            real = False
    if not real:  # ``security.NTACL`` needs CAP_SYS_ADMIN: simulated through the listing
        original = local_access.list_attributes

        def listed(link: str) -> list[str]:
            return [*original(link), "security.NTACL"]

        monkeypatch.setattr(local_access, "list_attributes", listed)
    await _unknown(src, ref)


async def test_an_ntacl_on_a_directory(root: Path) -> None:
    support.needs_known_evidence()
    write(root, "d/f.txt").chmod(0o644)
    src = _src(root)
    ref = _ref(root, "d/f.txt")
    await _evidence(src, ref)
    os.setxattr(root / "d", "user.NTACL", b"synthetic")
    await _unknown(src, ref)


async def test_no_evidence_is_cached(root: Path) -> None:
    support.needs_known_evidence()
    src, ref = _granting(root)
    first = _strings(await _evidence(src, ref))
    (root / "f.txt").chmod(0o000)
    second = _strings(await _evidence(src, ref))
    assert first != frozenset()
    assert second == frozenset()
