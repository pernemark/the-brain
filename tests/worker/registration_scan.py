"""The registration scans of M04-12 criteria 2 and 3: ``ast`` only, never importing what they read.

``connector_problems(root)`` and ``job_problems(root)`` take a ``brain`` package directory (the real
``src/brain`` or a synthetic tree in ``tmp_path``) and return the problems found, each a short line;
an empty list is green. This module imports nothing from ``brain`` (``test_scanner_never_imports``).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

CONNECTOR_TYPE = "CONNECTOR_TYPE"
FACTORY = "factory"
CONNECTORS = "CONNECTORS"
JOB_KIND = "JOB_KIND"
# Packages whose JOB_KIND modules are not pipeline registrations (criterion 3).
NOT_SCANNED = ("worker", "testing", "evaluation")


def module_name(root: Path, path: Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join([root.name, *parts])


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _assigned(node: ast.stmt) -> list[str]:
    """The plain names a top-level assignment binds."""
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def _imported_names(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.ImportFrom):
        return [alias.asname or alias.name for alias in node.names]
    return []


# --- criterion 2: connectors ---------------------------------------------------------------------


@dataclass(frozen=True)
class ConnectorModule:
    has_type: bool
    has_factory: bool


def connector_modules(root: Path) -> dict[str, ConnectorModule]:
    """Every ``<root>/connectors/*/connector.py``: whether it binds ``CONNECTOR_TYPE`` at the top
    level (an assignment, or an import that binds the name) and defines a top-level ``factory``
    (``def`` or ``async def``: a factory is registered whatever its form)."""
    found: dict[str, ConnectorModule] = {}
    for path in sorted((root / "connectors").glob("*/connector.py")):
        body = _parse(path).body
        names = {n for node in body for n in _assigned(node) + _imported_names(node)}
        factory = any(
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == FACTORY
            for node in body
        )
        found[module_name(root, path)] = ConnectorModule(CONNECTOR_TYPE in names, factory)
    return found


def _resolve(module: str, level: int, package: str) -> str:
    if level == 0:
        return module
    base = package.split(".")
    base = base[: len(base) - (level - 1)]
    return ".".join([*base, module] if module else base)


def import_aliases(tree: ast.Module, package: str) -> dict[str, str]:
    """Local name -> the dotted name it is bound to, for every import in ``tree``."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    aliases[head] = head
        elif isinstance(node, ast.ImportFrom):
            base = _resolve(node.module or "", node.level, package)
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{base}.{alias.name}"
    return aliases


def dotted(node: ast.expr, aliases: dict[str, str]) -> str | None:
    """The dotted name an expression of names and attributes resolves to, through the imports."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Attribute):
        base = dotted(node.value, aliases)
        return None if base is None else f"{base}.{node.attr}"
    return None


def _entry_module(entry: ast.expr, aliases: dict[str, str]) -> str | None:
    """The module an entry ``(<m>.CONNECTOR_TYPE, <m>.factory)`` names, else None."""
    if not (isinstance(entry, ast.Tuple) and len(entry.elts) == 2):
        return None
    first, second = entry.elts
    if not (isinstance(first, ast.Attribute) and isinstance(second, ast.Attribute)):
        return None
    if (first.attr, second.attr) != (CONNECTOR_TYPE, FACTORY):
        return None
    module, other = dotted(first.value, aliases), dotted(second.value, aliases)
    return module if module is not None and module == other else None


def connector_entries(registrations: Path, package: str) -> tuple[list[str], list[str]]:
    """The modules the ``CONNECTORS`` entries name, in order, and the problems of the file."""
    tree = _parse(registrations)
    aliases = import_aliases(tree, package)
    values = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and CONNECTORS in _assigned(node)
        and node.value is not None
    ]
    if len(values) != 1 or not isinstance(values[0], ast.Tuple):
        return [], [f"{CONNECTORS} is not assigned exactly once a literal tuple"]
    modules: list[str] = []
    problems: list[str] = []
    for index, entry in enumerate(values[0].elts):
        module = _entry_module(entry, aliases)
        if module is None:
            problems.append(f"entry {index} is not (<module>.CONNECTOR_TYPE, <module>.factory)")
        elif module in modules:
            problems.append(f"{module} is registered twice")
        else:
            modules.append(module)
    return modules, problems


def connector_problems(root: Path) -> list[str]:
    """Criterion 2: every ready connector module registered, every entry a ready module."""
    found = connector_modules(root)
    registered, problems = connector_entries(
        root / "worker" / "connectors.py", f"{root.name}.worker"
    )
    for module, info in found.items():
        if info.has_factory and not info.has_type:
            problems.append(f"{module} defines factory but not CONNECTOR_TYPE")
        elif info.has_factory and module not in registered:
            problems.append(f"{module} has a factory and is not registered")
    for module in registered:
        entry = found.get(module)
        if entry is None or not (entry.has_type and entry.has_factory):
            problems.append(f"an entry names {module}, which has no CONNECTOR_TYPE and factory")
    return problems


# --- criterion 3: pipeline job kinds -------------------------------------------------------------


@dataclass
class KindScan:
    kinds: dict[str, str | None] = field(default_factory=dict)  # module -> literal JOB_KIND
    problems: list[str] = field(default_factory=list)


def job_kind_modules(root: Path) -> dict[str, str | None]:
    """Every module under ``root`` (outside ``NOT_SCANNED``) with a top-level ``JOB_KIND``
    assignment, and its value when it is a string literal (else None)."""
    found: dict[str, str | None] = {}
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).parts
        if parts[0] in NOT_SCANNED:
            continue
        for node in _parse(path).body:
            if JOB_KIND in _assigned(node):
                value = getattr(node, "value", None)
                literal = (
                    value.value
                    if isinstance(value, ast.Constant) and isinstance(value.value, str)
                    else None
                )
                found[module_name(root, path)] = literal
    return found


def registry_kind_uses(registry: Path, package: str) -> set[str]:
    """The modules whose ``JOB_KIND`` ``registry.py`` uses (``<module>.JOB_KIND``, or the name
    imported from the module)."""
    tree = _parse(registry)
    aliases = import_aliases(tree, package)
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == JOB_KIND:
            module = dotted(node.value, aliases)
            if module is not None:
                used.add(module)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve(node.module or "", node.level, package)
            if any(alias.name == JOB_KIND for alias in node.names):
                used.add(base)
    return used


def job_scan(root: Path) -> KindScan:
    """Criterion 3: every module with ``JOB_KIND`` imported by ``registry.py`` with its
    ``JOB_KIND`` used there, and every ``JOB_KIND`` used there a module that defines one."""
    scan = KindScan(job_kind_modules(root))
    used = registry_kind_uses(root / "worker" / "registry.py", f"{root.name}.worker")
    for module, literal in scan.kinds.items():
        if module not in used:
            scan.problems.append(f"{module} defines JOB_KIND and is not registered")
        if literal is None:
            scan.problems.append(f"{module} has a JOB_KIND that is not a string literal")
    for module in sorted(used - set(scan.kinds)):
        scan.problems.append(f"registry.py uses JOB_KIND of {module}, which defines none")
    return scan
