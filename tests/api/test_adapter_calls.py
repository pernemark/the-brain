"""``brain.api`` reaches identity adapters only through the guards (M03-3 amendment M02-9 1) and
decides nothing about visibility itself (criterion 9).

An AST check in the style of ``tests/test_architecture.py``: it reads ``src/brain/api`` as text and
never imports it. Every rule is also run on synthetic modules, so a rule that cannot fail is caught.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[2] / "src" / "brain" / "api"
IDENTITY = "brain.core.identity"
GUARD = "authenticate"
ADAPTER_METHODS = frozenset({"principals_for", GUARD})
# Building scopes or deciding visibility belongs to brain.permissions (ADR 0003 rule 2).
# The one wrapper that stands in for an adapter (``brain.api.auth_outcome``).
OBSERVER = ("auth_outcome.py", "Observer")
DECIDERS = frozenset({"decide", "visible", "Entitlement", "EffectiveScope", "permission_policy"})


def _resolve(package: str, level: int, module: str | None) -> str:
    if level == 0:
        return module or ""
    parts = package.split(".")
    base = ".".join(parts[: len(parts) - (level - 1)])
    return base + ("." + module if module else "")


def _dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _dotted(node.value)
        return None if inner is None else f"{inner}.{node.attr}"
    return None


def _docstrings(tree: ast.Module) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


def _observer_nodes(name: str, tree: ast.Module) -> set[int]:
    """The two nodes the outcome observer may hold (M12-10 decision 5): its own ``authenticate``
    method, handed to the guard in place of the adapter, and the one ``self._adapter.authenticate``
    in it. Only in :data:`OBSERVER`'s module and class."""
    allowed: set[int] = set()
    if name != OBSERVER[0]:
        return allowed
    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef) or cls.name != OBSERVER[1]:
            continue
        for method in cls.body:
            if isinstance(method, ast.AsyncFunctionDef) and method.name == GUARD:
                allowed.add(id(method))
                allowed |= {
                    id(node)
                    for node in ast.walk(method)
                    if isinstance(node, ast.Attribute)
                    and node.attr == GUARD
                    and _dotted(node.value) == "self._adapter"
                }
    return allowed


