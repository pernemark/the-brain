"""The rules that keep ``fresh_until`` out of logs (M09-11 decision 5; M09-14, Architect ruling).

They read the source text of the modules of ``brain.relationships``, so that they can be tested on
synthetic sources. ``test_fresh_until.py`` applies them.
"""

from __future__ import annotations

import ast
import re

NAMERS = {"related_types.py", "traversal.py"}
# M09-14 and M09-15, Architect rulings: the modules with a logger. A further one needs a ruling.
LOGGERS = {"link_job.py", "infer_job.py"}
WALK = {"related_types", "traversal", "graph_calc"}
WALK_IMPORTERS = {"traversal.py", "graph_calc.py"}
_LOG_ROOTS = ("logging", "brain.core.log")

_WORD = re.compile(r"\bfresh_until\b")
_LOG_PARTS = frozenset(
    {"log", "logger", "logging", "warn", "warning", "warnings", "print"}
    | {"debug", "info", "error", "exception", "critical"}
)


def _imported(node: ast.AST) -> list[str]:
    """The absolute dotted names an import statement brings in: the modules and, for ``from``,
    each name under them."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    base = node.module or ""
    if node.level:
        parents = ["brain", "relationships"][: 3 - node.level]
        base = ".".join([*parents, base]).rstrip(".")
    return [base, *(f"{base}.{alias.name}".lstrip(".") for alias in node.names)]


def _is_logger(dotted: str) -> bool:
    return any(dotted == root or dotted.startswith(f"{root}.") for root in _LOG_ROOTS)


def _is_walk(dotted: str) -> bool:
    parts = dotted.split(".")
    if parts[:2] == ["brain", "relationships"]:
        parts = parts[2:]
    return bool(parts) and parts[0] in WALK


def _names(node: ast.AST) -> bool:
    return _WORD.search(ast.unparse(node)) is not None


def _is_logging_call(node: ast.Call) -> bool:
    parts = re.findall(r"\w+", ast.unparse(node.func))
    return any(part.lstrip("_") in _LOG_PARTS for part in parts)


def refusals(name: str, source: str) -> set[str]:
    """What the guard refuses in the module ``name`` of the package with this ``source``."""
    found: set[str] = set()
    if (_WORD.search(source) is not None) != (name in NAMERS):
        found.add("names")
    gets_logger = imports_walk = False
    for node in ast.walk(ast.parse(source)):
        imported = _imported(node)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            gets_logger |= _is_logger(node.value)
            imports_walk |= node.value.startswith("brain.relationships.") and _is_walk(node.value)
        gets_logger |= any(_is_logger(dotted) for dotted in imported)
        imports_walk |= any(_is_walk(dotted) for dotted in imported)
        if isinstance(node, ast.FunctionDef) and node.name == "__repr__" and _names(node):
            found.add("repr")
        if isinstance(node, ast.Call) and _is_logging_call(node) and _names(node):
            found.add("logged")
    if gets_logger != (name in LOGGERS):
        found.add("logger")
    if imports_walk != (name in WALK_IMPORTERS):
        found.add("walk")
    return found
