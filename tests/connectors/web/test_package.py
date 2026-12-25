"""Criterion 1: the package holds only pure modules, imports little and registers nothing."""

import ast
import builtins
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import NoReturn

import pytest

import brain.connectors.web as web_package
from brain.connectors.web import connector as connector_module

PACKAGE_DIR = Path(web_package.__file__ or "").parent
MODULES = sorted(p for p in PACKAGE_DIR.glob("*.py") if p.name != "__init__.py")
ASYNC_MODULES = (
    "polite_fetch.py",
    "site_rules.py",
    "sitemaps.py",
    "crawl.py",
    "connector.py",
    "discovery.py",
    "known_pages.py",
    "page_read.py",
    "room.py",
    "turns.py",
)


def test_modules_are_pure() -> None:
    assert MODULES, "the package holds modules"
    for path in MODULES:
        assert path.name.endswith(("_policy.py", "_calc.py")) or path.name in ASYNC_MODULES, (
            path.name
        )
    init = ast.parse((PACKAGE_DIR / "__init__.py").read_text(encoding="utf-8"))
    assert len(init.body) == 1
    node = init.body[0]
    assert isinstance(node, ast.Expr)
    assert isinstance(node.value, ast.Constant)
    assert isinstance(node.value.value, str)


def test_no_subpackages_or_other_files() -> None:
    assert not [p for p in PACKAGE_DIR.iterdir() if p.is_dir() and p.name != "__pycache__"]


def test_connectors_is_a_namespace_package() -> None:
    """Decision 1: no ``__init__.py`` directly in ``src/brain/connectors``.

    The tests directory is a regular package since M04-13 (``test_architecture.py`` guards it).
    """
    assert not (PACKAGE_DIR.parent / "__init__.py").exists()


