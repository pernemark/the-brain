"""M12-12 criterion 8 (decision 6): who may reach ``brain.permissions.collection_states``, and who
may name or write ``collections.retired_at``. An ``ast`` scan over ``src/brain/`` (tests are not
scanned), modelled on ``check_coverage_counts`` in ``tests/test_architecture.py``.

- Rule (a): the module is operator-only. Outside ``operations/``, ``testing/`` and
  ``permissions/`` no module imports it in any form, imports ``brain`` or ``brain.permissions`` as
  a package, imports dynamically without a literal name, or has a name, attribute, import alias or
  string that mentions ``collection_states``.
- Rule (b): a folded constant holding ``retired_at`` appears only in ``permissions/evaluator.py``,
  ``permissions/collection_states.py`` and under ``core/``; the raw text may also hold it under
  ``operations/`` and ``testing/``.
- Rule (c): under ``core/``, a folded constant holding ``retired_at`` holds no write word (the
  locking clauses ``FOR UPDATE`` and ``FOR NO KEY UPDATE`` removed first).

The texts of a module are read the way Python reads them (decision 6, "Texts of a module"); a file
that cannot be read so is a violation (rule ``texts``), never a skip. The scan is a tripwire over
the text of the code, not a proof: its residual is listed in ``docs/work/M12-12.md``.

The synthetic trees below are made-up modules, written to a temporary directory and parsed only,
never imported or run.
"""

from __future__ import annotations

import ast
import codecs
import io
import itertools
import re
import tokenize
import unicodedata
import warnings
from dataclasses import dataclass
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "brain"
FENCED = "brain.permissions.collection_states"
FENCED_WORD = "collection_states"
PACKAGES = frozenset({"brain", "brain.permissions"})
OPERATOR_PACKAGES = ("operations", "testing", "permissions")
COLUMN = "retired_at"
CONSTANT_FILES = (("permissions", "evaluator.py"), ("permissions", "collection_states.py"))
CONSTANT_PACKAGES = ("core",)
RAW_PACKAGES = ("operations", "testing")
UTF8 = frozenset({"utf-8", "utf-8-sig"})
WRITE_WORDS = re.compile(r"\b(insert|update|delete|merge|set|alter|drop|truncate|copy)\b")
LOCKING = re.compile(r"\bfor[ \t\n]+(?:no[ \t\n]+key[ \t\n]+)?update\b")
DYNAMIC = frozenset({"import_module", "__import__"})


@dataclass(frozen=True, order=True)
class Violation:
    rule: str  # "a", "b", "c", or "texts" (the file cannot be read as Python reads it)
    path: str
    line: int


class Unreadable(Exception):
    def __init__(self, line: int) -> None:
        super().__init__(line)
        self.line = line


@dataclass(frozen=True)
class Module:
    tree: ast.Module
    raw: str  # the decoded source, NFKC and lower case
    folded: list[tuple[int, str]]  # (line, fold) of every foldable expression, NFKC, lower case


# ---- reading -------------------------------------------------------------------------------


def _norm(value: str) -> str:
    return unicodedata.normalize("NFKC", value).lower()


def read_module(raw: bytes) -> tuple[str, ast.Module]:
    """The text and tree of ``raw`` as Python reads it, or :class:`Unreadable`."""
    normalised = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(normalised).readline)
        name = codecs.lookup(encoding).name
    except (SyntaxError, LookupError):
        raise Unreadable(1) from None
    if name not in UTF8:
        raise Unreadable(1)
    try:
        text = raw.decode(name, "strict")
    except UnicodeDecodeError:
        raise Unreadable(1) from None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError) as exc:
        raise Unreadable(getattr(exc, "lineno", None) or 1) from None
    return text, tree


def _is_text(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str | bytes)


def _is_plus(node: ast.AST) -> bool:
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)


def foldable(node: ast.AST) -> bool:
    return _is_text(node) or isinstance(node, ast.JoinedStr) or _is_plus(node)


