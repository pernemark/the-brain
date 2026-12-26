"""What an operator can do, found in the code (``docs/work/M13-15.md`` decision 7): every module
that can be run, with its subcommands and options as its own parser has them, every route of the
two apps, and the actions behind the console's catch-all routes. And the comparison with the table.
"""

from __future__ import annotations

import argparse
import ast
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from pathlib import Path
from types import ModuleType

from starlette.routing import BaseRoute

from brain.operations.operator_tools_policy import ACTION, JSON_OPTION, KINDS, Line

# Decision 7: exactly these are no action of an operator. A further one needs an Architect.
NO_ACTION = frozenset(
    {
        "operator app: GET /",
        "operator app: GET /static/{name:operator_rest}",
        "operator app: GET /healthz",
        "operator app: POST /mcp",
        # A path that is none, with its own 404: docs/work/M13-29.md.
        "operator app: POST /api/requests/{number:operator_rest}",
        "read API: GET /healthz",
        "read API: GET /readyz",
        "brain.extraction.docling_child",
        "brain.operations.onboard",  # allowed by the Architect: docs/work/M13-35.md decision 7
    }
)
# The routes that stand for the actions of ``ConsoleWriteRoutes.operations``.
CATCH_ALL = frozenset(
    f"{method} /api/sources/{{source_id:operator_rest}}" for method in ("POST", "PUT", "DELETE")
)
_ITEM = re.compile(r"M\d\d-\d+")


# --- the commands ---------------------------------------------------------------------------------


def _is_main_test(node: ast.AST) -> bool:
    if not isinstance(node, ast.Compare):
        return False
    sides = [node.left, *node.comparators]
    names = {side.id for side in sides if isinstance(side, ast.Name)}
    texts = {side.value for side in sides if isinstance(side, ast.Constant)}
    return "__name__" in names and "__main__" in texts


def runnable(root: Path) -> Iterator[tuple[str, Path, ast.Module]]:
    """Each module under ``root`` that ``python -m`` runs, by the name that it is run with."""
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parts = [root.name, *path.relative_to(root).with_suffix("").parts]
        if parts[-1] == "__main__":
            yield ".".join(parts[:-1]), path, tree
        elif any(_is_main_test(node) for node in ast.walk(tree)):
            yield ".".join(parts), path, tree


def _uses_argparse(tree: ast.Module) -> bool:
    return any(
        (isinstance(node, ast.Import) and any(each.name == "argparse" for each in node.names))
        or (isinstance(node, ast.ImportFrom) and node.module == "argparse")
        for node in ast.walk(tree)
    )


def _of_parser(name: str, parser: argparse.ArgumentParser) -> Iterator[str]:
    itself = True
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            itself = not action.required
            for command, below in action.choices.items():
                yield from _of_parser(f"{name} {command}", below)
        elif action.option_strings:
            if not isinstance(action, argparse._HelpAction):
                long = [each for each in action.option_strings if each.startswith("--")]
                yield f"{name} {(long or action.option_strings)[0]}"
        else:
            yield f"{name} {action.metavar or action.dest.upper()}"
    if itself:
        yield name


def commands(root: Path, load: Callable[[str, Path], ModuleType]) -> set[str]:
    """Each command under ``root`` with each subcommand, option and argument. A module that uses
    ``argparse`` and has no ``parser()`` that can be called is named as such, which no line is."""
    found: set[str] = set()
    for name, path, tree in runnable(root):
        if not _uses_argparse(tree):
            found.add(name)
            continue
        module = load(name if path.name != "__main__.py" else f"{name}.__main__", path)
        build = getattr(module, "parser", None) or getattr(module, "_parser", None)
        if build is None:
            found.add(f"{name} (its parser cannot be built)")
        else:
            found.update(_of_parser(name, build()))
    return {name for name in found if not name.endswith(JSON_OPTION)}


# --- the routes -----------------------------------------------------------------------------------


def routes(app: str, listed: Iterable[BaseRoute]) -> set[str]:
    """Each method of each route. What has no method, a mount for example, is named too."""
    found: set[str] = set()
    for route in listed:
        for method in getattr(route, "methods", None) or {type(route).__name__}:
            found.add(f"{app}{method} {getattr(route, 'path', '?')}")
    return found


def actions(app: str, found: set[str], operations: Collection[str]) -> set[str]:
    """``found`` with the console's actions in place of the three routes that lead to them."""
    replaced = {app + route for route in CATCH_ALL}
    assert replaced <= found
    return (found - replaced) | {ACTION + name for name in operations}


# --- the comparison -------------------------------------------------------------------------------


def _wrong_line(
    name: str, line: Line, tools: Mapping[str, Collection[str]], exceptions: Mapping[int, str]
) -> Iterator[str]:
    if line.no_action:
        if name not in NO_ACTION or line.uses or line.exception is not None:
            yield f"{name}: not on the list of what is no action"
        return
    if not line.uses and line.exception is None:
        yield f"{name}: neither a tool nor an exception"
    if line.exception is not None and not exceptions.get(line.exception, "").strip():
        yield f"{name}: an exception without a reason"
    for use in line.uses:
        if use.planned:
            if _ITEM.fullmatch(use.planned) is None:
                yield f"{name}: planned without an item"
        elif use.tool not in tools:
            yield f"{name}: {use.tool} is not served"
        elif not set(use.arguments) <= set(tools[use.tool]):
            yield f"{name}: {use.tool} has no such argument"


def problems(
    found: Collection[str],
    tools: Mapping[str, Collection[str]],
    lines: Mapping[str, Line],
    *,
    kinds: Mapping[str, str] = KINDS,
    exceptions: Mapping[int, str],
) -> list[str]:
    """All that differs between the code and the table. ``tools`` are the served ones, each with
    its arguments."""
    wrong = [f"{name}: not in the table" for name in set(found) - set(lines)]
    wrong += [f"{name}: not in the code" for name in set(lines) - set(found)]
    named: set[str] = set()
    done: set[str] = set()
    for name, line in lines.items():
        wrong += _wrong_line(name, line, tools, exceptions)
        named |= {use.tool for use in line.uses}
        done |= {use.tool for use in line.uses if not use.planned}
    wrong += [f"{tool}: served without a line" for tool in set(tools) - done]
    wrong += [f"{tool}: without a kind" for tool in (named | set(tools)) - set(kinds)]
    wrong += [f"{tool}: a kind of no tool" for tool in set(kinds) - named - set(tools)]
    return sorted(wrong)
