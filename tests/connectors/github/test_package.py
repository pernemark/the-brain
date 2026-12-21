"""M05-1 criterion 1 and M05-2 criterion 11: package, purity and interface of
``brain.connectors.github``."""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import pytest

import brain.connectors.github as github

PACKAGE = Path(github.__file__).resolve().parent
OWN = "brain.connectors.github"
CONNECTOR_API = "brain.core.connector_api"
# Standard library modules the pure rule modules may use: none does I/O (``json`` decodes bytes
# already read, M05-2 decision 7).
PURE_STDLIB = frozenset(
    {"__future__", "collections.abc", "dataclasses", "datetime", "json", "re", "typing"}
)
# The REST client's modules (M05-2): the only ones that are not pure rule modules.
CLIENT_MODULES = frozenset({"rest_auth.py", "rest_client.py", "rest_errors.py", "rest_values.py"})
CLIENT_STDLIB = PURE_STDLIB | {"asyncio", "logging", "time", "types"}
FORBIDDEN_NAMES = frozenset({"register", "ConnectorFactory", "Connector", "registered_types"})
# Decision 1: nothing case-folds or normalises a payload or configured value.
FOLDING_CALLS = frozenset({"lower", "upper", "casefold", "normalize", "swapcase", "title"})


def modules() -> list[tuple[str, ast.Module]]:
    return [
        (path.name, ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(PACKAGE.glob("*.py"))
    ]


def pure_modules() -> list[tuple[str, ast.Module]]:
    return [(name, tree) for name, tree in modules() if name not in CLIENT_MODULES]


def imported(tree: ast.Module) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative imports are not used"
            names.append(node.module or "")
    return names


def test_imports_only_connector_api_and_pure_stdlib() -> None:
    found = pure_modules()
    assert len(found) >= 6
    for name, tree in found:
        if name != "__init__.py":
            assert name.endswith("_policy.py"), name
        for module in imported(tree):
            allowed = (
                module in PURE_STDLIB
                or module in (CONNECTOR_API, OWN)
                or module.startswith(OWN + ".")
            )
            assert allowed, f"{name} imports {module}"
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"open", "print", "__import__", "eval", "exec"}
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"now", "utcnow", "today"}, f"{name} reads a clock"
                assert node.attr not in FOLDING_CALLS, f"{name} folds or normalises a value"


def test_no_factory_or_register() -> None:
    for name, tree in modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                assert node.id not in FORBIDDEN_NAMES, f"{name} uses {node.id}"
            if isinstance(node, ast.Attribute):
                assert node.attr not in FORBIDDEN_NAMES, f"{name} uses {node.attr}"
            if isinstance(node, ast.alias):
                assert node.name not in FORBIDDEN_NAMES, f"{name} imports {node.name}"
            if isinstance(node, ast.ClassDef):
                assert "Connector" not in node.name, f"{name} defines {node.name}"


def test_constants() -> None:
    assert github.CONNECTOR_TYPE == "github"
    assert github.NAMESPACE == "github"
    assert github.MAX_ENTRIES == 100_000
    assert github.MAX_PRINCIPALS == 50_000
    assert type(github.MESSAGES) is tuple
    assert len(set(github.MESSAGES)) == len(github.MESSAGES)
    for builder in (
        github.user_principal,
        github.team_principal,
        github.org_members_principal,
        github.instance_users_principal,
        github.repository_evidence,
    ):
        assert callable(builder)
    listing = github.Listing([], True)
    tree = github.TeamTree(500, listing)
    with pytest.raises(dataclasses.FrozenInstanceError):
        listing.complete = False  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        tree.org_id = 501  # type: ignore[misc]
    assert [f.name for f in dataclasses.fields(github.Listing)] == ["entries", "complete"]
    assert [f.name for f in dataclasses.fields(github.TeamTree)] == ["org_id", "listing"]
    assert repr(github.Listing([{"id": 7}, {"id": 8}], True)) == "<Listing 2 entries>"


def test_docstring_names_the_rest_resources() -> None:
    doc = github.__doc__ or ""
    for resource in (
        "/repositories/{repository_id}",
        "/repositories/{repository_id}/collaborators?affiliation=all",
        "/repositories/{repository_id}/teams",
        "/orgs/{org}/teams",
    ):
        assert resource in doc


def test_client_modules_import_only_connector_api_and_stdlib() -> None:
    names = {name for name, _ in modules()}
    assert names >= CLIENT_MODULES
    for name, tree in modules():
        if name not in CLIENT_MODULES:
            continue
        for module in imported(tree):
            allowed = (
                module in CLIENT_STDLIB
                or module in (CONNECTOR_API, OWN)
                or module.startswith(OWN + ".")
            )
            assert allowed, f"{name} imports {module}"
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"open", "print", "__import__", "eval", "exec"}
            if isinstance(node, ast.Attribute):
                assert node.attr not in FOLDING_CALLS, f"{name} folds or normalises a value"


def test_only_the_client_calls_the_fetcher() -> None:
    for name, tree in modules():
        uses = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == "fetcher"
        ]
        assert bool(uses) == (name == "rest_client.py"), name
        source = (PACKAGE / name).read_text(encoding="utf-8")
        assert ".reveal(" not in source, name


def test_client_exports() -> None:
    for exported in (
        "GitHubClient",
        "TokenCredentials",
        "NotModified",
        "ConfigInvalid",
        "AuthFailed",
        "RateLimited",
        "ApiUnavailable",
        "ApiError",
    ):
        assert exported in github.__all__
    assert github.MAX_PAGES == 1001
    assert github.MAX_PAGE_BYTES == 8 * 1024 * 1024