def _imported(path: Path) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "absolute imports only"
            base = node.module or ""
            names += [base] + [f"{base}.{alias.name}" for alias in node.names]
    return names


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_imports_are_stdlib_connector_api_or_own_package(path: Path) -> None:
    for name in _imported(path):
        top = name.split(".")[0]
        assert top != "urllib", f"{path.name} imports urllib"
        if top == "defusedxml":
            assert name.startswith("defusedxml.ElementTree") or name == "defusedxml", name
            continue
        if top == "brain":
            assert name in {"brain.core", "brain.core.connector_api"} or name.startswith(
                "brain.connectors.web"
            ), f"{path.name} imports {name}"
        else:
            assert top in sys.stdlib_module_names or top == "__future__", f"{path.name}: {name}"


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_text_ok_is_called_through_the_module(path: Path) -> None:
    """Rule 18: never ``from ... import text_ok`` and never an inline copy of the predicate."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            assert "text_ok" not in [alias.name for alias in node.names]
        if isinstance(node, ast.FunctionDef):
            assert node.name != "text_ok"


def _fetcher_attributes(path: Path) -> list[ast.Attribute]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "fetcher"]


def test_async_modules_reach_the_network_only_through_the_fetcher() -> None:
    """Only ``PoliteFetcher`` touches ``<source>.fetcher``, and only to call ``get``."""
    for name in ASYNC_MODULES:
        path = PACKAGE_DIR / name
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found = _fetcher_attributes(path)
        if name != "polite_fetch.py":
            assert not found, name
            continue
        fetcher_calls = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Attribute)
            and n.func.value.attr == "fetcher"
        ]
        assert [c.func.attr for c in fetcher_calls if isinstance(c.func, ast.Attribute)] == ["get"]
        owners = [
            c.name
            for c in ast.walk(tree)
            if isinstance(c, ast.ClassDef) and fetcher_calls[0] in ast.walk(c)
        ]
        assert owners == ["PoliteFetcher"]


def test_the_crawl_reaches_the_network_only_through_polite_fetcher_get() -> None:
    """M04-4 criterion 1: none of these modules makes a ``fetcher``
    call; the only network call among them is ``<site>.polite.get`` in ``page_read.py``."""
    calls: dict[str, list[str]] = {}
    for name in ("crawl.py", "connector.py", "discovery.py", "known_pages.py", "page_read.py"):
        path = PACKAGE_DIR / name
        assert not _fetcher_attributes(path), name
        tree = ast.parse(path.read_text(encoding="utf-8"))
        calls[name] = [
            n.func.attr
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Attribute)
            and n.func.value.attr == "polite"
        ]
    assert calls == {
        "crawl.py": [],
        "connector.py": [],
        "discovery.py": [],
        "known_pages.py": ["given_up", "backoffs", "given_up"],  # the state of a host, no request
        "page_read.py": ["get", "get"],  # the second one without redirects (M12-48)
    }


def test_no_credentials() -> None:
    """M04-4 criterion 1: no module names ``Credential``, ``secret`` or ``secrets``."""
    banned = {"Credential", "secret", "secrets"}
    for path in MODULES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in banned, (path.name, node.attr)
            if isinstance(node, ast.Name):
                assert node.id not in banned, (path.name, node.id)
            if isinstance(node, ast.alias):
                assert node.name.split(".")[-1] not in banned, (path.name, node.name)
            if isinstance(node, ast.keyword):
                assert node.arg not in {"credential", "secret"}, (path.name, node.arg)


def test_html_parser_logging_and_lxml() -> None:
    for path in MODULES:
        for name in _imported(path):
            if name.startswith("html.parser") or name == "html.HTMLParser":
                assert path.name == "html_policy.py", path.name
            assert not name.startswith("lxml"), (path.name, name)
            if name.startswith("logging"):  # one warning with a number each (M12-53, M12-77)
                assert path.name in {"known_pages.py", "discovery.py"}, path.name


def test_xml_and_gzip_come_only_from_the_safe_modules() -> None:
    for path in MODULES:
        for name in _imported(path):
            assert not name.startswith(("xml", "gzip", "urllib")), (path.name, name)
            if name.startswith("defusedxml"):
                assert path.name == "sitemap_policy.py"
                assert name in {"defusedxml", "defusedxml.ElementTree"}, name


def test_importing_registers_nothing() -> None:
    """Importing every module in a fresh interpreter registers nothing and prints nothing."""
    code = (
        "import importlib, sys\n"
        "from brain.core import connector_api\n"
        "before = connector_api.registered_types()\n"
        "for name in sys.argv[1:]:\n"
        "    importlib.import_module('brain.connectors.web.' + name)\n"
        "assert connector_api.registered_types() == before\n"
        "print('ok')\n"
    )
    names = [path.stem for path in MODULES]
    done = subprocess.run(
        [sys.executable, "-I", "-c", code, *names], capture_output=True, text=True, check=False
    )
    assert (done.returncode, done.stdout.strip(), done.stderr) == (0, "ok", "")
    for path in MODULES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = getattr(node, "attr", None) or getattr(node, "id", None) or ""
            assert name != "register", path.name
            if isinstance(node, ast.FunctionDef) and node.name.endswith("factory"):
                assert (path.name, node.name) == ("connector.py", "factory")


def test_connector_type_constant() -> None:
    assert connector_module.CONNECTOR_TYPE == "web"
    assert type(connector_module.CONNECTOR_TYPE) is str
    assert connector_module.factory().connector_type == connector_module.CONNECTOR_TYPE


def test_factory_returns_a_new_connector_per_call() -> None:
    first, second = connector_module.factory(), connector_module.factory()
    assert type(first) is connector_module.WebConnector
    assert type(second) is connector_module.WebConnector
    assert first is not second


def test_factory_does_no_io(monkeypatch: pytest.MonkeyPatch) -> None:
    """Calling the factory opens no socket, file or thread."""

    def refuse(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("the factory did I/O")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(builtins, "open", refuse)
    monkeypatch.setattr(os, "open", refuse)
    monkeypatch.setattr(threading.Thread, "start", refuse)
    assert connector_module.factory().connector_type == "web"
