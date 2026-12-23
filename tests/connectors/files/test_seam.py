"""The connector depends on the backend seam only (``docs/work/M04-6.md`` criterion 3,
``docs/work/M04-7.md`` criterion 3)."""

from __future__ import annotations

import ast
from pathlib import Path

import brain.connectors.files as package

PACKAGE = Path(package.__file__).parent
LOCAL = {
    "local_backend",
    "local_fs",
    "local_listing",
    "local_read",
    "local_access",
    "local_proc",
    "local_volume",
}
PREFIX = "brain.connectors.files."


def _imported(tree: ast.AST) -> list[tuple[str, ast.AST]]:
    """Every module of the package that ``tree`` imports, with the node that imports it."""
    found: list[tuple[str, ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith(PREFIX):
                found.append((node.module[len(PREFIX) :], node))
            elif node.module + "." == PREFIX:
                found.extend((alias.name, node) for alias in node.names)
        elif isinstance(node, ast.Import):
            found.extend(
                (a.name[len(PREFIX) :], node) for a in node.names if a.name.startswith(PREFIX)
            )
    return found


def test_connector_uses_only_the_protocol() -> None:
    for path in sorted(PACKAGE.glob("*.py")):
        module = path.stem
        if module in LOCAL:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        local = [(name, node) for name, node in _imported(tree) if name in LOCAL]
        if module != "backend":
            assert local == [], f"{module} depends on the local backend"
            continue
        # ``open_backend``'s selection is the only place that names the local backend.
        (selection,) = (
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "open_backend"
        )
        inside = {id(n) for n in ast.walk(selection)}
        assert [name for name, _ in local] == ["local_backend"]
        assert all(id(node) in inside for _, node in local)


def test_the_seam_names_its_parts() -> None:
    from brain.connectors.files import backend

    for name in (
        "Entry",
        "FileRead",
        "ShareBackend",
        "open_backend",
        "Unreadable",
        "Vanished",
        "TooLarge",
        "BackendFailure",
        "ItemAccess",
        "NodeAccess",
    ):
        assert hasattr(backend, name)
    for error in (backend.Unreadable, backend.Vanished, backend.TooLarge, backend.BackendFailure):
        assert error().args == ()
        assert str(error()) == ""