def _operands(node: ast.AST) -> list[ast.AST]:
    if _is_plus(node):
        assert isinstance(node, ast.BinOp)
        return [*_operands(node.left), *_operands(node.right)]
    return [node]


def _part(part: ast.AST) -> str:
    """What one part of an f-string contributes to its fold."""
    if _is_text(part):
        return fold(part)
    if isinstance(part, ast.FormattedValue) and foldable(part.value):
        return fold(part.value)
    return ""


def fold(node: ast.AST) -> str:
    """The text of a foldable expression; the parts that are not foldable contribute nothing."""
    if isinstance(node, ast.Constant) and isinstance(node.value, bytes):
        return node.value.decode("latin-1")
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_part(part) for part in node.values)
    if _is_plus(node):
        operands = _operands(node)
        return "".join(fold(part) if foldable(part) else "" for part in operands)
    return ""


def texts(raw: bytes) -> Module:
    text, tree = read_module(raw)
    folded = [
        (getattr(node, "lineno", 1), _norm(fold(node))) for node in ast.walk(tree) if foldable(node)
    ]
    return Module(tree, _norm(text), folded)


# ---- rule (a) -------------------------------------------------------------------------------


def _package_of(rel: Path) -> list[str]:
    parts = ["brain", *rel.parts[:-1]]
    return parts


def _absolute(node: ast.ImportFrom, rel: Path) -> str:
    if node.level == 0:
        return node.module or ""
    base = _package_of(rel)
    base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
    return ".".join([*base, *([node.module] if node.module else [])])


def _imported(node: ast.AST, rel: Path) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        base = _absolute(node, rel)
        return [f"{base}.{alias.name}" for alias in node.names]
    return []


def _fenced_import(target: str) -> bool:
    if target in PACKAGES or (target.endswith(".*") and target[:-2] in PACKAGES):
        return True
    return target == FENCED or target.startswith(FENCED + ".")