def violations(source: str, package: str = "brain.api", name: str = "") -> list[str]:
    """Each forbidden use in ``source`` (the module ``name``), as ``<line>: <what>``."""
    tree = ast.parse(source)
    observer = _observer_nodes(name, tree)
    guards: set[str] = set()  # local names bound to brain.core.identity.authenticate
    modules: set[str] = {IDENTITY}  # dotted names that refer to the module brain.core.identity
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = _resolve(package, node.level, node.module)
            for alias in node.names:
                full = f"{base}.{alias.name}"
                local = alias.asname or alias.name
                if full == f"{IDENTITY}.{GUARD}":
                    guards.add(local)
                elif full == IDENTITY:
                    modules.add(local)
                elif alias.name == GUARD or local == GUARD:
                    found.append(f"{node.lineno}: {GUARD} imported from elsewhere")
                if alias.name in DECIDERS - {"Entitlement", "EffectiveScope"}:
                    found.append(f"{node.lineno}: imports {alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == IDENTITY and alias.asname:
                    modules.add(alias.asname)
    docstrings = _docstrings(tree)
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if id(node) in observer:
            continue
        if isinstance(node, ast.Attribute) and node.attr in ADAPTER_METHODS:
            if not (node.attr == GUARD and _dotted(node.value) in modules):
                found.append(f"{line}: attribute .{node.attr} on an adapter")
        elif isinstance(node, ast.Name) and node.id in ADAPTER_METHODS | guards:
            if node.id not in guards:
                found.append(f"{line}: name {node.id} is not the guard")
            elif not isinstance(node.ctx, ast.Load):
                found.append(f"{line}: the guard name {node.id} is rebound")
        elif isinstance(node, ast.arg) and node.arg in ADAPTER_METHODS | guards:
            found.append(f"{line}: parameter {node.arg} shadows the guard")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in ADAPTER_METHODS | guards:
                found.append(f"{line}: definition {node.name} shadows the guard")
        elif isinstance(node, ast.Constant) and node.value in ADAPTER_METHODS:
            if id(node) not in docstrings:
                found.append(f"{line}: the string {node.value!r} names an adapter method")
        elif isinstance(node, ast.Call):
            called = _dotted(node.func) or ""
            if called.rpartition(".")[2] in DECIDERS:
                found.append(f"{line}: calls {called}")
    return found


def api_modules() -> list[Path]:
    return sorted(API_ROOT.rglob("*.py"))


def test_the_api_package_is_scanned() -> None:
    names = {path.name for path in api_modules()}
    assert {
        "app.py",
        "refusals.py",
        "run_headers.py",
        "run_identity.py",
        "run_reads.py",
        "snapshot.py",
    } <= names


@pytest.mark.parametrize("path", api_modules(), ids=lambda path: path.name)
def test_api_modules_use_only_the_guards(path: Path) -> None:
    assert violations(path.read_text(encoding="utf-8"), name=path.name) == []


_OBSERVER = (
    "class Observer:\n"
    "    async def authenticate(self, credentials):\n"
    "        return await self._adapter.authenticate(credentials)\n"
)
OBSERVER_BAD = {
    "observer in another module": ("run_identity.py", _OBSERVER),
    "another class": ("auth_outcome.py", _OBSERVER.replace("Observer", "Spy")),
    "another adapter": ("auth_outcome.py", _OBSERVER.replace("self._adapter", "self._other")),
    "principals_for": (
        "auth_outcome.py",
        _OBSERVER
        + "    async def m(self, i):\n        return await self._adapter.principals_for(i)\n",
    ),
    "a second call elsewhere": (
        "auth_outcome.py",
        _OBSERVER
        + "    async def again(self, c):\n        return await self._adapter.authenticate(c)\n",
    ),
    "a module-level call": (
        "auth_outcome.py",
        _OBSERVER + "async def f(a, c):\n    return await a.authenticate(c)\n",
    ),
}


def test_the_observer_is_allowed_in_its_module_only() -> None:
    assert violations(_OBSERVER, name="auth_outcome.py") == []


@pytest.mark.parametrize(("name", "source"), OBSERVER_BAD.values(), ids=list(OBSERVER_BAD))
def test_the_observer_exemption_is_narrow(name: str, source: str) -> None:
    assert violations(source, name=name)


def test_run_identity_calls_the_guards() -> None:
    # Phase two (the entitlements and the scope) moved to run_scope_in.py (M12-10 decision 9).
    called: set[str | None] = set()
    for name in ("run_identity.py", "run_scope_in.py"):
        tree = ast.parse((API_ROOT / name).read_text(encoding="utf-8"))
        called |= {_dotted(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    assert {"authenticate", "map_principals", "intersect"} <= called
    assert {"evaluator.user_entitlement", "evaluator.service_entitlement"} <= called


BAD = {
    "direct principals_for": "async def f(p, i):\n    return await p.principals_for(i)\n",
    "direct authenticate": "async def f(a, c):\n    return await a.authenticate(c)\n",
    "bound method": "def f(a):\n    g = a.authenticate\n    return g\n",
    "getattr": "def f(a):\n    return getattr(a, 'principals_for')\n",
    "getattr authenticate": "def f(a):\n    return getattr(a, 'authenticate')\n",
    "other authenticate": "from brain.testing.fake_identity import authenticate\n",
    "bare name": "async def f(c):\n    return await authenticate(c)\n",
    "rebound guard": ("from brain.core.identity import authenticate\nauthenticate = object()\n"),
    "aliased then shadowed": (
        "from brain.core.identity import authenticate as auth\ndef f(auth):\n    return auth\n"
    ),
    "local def": "async def authenticate(c):\n    return c\n",
    "method def": "class A:\n    async def principals_for(self, i):\n        return i\n",
    "wrong module attribute": (
        "from brain.testing import fake_identity\n"
        "async def f(a, c):\n    return await fake_identity.authenticate(a, c)\n"
    ),
    "decides": "from brain.permissions.evaluator import visible\n",
    "calls decide": "def f(m, s):\n    return m.decide(s)\n",
    "builds a scope": "def f(s, p):\n    return EffectiveScope(s, p, narrowed=False)\n",
    "builds an entitlement": "def f(s, p):\n    return scope_policy.Entitlement(s, p)\n",
}

GOOD = {
    "the guard": (
        "from brain.core.identity import authenticate\n"
        "async def f(a, c):\n    return await authenticate(a, c)\n"
    ),
    "aliased guard": (
        "from brain.core.identity import authenticate as auth\n"
        "async def f(a, c):\n    return await auth(a, c)\n"
    ),
    "module attribute": (
        "from brain.core import identity\n"
        "async def f(a, c):\n    return await identity.authenticate(a, c)\n"
    ),
    "relative-free dotted": (
        "import brain.core.identity\n"
        "async def f(a, c):\n    return await brain.core.identity.authenticate(a, c)\n"
    ),
    "map_principals": (
        "from brain.core.identity import map_principals\n"
        "async def f(p, i):\n    return await map_principals(p, i)\n"
    ),
    "docstring": '"""Calls authenticate."""\n',
    "intersect": "from brain.permissions.scope_policy import intersect\n",
}


@pytest.mark.parametrize("source", BAD.values(), ids=list(BAD))
def test_synthetic_violations_are_caught(source: str) -> None:
    assert violations(source)


@pytest.mark.parametrize("source", GOOD.values(), ids=list(GOOD))
def test_synthetic_allowed_uses_pass(source: str) -> None:
    assert violations(source) == []


def test_relative_import_of_the_guard_resolves() -> None:
    source = (
        "from ..core.identity import authenticate\n"
        "async def f(a, c):\n    return await authenticate(a, c)\n"
    )
    assert violations(source, package="brain.api") == []
    assert violations(source, package="brain.api.sub")
