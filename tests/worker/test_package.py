"""The ``brain.worker`` package (M04-12 criteria 1 and 7): its files, imports and importers.

Read with ``ast``; nothing here runs the worker. ``tests/test_architecture.py`` (M09-1's rules)
covers the package table; these are the rules the work file adds.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.worker.registration_scan import import_aliases, module_name

SRC_BRAIN = Path(__file__).resolve().parents[2] / "src" / "brain"
WORKER = SRC_BRAIN / "worker"
FILES = (
    "__init__.py",
    "__main__.py",
    "main.py",
    "composition.py",
    "connectors.py",
    "registry.py",
    "rebuild_index.py",
    "command_output.py",
    "reindex.py",
    "request_steps.py",
    "onboard.py",
    "console.py",
    "console_listeners.py",
)


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def imported_modules(path: Path) -> set[str]:
    """Every dotted name an import of the module binds or names (``from a import b``: ``a.b``)."""
    module = module_name(SRC_BRAIN, path)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    tree = parse(path)
    found = set(import_aliases(tree, package).values())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
        elif (
            isinstance(node, ast.Call)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and getattr(node.func, "attr", getattr(node.func, "id", "")) == "import_module"
        ):
            found.add(node.args[0].value)
    return found


def under(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def test_the_package_holds_its_files_each_under_300_lines() -> None:
    present = sorted(p.name for p in WORKER.glob("*.py"))
    assert present == sorted(FILES)
    for name in FILES:
        lines = (WORKER / name).read_text(encoding="utf-8").count("\n")
        assert lines < 300, name


def test_init_is_a_docstring_only() -> None:
    body = parse(WORKER / "__init__.py").body
    assert len(body) == 1
    assert isinstance(body[0], ast.Expr)
    assert isinstance(body[0].value, ast.Constant)
    assert isinstance(body[0].value.value, str)


def test_main_module_passes_main_to_sys_exit_and_nothing_else() -> None:
    body = parse(WORKER / "__main__.py").body
    statements = [
        node
        for node in body
        if not isinstance(node, ast.Import | ast.ImportFrom)
        and not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
    ]
    assert len(statements) == 1
    assert ast.unparse(statements[0]) == "sys.exit(brain.worker.main.main())"
    imports = {ast.unparse(node) for node in body if isinstance(node, ast.Import | ast.ImportFrom)}
    assert imports == {"import sys", "import brain.worker.main"}


def test_the_worker_imports_nothing_of_testing_or_evaluation() -> None:
    for path in WORKER.glob("*.py"):
        for name in imported_modules(path):
            assert not under(name, "brain.testing"), (path.name, name)
            assert not under(name, "brain.evaluation"), (path.name, name)


def connector_package(name: str) -> str | None:
    """``brain.connectors.<x>`` for a name under it, else None."""
    parts = name.split(".")
    if len(parts) >= 3 and parts[:2] == ["brain", "connectors"]:
        return ".".join(parts[:3])
    return None


def test_only_the_worker_and_evaluation_import_the_worker_or_a_connector_module() -> None:
    """Outside ``brain.worker`` and ``brain.evaluation``, nothing imports ``brain.worker``, and
    nothing but the connector's own package imports ``brain.connectors.<x>.connector``."""
    found: list[tuple[str, str]] = []
    for path in sorted(SRC_BRAIN.rglob("*.py")):
        module = module_name(SRC_BRAIN, path)
        if under(module, "brain.worker") or under(module, "brain.evaluation"):
            continue
        for name in imported_modules(path):
            target = connector_package(name)
            foreign_connector = (
                target is not None
                and under(name, f"{target}.connector")
                and connector_package(module) != target
            )
            if under(name, "brain.worker") or foreign_connector:
                found.append((module, name))
    assert found == []


def test_composition_runs_serve_and_one_task_beside_it() -> None:
    """Criterion 7 of M04-12, amended by M13-21: the requests of an operator, and no other task."""
    source = (WORKER / "composition.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    calls = [ast.unparse(node) for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert any(call.startswith("engine.serve(") for call in calls)
    started = [call for call in calls if "create_task" in call]
    assert started == ["asyncio.create_task(carry_requests(settings, stop_event))"]
    assert source.count("create_task") == 1
    assert "asyncio.gather" not in source
    assert "TaskGroup" not in source