def _dynamic_import(node: ast.AST) -> bool:
    """A call of ``import_module`` or ``__import__`` without a literal name, or with a fenced
    one."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    if called not in DYNAMIC:
        return False
    first = node.args[0] if node.args else None
    if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
        return True
    return _fenced_import(first.value)


def _identifiers(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, ast.alias):
        return [node.name, *([node.asname] if node.asname else [])]
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return [node.name]
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, ast.keyword) and node.arg is not None:
        return [node.arg]
    return []


def rule_a(rel: Path, module: Module) -> list[Violation]:
    if rel.parts[0] in OPERATOR_PACKAGES:
        return []
    path = rel.as_posix()
    found = []
    for node in ast.walk(module.tree):
        line = getattr(node, "lineno", 1)
        if any(_fenced_import(target) for target in _imported(node, rel)):
            found.append(Violation("a", path, line))
        if _dynamic_import(node):
            found.append(Violation("a", path, line))
        if any(FENCED_WORD in _norm(name) for name in _identifiers(node)):
            found.append(Violation("a", path, line))
    found += [Violation("a", path, line) for line, value in module.folded if FENCED_WORD in value]
    return found


# ---- rules (b) and (c) -----------------------------------------------------------------------


def rule_b(rel: Path, module: Module) -> list[Violation]:
    constants_ok = rel.parts[0] in CONSTANT_PACKAGES or rel.parts in CONSTANT_FILES
    raw_ok = constants_ok or rel.parts[0] in RAW_PACKAGES
    path = rel.as_posix()
    found = []
    if not raw_ok:
        lines = module.raw.split("\n")
        found += [Violation("b", path, n) for n, text in enumerate(lines, 1) if COLUMN in text]
    if not constants_ok:
        found += [Violation("b", path, line) for line, value in module.folded if COLUMN in value]
    return found


def rule_c(rel: Path, module: Module) -> list[Violation]:
    if rel.parts[0] != "core":
        return []
    found = []
    for line, value in module.folded:
        if COLUMN not in value:
            continue
        if WRITE_WORDS.search(LOCKING.sub(" ", value)):
            found.append(Violation("c", rel.as_posix(), line))
    return found


def scan(root: Path) -> list[Violation]:
    """Every violation of rules (a), (b) and (c) under ``root`` (a ``brain`` package)."""
    found: list[Violation] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        try:
            module = texts(path.read_bytes())
        except Unreadable as exc:
            found.append(Violation("texts", rel.as_posix(), exc.line))
            continue
        found += rule_a(rel, module) + rule_b(rel, module) + rule_c(rel, module)
    return sorted(set(found))


# ---- synthetic trees -----------------------------------------------------------------------


def tree_of(tmp_path: Path, rel: str, source: str | bytes) -> Path:
    """A ``brain`` tree holding one module at ``rel``."""
    root = tmp_path / "brain"
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(source.encode() if isinstance(source, str) else source)
    return root


def violations(tmp_path: Path, rel: str, source: str | bytes) -> list[Violation]:
    return scan(tree_of(tmp_path, rel, source))


def test_real_tree() -> None:
    assert (SRC / "permissions" / "collection_states.py").is_file()
    assert scan(SRC) == []
    for name in ("evaluator.py", "collection_states.py"):  # the scan sees the real column
        module = texts((SRC / "permissions" / name).read_bytes())
        assert any(COLUMN in value for _, value in module.folded), name


MODULE_FORMS = {
    "from-find": ("from brain.permissions.collection_states import find\n", 1),
    "from-list": ("from brain.permissions.collection_states import list_for_source\n", 1),
    "alias": (
        "from brain.permissions import collection_states as cs\n\n\n"
        "async def f(conn, c):\n    return await cs.retire(conn, c)\n",
        1,
    ),
    "import-module": (
        "import brain.permissions.collection_states\n\n\n"
        "async def f(conn, c):\n"
        "    return await brain.permissions.collection_states.reinstate(conn, c)\n",
        1,
    ),
    "star-module": ("from brain.permissions.collection_states import *\n", 1),
    "star-package": ("from brain.permissions import *\n", 1),
    "import-package": ("import brain.permissions\n", 1),
    "import-brain": ("import brain\n", 1),
    "from-brain": ("from brain import permissions\n", 1),
    "relative": ("from ..permissions import collection_states\n", 1),
    "dynamic": (
        "import importlib\n\nname = 'brain.' + PART\nmodule = importlib.import_module(name)\n",
        4,
    ),
    "dunder-import": ("module = __import__(name)\n", 1),
    "dynamic-literal": (
        "import importlib\n\n"
        'module = importlib.import_module("brain.permissions.collection_states")\n',
        3,
    ),
    "getattr": (
        "from brain.permissions import evaluator as module\n\n"
        'f = getattr(module, "collection_states")\n',
        3,
    ),
    "attrgetter": ('import operator\n\nget = operator.attrgetter("collection_states.find")\n', 3),
}
MODULE_CASES = [("api", key) for key in MODULE_FORMS]
MODULE_CASES[2] = ("search", "alias")
MODULE_CASES += [("core", "from-find"), ("relationships", "from-find")]


@pytest.mark.parametrize(
    ("package", "form"), MODULE_CASES, ids=[f"{p}-{f}" for p, f in MODULE_CASES]
)
def test_module_rule_fails_on(tmp_path: Path, package: str, form: str) -> None:
    source, line = MODULE_FORMS[form]
    found = violations(tmp_path, f"{package}/case.py", source)
    assert Violation("a", f"{package}/case.py", line) in found, found


@pytest.mark.parametrize("package", ["operations", "testing", "permissions"])
def test_module_rule_allows(tmp_path: Path, package: str) -> None:
    for n, (source, _) in enumerate(MODULE_FORMS.values()):
        assert violations(tmp_path / str(n), f"{package}/case.py", source) == []
    allowed = "from brain.permissions import evaluator\n"
    assert violations(tmp_path / "api", "api/case.py", allowed) == []


UPDATE = "UPDATE collections SET retired_at = NULL"
LITERAL_FORMS: dict[str, tuple[str, str | bytes, str]] = {
    # The raw text holds retired_at.
    "str": ("api/case.py", 'Q = "SELECT retired_at FROM collections"\n', "b"),
    "str-relationships": (
        "relationships/case.py",
        'Q = "SELECT retired_at FROM collections"\n',
        "b",
    ),
    "str-search": ("search/case.py", 'Q = "SELECT retired_at FROM collections"\n', "b"),
    "str-views": ("permissions/views.py", 'Q = "SELECT retired_at FROM collections"\n', "b"),
    "bytes": ("api/case.py", 'Q = b"SELECT retired_at FROM collections"\n', "b"),
    "comment": ("search/case.py", "# retired_at\nX = 1\n", "b"),
    "attribute": ("api/case.py", "def f(state):\n    return state.retired_at\n", "b"),
    "constant-operations": ("operations/case.py", 'Q = "retired_at"\n', "b"),
    # The raw text holds no retired_at; each spells UPDATE.
    "x5f": ("api/case.py", r'Q = "UPDATE collections SET retired\x5fat = NULL"' + "\n", "b"),
    "u005f": ("api/case.py", r'Q = "UPDATE collections SET retired\u005fat = NULL"' + "\n", "b"),
    "N": ("api/case.py", r'Q = "UPDATE collections SET retired\N{LOW LINE}at = NULL"' + "\n", "b"),
    "137": ("api/case.py", r'Q = "UPDATE collections SET retired\137at = NULL"' + "\n", "b"),
    "bytes-x5f": ("api/case.py", r'Q = b"UPDATE collections SET retired\x5fat = NULL"' + "\n", "b"),
    "implicit": ("api/case.py", 'Q = "UPDATE collections SET retired_" "at = NULL"\n', "b"),
    "plus": ("api/case.py", 'Q = "UPDATE collections SET retired_" + "at = NULL"\n', "b"),
    "plus-nonconstant": (
        "api/case.py",
        'Q = "UPDATE collections SET retired_" + f"{x}" + "at = NULL"\n',
        "b",
    ),
    "f-at": ("api/case.py", "Q = f\"UPDATE collections SET retired_{'at'} = NULL\"\n", "b"),
    "f-two": ("api/case.py", "Q = f\"{'retired_'}{'at'}\"\n", "b"),
    "f-nested": ("api/case.py", "Q = f\"{f'retired_'}{'at'}\"\n", "b"),
    "fullwidth-attribute": ("api/case.py", "X = row.\uff52etired_at\n", "b"),
    "dashed-name": (
        "api/case.py",
        "def retired\ufe4dat(): ...\n\n\nX = sql.Identifier(retired\ufe4dat.__name__)\n",
        "b",
    ),
    "fullwidth-comment": ("search/case.py", "# \uff52etired_at\nX = 1\n", "b"),
    "uff3f": ("api/case.py", r'Q = "UPDATE collections SET retired\uff3fat = NULL"' + "\n", "b"),
    "plus-f-operand": (
        "api/case.py",
        'Q = "UPDATE collections SET retired_" + f"at = NULL"\n',
        "b",
    ),
    # Read with its cookie the module names retired_at; read as UTF-8 it does not.
    "utf7": ("api/case.py", b"# coding: utf-7\nX = S.retired+AF8-at\n", "texts"),
    "utf7-ff": ("api/case.py", b"#!x\x0c#y\n# coding: utf-7\nX = S.retired+AF8-at\n", "texts"),
    "utf7-fs": ("api/case.py", b"#!x\x1c#y\n# coding: utf-7\nX = S.retired+AF8-at\n", "texts"),
    "utf7-ff-only": ("api/case.py", b"\x0c\n# coding: utf-7\nX = S.retired+AF8-at\n", "texts"),
    "utf7-cr": (
        "api/case.py",
        b"\r# coding: utf-7\rfrom typing import Any\r\r\r"
        b"def f(state: Any) -> Any:\r    return state.retired+AF8-at\r",
        "texts",
    ),
    "utf7-cr-lf": ("api/case.py", b"\r# coding: utf-7\nX = S.retired+AF8-at\n", "texts"),
    "utf7-crlf": ("api/case.py", b"\r\n# coding: utf-7\r\nX = S.retired+AF8-at\r\n", "texts"),
    "unparseable": ("api/case.py", "x = (\n", "texts"),
}


@pytest.mark.parametrize("form", list(LITERAL_FORMS))
def test_literal_rule_fails_on(tmp_path: Path, form: str) -> None:
    rel, source, rule = LITERAL_FORMS[form]
    found = violations(tmp_path, rel, source)
    assert any(v.rule == rule and v.path == rel for v in found), found


ATTRIBUTE_AND_COMMENT = "def f(state):\n    return state.retired_at  # retired_at\n"


@pytest.mark.parametrize("package", ["operations", "testing"])
def test_literal_rule_allows(tmp_path: Path, package: str) -> None:
    rel = f"{package}/case.py"
    for n, source in enumerate(
        [
            ATTRIBUTE_AND_COMMENT.encode(),
            b"\xef\xbb\xbf" + ATTRIBUTE_AND_COMMENT.encode(),
            b"# coding: utf_8\n" + ATTRIBUTE_AND_COMMENT.encode(),
        ]
    ):
        assert violations(tmp_path / str(n), rel, source) == [], n
    constant = 'Q = "SELECT retired_at FROM collections"\n'
    for rel in ("permissions/evaluator.py", "permissions/collection_states.py", "core/case.py"):
        assert violations(tmp_path / rel.replace("/", "-"), rel, constant) == [], rel


CORE_WRITES: dict[str, str | bytes] = {
    "plain": f'Q = "{UPDATE}"\n',
    "implicit": 'Q = "UPDATE collections " "SET retired_at = NULL"\n',
    "plus": 'Q = "UPDATE collections SET " + "retired_at = NULL"\n',
    "insert": (
        'Q = "INSERT INTO collections (source_id, external_id, name, retired_at) VALUES (1)"\n'
    ),
    "delete": 'Q = "DELETE FROM collections WHERE retired_at IS NOT NULL"\n',
    "lower": 'Q = "update collections set retired_at = null"\n',
    "f-table": 'Q = f"UPDATE {table} SET retired_at = NULL"\n',
    "bytes": f'Q = b"{UPDATE}"\n',
    "bytes-implicit": 'Q = b"UPDATE collections " b"SET retired_at = NULL"\n',
    "bytes-plus": 'Q = b"UPDATE collections SET " + b"retired_at = NULL"\n',
    "x5f": r'Q = "UPDATE collections SET retired\x5fat = NULL"' + "\n",
    "u005f": r'Q = "UPDATE collections SET retired\u005fat = NULL"' + "\n",
    "N": r'Q = "UPDATE collections SET retired\N{LOW LINE}at = NULL"' + "\n",
    "137": r'Q = "UPDATE collections SET retired\137at = NULL"' + "\n",
    "bytes-x5f": r'Q = b"UPDATE collections SET retired\x5fat = NULL"' + "\n",
    "split-implicit": 'Q = "UPDATE collections SET retired_" "at = NULL"\n',
    "split-plus": 'Q = "UPDATE collections SET retired_" + "at = NULL"\n',
    "plus-nonconstant": 'Q = "UPDATE collections SET retired_" + f"{x}" + "at = NULL"\n',
    "f-at": "Q = f\"UPDATE collections SET retired_{'at'} = NULL\"\n",
    "f-column": "Q = f\"UPDATE collections SET {'retired_at'} = NULL\"\n",
    "f-words": "Q = f\"{'UPDATE'} collections {'SET'} retired_at = NULL\"\n",
    "f-nested": "Q = f\"UPDATE collections SET {f'retired_at'} = NULL\"\n",
    "f-operand-right": 'Q = "UPDATE collections SET " + f"retired_at = NULL"\n',
    "f-operand-left": 'Q = f"UPDATE collections SET " + "retired_at = NULL"\n',
    "f-plus-inside": "Q = f\"{'UPDATE collections SET ' + f'retired_at = NULL'}\"\n",
    "lock-then-write": (
        'Q = "SELECT id FROM collections WHERE retired_at IS NULL FOR UPDATE; '
        'UPDATE collections SET retired_at = NULL"\n'
    ),
    # Read with its cookie (Python reads ``retired_at``); read as UTF-8 a backslash remains.
    "cr-unicode-escape": (
        b'\r#coding: unicode_escape\rQ = "UPDATE collections SET retired\\\\x5fat = NULL"\r'
    ),
}


@pytest.mark.parametrize("form", list(CORE_WRITES))
def test_core_write_rule_fails_on(tmp_path: Path, form: str) -> None:
    found = violations(tmp_path, "core/case.py", CORE_WRITES[form])
    rule = "texts" if form == "cr-unicode-escape" else "c"
    assert any(v.rule == rule for v in found), found


def test_core_write_rule_allows(tmp_path: Path) -> None:
    for n, source in enumerate(
        [
            'Q = "SELECT id FROM collections WHERE retired_at IS NULL"\n',
            'Q = b"SELECT id FROM collections WHERE retired_at IS NULL"\n',
            'Q = "SELECT a.id FROM assets a LEFT JOIN collections col ON col.id = a.collection_id '
            'WHERE col.retired_at IS NOT NULL"\n',
            'Q = "SELECT id FROM collections WHERE retired_at IS NULL FOR UPDATE"\n',
            'Q = b"SELECT id FROM collections WHERE retired_at IS NULL FOR NO KEY UPDATE"\n',
            'Q = "SELECT id FROM collections WHERE retired_at IS NULL FOR  \\n\\t UPDATE"\n',
        ]
    ):
        assert violations(tmp_path / str(n), "core/case.py", source) == [], source


BOMS = (b"", b"\xef\xbb\xbf")
FIRST_LINES = (b"", b"#!x", b"\x0c", b"#!x\x0c#y", b"#!x\x1c#y", b" \t\x0c")
SEPARATORS = (b"\n", b"\r\n", b"\r", b"\x0c", b"\x1c")
COOKIES = (
    b"# coding: utf-7",
    b"# -*- coding: utf-7 -*-",
    b"#coding: unicode_escape",
    b"# coding: utf-8",
    b"# coding: latin-1",
)
BODY = b"\nX = '+AF8-\\u005f\xc3\xa9'\n"


def test_encoding_reading_matches_python() -> None:
    accepted = refused = 0
    differ = []
    for bom, first, sep, cookie, order in itertools.product(
        BOMS, FIRST_LINES, SEPARATORS, COOKIES, (0, 1)
    ):
        head = first + sep + cookie if order == 0 else cookie + sep + first
        raw = bom + head + BODY
        try:
            _, tree = read_module(raw)
        except Unreadable:
            refused += 1
            continue
        accepted += 1
        try:  # Python's own reading of the bytes, cookie honoured; parsed only, never run
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                python = ast.dump(ast.parse(raw))
        except (SyntaxError, ValueError):
            differ.append(raw)  # Python cannot read a file the scan accepted: a mismatch
            continue
        if ast.dump(tree) != python:
            differ.append(raw)
    assert accepted + refused == 600
    assert accepted > 0
    assert refused > 0
    assert differ == [], differ[:5]
