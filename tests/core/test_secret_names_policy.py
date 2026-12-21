"""The secret-name rule moved out of ``brain.core.secret_refs`` (M09-1): same answers."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from brain.core import secret_names_policy
from brain.core.secret_names_policy import is_secret_name


@pytest.mark.parametrize("name", ["a", "github_token", "A1.b-c_d", "x" * 128])
def test_usable_names(name: str) -> None:
    assert is_secret_name(name)


@pytest.mark.parametrize(
    "value",
    ["", "x" * 129, "_a", ".a", "a/b", "a..b", "a b", "a\x00b", "é", None, 1, b"a", ["a"]],
)
def test_refused_values(value: object) -> None:
    assert not is_secret_name(value)


def test_str_subclass_is_refused() -> None:
    class Name(str):
        pass

    assert not is_secret_name(Name("a"))


def test_the_module_imports_nothing_from_brain() -> None:
    tree = ast.parse(Path(secret_names_policy.__file__).read_text(encoding="utf-8"))
    names = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)] + [
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    ]
    assert not [n for n in names if n.split(".")[0] == "brain"]
