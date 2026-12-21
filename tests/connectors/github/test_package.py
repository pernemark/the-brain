"""M05-1 criterion 1, M05-2 criterion 11, M05-3 criterion 11 and M05-5 criterion 9: package,
purity and interface of ``brain.connectors.github``."""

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
# already read, M05-2 decision 7; ``hashlib`` digests the revision fields and ``types`` gives
# ``MappingProxyType`` for the exact settings check, M05-3 decisions 2 and 5; ``base64`` encodes
# the App JWT's segments, M05-5 decision 4).
PURE_STDLIB = frozenset(
    {
        "__future__",
        "base64",
        "collections.abc",
        "dataclasses",
        "datetime",
        "hashlib",
        "json",
        "re",
        "types",
        "typing",
    }
)
# The REST client's modules (M05-2) and the GitHub App credential's (M05-5): with the connector's,
# the only ones that are not pure rule modules.
CLIENT_MODULES = frozenset(
    {
        "rest_auth.py",
        "rest_client.py",
        "rest_errors.py",
        "rest_values.py",
        "app_jwt.py",
        "app_tokens.py",
        "app_credentials.py",
        "client_factory.py",
    }
)
CLIENT_STDLIB = PURE_STDLIB | {"asyncio", "logging", "time", "types", "threading"}
# The only third-party imports (M05-5 decision 10): ``cryptography`` in ``app_jwt.py``, only from
# these two modules.
THIRD_PARTY_IMPORTS = {
    "app_jwt.py": frozenset(
        {"cryptography.hazmat.primitives", "cryptography.hazmat.primitives.asymmetric"}
    )
}
# The modules that may call ``source.fetcher`` (M05-2 and M05-5 decision 5), and the one that may
# reveal a secret (M05-5 decision 3).
FETCHER_MODULES = frozenset({"rest_client.py", "app_tokens.py"})
REVEAL_MODULE = "app_jwt.py"
REVEAL_FUNCTION = "load_key"
# The connector's modules (M05-3): I/O through the client only, and no log records of their own.
SYNC_MODULES = frozenset({"connector.py", "evidence_reads.py", "inventory.py", "sync_errors.py"})
SYNC_STDLIB = PURE_STDLIB
IO_MODULES = CLIENT_MODULES | SYNC_MODULES
FORBIDDEN_NAMES = frozenset({"register", "ConnectorFactory", "Connector", "registered_types"})
# The one connector class (M05-3 decision 10), defined in ``connector.py`` only.
CONNECTOR_CLASS = ("connector.py", "GitHubConnector")
# Decision 1: nothing case-folds or normalises a payload or configured value.
FOLDING_CALLS = frozenset({"lower", "upper", "casefold", "normalize", "swapcase", "title"})


def modules() -> list[tuple[str, ast.Module]]:
    return [
        (path.name, ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(PACKAGE.glob("*.py"))
    ]


def pure_modules() -> list[tuple[str, ast.Module]]:
    return [(name, tree) for name, tree in modules() if name not in IO_MODULES]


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
            if isinstance(node, ast.ClassDef) and (name, node.name) != CONNECTOR_CLASS:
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
                or module in THIRD_PARTY_IMPORTS.get(name, frozenset())
            )
            assert allowed, f"{name} imports {module}"
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"open", "print", "__import__", "eval", "exec"}
            if isinstance(node, ast.Attribute):
                assert node.attr not in FOLDING_CALLS, f"{name} folds or normalises a value"


def test_fetcher_and_reveal_only_where_allowed() -> None:
    assert (PACKAGE / REVEAL_MODULE).is_file()
    for name, tree in modules():
        uses = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == "fetcher"
        ]
        assert bool(uses) == (name in FETCHER_MODULES), name
        source = (PACKAGE / name).read_text(encoding="utf-8")
        expected = 1 if name == REVEAL_MODULE else 0
        assert source.count(".reveal(") == expected, name


def _reveal_calls(tree: ast.Module) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "reveal"
    ]


