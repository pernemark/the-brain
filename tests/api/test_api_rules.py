"""Static rules on ``src/brain/api`` (M10-1 criteria 6, 12 and 14; M12-10 criterion 9).

AST checks in the style of ``tests/test_architecture.py``: the modules are read as text and never
imported. Every rule also runs on synthetic modules, so a rule that cannot fail is caught; each
failure names the file and the line.

- Session state (criterion 6): no SQL that changes session state (no ``SET`` but ``SET
  TRANSACTION``, no ``set_config(``, ``RESET``, ``LISTEN``, ``PREPARE``, temporary tables, advisory
  locks or ``DISCARD``); nothing assigns or sets ``autocommit``, ``isolation_level``, ``read_only``,
  ``deferrable`` or ``prepare_threshold`` on a connection. One exception (M12-10 decision 8): the
  exact ``SET LOCAL statement_timeout = %d`` of the hold bound, in ``snapshot.py`` only.
- Storage (criterion 6): no ``ContextVar``, no caching decorator, no ``global``/``nonlocal``, no
  ``setattr``, no state on ``app.state``/``request.state`` but the two installed configurations, no
  class attribute written from code and no module-level container mutated. No instance keeps a
  table it mutates, except ``RateLimiter`` in ``rate_limiter.py`` and ``RequestMetrics`` in
  ``request_metrics.py`` (M12-10 decision 8), which hold only client keys, fixed labels and numbers.
- Mechanisms (criterion 12): no authentication mechanism is named.
- Boundaries (criterion 14): only ``run_reads.py`` and ``resolve`` in ``run_identity.py`` call a
  connection factory and nothing opens a connection itself; only ``snapshot.py`` opens or ends a
  transaction; ``run_context`` and ``resolve`` are referenced in ``run_identity.py`` only.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[2] / "src" / "brain" / "api"

SESSION_SQL = re.compile(
    r"\bSET\b(?!\s+TRANSACTION\b)|set_config\s*\(|\bRESET\b|\bLISTEN\b|\bPREPARE\b"
    r"|\bTEMP(ORARY)?\b|advisory|\bDISCARD\b",
    re.IGNORECASE,
)
TRANSACTION_SQL = re.compile(
    r"\b(BEGIN|START\s+TRANSACTION|COMMIT|ROLLBACK|SAVEPOINT|SET\s+TRANSACTION)\b",
    re.IGNORECASE,
)
# The whole of one string of one module, no statement: a part of an address at a Git host (M10-18).
NO_SQL = frozenset({("citation_policy.py", "/commit/")})
CONNECTION_ATTRIBUTES = frozenset(
    {"autocommit", "isolation_level", "read_only", "deferrable", "prepare_threshold"}
)
CONNECTION_SETTERS = frozenset({f"set_{name}" for name in CONNECTION_ATTRIBUTES})
TRANSACTION_CALLS = frozenset({"transaction", "commit", "rollback", "tpc_begin"})
CACHES = frozenset({"cache", "lru_cache", "cached_property", "alru_cache"})
MUTATORS = frozenset(
    {"append", "add", "update", "setdefault", "extend", "insert", "__setitem__", "appendleft"}
)
INSTALLED = frozenset({"run_identity", "run_reads"})
# M12-10 decision 8: the one session setting a run may change, only in snapshot.py, only as this
# exact text (a transaction-local bound, formatted from a checked integer).
ALLOWED_SESSION_SQL = {"snapshot.py": re.compile(r"SET LOCAL statement_timeout = %d")}
# M12-10 decision 8: the only classes whose instances keep containers they change. They hold
# client keys, labels from fixed sets and numbers (criterion 9 tests this).
# M10-21 decision 3: ``Turns`` holds the kind and name of a service identity and, for each waiting
# request, a future that gets one time. No asset, person, query, answer or decision.
STATEFUL = frozenset(
    {
        ("rate_limiter.py", "RateLimiter"),
        ("request_metrics.py", "RequestMetrics"),
        ("walk_turns.py", "Turns"),
    }
)
INSTANCE_MUTATORS = MUTATORS | {"move_to_end", "pop", "popitem", "clear", "remove", "discard"}
MECHANISMS = re.compile(r"jwt|jose|oidc|oauth|saml|cookie|session|ldap|kerberos", re.IGNORECASE)
RUN_ONLY_NAMES = frozenset({"run_context", "resolve"})


def _docstrings(tree: ast.Module) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


def _strings(tree: ast.Module) -> Iterator[tuple[int, str]]:
    docstrings = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and id(node) not in docstrings:
            if isinstance(node.value, str):
                yield node.lineno, node.value
            elif isinstance(node.value, bytes):
                yield node.lineno, node.value.decode("utf-8", "replace")


def _targets(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, ast.Assign):
        return list(node.targets)
    if isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        return [node.target]
    return []


def _label(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _called(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _allowed_sql(name: str, text: str) -> bool:
    allowed = ALLOWED_SESSION_SQL.get(name)
    return allowed is not None and allowed.fullmatch(text) is not None


def session_state(name: str, source: str) -> list[str]:
    tree = ast.parse(source)
    found = [
        f"{name}:{line}: SQL that changes session state"
        for line, text in _strings(tree)
        if SESSION_SQL.search(text) and not _allowed_sql(name, text)
    ]
    for node in ast.walk(tree):
        for target in _targets(node):
            if isinstance(target, ast.Attribute) and target.attr in CONNECTION_ATTRIBUTES:
                found.append(f"{name}:{target.lineno}: assigns .{target.attr}")
        if isinstance(node, ast.Call) and _called(node) in CONNECTION_SETTERS:
            found.append(f"{name}:{node.lineno}: calls {_called(node)}")
    return found


def _module_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        for target in _targets(node):
            if isinstance(target, ast.Name):
                names.add(target.id)
    return names


def _on_self(node: ast.expr) -> bool:
    """Whether ``node`` is ``self.<attr>`` or something reached from it."""
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
        if isinstance(node, ast.Name) and node.id == "self":
            return True
    return False


def instance_state(name: str, tree: ast.Module) -> list[str]:
    """Containers held by an instance and changed by its methods, outside :data:`STATEFUL`."""
    found: list[str] = []
    for cls in ast.walk(tree):
        if not isinstance(cls, ast.ClassDef) or (name, cls.name) in STATEFUL:
            continue
        for node in ast.walk(cls):
            targets = list(node.targets) if isinstance(node, ast.Delete) else _targets(node)
            for target in targets:
                if isinstance(target, ast.Subscript) and _on_self(target):
                    found.append(f"{name}:{target.lineno}: {cls.name} changes its own container")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in INSTANCE_MUTATORS
                and _on_self(node.func)
            ):
                found.append(f"{name}:{node.lineno}: {cls.name} changes its own container")
    return found


def storage(name: str, source: str) -> list[str]:
    tree = ast.parse(source)
    found: list[str] = instance_state(name, tree)
    module_names = _module_names(tree)
    classes = {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            found.append(f"{name}:{line}: global or nonlocal")
        elif _label(node) == "ContextVar":
            found.append(f"{name}:{line}: ContextVar")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                label = (
                    target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
                )
                if label in CACHES:
                    found.append(f"{name}:{line}: caching decorator {label}")
        elif isinstance(node, ast.Call):
            called = _called(node)
            if called == "setattr":
                found.append(f"{name}:{line}: setattr")
            func = node.func
            if (
                called in MUTATORS
                and isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id in module_names
            ):
                found.append(f"{name}:{line}: mutates the module-level {func.value.id}")
        for target in _targets(node):
            if isinstance(target, ast.Attribute):
                owner = target.value
                if isinstance(owner, ast.Attribute) and owner.attr == "state":
                    if target.attr not in INSTALLED:
                        found.append(f"{name}:{line}: stores .state.{target.attr}")
                elif isinstance(owner, ast.Name) and owner.id in classes | {"cls"}:
                    found.append(f"{name}:{line}: writes a class attribute")
                elif isinstance(owner, ast.Name) and owner.id in module_names:
                    found.append(f"{name}:{line}: writes on the module-level {owner.id}")
            if (
                isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Name)
                and target.value.id in module_names
            ):
                found.append(f"{name}:{line}: writes into the module-level {target.value.id}")
    return found


def mechanisms(name: str, source: str) -> list[str]:
    tree = ast.parse(source)
    found = [
        f"{name}:{line}: names a mechanism"
        for line, text in _strings(tree)
        if MECHANISMS.search(text)
    ]
    for node in ast.walk(tree):
        label = ""
        if isinstance(node, ast.Name):
            label = node.id
        elif isinstance(node, ast.Attribute):
            label = node.attr
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.alias)):
            label = node.name
        if label and MECHANISMS.search(label):
            found.append(f"{name}:{getattr(node, 'lineno', 0)}: names a mechanism")
    return found


def _functions(tree: ast.Module) -> Iterator[tuple[str, ast.AST]]:
    """Each node with the name of the outermost function it is in ("" at module level)."""
    for top in tree.body:
        owner = top.name if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)) else ""
        for node in ast.walk(top):
            yield owner, node


def boundaries(modules: Mapping[str, str]) -> list[str]:
    found: list[str] = []
    for name, source in modules.items():
        tree = ast.parse(source)
        for owner, node in _functions(tree):
            line = getattr(node, "lineno", 0)
            if isinstance(node, ast.Call):
                called = _called(node)
                if called == "connections":
                    allowed = name == "run_reads.py" or (
                        name == "run_identity.py" and owner == "resolve"
                    )
                    if not allowed:
                        found.append(f"{name}:{line}: calls a connection factory")
                if called == "connect":
                    found.append(f"{name}:{line}: opens a connection")
                if called in TRANSACTION_CALLS and name != "snapshot.py":
                    found.append(f"{name}:{line}: calls {called}")
            label = ""
            if isinstance(node, ast.Name):
                label = node.id
            elif isinstance(node, ast.Attribute):
                label = node.attr
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                label = node.name
            elif isinstance(node, ast.alias):
                label = node.asname or node.name
            if label in RUN_ONLY_NAMES and name != "run_identity.py":
                found.append(f"{name}:{line}: references {label}")
        if name != "snapshot.py":
            for line, text in _strings(tree):
                if TRANSACTION_SQL.search(text) and (name, text) not in NO_SQL:
                    found.append(f"{name}:{line}: transaction SQL")
    return found


def api_sources() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(API_ROOT.rglob("*.py"))}


def test_the_new_modules_are_scanned() -> None:
    names = set(api_sources())
    assert {"refusals.py", "snapshot.py", "run_reads.py", "run_identity.py", "app.py"} <= names


@pytest.mark.parametrize("name", sorted(api_sources()))
def test_api_modules_keep_no_session_state_and_store_no_caller(name: str) -> None:
    source = api_sources()[name]
    assert session_state(name, source) == []
    assert storage(name, source) == []
    assert mechanisms(name, source) == []


def test_api_boundaries_hold() -> None:
    assert boundaries(api_sources()) == []


def test_api_modules_stay_small_and_run_headers_pure() -> None:
    for name, source in api_sources().items():
        assert len(source.splitlines()) < 300, name
    tree = ast.parse(api_sources()["run_headers.py"])
    imported = {
        root
        for node in ast.walk(tree)
        for root in (
            [alias.name.split(".")[0] for alias in node.names]
            if isinstance(node, ast.Import)
            else [(node.module or "").split(".")[0]]
            if isinstance(node, ast.ImportFrom)
            else []
        )
    }
    assert imported <= {"__future__", "re", "typing", "uuid"}


SESSION_BAD = {
    "set_config": (
        "def f(c):\n    return c.execute(\"SELECT set_config('brain.subject', 'x', false)\")\n"
    ),
    "set role": "Q = b'SET ROLE reader'\n",
    "set session": "Q = 'set session characteristics as transaction read only'\n",
    "set local": "Q = 'SET LOCAL statement_timeout = 1'\n",
    "reset": "Q = 'RESET ALL'\n",
    "listen": "Q = 'LISTEN changes'\n",
    "prepare": "Q = 'PREPARE p AS SELECT 1'\n",
    "temp": "Q = 'CREATE TEMP TABLE t (x int)'\n",
    "temporary": "Q = 'CREATE TEMPORARY TABLE t (x int)'\n",
    "advisory": "Q = 'SELECT pg_advisory_lock(1)'\n",
    "discard": "Q = 'DISCARD ALL'\n",
    "f-string": "def f(x):\n    return f'SET search_path = {x}'\n",
    "set local timeout elsewhere": "Q = b'SET LOCAL statement_timeout = %d'\n",
    "autocommit": "def f(c):\n    c.autocommit = True\n",
    "isolation": "def f(c, v):\n    c.isolation_level = v\n",
    "read_only": "def f(c):\n    c.read_only = True\n",
    "prepare_threshold": "def f(c):\n    c.prepare_threshold = None\n",
    "set_autocommit": "async def f(c):\n    await c.set_autocommit(True)\n",
    "set_read_only": "async def f(c):\n    await c.set_read_only(True)\n",
}

STORAGE_BAD = {
    "app.state": "def f(app, ctx):\n    app.state.last = ctx\n",
    "request.state": "def f(request, ctx):\n    request.state.run = ctx\n",
    "contextvar": "from contextvars import ContextVar\nRUN = ContextVar('run')\n",
    "contextvar attribute": "import contextvars\nRUN = contextvars.ContextVar('run')\n",
    "lru_cache": "import functools\n@functools.lru_cache\ndef f(t):\n    return t\n",
    "cache": "from functools import cache\n@cache\ndef f(t):\n    return t\n",
    "global": "LAST = None\ndef f(ctx):\n    global LAST\n    LAST = ctx\n",
    "module list": "SEEN = []\ndef f(ctx):\n    SEEN.append(ctx)\n",
    "module dict": "SEEN = {}\ndef f(t, ctx):\n    SEEN[t] = ctx\n",
    "class attribute": "class R:\n    last = None\ndef f(ctx):\n    R.last = ctx\n",
    "setattr": "def f(conn, ctx):\n    setattr(conn, 'brain_run', ctx)\n",
    "new app.state attribute": "def f(app, m):\n    app.state.metrics = m\n",
    "instance dict": (
        "class Seen:\n    def __init__(self):\n        self._by = {}\n"
        "    def put(self, k, v):\n        self._by[k] = v\n"
    ),
    "instance list": (
        "class Seen:\n    def __init__(self):\n        self._all = []\n"
        "    def put(self, v):\n        self._all.append(v)\n"
    ),
    "nested instance dict": (
        "class Seen:\n    def put(self, k, v):\n        self.by.kind[k] = v\n"
    ),
    "instance augmented": ("class Seen:\n    def put(self, k):\n        self._n[k] += 1\n"),
}

# The exemption names a file and a class: the same class elsewhere, or another class in the same
# file, is still caught (M12-10 criterion 9).
_LIMITER_LIKE = (
    "class RateLimiter:\n    def __init__(self):\n        self._table = {}\n"
    "    def admit(self, k, v):\n        self._table[k] = v\n"
)
_METRICS_LIKE = (
    "class Other:\n    def __init__(self):\n        self._c = {}\n"
    "    def count(self, k):\n        self._c.setdefault(k, 0)\n"
)
STORAGE_EXEMPTION_BAD = {
    "limiter class in another module": ("run_identity.py", _LIMITER_LIKE),
    "another class in rate_limiter.py": ("rate_limiter.py", _METRICS_LIKE),
    "another class in request_metrics.py": ("request_metrics.py", _METRICS_LIKE),
}

MECHANISM_BAD = {
    "jwt": "import jwt\n",
    "oidc": "def oidc_login():\n    pass\n",
    "cookie": "def f(request):\n    return request.cookies\n",
    "session": "Q = 'session'\n",
}

_FACTORY = "async def {}(config):\n    async with config.connections() as c:\n        return c\n"
_CONNECT = "async def f(psycopg):\n    return await psycopg.AsyncConnection.connect('')\n"

BOUNDARY_BAD = {
    "factory in app": {"app.py": _FACTORY.format("f")},
    "factory outside resolve": {"run_identity.py": _FACTORY.format("scope_in")},
    "connect": {"run_reads.py": _CONNECT},
    "transaction": {
        "run_reads.py": "async def f(c):\n    async with c.transaction():\n        pass\n"
    },
    "commit": {"run_identity.py": "async def f(c):\n    await c.commit()\n"},
    "begin sql": {"run_reads.py": "Q = 'BEGIN'\n"},
    "commit sql beside the address": {"citation_policy.py": "Q = 'COMMIT'\n"},
    "more than the address": {"citation_policy.py": "Q = '/commit/;COMMIT'\n"},
    "the address in another module": {"read_route.py": "Q = '/commit/'\n"},
    "isolation sql": {"app.py": "Q = 'SET TRANSACTION ISOLATION LEVEL READ COMMITTED'\n"},
    "run_context used": {"app.py": "from brain.api.run_identity import run_context\n"},
    "resolve used": {"run_reads.py": "def f(run_identity):\n    return run_identity.resolve\n"},
}

GOOD = {
    "set transaction": "Q = b'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'\n",
    "settings": "Q = \"SELECT current_setting('transaction_isolation')\"\n",
    "docstring": '"""Never SET ROLE, never a TEMP table, never a session."""\n',
    "instance attribute": "class P:\n    def __init__(self, d):\n        self._database = d\n",
    "installed": "def f(app, c):\n    app.state.run_identity = c\n    app.state.run_reads = c\n",
    "local list": "def f(ctx):\n    seen = []\n    seen.append(ctx)\n    return seen\n",
}


# M12-10 criterion 9: the narrowed rule still refuses everything but the one exact text in
# snapshot.py.
SNAPSHOT_SQL_BAD = {
    "set local work_mem": ("snapshot.py", "Q = b'SET LOCAL work_mem = %d'\n"),
    "set statement_timeout": ("snapshot.py", "Q = b'SET statement_timeout = %d'\n"),
    "set session statement_timeout": (
        "snapshot.py",
        "Q = b'SET SESSION statement_timeout = %d'\n",
    ),
    "set local timeout with more": (
        "snapshot.py",
        "Q = b'SET LOCAL statement_timeout = %d; SET ROLE x'\n",
    ),
    "set local timeout from text": ("snapshot.py", "Q = 'SET LOCAL statement_timeout = %s'\n"),
    "set_config in snapshot": ("snapshot.py", "Q = \"SELECT set_config('statement_timeout')\"\n"),
    "set local timeout in run_reads": (
        "run_reads.py",
        "Q = b'SET LOCAL statement_timeout = %d'\n",
    ),
}


@pytest.mark.parametrize(("name", "source"), SNAPSHOT_SQL_BAD.values(), ids=list(SNAPSHOT_SQL_BAD))
def test_the_narrowed_session_rule_refuses_everything_else(name: str, source: str) -> None:
    assert session_state(name, source)


def test_the_bound_is_allowed_in_snapshot_only() -> None:
    allowed = "Q = b'SET LOCAL statement_timeout = %d'\n"
    assert session_state("snapshot.py", allowed) == []
    assert session_state("run_identity.py", allowed)


@pytest.mark.parametrize(
    ("name", "source"), STORAGE_EXEMPTION_BAD.values(), ids=list(STORAGE_EXEMPTION_BAD)
)
def test_the_storage_exemption_is_one_class_in_one_module(name: str, source: str) -> None:
    assert storage(name, source)


def test_the_exempt_classes_may_keep_their_tables() -> None:
    limiter = _LIMITER_LIKE
    metrics = _LIMITER_LIKE.replace("RateLimiter", "RequestMetrics")
    assert storage("rate_limiter.py", limiter) == []
    assert storage("request_metrics.py", metrics) == []


@pytest.mark.parametrize("source", SESSION_BAD.values(), ids=list(SESSION_BAD))
def test_synthetic_session_state_is_caught(source: str) -> None:
    found = session_state("bad.py", source)
    assert found
    assert found[0].startswith("bad.py:")


@pytest.mark.parametrize("source", STORAGE_BAD.values(), ids=list(STORAGE_BAD))
def test_synthetic_storage_is_caught(source: str) -> None:
    assert storage("bad.py", source)


@pytest.mark.parametrize("source", MECHANISM_BAD.values(), ids=list(MECHANISM_BAD))
def test_synthetic_mechanisms_are_caught(source: str) -> None:
    assert mechanisms("bad.py", source)


@pytest.mark.parametrize("modules", BOUNDARY_BAD.values(), ids=list(BOUNDARY_BAD))
def test_synthetic_boundary_breaks_are_caught(modules: dict[str, str]) -> None:
    assert boundaries(modules)


@pytest.mark.parametrize("source", GOOD.values(), ids=list(GOOD))
def test_synthetic_allowed_code_passes(source: str) -> None:
    assert session_state("good.py", source) == []
    assert storage("good.py", source) == []
    assert mechanisms("good.py", source) == []


def test_the_factory_is_allowed_in_resolve_and_run_reads_only() -> None:
    call = "async def {}(config):\n    async with config.connections() as c:\n        return c\n"
    assert boundaries({"run_identity.py": call.format("resolve")}) == []
    assert boundaries({"run_reads.py": call.format("read_in_run")}) == []
    assert boundaries({"snapshot.py": "async def f(c):\n    await c.rollback()\n"}) == []
