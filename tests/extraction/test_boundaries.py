"""No I/O and the package boundary inside the lane (M07-1 criteria 13 and 14).

The scanner reads ``src/brain/extraction`` as text and parses it with ``ast``; it never imports the
modules. ``tests/test_architecture.py`` does not know this package until M09-1, so the lane checks
itself. Every rule also runs on synthetic trees, so a rule that cannot fail is caught.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

from tests.test_architecture import IO_MODULES, under

PACKAGE = "brain.extraction"
ROOT = Path(__file__).resolve().parents[2] / "src" / "brain" / "extraction"
ASYNCIO_MODULES = (
    "docling_extractor.py",
    "extractor_guard.py",
    "fake_extractor.py",
    "office_service.py",
    "slices.py",
)
FORBIDDEN_CALLS = ("open", "print", "input", "eval", "exec", "compile")
DYNAMIC_IMPORTS = ("__import__", "import_module")
ALLOWED_BRAIN = (
    "brain.extraction",
    "brain.core.exact_types",
    "brain.core.media_types",
    "brain.core.content_store.hash_bytes",
    "brain.core.content_store.validate_hash",
)
ABSTRACT_MODULES = ("collections.abc", "typing", "numbers", "abc")
# The modules that do I/O (M07-2), each with what it may import beyond the list above. Every other
# module stays pure. None of these may import brain.permissions, brain.search or brain.connectors.
IO_ALLOWED: dict[str, tuple[str, ...]] = {
    "adapters.py": ("brain.config.Settings", "logging"),
    # M07-16: the client of the service for Office files, the service and what ends its leftovers.
    "office_client.py": (
        "httpx",
        "logging",
        "brain.core.h11_patterns",
        "brain.core.library_logs.quiet_library_logs",
    ),
    "office_service.py": (
        "logging",
        "os",
        "uvicorn",
        "brain.config.Settings",
        "brain.core.h11_patterns",
        "brain.core.http_reads.LISTENER",
        "brain.core.log.configure",
    ),
    "office_sweep.py": ("os", "signal"),
    "extract_job.py": (
        "psycopg",
        "brain.core.engine_env.Env",
        "brain.core.job_registry.AFTER_RUN",
        "brain.core.job_types.Job",
        "brain.core.pipeline_trigger.trigger_payload",
        "logging",
    ),
    "extract_attempt.py": (
        "psycopg",
        "brain.core.engine_env.Env",
        "brain.core.content_store.BlobNotFound",
        "brain.core.content_store.ContentIntegrityError",
    ),
    "extraction_store.py": ("psycopg",),
    "extraction_stalls.py": ("psycopg",),
    "extraction_purge.py": ("psycopg",),  # M12-29: it deletes records, never a blob
    # M07-13: the rows of the parts, their reader and the walk that makes them.
    "parts_store.py": ("psycopg",),
    "parts_excerpt.py": (
        "psycopg",
        "brain.core.content_store.BlobNotFound",
        "brain.core.content_store.ContentIntegrityError",
    ),
    "parts_job.py": (
        "psycopg",
        "logging",
        "brain.core.content_store.BlobNotFound",
        "brain.core.content_store.ContentIntegrityError",
        "brain.core.engine_env.Env",
    ),
    # M07-7: the read of a revision's excerpt takes a connection and a store and passes them on.
    "excerpts.py": ("psycopg", "brain.core.content_store.ContentStore"),
    # M07-4: the one module that talks to the Tika service.
    "tika_extractor.py": (
        "httpx",
        "logging",
        "brain.core.h11_patterns",
        "brain.core.library_logs.quiet_library_logs",
    ),
    # M07-5: the child that parses Office files, and the limits it puts on itself.
    "docling_child.py": ("os", "io", "docling", "docling_core", "PIL"),
    "docling_word.py": ("docling", "docling_core"),  # M07-11: the child's Word backend
    "docling_slides.py": ("logging",),  # M07-19: the child reads Docling's records
    "docling_extractor.py": ("os", "signal"),  # to kill the child's process group
    "docling_sandbox.py": ("os", "socket"),
    "records.py": (
        "psycopg",
        "brain.core.content_store.BlobNotFound",
        "brain.core.content_store.ContentIntegrityError",
        "brain.core.content_store.ContentStore",
    ),
}


class Violation(NamedTuple):
    path: str
    line: int
    detail: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.detail}"


def absolute(module: str | None, level: int) -> str:
    """The dotted name a ``from`` import names, relative levels resolved against the package."""
    if level == 0:
        return module or ""
    parts = PACKAGE.split(".")
    if level - 1 >= len(parts):
        return "<beyond-top-level>"
    base = ".".join(parts[: len(parts) - (level - 1)])
    return base + ("." + module if module else "")


def imported_names(tree: ast.AST) -> Iterator[tuple[str | None, int]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            base = absolute(node.module, node.level)
            for alias in node.names:
                yield f"{base}.{alias.name}", node.lineno
        elif isinstance(node, ast.Call) and called(node) in DYNAMIC_IMPORTS:
            arg = node.args[0] if node.args else None
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                yield arg.value, node.lineno
            else:
                yield None, node.lineno


def called(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def import_problem(path: Path, name: str | None) -> str | None:
    if name is None:
        return "dynamic import without a literal name"
    if any(under(name, ok) for ok in IO_ALLOWED.get(path.name, ())):
        return None
    if under(name, "brain"):
        return None if any(under(name, ok) for ok in ALLOWED_BRAIN) else f"imports {name}"
    if under(name, "asyncio") and path.name in ASYNCIO_MODULES:
        return None
    return f"imports {name}" if any(under(name, banned) for banned in IO_MODULES) else None


def check_imports(path: Path, shown: str, tree: ast.AST) -> Iterator[Violation]:
    for name, line in imported_names(tree):
        problem = import_problem(path, name)
        if problem is not None:
            yield Violation(shown, line, problem)


def check_calls(tree: ast.AST, shown: str) -> Iterator[Violation]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                yield Violation(shown, node.lineno, f"calls {node.func.id}()")
            if called(node) in DYNAMIC_IMPORTS:
                yield Violation(shown, node.lineno, f"dynamic import {called(node)}()")


def abstract_names(tree: ast.AST) -> set[str]:
    """Names (and module aliases) bound to ``collections.abc``, ``typing``, ``numbers``, ``abc``."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in ABSTRACT_MODULES:
            names.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ABSTRACT_MODULES:
                    names.add(alias.asname or alias.name.partition(".")[0])
    return names


