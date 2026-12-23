"""Package boundaries of ``brain.connectors.files`` (``docs/work/M04-6.md`` criterion 1).

``tests/test_architecture.py`` (unchanged) scans the package too: imports of ``brain`` only
through ``brain.core.connector_api`` or the package itself, no private attribute of another
object, and no I/O in ``*_policy.py``/``*_calc.py``.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

import brain.connectors.files as package
from brain.connectors.files import FileShareConnector, connector

PACKAGE = Path(package.__file__).parent
SECRET_CALLS = ("secret", "secrets", "read")
# ``docs/work/M04-20.md`` decision 4: the SMB backend reads its two credential secrets with
# ``source.secret(...)`` on each contract call; no other module reads a secret.
SECRET_READER = "smb_backend.py"


def _trees() -> dict[str, ast.Module]:
    return {
        path.name: ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(PACKAGE.glob("*.py"))
    }


def test_no_factory_no_register_no_logging() -> None:
    trees = _trees()
    assert "connector.py" in trees
    for name, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(a.name.split(".")[0] != "logging" for a in node.names), name
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "logging", name
                assert all(a.name not in ("ConnectorFactory", "register") for a in node.names)
            elif isinstance(node, ast.Name | ast.Attribute):
                label = node.id if isinstance(node, ast.Name) else node.attr
                assert label not in ("ConnectorFactory", "register", "getLogger"), name
                # No secret is read outside the SMB backend, which only calls
                # ``source.secret(...)``: no ``source.secrets`` or ``source.read`` anywhere.
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    allowed = ("secret",) if name == SECRET_READER else ()
                    banned = node.value.id == "source" and node.attr in SECRET_CALLS
                    assert not (banned and node.attr not in allowed), name
    assert package.__all__ == ["FileShareConnector"]


def test_only_the_smb_backend_reads_a_secret() -> None:
    readers = {
        name
        for name, tree in _trees().items()
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "source"
        and node.attr in SECRET_CALLS
    }
    assert readers == {SECRET_READER}


def test_every_module_stays_under_the_line_cap() -> None:
    for path in PACKAGE.glob("*.py"):
        assert len(path.read_text(encoding="utf-8").splitlines()) <= 300, path.name


def test_type_and_namespaces() -> None:
    connector = FileShareConnector()
    assert type(connector.connector_type) is str
    assert connector.connector_type == "files"
    assert type(connector.principal_namespaces) is frozenset
    assert connector.principal_namespaces == frozenset({"fs"})


def test_building_does_no_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("I/O while building the connector")

    for name in ("open", "stat", "lstat", "scandir", "listdir"):
        monkeypatch.setattr(os, name, refuse)
    connector = FileShareConnector()
    assert connector.connector_type == "files"


def test_the_factory_builds_a_new_connector_without_io(monkeypatch: pytest.MonkeyPatch) -> None:
    """``docs/work/M04-8.md`` criterion 9 and decision 7."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("I/O while building the connector")

    for name in ("open", "stat", "lstat", "scandir", "listdir"):
        monkeypatch.setattr(os, name, refuse)
    first, second = connector.factory(), connector.factory()
    assert type(first) is FileShareConnector
    assert type(second) is FileShareConnector
    assert first is not second
    assert connector.CONNECTOR_TYPE == first.connector_type == "files"


def test_one_registration_entry() -> None:
    from brain.worker.connectors import CONNECTORS

    entries = [(t, f) for t, f in CONNECTORS if t == "files"]
    assert entries == [("files", connector.factory)]
    assert [t for t, _ in CONNECTORS] == sorted(t for t, _ in CONNECTORS)
