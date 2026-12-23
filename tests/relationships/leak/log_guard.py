"""The rules that keep ``fresh_until`` out of logs (M09-11 decision 5; M09-14, Architect ruling;
M09-16).

They read the source text of the modules of ``brain.relationships``, so that they can be tested on
synthetic sources. ``test_fresh_until.py`` applies them. A module is named by its path relative to
the package, with ``/``. The refusals:

- ``names``: ``fresh_until`` is named outside ``NAMERS``, or not named in one of them.
- ``repr``: a ``__repr__`` names it.
- ``logged``: a logging call has it in its arguments.
- ``logger``: the module gets at ``logging`` or ``brain.core.log`` and is not in ``LOGGERS``.
- ``walk``: the module imports the walk and is not in ``WALK_IMPORTERS``.
- ``borrowed``: it takes a logger of another module, or more than constants from a module with one.
- ``package``: it gets at a package object of ``brain``, from which every module can be reached.
- ``dynamic``: it imports a module by a computed name.

They find mistakes. Code that hides on purpose (``getattr``, ``sys.modules``) is for the reviews.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path, PurePosixPath

import brain

BRAIN = Path(brain.__file__).parent

NAMERS = {"related_types.py", "traversal.py"}
# M09-14 and M09-15, Architect rulings: the modules with a logger. A further one needs a ruling.
LOGGERS = {"link_job.py", "infer_job.py"}
WALK = {"related_types", "traversal", "graph_calc"}
WALK_IMPORTERS = {"traversal.py", "graph_calc.py"}
_LOG_ROOTS = ("logging", "brain.core.log")
_LOGGER_NAMES = frozenset({"log", "logger", "LOG", "LOGGER"})
_CONSTANT = re.compile(r"_*[A-Z][A-Z0-9_]*")
_IMPORTERS = frozenset({"__import__", "import_module"})

_WORD = re.compile(r"\bfresh_until\b")
_LOG_PARTS = frozenset(
    {"log", "logger", "logging", "warn", "warning", "warnings", "print"}
    | {"debug", "info", "error", "exception", "critical"}
)


def _base(node: ast.ImportFrom, package: tuple[str, ...]) -> str:
    """The absolute module of a ``from`` import in a module of ``package``. Empty for a relative
    import that leaves ``brain``."""
    parents = package[: max(0, len(package) - node.level + 1)] if node.level else ()
    return ".".join([*parents, *([node.module] if node.module else [])])


def _imported(node: ast.AST, package: tuple[str, ...]) -> list[str]:
    """The absolute dotted names an import statement brings in: the modules and, for ``from``,
    each name under them."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    base = _base(node, package)
    return [base, *(f"{base}.{alias.name}".lstrip(".") for alias in node.names)]


def _is_logger(dotted: str) -> bool:
    return any(dotted == root or dotted.startswith(f"{root}.") for root in _LOG_ROOTS)


def _is_logger_name(name: str) -> bool:
    return name.lstrip("_") in _LOGGER_NAMES


def _is_brain(dotted: str) -> bool:
    return dotted == "brain" or dotted.startswith("brain.")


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


def _gets_logger(node: ast.AST, package: tuple[str, ...]) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _is_logger(node.value)
    return any(_is_logger(dotted) for dotted in _imported(node, package))


def _path(dotted: str, root: Path) -> Path:
    return root.joinpath(*dotted.split(".")[1:])


def _is_package(dotted: str, root: Path) -> bool:
    return _is_brain(dotted) and _path(dotted, root).is_dir()


def _is_module(dotted: str, root: Path) -> bool:
    return _is_brain(dotted) and _path(dotted, root).with_suffix(".py").is_file()


@functools.cache
def _has_logger(dotted: str, root: Path) -> bool:
    """Whether the source of this module of ``brain`` gets at a logger. A module that is not found
    counts as one that does."""
    parts = tuple(dotted.split("."))
    file = _path(dotted, root).with_suffix(".py")
    if _is_package(dotted, root):
        file = _path(dotted, root) / "__init__.py"
    else:
        parts = parts[:-1]
    if not file.is_file():
        return True
    return any(_gets_logger(node, parts) for node in ast.walk(ast.parse(file.read_text())))


