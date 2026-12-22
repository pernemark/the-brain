"""The local roots policy, row by row (M04-16 criterion 2, decision 2). Pure: no filesystem.

Synthetic paths only; none of them needs to exist.
"""

from __future__ import annotations

import ast
import unicodedata
from pathlib import Path

import pytest

from brain.core import local_roots_policy
from brain.core.local_roots_policy import allows, canonical
from brain.core.text_policy import MAX_PATH_BYTES

ROOTS = ("/srv/share",)
NFC_ROOT = "/srv/caf\u00e9"  # precomposed
NFD_PATH = unicodedata.normalize("NFD", NFC_ROOT) + "/a"  # looks equal, other code points


class Sly(str):
    """A ``str`` subclass that claims to start with anything."""

    def startswith(self, *args: object, **kwargs: object) -> bool:
        return True

    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return 0


TABLE = [
    ("equal", ROOTS, "/srv/share", True),
    ("under", ROOTS, "/srv/share/a", True),
    ("deep under", ROOTS, "/srv/share/a/b/c.txt", True),
    ("one of several", ("/data/x", "/srv/share"), "/srv/share/a", True),
    ("sibling with a shared prefix", ROOTS, "/srv/shared", False),
    ("under the sibling", ROOTS, "/srv/shared/a", False),
    ("prefix without a separator", ROOTS, "/srv/sharea", False),
    ("parent", ROOTS, "/srv", False),
    ("the filesystem root", ROOTS, "/", False),
    ("dot-dot inside", ROOTS, "/srv/share/../secrets", False),
    ("dot-dot at the end", ROOTS, "/srv/share/a/..", False),
    ("dot segment", ROOTS, "/srv/share/./a", False),
    ("trailing slash on the root", ROOTS, "/srv/share/", False),
    ("trailing slash under", ROOTS, "/srv/share/a/", False),
    ("empty segment", ROOTS, "/srv/share//a", False),
    ("leading double slash", ROOTS, "//srv/share/a", False),
    ("relative", ROOTS, "srv/share/a", False),
    ("empty", ROOTS, "", False),
    ("NUL", ROOTS, "/srv/share/a\x00b", False),
    ("lone surrogate", ROOTS, "/srv/share/\ud800", False),
    ("over the byte bound", ROOTS, "/srv/share/" + "a" * MAX_PATH_BYTES, False),
    ("not NFC, looks equal", (NFC_ROOT,), NFD_PATH, False),
    ("NFC itself", (NFC_ROOT,), NFC_ROOT + "/a", True),
    ("case variant of the root", ROOTS, "/SRV/share/a", False),
    ("case variant of a segment", ROOTS, "/srv/Share/a", False),
    ("str subclass", ROOTS, Sly("/srv/share/a"), False),
    ("bytes", ROOTS, b"/srv/share/a", False),
    ("Path", ROOTS, Path("/srv/share/a"), False),
    ("None", ROOTS, None, False),
    ("empty list, equal", (), "/srv/share", False),
    ("empty list, any path", (), "/a", False),
]


@pytest.mark.parametrize(
    ("roots", "path", "expected"),
    [row[1:] for row in TABLE],
    ids=[row[0] for row in TABLE],
)
def test_policy_table(roots: tuple[str, ...], path: object, expected: bool) -> None:
    assert allows(roots, path) is expected


def test_the_sibling_row_is_refused_only_by_the_separator() -> None:
    # Guards the segment alignment: a plain `startswith(root)` would allow it.
    assert "/srv/shared".startswith("/srv/share")
    assert allows(ROOTS, "/srv/shared") is False


@pytest.mark.parametrize(
    "path",
    ["/srv/share", "/a", "/srv/caf\u00e9", "/srv/a b/c", "/srv/.hidden", "/srv/...", "/srv/a..b"],
)
def test_canonical_accepts(path: str) -> None:
    assert canonical(path)


@pytest.mark.parametrize(
    "path",
    ["/", "", "a", "./a", "/a/", "/a//b", "/a/./b", "/a/../b", "/..", "/.", "/a\x00", None, 1],
)
def test_canonical_refuses(path: object) -> None:
    assert not canonical(path)


def test_the_policy_imports_nothing_that_does_io() -> None:
    """Code rule 3: the module imports only ``collections.abc`` and ``brain.core.text_policy``
    (itself pure), and calls no ``open``."""
    tree = ast.parse(Path(local_roots_policy.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"open", "exec", "eval", "__import__"}
    assert imported == {"__future__", "collections.abc", "brain.core"}
    names = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "brain.core"
        for alias in node.names
    }
    assert names == {"text_policy"}
