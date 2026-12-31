"""Package boundaries of ``brain.connectors.confluencecloud`` (M06-14 criterion 1).

Synthetic: no fixture data; the tests parse the package's own source, independently of
``tests/test_architecture.py`` (which also runs).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import brain.connectors.confluencecloud as package

ROOT = Path(package.__file__).parent
OWN = "brain.connectors.confluencecloud"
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
    "time",
}
MODULES = {
    "__init__.py",
    "access_check.py",
    "access_model.py",
    "access_policy.py",
    "access_reads.py",
    "access_values.py",
    "chain_policy.py",
    "changes.py",
    "checkpoint_policy.py",
    "client.py",
    "config.py",
    "connector.py",
    "content.py",
    "cursor_paging.py",
    "errors.py",
    "instance.py",
    "items.py",
    "items_policy.py",
    "json_policy.py",
    "listing.py",
    "member_policy.py",
    "member_reads.py",
    "principal_policy.py",
    "restriction_policy.py",
    "retry_after_policy.py",
    "shape_policy.py",
    "site.py",
    "space_policy.py",
    "sync.py",
}
# The client and the connector (M06-15) log; every other module stays silent.
LOGGING = {"client.py", "connector.py"}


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


def _names(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            found.add(node.name)
    return found


def test_imports_only_the_contract() -> None:
    trees = _trees()
    assert set(trees) == MODULES
    for name, tree in trees.items():
        for module in _imports(tree):
            top = module.split(".")[0]
            stdlib = top in sys.stdlib_module_names and top != "brain"
            own = module in (CONTRACT, OWN) or module.startswith(OWN + ".")
            assert own or stdlib, (name, module)


def test_policy_modules_have_no_io_clock_or_log() -> None:
    for name, tree in _trees().items():
        assert name in LOGGING or "logging" not in _imports(tree), name
        assert "print" not in _names(tree), name
        if name.endswith("_policy.py"):
            assert not {m.split(".")[0] for m in _imports(tree)} & IO_MODULES, name
            assert not {"open", "now", "utcnow", "today"} & _names(tree), name


def test_nothing_registers_and_only_the_connector_module_has_a_factory() -> None:
    banned = {"register", "registered_types", "Registry", "ConnectorFactory"}
    factories: list[tuple[str, str]] = []
    for name, tree in _trees().items():
        assert not banned & _names(tree), name
        factories += [
            (name, node.name)
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and "factory" in node.name.lower()
        ]
    assert factories == [("connector.py", "factory")]


def test_exports() -> None:
    assert package.CONNECTOR_TYPE == package.NAMESPACE == "confluencecloud"