def test_reveal_only_for_the_app_key() -> None:
    found: list[tuple[str, str]] = []
    for name, tree in modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "getattr":
                    literal = [
                        arg.value for arg in node.args if isinstance(arg, ast.Constant)
                    ]
                    assert "reveal" not in literal, f"{name} reaches reveal by getattr"
            if isinstance(node, ast.Constant):
                assert node.value != "reveal", f"{name} names reveal as a string"
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                found.extend((name, node.name) for _ in _reveal_calls_directly_in(node))
    assert found == [(REVEAL_MODULE, REVEAL_FUNCTION)]
    total = sum(len(_reveal_calls(tree)) for _, tree in modules())
    assert total == 1


def _reveal_calls_directly_in(function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.Call]:
    """The ``.reveal()`` calls in ``function``'s own body, not in a nested function."""
    calls: list[ast.Call] = []
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "reveal"
        ):
            calls.append(node)
        pending.extend(ast.iter_child_nodes(node))
    return calls


def test_cryptography_only_in_app_jwt() -> None:
    for name, tree in modules():
        for module in imported(tree):
            if module == "cryptography" or module.startswith("cryptography."):
                assert name == REVEAL_MODULE, f"{name} imports {module}"
                assert module in THIRD_PARTY_IMPORTS[REVEAL_MODULE], f"{name} imports {module}"


def test_no_module_level_token_cache() -> None:
    """M05-5 criterion 1: no ``InstallationTokens(...)`` outside a function (no shared cache)."""
    for name, tree in modules():
        nested: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                nested.update(id(inner) for inner in ast.walk(node))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name | ast.Attribute)
                and (node.func.id if isinstance(node.func, ast.Name) else node.func.attr)
                == "InstallationTokens"
            ):
                assert id(node) in nested, f"{name} builds InstallationTokens at module level"


def test_app_exports() -> None:
    for exported in (
        "AppCredentials",
        "InstallationTokens",
        "AppAuthFailed",
        "credentials_for",
        "default_client_factory",
        "MAX_TOKEN_LIFETIME",
        "REFRESH_MARGIN",
        "MAX_CACHED_TOKENS",
    ):
        assert exported in github.__all__
    assert github.MAX_TOKEN_LIFETIME == 3600
    assert github.REFRESH_MARGIN == 300
    assert github.MAX_CACHED_TOKENS == 1024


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


def test_sync_modules_import_only_connector_api_and_stdlib() -> None:
    names = {name for name, _ in modules()}
    assert names >= SYNC_MODULES
    for name, tree in modules():
        if name not in SYNC_MODULES:
            continue
        for module in imported(tree):
            allowed = (
                module in SYNC_STDLIB
                or module in (CONNECTOR_API, OWN)
                or module.startswith(OWN + ".")
            )
            assert allowed, f"{name} imports {module}"
        assert "logging" not in imported(tree), f"{name} logs"
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"open", "print", "__import__", "eval", "exec"}
            if isinstance(node, ast.Attribute):
                assert node.attr not in FOLDING_CALLS, f"{name} folds or normalises a value"
                assert node.attr not in {"getLogger", "warning", "info", "debug", "error"}


def test_connector_class_and_exports() -> None:
    defined = [
        (name, node.name)
        for name, tree in modules()
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and "Connector" in node.name
    ]
    assert defined == [CONNECTOR_CLASS]
    for exported in (
        "GitHubConnector",
        "repository_permissions",
        "CHANGES_PER_BATCH",
        "MAX_REPOSITORIES",
        "ListingIncomplete",
        "ListingUnavailable",
        "ListingInvalid",
        "ScopeMismatch",
    ):
        assert exported in github.__all__
    assert github.CHANGES_PER_BATCH == 500
    assert github.MAX_REPOSITORIES == 100_000
    connector = github.GitHubConnector()
    assert type(connector.connector_type) is str
    assert connector.connector_type == "github"
    assert type(connector.principal_namespaces) is frozenset
    assert connector.principal_namespaces == frozenset({"github"})


def test_source_files_stay_small() -> None:
    for path in sorted(PACKAGE.glob("*.py")):
        assert len(path.read_text(encoding="utf-8").splitlines()) < 300, path.name