def class_args(node: ast.expr) -> Iterator[ast.expr]:
    if isinstance(node, ast.Tuple):
        for member in node.elts:
            yield from class_args(member)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        yield from class_args(node.left)
        yield from class_args(node.right)
    else:
        yield node


def root_name(node: ast.expr) -> str:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else ""


def is_type_call(node: ast.expr) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type"


def check_exact_types(tree: ast.AST, shown: str) -> Iterator[Violation]:
    abstract = abstract_names(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            bad_op = any(isinstance(op, ast.Eq | ast.NotEq | ast.In | ast.NotIn) for op in node.ops)
            if bad_op and any(is_type_call(operand) for operand in operands):
                yield Violation(shown, node.lineno, "compares type(...) with ==, !=, in or not in")
        elif (
            isinstance(node, ast.Call)
            and called(node) in ("isinstance", "issubclass")
            and len(node.args) == 2
        ):
            for cls in class_args(node.args[1]):
                if root_name(cls) in abstract:
                    yield Violation(shown, node.lineno, f"{called(node)} against an abstract class")


def scan(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path in sorted(root.rglob("*.py")):
        shown = str(path.relative_to(root))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found += check_imports(path, shown, tree)
        found += check_calls(tree, shown)
        found += check_exact_types(tree, shown)
    return found


def test_the_real_tree_passes() -> None:
    assert ROOT.is_dir()
    assert [str(v) for v in scan(ROOT)] == []


def test_the_scan_sees_every_module() -> None:
    names = {path.name for path in ROOT.rglob("*.py")}
    assert {"anchor_calc.py", "document.py", "extractor_guard.py", "fake_extractor.py"} <= names


GOOD = {
    "own package": "from brain.extraction.anchors import PageAnchor\n",
    "relative": "from . import anchors\nfrom .errors import InvalidAnchor\n",
    "exact types": "from brain.core.exact_types import is_exactly\n",
    "media types": "from brain.core.media_types import is_media_type\n",
    "hash": "from brain.core.content_store import hash_bytes, validate_hash\n",
    "concrete isinstance": "isinstance(x, (str, int))\nissubclass(type(x), Exception)\n",
    "type is": "type(x) is str\ntype(x) is not int\n",
    "stdlib": "import json, re, dataclasses, unicodedata, hashlib\n",
    "typing annotation": "from typing import Any\ny: Any = 1\n",
}

BAD = {
    "logging": "import logging\n",
    "os": "import os.path\n",
    "pathlib": "from pathlib import Path\n",
    "subprocess": "import subprocess\n",
    "urllib": "from urllib.parse import quote\n",
    "psycopg": "import psycopg\n",
    "db": "from brain.core.db import connect\n",
    "catalog": "import brain.core.catalog\n",
    "connector api": "from brain.core.connector_api import ItemRef\n",
    "jobs": "from brain.core import jobs\n",
    "config": "from brain.config import Settings\n",
    "permissions": "from brain.permissions import evaluator\n",
    "search": "from brain.search import x\n",
    "testing": "from brain.testing import netguard\n",
    "api": "from brain.api import app\n",
    "connectors": "from brain.connectors import x\n",
    "content store others": "from brain.core.content_store import ContentStore\n",
    "bare brain": "import brain\n",
    "relative beyond": "from ..core import db\n",
    "relative core": "from ..core.jobs import enqueue\n",
    "relative up": "from .. import config\n",
    "type checking": (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from brain.core import x\n"
    ),
    "in function": "def f() -> None:\n    from brain.core import engine\n",
    "open": "open('x')\n",
    "print": "def f() -> None:\n    print('x')\n",
    "input": "input()\n",
    "eval": "eval('1')\n",
    "exec": "exec('1')\n",
    "compile": "compile('1', 'x', 'exec')\n",
    "__import__": "__import__('os')\n",
    "import_module": "import importlib\nimportlib.import_module('json')\n",
    "dynamic name": "__import__(name)\n",
    "type ==": "type(x) == str\n",
    "type !=": "type(x) != str\n",
    "type in": "type(x) in (str, int)\n",
    "type not in": "type(x) not in S\n",
    "reversed type": "str == type(x)\n",
    "isinstance abc": "from collections.abc import Mapping\nisinstance(x, Mapping)\n",
    "isinstance tuple": "from typing import Sequence\nisinstance(x, (str, Sequence))\n",
    "isinstance module": "import collections.abc\nisinstance(x, collections.abc.Iterable)\n",
    "isinstance alias": ("from collections.abc import Sized as S\nisinstance(x, S)\n"),
    "isinstance numbers": "import numbers\nisinstance(x, numbers.Number)\n",
    "issubclass union": "from abc import ABC\nissubclass(x, int | ABC)\n",
}


def synthetic(tmp_path: Path, source: str, name: str = "document.py") -> list[Violation]:
    root = tmp_path / "extraction"
    root.mkdir(exist_ok=True)
    (root / name).write_text(source, encoding="utf-8")
    return scan(root)


@pytest.mark.parametrize("name", list(GOOD))
def test_allowed_forms_pass(name: str, tmp_path: Path) -> None:
    assert synthetic(tmp_path, GOOD[name]) == []


@pytest.mark.parametrize("name", list(BAD))
def test_each_forbidden_form_fails_with_file_and_line(name: str, tmp_path: Path) -> None:
    found = synthetic(tmp_path, BAD[name])
    assert found, name
    assert found[0].path == "document.py"
    assert found[0].line >= 1


def test_the_failure_names_the_line(tmp_path: Path) -> None:
    found = synthetic(tmp_path, "x = 1\n\nimport logging\n")
    assert [(v.path, v.line) for v in found] == [("document.py", 3)]


@pytest.mark.parametrize(
    ("name", "source", "passes"),
    [
        ("records.py", "import psycopg\n", True),
        ("extraction_store.py", "import psycopg\n", True),
        ("document.py", "import psycopg\n", False),
        ("adapters.py", "from brain.config import Settings\n", True),
        ("adapters.py", "import psycopg\n", False),
        ("extract_job.py", "from brain.core.engine_env import Env\n", True),
        ("extract_job.py", "from brain.permissions import evaluator\n", False),
        ("extract_job.py", "from brain.search import x\n", False),
        ("extract_job.py", "from brain.connectors import x\n", False),
        ("records.py", "from brain.core.content_store import hash_bytes\n", True),
        ("records.py", "from brain.core.engine_env import Env\n", False),
        ("extraction_store.py", "import os\n", False),
        ("extraction_purge.py", "import psycopg\n", True),
        ("extraction_purge.py", "from brain.core.content_store import ContentStore\n", False),
        ("extraction_purge.py", "from brain.permissions import evaluator\n", False),
    ],
)
def test_each_io_module_has_its_own_allowance(
    name: str, source: str, passes: bool, tmp_path: Path
) -> None:
    assert (synthetic(tmp_path, source, name) == []) is passes


def test_the_io_allowances_name_real_modules() -> None:
    assert {name for name in IO_ALLOWED if not (ROOT / name).is_file()} == set()


def test_asyncio_is_allowed_only_in_the_guard_and_the_fake(tmp_path: Path) -> None:
    assert synthetic(tmp_path, "import asyncio\n", "extractor_guard.py") == []
    assert synthetic(tmp_path, "import asyncio\n", "fake_extractor.py") == []
    assert synthetic(tmp_path, "import asyncio\n", "document.py") != []
    assert synthetic(tmp_path, "from asyncio import Event\n", "extractor.py") != []


def test_asyncio_is_imported_by_no_other_real_module() -> None:
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = [name for name, _ in imported_names(tree) if name and under(name, "asyncio")]
        if names:
            assert path.name in ASYNCIO_MODULES, path.name


# M07-4 decision 1: the only module that may import each of these.
PARSER_OR_NETWORK_OWNERS = {
    "tika_xhtml.py": "defusedxml",
    "office_client.py": "httpx",  # M07-16: the client of the service for Office files
    "tika_extractor.py": "httpx",
    "docling_sandbox.py": "socket",  # M07-5: it only refuses connections
}


def test_no_module_imports_an_html_or_xml_parser_or_the_network() -> None:
    banned = (
        "html.parser",
        "xml",
        "xmlrpc",
        "defusedxml",
        "lxml",
        "socket",
        "urllib",
        "http",
        "httpx",
    )
    found = [
        (path.name, name)
        for path in ROOT.rglob("*.py")
        for name, _ in imported_names(ast.parse(path.read_text(encoding="utf-8")))
        if name
        and any(under(name, parser) for parser in banned)
        and not under(name, PARSER_OR_NETWORK_OWNERS.get(path.name, "-"))
    ]
    assert found == []


def test_only_the_child_imports_docling_and_only_its_adapter_starts_a_process() -> None:
    """M07-5 criterion 13, over all of ``src/brain``."""
    libraries = ("docling", "docling_core", "docx", "pptx", "openpyxl")
    importers, starters = set(), set()
    for path in ROOT.parent.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(
            name and under(name, library)
            for name, _ in imported_names(tree)
            for library in libraries
        ):
            importers.add(path.relative_to(ROOT.parent).as_posix())
        if path.parent == ROOT and any(
            isinstance(node, ast.Call) and called(node).startswith("create_subprocess")
            for node in ast.walk(tree)
        ):
            starters.add(path.name)
    assert importers == {"extraction/docling_child.py", "extraction/docling_word.py"}
    assert starters == {"docling_extractor.py"}