def _only_constants(tree: ast.AST, bound: str) -> bool:
    """Whether the module bound to this name is used, and only to read upper-case constants."""
    uses = sum(isinstance(node, ast.Name) and node.id == bound for node in ast.walk(tree))
    reads = sum(
        isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Load)
        and isinstance(node.value, ast.Name)
        and node.value.id == bound
        and _CONSTANT.fullmatch(node.attr) is not None
        for node in ast.walk(tree)
    )
    return 0 < uses == reads


def _from_brain(tree: ast.AST, package: tuple[str, ...]) -> list[tuple[str, ast.alias]]:
    """Each name taken from ``brain`` by a ``from`` import, with the module it is taken from."""
    return [
        (base, alias)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and _is_brain(base := _base(node, package))
        for alias in node.names
    ]


def _borrows(tree: ast.AST, package: tuple[str, ...], root: Path) -> bool:
    bound = set()
    for base, alias in _from_brain(tree, package):
        name, dotted = alias.asname or alias.name, f"{base}.{alias.name}"
        bound.add(name)
        if _is_logger_name(alias.name):
            return True
        if _is_module(dotted, root):
            if _has_logger(dotted, root) and not _only_constants(tree, name):
                return True
        elif not _is_package(dotted, root) and _has_logger(base, root):
            return True
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _is_logger_name(node.attr):
            value = node.value
            while isinstance(value, ast.Attribute):
                value = value.value
            if isinstance(value, ast.Name) and value.id in bound:
                return True
    return False


def _takes_package(node: ast.AST, package: tuple[str, ...], root: Path) -> bool:
    if isinstance(node, ast.Import):
        return any(_is_brain(alias.name) for alias in node.names)
    if not isinstance(node, ast.ImportFrom):
        return False
    if node.level > len(package):  # it leaves ``brain``: it cannot run, and names nothing
        return True
    base = _base(node, package)
    return _is_brain(base) and any(
        alias.name == "*" or _is_package(f"{base}.{alias.name}", root) for alias in node.names
    )


def _is_dynamic(node: ast.AST, package: tuple[str, ...]) -> bool:
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        return name in _IMPORTERS
    return any(dotted.split(".")[0] == "importlib" for dotted in _imported(node, package))


def modules(package: Path) -> dict[str, str]:
    """The source of every module below ``package``, by its path relative to it."""
    return {
        path.relative_to(package).as_posix(): path.read_text() for path in package.rglob("*.py")
    }


def refusals(name: str, source: str, root: Path = BRAIN) -> set[str]:
    """What the guard refuses in the module ``name`` of the package with this ``source``.

    ``root`` is the directory of ``brain``, in which the imported modules are read."""
    found: set[str] = set()
    package = ("brain", "relationships", *PurePosixPath(name).parent.parts)
    tree = ast.parse(source)
    if (_WORD.search(source) is not None) != (name in NAMERS):
        found.add("names")
    gets_logger = imports_walk = False
    for node in ast.walk(tree):
        gets_logger |= _gets_logger(node, package)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            imports_walk |= node.value.startswith("brain.relationships.") and _is_walk(node.value)
        imports_walk |= any(_is_walk(dotted) for dotted in _imported(node, package))
        if isinstance(node, ast.FunctionDef) and node.name == "__repr__" and _names(node):
            found.add("repr")
        if isinstance(node, ast.Call) and _is_logging_call(node) and _names(node):
            found.add("logged")
        if _takes_package(node, package, root):
            found.add("package")
        if _is_dynamic(node, package):
            found.add("dynamic")
    if gets_logger != (name in LOGGERS):
        found.add("logger")
    if imports_walk != (name in WALK_IMPORTERS):
        found.add("walk")
    if _borrows(tree, package, root):
        found.add("borrowed")
    return found
