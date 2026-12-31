"""Package boundaries of ``brain.connectors.jiracloud`` (M06-11 criterion 1, M06-12).

Synthetic: no fixture data; the tests parse the package's own source, independently of
``tests/test_architecture.py`` (which also runs).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import brain.connectors.jiracloud as package

ROOT = Path(package.__file__).parent
OWN = "brain.connectors.jiracloud"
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
    "psycopg",
    "psycopg_pool",
    "boto3",
    "botocore",
    "aiobotocore",
    "logging",
}
# The pure mapping of M06-11: no logging and no clock at all.
MAPPING = {
    "__init__.py",
    "access_check.py",
    "access_model.py",
    "access_policy.py",
    "access_walk.py",
    "holder_policy.py",
    "instance.py",
    "payload_policy.py",
    "principal_policy.py",
    "soundness_policy.py",
    "value_check.py",
}
# The reads, listings and contract methods of M06-12.
MODULES = MAPPING | {
    "access_reads.py",
    "changes.py",
    "checkpoint_policy.py",
    "client.py",
    "config.py",
    "connector.py",
    "content.py",
    "content_policy.py",
    "errors.py",
    "items.py",
    "items_policy.py",
    "json_policy.py",
    "listing.py",
    "listing_reads.py",
    "paging_policy.py",
    "project_policy.py",
    "reads_policy.py",
    "retry_after_policy.py",
    "session.py",
    "sync.py",
}
# Only the contract methods and the request client log, and only counts and reason codes.
LOGGING = {"client.py", "connector.py"}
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
            assert "brain.core.db" not in _imports(tree), name
            assert "open" not in _calls(tree), name


def test_nothing_registers_and_only_the_connector_module_has_a_factory() -> None:
    banned = ("register", "registered_types", "Registry", "ConnectorFactory")
    factories: list[tuple[str, str]] = []
    for name, tree in _trees().items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name | ast.Attribute):
                assert (node.id if isinstance(node, ast.Name) else node.attr) not in banned, name
            if isinstance(node, ast.alias):
                assert node.name not in banned, name
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                assert node.name != "create", name
                if "factory" in node.name.lower():
                    factories.append((name, node.name))
    assert factories == [("connector.py", "factory")]


def test_no_module_state() -> None:
    """No module-level mutable value, no cache: the mapping keeps nothing between calls."""
    for name, tree in _trees().items():
        for node in tree.body:
            if isinstance(node, ast.Assign | ast.AnnAssign):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if [t.id for t in targets if isinstance(t, ast.Name)] == ["__all__"]:
                    continue  # the export list, read by nothing at run time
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


def test_no_logging_no_clock() -> None:
    for name, tree in _trees().items():
        banned = ("time",) if name in LOGGING else ("logging", "time")
        assert not any(m.split(".")[0] in banned for m in _imports(tree)), name
        if name == "connector.py":  # the factory's clock is the one place that reads the time
            clocks = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
            (clock,) = [n for n in clocks if n.name == "platform_clock"]
            assert _calls(ast.Module([clock], [])) == {"now"}
            tree = ast.Module([n for n in tree.body if n is not clock], [])
        calls = _calls(tree)
        assert "print" not in calls, name
        assert not {"now", "utcnow", "today", "time", "monotonic"} & calls, name


def test_modules_are_short() -> None:
    for path in ROOT.glob("*.py"):
        assert len(path.read_text("utf-8").splitlines()) < MAX_LINES, path.name


def test_exports() -> None:
    assert package.CONNECTOR_TYPE == "jiracloud"
    assert package.NAMESPACE == "jiracloud"
    assert set(package.__all__) == {n for n in dir(package) if not n.startswith("_")} - {
        "annotations",
        *(module.removesuffix(".py") for module in MODULES if module != "__init__.py"),
    }
