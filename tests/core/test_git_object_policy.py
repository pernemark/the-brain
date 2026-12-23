"""The one regular-file mode rule of the mirror store's parsers (M05-9 decision 2). Pure."""

from __future__ import annotations

import ast
import inspect

import pytest

from brain.core import git_object_policy, git_reads
from brain.core.connector_errors import MirrorFailed

SHA = "a" * 40


def _record(mode: bytes) -> bytes:
    return mode + b" blob " + SHA.encode() + b"       1\tpath\x00"


def test_unknown_blob_mode_refused() -> None:
    # Only a broken ``git`` prints these: Git canonicalises them when it decodes a tree.
    for mode in (b"100664", b"100600"):
        with pytest.raises(MirrorFailed) as info:
            git_object_policy.tree_entries(_record(mode))
        assert info.value.reason == "bad_object"
    for mode in (b"100644", b"100755"):
        (entry,) = git_object_policy.tree_entries(_record(mode))
        assert entry.kind == "blob"


def _mode_tuples(module: object) -> list[str]:
    """Names bound at module level to a tuple of bytes literals that look like file modes."""
    tree = ast.parse(inspect.getsource(module))  # type: ignore[arg-type]
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple):
            values = node.value.elts
            if values and all(
                isinstance(v, ast.Constant)
                and isinstance(v.value, bytes)
                and v.value.startswith(b"100")
                for v in values
            ):
                found.extend(ast.unparse(target) for target in node.targets)
    return found


def test_regular_file_modes_single_source() -> None:
    assert git_object_policy.REGULAR_FILE_MODES == (b"100644", b"100755")
    assert _mode_tuples(git_object_policy) == ["REGULAR_FILE_MODES"]
    assert _mode_tuples(git_reads) == []
    for module in (git_object_policy, git_reads):
        assert not hasattr(module, "_BLOB_MODES")
        assert not hasattr(module, "_FILE_MODES")
    assert vars(git_reads)["REGULAR_FILE_MODES"] is git_object_policy.REGULAR_FILE_MODES
    assert "in REGULAR_FILE_MODES" in inspect.getsource(git_reads.Mirror._read_path)
