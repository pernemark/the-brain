"""Package boundaries of ``brain.connectors.jira`` (M06-5 criterion 1, M06-6 criterion 1 and
decision 12).

Synthetic: no fixture data; the tests parse the package's own source, independently of
``tests/test_architecture.py`` (which also runs).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import brain.connectors.jira as package

ROOT = Path(package.__file__).parent
OWN = "brain.connectors.jira"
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
MODULES = {
    "__init__.py",
    "access_check.py",
    "access_model.py",
    "access_policy.py",
    "access_reads.py",
    "access_walk.py",
    "changes.py",
    "checkpoint_policy.py",
    "client.py",
    "config.py",
    "connector.py",
    "content.py",
    "content_policy.py",
    "errors.py",
    "holder_policy.py",
    "instance.py",
    "items.py",
    "items_policy.py",
    "json_policy.py",
    "listing.py",
    "paging_policy.py",
    "payload_policy.py",
    "principal_policy.py",
    "reads_policy.py",
    "retry_after_policy.py",
    "sign_in_policy.py",
    "sync.py",
    "user_reads.py",
    "value_check.py",
}
# Decision 12: only the connector class module and the client module may log.
LOGGING = {"connector.py", "client.py"}
# The platform clock is read in the connector class module only; every other module is given it.
CLOCK = {"connector.py"}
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


def test_no_registration_factory_only_in_the_connector() -> None:
    """M06-7 decision 1: one ``factory`` in ``connector.py``, no ``create``, nothing registers."""
    banned = ("register", "registered_types", "Registry")
    factories = []
    for name, tree in _trees().items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name | ast.Attribute):
                ident = node.id if isinstance(node, ast.Name) else node.attr
                assert ident not in banned, name
                assert ident != "create", name
                if name != "connector.py":
                    assert ident not in ("Connector", "ConnectorFactory"), name
            if isinstance(node, ast.alias):
                assert node.name not in (*banned, "create"), name
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                assert node.name != "create", name
                if "factory" in node.name.lower():
                    factories.append((name, node.name, node in tree.body))
    assert factories == [("connector.py", "factory", True)]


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
    """Logging only in the connector class and client modules (decision 12); the clock only in the
    connector class module; every ``*_policy.py`` and the model free of both."""
    for name, tree in _trees().items():
        logs = any(m.split(".")[0] == "logging" for m in _imports(tree))
        assert not logs or name in LOGGING, name
        calls = _calls(tree)
        assert "print" not in calls, name
        if name not in CLOCK:
            assert not {"now", "utcnow", "today", "time", "monotonic"} & calls, name
    for path in ROOT.glob("*.py"):
        if path.name.endswith("_policy.py") or path.name == "access_model.py":
            assert path.name not in LOGGING | CLOCK


def test_modules_are_short() -> None:
    for path in ROOT.glob("*.py"):
        assert len(path.read_text("utf-8").splitlines()) < MAX_LINES, path.name


def test_exports() -> None:
    assert package.CONNECTOR_TYPE == "jira"
    assert package.NAMESPACE == "jira"
    for binding in (
        "instance_key",
        "user_principal",
        "group_principal",
        "app_principal",
        "authenticated_principal",
        "map_access",
        "AccessResult",
        "parse_browse_grants",
        "parse_role_actors",
        "parse_comment_visibility",
        "with_users",
    ):
        assert binding in package.__all__
        assert callable(getattr(package, binding))
    assert set(package.__all__) == {n for n in dir(package) if not n.startswith("_")} - {
        "annotations",
        *(module.removesuffix(".py") for module in MODULES if module != "__init__.py"),
    }
