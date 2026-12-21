"""Package boundaries of ``brain.connectors.jira`` (M06-5 criterion 1).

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
    "access_walk.py",
    "holder_policy.py",
    "instance.py",
    "payload_policy.py",
    "principal_policy.py",
    "value_check.py",
}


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


def test_no_factory_no_registration() -> None:
    banned = ("register", "ConnectorFactory", "Connector", "registered_types")
    for name, tree in _trees().items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name | ast.Attribute):
                ident = node.id if isinstance(node, ast.Name) else node.attr
                assert ident not in banned, name
            if isinstance(node, ast.alias):
                assert node.name not in banned, name
            if isinstance(node, ast.FunctionDef | ast.ClassDef):
                assert "factory" not in node.name.lower(), name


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
        assert not any(m.split(".")[0] == "logging" for m in _imports(tree)), name
        calls = _calls(tree)
        assert "print" not in calls, name
        assert not {"now", "utcnow", "today", "time", "monotonic"} & calls, name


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
        "access_check",
        "access_model",
        "access_policy",
        "access_walk",
        "holder_policy",
        "instance",
        "payload_policy",
        "principal_policy",
        "value_check",
    }
