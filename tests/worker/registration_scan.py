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


# --- criterion 2: connectors ---------------------------------------------------------------------


def _target_names(target: ast.expr) -> set[str]:
    """The plain names a target (a name, or a tuple, list or starred target of them) binds."""
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    if isinstance(target, ast.Tuple | ast.List):
        return {name for element in target.elts for name in _target_names(element)}
    return set()  # an attribute or a subscript binds no module name


def _walrus_names(node: ast.AST) -> set[str]:
    """The names bound by ``:=`` in an expression, outside any lambda."""
    if isinstance(node, ast.Lambda):
        return set()
    names = _target_names(node.target) if isinstance(node, ast.NamedExpr) else set()
    for child in ast.iter_child_nodes(node):
        names |= _walrus_names(child)
    return names


def _pattern_names(pattern: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(pattern):
        if isinstance(node, ast.MatchAs | ast.MatchStar) and node.name is not None:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest is not None:
            names.add(node.rest)
    return names


@dataclass
class Bindings:
    """The names a module binds at the top level, and whether a ``*`` import hides some."""

    names: set[str] = field(default_factory=set)
    star: bool = False


def _header_expressions(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
) -> list[ast.expr]:
    """The decorators and the defaults (or bases and keywords) of a definition."""
    if isinstance(node, ast.ClassDef):
        return [*node.decorator_list, *node.bases, *(k.value for k in node.keywords)]
    defaults = [d for d in node.args.kw_defaults if d is not None]
    return [*node.decorator_list, *node.args.defaults, *defaults]


def _bind_statement(node: ast.stmt, found: Bindings) -> None:
    """Add what one statement binds at module level, and descend into its blocks (never into a
    function or class body)."""
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        found.names.add(node.name)
        for expr in _header_expressions(node):  # evaluated at module level
            found.names |= _walrus_names(expr)
        return
    if isinstance(node, ast.TypeAlias):
        found.names.add(node.name.id)
        return
    if isinstance(node, ast.Assign):
        for target in node.targets:
            found.names |= _target_names(target)
    elif (isinstance(node, ast.AnnAssign) and node.value is not None) or isinstance(
        node, ast.AugAssign | ast.For | ast.AsyncFor
    ):
        found.names |= _target_names(node.target)
    elif isinstance(node, ast.Import):
        for alias in node.names:
            found.names.add(alias.asname or alias.name.split(".")[0])
    elif isinstance(node, ast.ImportFrom):
        for alias in node.names:
            if alias.name == "*":
                found.star = True
            else:
                found.names.add(alias.asname or alias.name)
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.expr):
            found.names |= _walrus_names(child)
        elif isinstance(child, ast.withitem):
            found.names |= _walrus_names(child.context_expr)
            if child.optional_vars is not None:
                found.names |= _target_names(child.optional_vars)
        elif isinstance(child, ast.ExceptHandler):
            if child.name is not None:
                found.names.add(child.name)
            for inner in child.body:
                _bind_statement(inner, found)
        elif isinstance(child, ast.match_case):
            found.names |= _pattern_names(child.pattern)
            for inner in child.body:
                _bind_statement(inner, found)
        elif isinstance(child, ast.stmt):
            _bind_statement(child, found)


def module_bindings(body: list[ast.stmt]) -> Bindings:
    """Every name bound at the top level of a module body, by whatever statement (decision 3 of
    M04-5): the one rule for ``factory`` and ``CONNECTOR_TYPE``. ``del`` is not a binding, nor is
    a use, an attribute target or a binding inside a function or class body."""
    found = Bindings()
    for node in body:
        _bind_statement(node, found)
    return found


@dataclass(frozen=True)
class ConnectorModule:
    has_type: bool
    has_factory: bool
    star: bool = False


def connector_modules(root: Path) -> dict[str, ConnectorModule]:
    """Every ``<root>/connectors/*/connector.py``: whether it binds ``CONNECTOR_TYPE`` and
    ``factory`` at the top level (``module_bindings``: a factory is registered whatever its form)
    and whether a ``*`` import hides bindings from the scan."""
    found: dict[str, ConnectorModule] = {}
    for path in sorted((root / "connectors").glob("*/connector.py")):
        bound = module_bindings(_parse(path).body)
        found[module_name(root, path)] = ConnectorModule(
            CONNECTOR_TYPE in bound.names, FACTORY in bound.names, bound.star
        )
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
        if info.star:
            problems.append(f"{module} has a star import: the scan cannot see what it binds")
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
