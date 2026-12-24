"""Directories above the share root count (``docs/work/M04-7.md`` criterion 7, decision 4).

The share root is created under a test directory ``outer``. The expectation is computed here,
independently of ``access_calc``, from ``os.stat`` of every real directory from ``/`` to the file:
a principal is expected when every node grants it, or grants ``other``; and every subject the
evidence grants must be allowed by the reference model (``posix_model``) over the same nodes.
pytest's base directory is ``0o700``, so on CI the ``0o711`` case equals the owner-only result;
the ``0o700`` case is the one a run without the ancestors fails.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from brain.connectors.files import FileShareConnector
from brain.connectors.files.backend import NodeAccess
from brain.core.connector_api import ItemRef
from tests.connectors.files import posix_model as model
from tests.connectors.files import support
from tests.connectors.files.support import file_id, umask_zero, write

pytestmark = pytest.mark.anyio
HOST = "share.test"
ACL = "system.posix_acl_access"


def _acl(path: Path) -> bytes | None:
    try:
        return os.getxattr(path, ACL)
    except OSError:
        return None


def _real_nodes(file: Path) -> list[NodeAccess]:
    chain = [Path("/"), *reversed(file.parents[:-1]), file]
    nodes = []
    for index, path in enumerate(chain):
        status = os.stat(path, follow_symlinks=False)
        nodes.append(
            NodeAccess(
                kind="file" if index == len(chain) - 1 else "directory",
                uid=status.st_uid,
                gid=status.st_gid,
                mode=status.st_mode & 0o777,
                ctime_ns=status.st_ctime_ns,
                acl=_acl(path),
                other_mechanism=False,
                mount_id=None,
            )
        )
    return nodes


def _grants(node: NodeAccess, bit: int) -> set[str]:
    """Mode bits only (the oracle refuses a chain with an ACL above the root: the test fails)."""
    assert node.acl is None, "an ancestor with an ACL: compute this case by hand"
    found = set()
    if node.mode >> 6 & bit:
        found.add(f"fs:uid/{HOST}/{node.uid}")
    if node.mode >> 3 & bit:
        found.add(f"fs:gid/{HOST}/{node.gid}")
    if node.mode & bit:
        found.add(f"fs:other/{HOST}")
    return found


def _expected(nodes: list[NodeAccess]) -> frozenset[str]:
    sets = [_grants(n, 4 if i == len(nodes) - 1 else 1) for i, n in enumerate(nodes)]
    everyone = f"fs:other/{HOST}"
    found = {p for p in set().union(*sets) if all(p in s or everyone in s for s in sets)}
    if not all(everyone in s for s in sets):
        found.discard(everyone)
    return frozenset(found)


def _subjects() -> list[model.Subject]:
    return [
        model.Subject(os.getuid(), frozenset({os.getgid(), *os.getgroups()})),
        model.Subject(0, frozenset({0})),
        model.Subject(4242, frozenset({4242})),  # a synthetic stranger
    ]


@pytest.mark.parametrize("outer_mode", [0o700, 0o711])
async def test_ancestors_above_the_root(tmp_path: Path, outer_mode: int) -> None:
    support.needs_known_evidence()
    with umask_zero():
        outer = tmp_path.resolve() / "outer"
        outer.mkdir(0o755)
        share = outer / "share"
        share.mkdir(0o755)
        file = write(share, "f.txt")
        file.chmod(0o644)
        outer.chmod(outer_mode)
    src = support.source(share, principal_host=HOST)
    evidence = await FileShareConnector().permissions(src, ItemRef(file_id(file), "f.txt"))
    found = frozenset(evidence.principal_strings())
    nodes = _real_nodes(file)
    assert found == _expected(nodes)
    me = os.getuid()
    assert f"fs:uid/{HOST}/{me}" in found
    if outer_mode == 0o700:  # only the owner of ``outer`` passes it (and only through its uid)
        assert found == {f"fs:uid/{HOST}/{me}"}
    # The share root and the file alone grant the group and other: the ancestors cut them.
    assert _expected(nodes[-2:]) > {f"fs:uid/{HOST}/{me}"}
    for subject in _subjects():
        if model.principals(subject, HOST) & found:
            assert model.chain_allows(nodes, subject), subject
