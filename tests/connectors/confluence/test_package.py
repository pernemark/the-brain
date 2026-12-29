"""Package boundaries of ``brain.connectors.confluence`` (M06-1 criterion 1, M06-2 criterion 1 and
decision 12).

Synthetic: no fixture data; the tests parse the package's own source, independently of
``tests/test_architecture.py`` (which also runs).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import brain.connectors.confluence as package

ROOT = Path(package.__file__).parent
OWN = "brain.connectors.confluence"
CONTRACT = "brain.core.connector_api"
IO_MODULES = {
    "socket",
    "ssl",
    "os",
    "io",
    "pathlib",
    "shutil",
    "subprocess",
    "asyncio",
    "urllib",
    "http",
    "httpx",
    "logging",
}
MODULES = {
    "__init__.py",
    "access_check.py",
    "access_model.py",
    "access_policy.py",
    "access_reads.py",
    "changes.py",
    "checkpoint_policy.py",
    "client.py",
    "config.py",
    "connector.py",
    "content.py",
    "errors.py",
    "instance.py",
    "items.py",
    "items_policy.py",
    "json_policy.py",
    "listing.py",
    "member_reads.py",
    "paging_policy.py",
    "principal_policy.py",
    "restriction_policy.py",
    "retry_after_policy.py",
    "space_policy.py",
    "sign_in_policy.py",
    "space_reads.py",
    "sync.py",
}
# Decision 12: only the connector class module and the client module may log.
LOGGING = {"connector.py", "client.py"}
# The platform clock is read in the connector class module; the model checks "not in the future".
CLOCK = {"connector.py", "access_model.py"}
MAX_LINES = 300


def _trees() -> dict[str, ast.Module]:
    return {path.name: ast.parse(path.read_text("utf-8")) for path in sorted(ROOT.glob("*.py"))}


def _imports(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative imports are not used"
            found.add(node.module or "")
    return found


def _calls(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def test_imports_only_the_contract() -> None:
    trees = _trees()
    assert set(trees) == MODULES
    for name, tree in trees.items():
        for module in _imports(tree):
            top = module.split(".")[0]
            allowed = (
                module in (CONTRACT, OWN)
                or module.startswith(OWN + ".")
                or (top in sys.stdlib_module_names and top != "brain")
            )
            assert allowed, (name, module)
        if name.endswith("_policy.py"):
            assert not {m.split(".")[0] for m in _imports(tree)} & IO_MODULES, name
            assert "open" not in _calls(tree), name


def test_no_registration_factory_only_in_the_connector() -> None:
    """M06-3 decision 1: exactly one top-level ``factory``, in ``connector.py``; no other name
    holds ``factory``, nothing is called ``create`` and nothing registers."""
    banned = ("register", "registered_types", "Registry", "create")
    factories = []
    for name, tree in _trees().items():
        top = {id(node) for node in tree.body if isinstance(node, ast.FunctionDef)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name | ast.Attribute):
                ident = node.id if isinstance(node, ast.Name) else node.attr
                assert ident not in banned, name
                if name != "connector.py":
                    assert ident not in ("Connector", "ConnectorFactory"), name
            if isinstance(node, ast.alias):
                assert node.name not in banned, name
                assert node.asname not in banned, name
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                assert node.name not in banned, name
                if "factory" in node.name.lower():
                    assert (name, node.name) == ("connector.py", "factory"), name
                    assert id(node) in top, name
                    factories.append(name)
    assert factories == ["connector.py"]


def test_no_module_state() -> None:
    """No module-level mutable value, no cache: nothing outlives a contract call."""
    for name, tree in _trees().items():
        for node in tree.body:
            if isinstance(node, ast.Assign | ast.AnnAssign):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if [t.id for t in targets if isinstance(t, ast.Name)] == ["__all__"]:
                    continue
                value = node.value
                assert not isinstance(
                    value, ast.List | ast.Dict | ast.Set | ast.ListComp | ast.DictComp
                ), name
                if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
                    assert value.func.id not in ("dict", "list", "set", "Counter"), name
        for found in ast.walk(tree):
            if isinstance(found, ast.Attribute | ast.Name):
                ident = found.attr if isinstance(found, ast.Attribute) else found.id
                assert ident not in ("cache", "lru_cache", "cached_property"), name
            if isinstance(found, ast.Global | ast.Nonlocal):
                raise AssertionError(name)


def test_no_logging() -> None:
    """Logging only in exactly the connector class and client modules (decision 12); every
    ``*_policy.py`` and the model are free of it, and nothing prints."""
    for name, tree in _trees().items():
        logs = any(m.split(".")[0] == "logging" for m in _imports(tree))
        assert logs == (name in LOGGING), name
        calls = _calls(tree)
        assert "print" not in calls, name
        if name not in CLOCK:
            assert not {"now", "utcnow", "today", "time", "monotonic"} & calls, name
    for name in LOGGING:
        assert not name.endswith("_policy.py")
        assert name != "access_model.py"


def test_modules_are_short() -> None:
    for path in ROOT.glob("*.py"):
        assert len(path.read_text("utf-8").splitlines()) < MAX_LINES, path.name


def test_exports() -> None:
    assert package.CONNECTOR_TYPE == "confluence"
    assert package.NAMESPACE == "confluence"
