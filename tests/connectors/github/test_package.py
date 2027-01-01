"""M05-1 criterion 1, M05-2 criterion 11, M05-3 criterion 11, M05-5 criterion 9, M05-4
criterion 11 and M05-8 criterion 10: package, purity and interface of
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
# What is kept of a repository's evidence (M05-22), and what it alone may import besides.
KEPT_EVIDENCE = "kept_evidence.py"
KEPT_STDLIB = frozenset({"collections", "contextlib"})
# The Git modules (M05-4): the mirror store through ``source.mirrors`` and the API through the
# client only, no log records; ``git_auth`` takes the platform clock and sleep as defaults.
GIT_MODULES = frozenset(
    {
        "change_keys.py",
        "changes_pass.py",
        "git_auth.py",
        "git_items.py",
        "item_fetch.py",
        KEPT_EVIDENCE,
        "kept_inventory.py",
        "mirror_sync.py",
        "presence_reads.py",
        "repository_listing.py",
        "still_reads.py",
        "tree_listing.py",
    }
)
GIT_STDLIB = PURE_STDLIB | {"asyncio", "time"}
# The pure modules M05-4 adds (``check_pure_modules`` above covers them by name).
GIT_POLICIES = frozenset(
    {
        "git_path_policy.py",
        "git_target_policy.py",
        "item_ids_policy.py",
        "media_policy.py",
        "pass_policy.py",
    }
)
# The thread modules (M05-8): the API through the client only, no log records.
THREAD_MODULES = frozenset({"thread_listings.py", "thread_reads.py"})
# The listing gives way to the event loop between pages (M05-25), and it alone may import this.
THREAD_LISTINGS = "thread_listings.py"
# The pure modules M05-8 adds.
THREAD_POLICIES = frozenset({"thread_policy.py", "thread_view_policy.py"})
# The denied repository (M05-23): the API through the client only, and one warning of its own.
DENIED_MODULE = "denied_repository.py"
IO_MODULES = CLIENT_MODULES | SYNC_MODULES | GIT_MODULES | THREAD_MODULES | {DENIED_MODULE}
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
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
            ):
                literal = [arg.value for arg in node.args if isinstance(arg, ast.Constant)]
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
        "CallInvalid",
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


def test_the_denied_repository_module() -> None:
    """The contract, this package and ``logging``, and exactly one log record."""
    (tree,) = (tree for name, tree in modules() if name == DENIED_MODULE)
    for module in imported(tree):
        allowed = module in PURE_STDLIB | {"logging"} or module in (CONNECTOR_API, OWN)
        assert allowed or module.startswith(OWN + "."), module
    levels = {"warning", "info", "debug", "error", "exception", "critical", "log"}
    nodes = [node for node in ast.walk(tree) if isinstance(node, ast.Attribute)]
    assert [node.attr for node in nodes if node.attr in levels] == ["warning"]
    assert not [node for node in nodes if node.attr in FOLDING_CALLS]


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


def test_git_modules_import_only_connector_api_and_stdlib() -> None:
    names = {name for name, _ in modules()}
    assert names >= GIT_MODULES | GIT_POLICIES
    assert {name for name, _ in pure_modules()} >= GIT_POLICIES
    for name, tree in modules():
        if name not in GIT_MODULES:
            continue
        for module in imported(tree):
            allowed = (
                module in GIT_STDLIB
                or (name == KEPT_EVIDENCE and module in KEPT_STDLIB)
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


def test_git_exports() -> None:
    for exported in (
        "COMMIT_WINDOW",
        "SYNCS_PER_BATCH",
        "GitCredentials",
        "TokenGitCredentials",
        "AppGitCredentials",
        "MirrorMoved",
        "MirrorNotReady",
        "RevisionMismatch",
    ):
        assert exported in github.__all__
    assert github.COMMIT_WINDOW == 100
    assert github.SYNCS_PER_BATCH == 50


def test_thread_modules_import_only_connector_api_and_stdlib() -> None:
    names = {name for name, _ in modules()}
    assert names >= THREAD_MODULES | THREAD_POLICIES
    assert {name for name, _ in pure_modules()} >= THREAD_POLICIES
    for name, tree in modules():
        if name not in THREAD_MODULES:
            continue
        for module in imported(tree):
            allowed = (
                module in SYNC_STDLIB
                or (name == THREAD_LISTINGS and module == "asyncio")
                or module in (CONNECTOR_API, OWN)
                or module.startswith(OWN + ".")
            )
            assert allowed, f"{name} imports {module}"
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"open", "print", "__import__", "eval", "exec"}
            if isinstance(node, ast.Attribute):
                assert node.attr not in FOLDING_CALLS, f"{name} folds or normalises a value"
                assert node.attr not in {"getLogger", "warning", "info", "debug", "error"}
                assert node.attr != "fetcher", f"{name} calls the fetcher"


def test_thread_exports() -> None:
    assert "MAX_THREADS" in github.__all__
    assert github.MAX_THREADS == 500_000
