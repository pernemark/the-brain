"""Repository path rules shared by the POM and OpenAPI parsers (M09-5 criterion 2)."""

from __future__ import annotations

import pytest

from brain.references.repo_path_policy import MAX_PATH_CHARS, join_repo_path, valid_repo_path


def test_valid_paths() -> None:
    assert valid_repo_path("a/b/openapi.yaml")
    for bad in ("", "/a", "a/../b", "a/./b", "a//b", "a\\b", "C:/x", "a/\x00", 3, None, "ä", "a/ "):
        assert not valid_repo_path(bad)
    assert valid_repo_path("a" * MAX_PATH_CHARS)
    assert not valid_repo_path("a" * (MAX_PATH_CHARS + 1))


@pytest.mark.parametrize(
    ("base", "relative", "expected"),
    [
        ("services/api/openapi.yaml", "common.yaml", "services/api/common.yaml"),
        ("services/api/openapi.yaml", "../common/e.yaml", "services/common/e.yaml"),
        ("services/api/openapi.yaml", "./x.yaml", "services/api/x.yaml"),
        ("openapi.yaml", "x.yaml", "x.yaml"),
        ("services/api/openapi.yaml", "../../x.yaml", "x.yaml"),
        ("services/api/openapi.yaml", "../../../x.yaml", None),
        ("openapi.yaml", "../x.yaml", None),
        ("a/b.yaml", "/etc/x.yaml", None),
        ("a/b.yaml", "C:/x.yaml", None),
        ("a/b.yaml", "a\\b.yaml", None),
        ("a/b.yaml", "", None),
        ("a/b.yaml", "x//y.yaml", None),
        ("a/b.yaml", "..", None),
        ("a/b.yaml", "a" * 1100, None),
    ],
)
def test_join(base: str, relative: str, expected: str | None) -> None:
    assert join_repo_path(base, relative) == expected
