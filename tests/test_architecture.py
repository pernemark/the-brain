"""Architecture tests: ADR 0003 package boundaries and AGENTS.md code rules 1, 3 and 4.

The scanner reads ``src/brain`` as text and parses it with ``ast``; it never imports the
scanned modules. Every rule is also run against synthetic package trees in ``tmp_path`` so a
rule that cannot fail is caught. No service is needed.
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
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import pytest

from brain.core.secret_binding_policy import PLATFORM_SECRET_NAMES

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "brain"
MAX_LINES = 300
CONNECTOR_API = "brain.core.connector_api"
# Packages that `brain.core` and `brain.permissions` must not depend on.
HIGHER_LAYERS = (
    "brain.connectors",
    "brain.search",
    "brain.extraction",
    "brain.api",
    "brain.relationships",
    "brain.references",
    "brain.mcp",
    "brain.evaluation",
    "brain.operations",
    "brain.worker",
    "brain.testing",
)
EVIDENCE_TABLE = "permission_evidence"
EVIDENCE_WRITE_PATH = ("core", "catalog", "evidence.py")
# M12-36: the rights of the database roles name every table of the schema. These two files (M13-20:
# the rows of the tables, and the rest) alone may hold the names that `evidence`, `coverage-counts`,
# `secret-bindings-write` and `collection-states` (b) keep out of `brain.operations`, each as one
# bare name, so never in a query. The rule `database-grants` keeps the names in them.
GRANTS_TABLES = ("operations", "database_grants_tables_policy.py")
GRANTS_POLICY = (GRANTS_TABLES, ("operations", "database_grants_policy.py"))
GRANTS_IMPORTS = ("__future__", "collections.abc", "dataclasses", "enum", "typing")
GRANTS_TABLES_MODULE = "brain.operations.database_grants_tables_policy"
GRANTS_MODULES = (
    "database_grants_policy",
    "database_grants_tables_policy",
    "database_access_policy",
    "database_acl_catalogs",
    "database_role_reads",
    "database_roles",
)
# M13-20 decision 7: the console awaits the check that the command runs, and one module takes it
# over: these names, imported from their module. Neither what gives rights nor the blocking check.
ROLE_CHECK_MODULE = "brain.operations.role_check_read"
ROLE_CHECK_NAMES = tuple(
    f"brain.operations.database_roles.{name}"
    for name in ("role_differences", "OldServer", "PREFIX", "printable")
)
# A table, a column, or a function with its argument types in brackets.
BARE_NAME = re.compile(r"[a-z_]+(?:\([a-z_, \[\]]*\))?")
PURE_SUFFIXES = ("_policy.py", "_calc.py")
# Raw coverage counts are operator data (M02-6, ADR 0003 rule 2): the packages that answer callers
# never read them. Counts for callers are filtered per asset by `brain.permissions` (M03-4).
RAW_COVERAGE_MODULE = "brain.core.coverage"
RAW_COVERAGE_NAMES = ("coverage_counts", "coverage_items")
COUNTS_ALLOWED = ("core", "permissions", "testing")
PACKAGE_IMPORTS = ("brain", "brain.core")
CALLER_FACING = ("api", "search", "extraction", "connectors", "other")  # samples for the tests
# The S3 client library is imported by the S3 content store adapter only (M02-3, ADR 0003 rule 5).
S3_CLIENT_LIBRARIES = ("boto3", "botocore", "aiobotocore", "s3transfer")
S3_ADAPTER_PATH = ("core", "s3_content_store.py")
# M04-1 criterion 16: connectors open no connection of their own; the HTTP and TLS libraries are
# imported by the fetch layer's transport only.
NETWORK_MODULES = (
    "socket",
    "ssl",
    "http.client",
    "http.server",
    "urllib.request",
    "urllib3",
    "httpx",
    "httpcore",
    "h11",
    "h2",
    "aiohttp",
    "requests",
    "websockets",
    "ftplib",
    "smtplib",
    "telnetlib",
    "xmlrpc",
    "subprocess",
    "ctypes",
    "multiprocessing",
    "pty",
    # Raw and server-side sockets, other protocols, processes and clients of other services.
    "_socket",
    "_ssl",
    "_posixsubprocess",
    "_multiprocessing",
    "_overlapped",
    "_winapi",
    "socketserver",
    "asyncio.subprocess",
    "concurrent.futures.process",
    "imaplib",
    "poplib",
    "nntplib",
    "smtpd",
    "asyncore",
    "asynchat",
    "wsgiref",
    "webbrowser",
    "pycurl",
    "trio",
    "grpc",
    "paramiko",
    "uvicorn",
    "pip",
    "cachecontrol",
    "boto3",
    "botocore",
    "aiobotocore",
    "s3transfer",
    "psycopg",
    "psycopg_pool",
    # Async and event-driven I/O libraries (anyio is installed with httpcore) and other resolvers
    # and protocol clients.
    "anyio",
    "gevent",
    "eventlet",
    "twisted",
    "tornado",
    "zmq",
    "dns",
    "aiodns",
    "pycares",
    "pexpect",
    "asyncssh",
    "ldap3",
    "smbclient",
    "smbprotocol",
    # M04-20 decision 9: the SMB library's authentication package, and ``pysmb``'s two packages.
    "spnego",
    "smb",
    "nmb",
    # Standard modules that open a URL or a socket themselves when given one: robots.txt, SAX
    # and pulldom parsing of a URL (``defusedxml`` passes it on to ``urllib.request``), DOM
    # entity resolution, lxml's URL loading, and logging's network handlers and listener.
    "urllib.robotparser",
    "xml.sax",
    "xml.dom.pulldom",
    "xml.dom.xmlbuilder",
    "defusedxml.sax",
    "defusedxml.pulldom",
    "defusedxml.expatreader",
    "defusedxml.xmlrpc",
    "defusedxml.lxml",
    "lxml",
    "logging.handlers",
    "logging.config",
)
OS_PROCESS_CALLS = (
    *tuple(
        f"{kind}{suffix}"
        for kind, suffixes in (
            ("exec", ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")),
            ("spawn", ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")),
        )
        for suffix in suffixes
    ),
    "posix_spawn",
    "posix_spawnp",
    "fork",
    "forkpty",
)
# asyncio's stream, server, socket and subprocess helpers (module functions and loop methods).
ASYNCIO_CALLS = (
    "open_connection",
    "open_unix_connection",
    "start_server",
    "start_unix_server",
    "create_connection",
    "create_unix_connection",
    "create_datagram_endpoint",
    "create_server",
    "create_unix_server",
    "connect_accepted_socket",
    "create_subprocess_exec",
    "create_subprocess_shell",
    "subprocess_exec",
    "subprocess_shell",
    "connect_read_pipe",
    "connect_write_pipe",
    "sock_connect",
    "sock_accept",
    "sock_sendall",
    "sock_sendto",
    "sock_sendfile",
    "sock_recv",
    "sock_recv_into",
    "sock_recvfrom",
    "sock_recvfrom_into",
    "getaddrinfo",
    "getnameinfo",
)
# anyio's network and process helpers (anyio is installed with httpcore).
ANYIO_CALLS = (
    "connect_tcp",
    "connect_unix",
    "create_tcp_listener",
    "create_unix_listener",
    "create_udp_socket",
    "create_connected_udp_socket",
    "create_unix_datagram_socket",
    "create_connected_unix_datagram_socket",
    "run_process",
    "open_process",
)
# Names that open a URL or a network log destination (urllib, robots.txt, logging handlers).
URL_OPENING_CALLS = (
    "urlopen",
    "urlretrieve",
    "build_opener",
    "install_opener",
    "OpenerDirector",
    "RobotFileParser",
    "HTTPHandler",
    "SocketHandler",
    "DatagramHandler",
    "SysLogHandler",
    "SMTPHandler",
)
# Banned names that are also ordinary words for a local variable (``for system in systems``):
# as a bare name they are reported only when called. As an attribute (``os.system``), an
# imported name (``from os import system as run``) or through ``getattr`` they are always
# reported, and a bare reference needs one of those imports first.
WORD_NAMES = ("system", "fork")
NETWORK_CALLS = tuple(
    dict.fromkeys(
        (
            *ASYNCIO_CALLS,
            *ANYIO_CALLS,
            "system",
            "popen",
            "ProcessPoolExecutor",
            *URL_OPENING_CALLS,
            *OS_PROCESS_CALLS,
        )
    )
)
TRANSPORT_LIBRARIES = ("httpcore", "h11", "ssl")
TRANSPORT_PATH = ("core", "fetch_transport.py")
# M12-102 decision 4: the module that replaces two patterns of h11 may import `h11._readers`, by
# that name and nothing below or beside it; and whoever brings h11 in imports that module.
H11_PATTERNS_PATH = ("core", "h11_patterns.py")
H11_PATTERNS_MODULE = "brain.core.h11_patterns"
H11_READERS = "h11._readers"
H11_BRINGERS = ("httpx", "httpcore", "httpx2", "httpcore2", "uvicorn", "h11")
# M04-20 decisions 4 and 9: the one connector module that imports the SMB library and its
# authentication package (never ``smbclient``); it connects only to ``Fetcher.pin``'s addresses.
SMB_TRANSPORT_PATH = ("connectors", "files", "smb_transport.py")
SMB_LIBRARIES = ("smbprotocol", "spnego")
IO_MODULES = (
    "socket",
    "ssl",
    "os",
    "io",
    "pathlib",
    "shutil",
    "subprocess",
    "asyncio",
    "urllib",
    "http",
    "httpx",
    "psycopg",
    "psycopg_pool",
    "boto3",
    "botocore",
    "aiobotocore",
    "logging",
    "brain.core.db",
)
DYNAMIC_IMPORTERS = ("__import__", "import_module")
# Calls that reach an attribute by a name given as an argument (M02-7 criterion 7).
NAMED_ATTRIBUTE_CALLS = (
    "getattr",
    "setattr",
    "delattr",
    "hasattr",
    "attrgetter",
    "__getattribute__",
    "__getattr__",
    "__setattr__",
    "__delattr__",
)
OWN_RECEIVERS = ("self", "cls")
# M02-12 criterion 10: modules that check connector- or adapter-supplied values by exact type.
EXACT_TYPE_MODULES = ("utc_times.py", "identity.py", "guard_exceptions.py", "exact_types.py")
ABC_ORIGINS = ("collections.abc", "typing", "numbers", "abc")
TYPE_COMPARISONS = (ast.Eq, ast.NotEq, ast.In, ast.NotIn)
TYPE_CHECK_CALLS = ("isinstance", "issubclass")
NAMESPACE_DUNDERS = ("__dict__", "__slots__")
# M09-1 criterion 9 (the gaps the PR #141 Security review listed).
ABC_MODULES = ("collections", "collections.abc", "typing", "numbers", "abc")
TYPE_CHECK_FUNCTIONS = ("isinstance", "issubclass", "builtins.isinstance", "builtins.issubclass")
TYPE_NAME_ATTRIBUTES = ("__name__", "__qualname__", "__module__")
TYPE_COMPARE_METHODS = ("__eq__", "__ne__", "__contains__")
OPERATOR_COMPARISONS = ("eq", "ne", "contains", "is_", "countOf", "indexOf")


class Violation(NamedTuple):
    path: str
    line: int
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.detail}"


class Ref(NamedTuple):
    """One thing a module imports: the dotted name and the line. ``None`` names a dynamic import."""

    name: str | None
    line: int


def under(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def module_name(root: Path, path: Path) -> str:
    parts = [root.name, *path.relative_to(root).with_suffix("").parts]
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def package_of(root: Path, path: Path) -> str:
    name = module_name(root, path)
    return name if path.name == "__init__.py" else name.rpartition(".")[0]


def resolve_from(package: str, level: int, module: str | None) -> str:
    """Absolute dotted name of the module a ``from`` import names (relative levels resolved)."""
    if level == 0:
        return module or ""
    parts = package.split(".")
    if level - 1 >= len(parts):
        return "<beyond-top-level>" + ("." + module if module else "")
    base = ".".join(parts[: len(parts) - (level - 1)])
    return base + ("." + module if module else "")


def dynamic_target(
    node: ast.Call, aliases: frozenset[str] = frozenset()
) -> tuple[bool, str | None]:
    """(is a dynamic import call, its literal module name or None). ``aliases`` are further names
    a bare call may use for an importer."""
    func = node.func
    called = (
        func.id
        if isinstance(func, ast.Name)
        else func.attr
        if isinstance(func, ast.Attribute)
        else ""
    )
    aliased = isinstance(func, ast.Name) and called in aliases
    if called not in DYNAMIC_IMPORTERS and not aliased:
        return False, None
    arg = (
        node.args[0]
        if node.args
        else next((k.value for k in node.keywords if k.arg == "name"), None)
    )
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return True, arg.value
    return True, None


def imports_of(tree: ast.AST, package: str) -> Iterator[Ref]:
    """Every import in the tree, at any depth (functions, ``TYPE_CHECKING`` blocks, ``try``)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield Ref(alias.name, node.lineno)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_from(package, node.level, node.module)
            for alias in node.names:
                yield Ref(f"{base}.{alias.name}", node.lineno)
        elif isinstance(node, ast.Call):
            is_dynamic, literal = dynamic_target(node)
            if is_dynamic:
                yield Ref(literal, node.lineno)


def modules(root: Path) -> Iterator[tuple[Path, str, ast.Module]]:
    for path in sorted(root.rglob("*.py")):
        yield path, str(path.relative_to(root.parent)), ast.parse(path.read_text(encoding="utf-8"))


def check_connectors(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = module_name(root, path).split(".")
        if len(parts) < 3 or parts[1] != "connectors":
            continue
        own = ".".join(parts[:3])
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                found.append(
                    Violation(
                        shown, ref.line, "connectors", "dynamic import without a literal name"
                    )
                )
            elif under(ref.name, "brain") and not any(
                under(ref.name, ok) for ok in (CONNECTOR_API, own)
            ):
                found.append(Violation(shown, ref.line, "connectors", f"imports {ref.name}"))
            elif ref.name.startswith(".") or ref.name.startswith("<"):
                found.append(
                    Violation(shown, ref.line, "connectors", f"unresolvable import {ref.name}")
                )
    return found


def is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


def is_private(name: str) -> bool:
    """A name that starts with an underscore and is not a dunder (``_x`` and ``__x``)."""
    return name.startswith("_") and not is_dunder(name)


def receiver_is(node: ast.expr, names: tuple[str, ...]) -> bool:
    return isinstance(node, ast.Name) and node.id in names


def called_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def private_access(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """(line, detail) for each private attribute reached on an object that is not the module's own
    ``self``/``cls``, by attribute syntax, by a name-taking call, ``vars`` or ``__dict__``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if is_private(node.attr) and not receiver_is(node.value, OWN_RECEIVERS):
                yield node.lineno, f"reads private attribute {node.attr} of another object"
            elif node.attr in NAMESPACE_DUNDERS and not receiver_is(node.value, ("self",)):
                yield node.lineno, f"reads {node.attr} of another object"
        elif isinstance(node, ast.Call):
            name = called_name(node)
            if name in NAMED_ATTRIBUTE_CALLS and any(
                isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
                and arg.value[:1] == "_"
                for arg in node.args
            ):
                yield node.lineno, f"{name} with a private attribute name"
            elif name == "vars" and not (
                len(node.args) == 1 and receiver_is(node.args[0], ("self",))
            ):
                yield node.lineno, "vars() of another object"


def check_private_access(root: Path) -> list[Violation]:
    """Connector code reaches no private attribute of another object (M02-7 criterion 7).

    Refused under ``brain.connectors``: ``x._a`` (and ``x.__a``) on anything but the plain names
    ``self`` and ``cls`` (``super()._a`` too: a connector reaches its own inherited helpers through
    ``self._a``); ``getattr``, ``setattr``, ``delattr``, ``hasattr``, ``attrgetter`` and the
    ``__getattribute__``/``__setattr__`` family with a string literal starting with ``_``; ``vars``
    of anything but ``self``; ``__dict__`` or ``__slots__`` of anything but ``self``. Dunder
    methods (``super().__init__()``) and a module's own private names called by name are allowed.

    This guards against mistakes only, not against hostile in-process code; the scoped
    ``SecretReader`` is a safeguard of the same kind. It does NOT catch: a name built at run time
    (concatenation, an f-string, a module constant, an aliased ``getattr``, ``dir()`` followed by
    ``getattr``); ``operator.attrgetter`` or ``methodcaller`` with a computed name,
    ``inspect.getattr_static`` or ``inspect.getmembers``; ``x.__getstate__()``; a class pattern
    such as ``case object(_read=r)``; or ``self`` rebound to another object.
    """
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = module_name(root, path).split(".")
        if len(parts) < 3 or parts[1] != "connectors":
            continue
        for line, detail in private_access(tree):
            found.append(Violation(shown, line, "private-access", detail))
    return found


def check_no_higher_layers(root: Path, package: str, rule: str) -> list[Violation]:
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if not under(module_name(root, path), package):
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name and any(under(ref.name, layer) for layer in HIGHER_LAYERS):
                found.append(Violation(shown, ref.line, rule, f"imports {ref.name}"))
    return found


def check_core(root: Path) -> list[Violation]:
    return check_no_higher_layers(root, "brain.core", "core")


def check_permissions_imports(root: Path) -> list[Violation]:
    return check_no_higher_layers(root, "brain.permissions", "permissions")


def more_than_a_name(folded: list[tuple[int, str]], word: str) -> list[int]:
    """The lines of the texts that hold ``word`` and are not one bare name (M12-36)."""
    return sorted({n for n, text in folded if word in text and not BARE_NAME.fullmatch(text)})


def grants_queries(path: Path, shown: str, rule: str, word: str) -> list[Violation]:
    """What of ``rule`` a file of ``GRANTS_POLICY`` is not free of: ``word`` in a longer text."""
    lines = more_than_a_name(texts(path.read_bytes()).folded, word)
    return [Violation(shown, line, rule, f"{word} in more than a bare name") for line in lines]


def check_database_grants(root: Path) -> list[Violation]:
    """The modules of the database roles (M12-36): the two files of the policy, which may name every
    table, import nothing that reaches a database, but the one the rows of the other, and the six
    are imported by each other alone, so nobody takes a name from the rows to build a query. One
    module more may import the four names of the check (M13-20)."""
    found: list[Violation] = []
    theirs = tuple(f"brain.operations.{name}" for name in GRANTS_MODULES)
    for path, shown, tree in modules(root):

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "database-grants", detail))

        refs = list(imports_of(tree, package_of(root, path)))
        rel = path.relative_to(root).parts
        if rel in GRANTS_POLICY:
            rows = () if rel == GRANTS_TABLES else (GRANTS_TABLES_MODULE,)
            modules_of_it = (*GRANTS_IMPORTS, *rows)
            for ref in refs:
                if ref.name is None or not any(under(ref.name, each) for each in modules_of_it):
                    add(ref.line, f"imports {ref.name}")
        if module_name(root, path) in theirs:
            continue
        allowed = ROLE_CHECK_NAMES if module_name(root, path) == ROLE_CHECK_MODULE else ()
        for ref in refs:
            if ref.name in allowed:
                continue
            if ref.name is not None and any(under(ref.name, each) for each in theirs):
                add(ref.line, f"imports {ref.name}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in GRANTS_MODULES:
                add(node.lineno, f"attribute {node.attr}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value.rpartition(".")[2] in GRANTS_MODULES
            ):
                add(node.lineno, "a string naming a module of the database roles")
    return found


def check_evidence_table(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).parts
        if rel[0] == "permissions" or rel == EVIDENCE_WRITE_PATH:
            continue
        if rel in GRANTS_POLICY:
            shown = str(path.relative_to(root.parent))
            found += grants_queries(path, shown, "evidence", EVIDENCE_TABLE)
            continue
        for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if EVIDENCE_TABLE in text:
                found.append(
                    Violation(
                        str(path.relative_to(root.parent)), number, "evidence", EVIDENCE_TABLE
                    )
                )
    return found


def check_pure_modules(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if not path.name.endswith(PURE_SUFFIXES):
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                found.append(
                    Violation(shown, ref.line, "pure", "dynamic import without a literal name")
                )
            elif any(under(ref.name, banned) for banned in IO_MODULES):
                found.append(Violation(shown, ref.line, "pure", f"imports {ref.name}"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "open"
            ):
                found.append(Violation(shown, node.lineno, "pure", "calls open()"))
    return found


def check_line_cap(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path in sorted(root.rglob("*.py")):
        count = len(path.read_text(encoding="utf-8").splitlines())
        if count > MAX_LINES:
            found.append(
                Violation(
                    str(path.relative_to(root.parent)),
                    count,
                    "line-cap",
                    f"{count} lines (max {MAX_LINES})",
                )
            )
    return found


def check_s3_client(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if path.relative_to(root).parts == S3_ADAPTER_PATH:
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                found.append(
                    Violation(shown, ref.line, "s3-client", "dynamic import without a literal name")
                )
            elif any(under(ref.name, library) for library in S3_CLIENT_LIBRARIES):
                found.append(Violation(shown, ref.line, "s3-client", f"imports {ref.name}"))
    return found


# A dotted banned module can be reached by attribute after importing its parent alone (``import
# urllib`` then ``urllib.request``); a one-word module needs its own import, which is reported.
DOTTED_MODULES = tuple(m for m in NETWORK_MODULES if "." in m)


def attribute_chain(node: ast.expr) -> str | None:
    """``a.b.c`` for an attribute chain on a bare name, else None."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def network_calls(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """(line, name) of each use of a banned name, called or not: as an attribute of anything, as
    a bare name read (a name in :data:`WORD_NAMES` only when called; a name being assigned is
    never a use), as a name imported from any module (an alias included), or through
    ``getattr`` with a literal name; and each attribute chain that reaches a banned module
    (``urllib.request.urlopen`` after ``import urllib``)."""
    return banned_uses(tree, NETWORK_CALLS, DOTTED_MODULES)


def banned_uses(
    tree: ast.AST, names: tuple[str, ...], dotted_modules: tuple[str, ...]
) -> Iterator[tuple[int, str]]:
    """:func:`network_calls` for any tuple of banned names and dotted banned modules."""
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            chain = attribute_chain(node)
            if chain is not None and any(under(chain, m) for m in dotted_modules):
                yield node.lineno, chain
            elif node.attr in names:
                yield node.lineno, node.attr
        elif (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in names
            and (node.id not in WORD_NAMES or id(node) in called)
        ):
            yield node.lineno, node.id
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in names:
                    yield node.lineno, alias.name
        elif (
            isinstance(node, ast.Call)
            and called_name(node) in NAMED_ATTRIBUTE_CALLS
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in names
        ):
            yield node.lineno, str(node.args[1].value)


def check_network(root: Path) -> list[Violation]:
    """Connectors open no network connection or process of their own (M04-1 criterion 16).

    A module under ``brain.connectors`` imports none of :data:`NETWORK_MODULES` and uses none of
    :data:`NETWORK_CALLS` (on anything, by name, imported under any alias or through
    ``getattr``, called or not); it reaches HTTP through
    ``source.fetcher`` and other protocols through ``Fetcher.pin``'s addresses. Under
    ``src/brain``, ``httpcore``, ``h11`` and ``ssl`` are imported only by the fetch transport.
    One exemption (M04-20 decision 9): ``brain/connectors/files/smb_transport.py`` may import
    ``smbprotocol`` and ``spnego`` (never ``smbclient``), and only those. Another (M12-102 decision
    4): ``brain/core/h11_patterns.py`` may import ``h11._readers``, and only that.
    The rule guards against mistakes, not against hostile in-process code (as the private-access
    rule says): code that builds a name at run time is out of its reach.
    """
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = module_name(root, path).split(".")
        connector = len(parts) >= 3 and parts[1] == "connectors"
        transport = path.relative_to(root).parts == TRANSPORT_PATH
        smb = path.relative_to(root).parts == SMB_TRANSPORT_PATH
        patterns = path.relative_to(root).parts == H11_PATTERNS_PATH
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                if connector:
                    detail = "dynamic import without a literal name"
                    found.append(Violation(shown, ref.line, "network", detail))
                continue
            if smb and any(under(ref.name, lib) for lib in SMB_LIBRARIES):
                continue
            if patterns and ref.name == H11_READERS:
                continue
            if (connector and any(under(ref.name, banned) for banned in NETWORK_MODULES)) or (
                not transport and any(under(ref.name, lib) for lib in TRANSPORT_LIBRARIES)
            ):
                found.append(Violation(shown, ref.line, "network", f"imports {ref.name}"))
        if connector:
            for line, name in network_calls(tree):
                found.append(Violation(shown, line, "network", f"uses {name}"))
    return found


def h11_bringers(root: Path) -> Iterator[tuple[Path, str, ast.Module, Ref]]:
    """Each module but the patterns' own that imports, at any place in it, a library that brings
    h11 into the process, with the first such import."""
    for path, shown, tree in modules(root):
        if path.relative_to(root).parts == H11_PATTERNS_PATH:
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is not None and any(under(ref.name, lib) for lib in H11_BRINGERS):
                yield path, shown, tree, ref
                break


def h11_importers(root: Path) -> list[str]:
    """The names of the modules that the rule ``h11-patterns`` is about."""
    return [module_name(root, path) for path, *_ in h11_bringers(root)]


def check_h11_patterns(root: Path) -> list[Violation]:
    """Whoever brings h11 into a process brings the item's two patterns too (M12-102 decision 4): a
    module that imports one of :data:`H11_BRINGERS` anywhere imports ``brain.core.h11_patterns`` as
    a statement of its own top level, not inside a function, a condition or a ``try``. A library
    that brings h11 in without being named here is out of its reach
    (``tests/core/test_h11_patterns.py`` imports every command for that). That uvicorn takes h11 and
    no other parser that is installed is for the rule ``listeners``: its class is named."""
    found: list[Violation] = []
    for path, shown, tree, ref in h11_bringers(root):
        plain = [node for node in tree.body if isinstance(node, ast.Import | ast.ImportFrom)]
        own = imports_of(ast.Module(body=list(plain), type_ignores=[]), package_of(root, path))
        if not any(each.name == H11_PATTERNS_MODULE for each in own):
            detail = f"imports {ref.name} without {H11_PATTERNS_MODULE} at its top level"
            found.append(Violation(shown, ref.line, "h11-patterns", detail))
    return found


# M12-98 decision 4: a listener takes uvicorn's options from one of these, which have the class of
# `brain.core.http_reads`, or names that class itself. M12-109 decision 2: and so for its queue.
LISTENER_MODULES = ("brain.api.__main__", "brain.operations.__main__")
LISTENER_FUNCTION = "server_options"
LISTENER_CLASS = "brain.core.http_reads.ReadsOnDemand"
LISTENER_OPTIONS = "brain.core.http_reads.LISTENER"
LISTENER_QUEUE_MODULES = ("brain.core.http_reads", "brain.worker.console_listeners")
LISTENER_QUEUES = tuple(f"{module}.BACKLOG" for module in LISTENER_QUEUE_MODULES)
LISTENER_NEEDS = {
    "http": ((LISTENER_CLASS,), "the class of brain.core.http_reads"),
    "backlog": (LISTENER_QUEUES, "a queue of brain.core.http_reads or of the console's listeners"),
}
"""What each listener has: the option, the names that are good for it, and how to say it."""
UVICORN_STARTS = ("uvicorn.run", "uvicorn.Config", "uvicorn.main.run", "uvicorn.config.Config")
UVICORN_COMMANDS = ("uvicorn.main", "uvicorn.main.main", "uvicorn.__main__", "uvicorn.workers")
"""What starts a listener with options of its own: nothing of the platform needs it."""


def annotation_nodes(tree: ast.AST) -> set[int]:
    """The ids of the nodes inside annotations, where a name is a type and nothing is called."""
    found: set[int] = set()
    for node in ast.walk(tree):
        for field in ("annotation", "returns"):
            inner = getattr(node, field, None)
            if isinstance(inner, ast.expr):
                found.update(id(each) for each in ast.walk(inner))
    return found


def gives_option(node: ast.expr, values: Values, bound: dict[str, str], option: str) -> bool:
    """Whether the options ``node`` have a good ``option`` (:data:`LISTENER_NEEDS`), and nothing
    after it another one: what is spread behind it can bring one, so it has to be good too."""
    good = LISTENER_NEEDS[option][0]
    if isinstance(node, ast.Call):
        name = bound_dotted(node.func, bound)
        return name in {f"{module}.{LISTENER_FUNCTION}" for module in LISTENER_MODULES}
    if bound_dotted(node, bound) == LISTENER_OPTIONS:
        return True
    if isinstance(node, ast.Name):
        given = [each for each in values.get(node.id, []) if each is not node]
        rest = {name: found for name, found in values.items() if name != node.id}
        return bool(given) and all(gives_option(each, rest, bound, option) for each in given)
    if not isinstance(node, ast.Dict):
        return False
    gives = False
    for key, value in zip(node.keys, node.values, strict=True):
        if key is None:
            gives = gives_option(value, values, bound, option)
        elif isinstance(key, ast.Constant) and key.value == option:
            gives = bound_dotted(value, bound) in good
    return gives


def listener_options(tree: ast.Module) -> list[ast.stmt]:
    """Where the module of ``LISTENER`` says what it is."""
    return [
        node
        for node in tree.body
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and "LISTENER" in [each.id for each in ast.walk(node) if isinstance(each, ast.Name)]
    ]


def check_listeners(root: Path) -> list[Violation]:
    """No listener without the bounds of ``brain.core.http_reads`` (M12-98 decision 4, M12-109
    decision 2): each use of ``uvicorn.run`` and ``uvicorn.Config`` is a call that takes its
    options from one of the two ``server_options`` or from ``LISTENER``, or names the class and a
    queue itself; what the two return has both, and so has ``LISTENER``. With the class named
    uvicorn chooses no other parser when a dependency brings one (``httptools``, for example),
    which the patterns of :func:`check_h11_patterns` would not cover, and without a queue of ours
    it asks for 2048 waiting connections. An option that is changed later, in a dictionary, is out
    of its reach, and so are ``create_server`` and ``listen``: ``tests/worker/test_listeners.py``
    looks at the running processes."""
    found: list[Violation] = []

    def add(node: ast.expr | ast.stmt, detail: str) -> None:
        found.append(Violation(shown, node.lineno, "listeners", detail))

    for path, shown, tree in modules(root):
        own = module_name(root, path)
        bound = name_bindings(tree, package_of(root, path))
        if own in LISTENER_MODULES:
            bound[LISTENER_FUNCTION] = f"{own}.{LISTENER_FUNCTION}"
        if own in LISTENER_QUEUE_MODULES:
            bound["BACKLOG"] = f"{own}.BACKLOG"
        if own == "brain.core.http_reads":
            bound["ReadsOnDemand"] = LISTENER_CLASS
        types = annotation_nodes(tree)
        good: set[int] = set()
        for call, values in calls_with_values(tree):
            if bound_dotted(call.func, bound) not in UVICORN_STARTS:
                continue
            good.add(id(call.func))
            spread = [each.value for each in call.keywords if each.arg is None]
            for option, (names, what) in LISTENER_NEEDS.items():
                named = [each.value for each in call.keywords if each.arg == option]
                if named:
                    gives = all(bound_dotted(each, bound) in names for each in named)
                else:
                    gives = any(gives_option(each, values, bound, option) for each in spread)
                if not gives:
                    add(call, f"a listener without {what}")
        for node in ast.walk(tree):
            if not isinstance(node, ast.Name | ast.Attribute) or id(node) in good | types:
                continue
            name = bound_dotted(node, bound)
            if name in UVICORN_STARTS:
                add(node, f"{name} is handed on, and not called here")
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name in UVICORN_COMMANDS or (ref.name or "").startswith("uvicorn.workers."):
                found.append(Violation(shown, ref.line, "listeners", f"imports {ref.name}"))
        if own == "brain.core.http_reads":
            for node in listener_options(tree):
                value = getattr(node, "value", None)
                if isinstance(value, ast.Call) and len(value.args) == 1:
                    value = value.args[0]  # MappingProxyType
                for option, (_, what) in LISTENER_NEEDS.items():
                    if value is None or not gives_option(value, {}, bound, option):
                        add(node, f"LISTENER without {what}")
        if own in LISTENER_MODULES:
            for node in tree.body:
                if not isinstance(node, ast.FunctionDef) or node.name != LISTENER_FUNCTION:
                    continue
                values = assigned_values(ast.walk(node))
                for each in ast.walk(node):
                    if not isinstance(each, ast.Return):
                        continue
                    for option, (_, what) in LISTENER_NEEDS.items():
                        given = each.value
                        if given is None or not gives_option(given, values, bound, option):
                            add(each, f"options without {what}")
    return found


# M05-7 decision 1: one core module starts processes (the `git` adapter); M07-5 decision 4 adds
# one call of the `docling` adapter (DOCLING_PROCESS_PATH).
GIT_PROCESS_PATH = ("core", "git_process.py")
PROCESS_MODULES = (
    "subprocess",
    "_posixsubprocess",
    "asyncio.subprocess",
    "multiprocessing",
    "concurrent.futures.process",
    "pty",
)
PROCESS_CALLS = tuple(
    dict.fromkeys(
        (
            "create_subprocess_exec",
            "create_subprocess_shell",
            "subprocess_exec",
            "subprocess_shell",
            "run_process",
            "open_process",
            "system",
            "popen",
            "ProcessPoolExecutor",
            *OS_PROCESS_CALLS,
        )
    )
)
DOTTED_PROCESS_MODULES = tuple(m for m in PROCESS_MODULES if "." in m)
# M07-5 decision 4: the `docling` adapter starts its parser child, by this one call only.
DOCLING_PROCESS_PATH = ("extraction", "docling_extractor.py")
DOCLING_PROCESS_NAMES = ("asyncio.subprocess", "create_subprocess_exec")
# What the adapter may reach through that module: its one call and what the call takes. Every
# name is matched whole, so ``asyncio.subprocess.create_subprocess_shell`` is not allowed.
DOCLING_PERMITTED = frozenset(
    (
        *DOCLING_PROCESS_NAMES,
        *(
            f"asyncio.subprocess.{name}"
            for name in ("DEVNULL", "PIPE", "Process", "create_subprocess_exec")
        ),
    )
)


def check_git_process(root: Path) -> list[Violation]:
    """Under ``src/brain`` only ``core/git_process.py`` imports a process module or uses a
    process call (M05-7 decision 1): the ``git`` argument list, environment and process start
    live there alone. ``extraction/docling_extractor.py`` may also import ``asyncio.subprocess``
    and use ``create_subprocess_exec`` (M07-5 decision 4). The ``network`` rule for connectors is
    unchanged."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = path.relative_to(root).parts
        if parts == GIT_PROCESS_PATH:
            continue
        allowed = DOCLING_PERMITTED if parts == DOCLING_PROCESS_PATH else frozenset[str]()
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None or ref.name in allowed:
                continue
            if any(under(ref.name, m) for m in PROCESS_MODULES):
                found.append(Violation(shown, ref.line, "git", f"imports {ref.name}"))
        for line, name in banned_uses(tree, PROCESS_CALLS, DOTTED_PROCESS_MODULES):
            if name not in allowed:
                found.append(Violation(shown, line, "git", f"uses {name}"))
    return found


# M05-7 decision 11: a connector uses `source.mirrors` and never builds a store or a mirror.
MIRROR_CLASSES = ("MirrorStore", "Mirror")


def names_a_mirror_class(node: ast.expr, bound: dict[str, str]) -> bool:
    name = dotted(node, bound)
    return name is not None and name.rpartition(".")[2] in MIRROR_CLASSES


def allowed_mirror_references(tree: ast.AST) -> set[int]:
    """Ids of the nodes inside an annotation or an ``isinstance``/``issubclass`` class argument."""
    roots: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.arg) and node.annotation is not None:
            roots.append(node.annotation)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.returns:
            roots.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            roots.append(node.annotation)
        elif isinstance(node, ast.Call) and called_name(node) in TYPE_CHECK_CALLS:
            roots.extend(node.args[1:2])
    return {id(inner) for root in roots for inner in ast.walk(root)}


def check_mirror_construct(root: Path) -> list[Violation]:
    """A connector module names ``MirrorStore`` or ``Mirror`` (by name, alias or attribute) only
    in an annotation or as an ``isinstance``/``issubclass`` class: never called, never reached
    for a class method or another attribute, never re-bound, never through ``getattr``."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = module_name(root, path).split(".")
        if not (len(parts) >= 3 and parts[1] == "connectors"):
            continue
        bound = import_bindings(tree)
        allowed = allowed_mirror_references(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name | ast.Attribute)
                and isinstance(node.ctx, ast.Load)
                and id(node) not in allowed
                and names_a_mirror_class(node, bound)
            ):
                found.append(Violation(shown, node.lineno, "mirror-construct", "uses the class"))
            elif (
                isinstance(node, ast.Call)
                and called_name(node) in NAMED_ATTRIBUTE_CALLS
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in MIRROR_CLASSES
            ):
                found.append(Violation(shown, node.lineno, "mirror-construct", "getattr"))
    return found


# M04-15: a connector reads `source.known`; it never builds the view or reaches the engine binding.
KNOWN_NAMES = ("KnownItems", "no_known_items", "known_binding")
KNOWN_BINDING_MODULES = ("brain.core.known_binding", "brain.core.catalog.known")


def names_the_known_binding(node: ast.expr, bound: dict[str, str]) -> bool:
    name = dotted(node, bound)
    if name is None:
        return False
    return name.rpartition(".")[2] in KNOWN_NAMES or any(
        under(name, module) for module in KNOWN_BINDING_MODULES
    )


def check_known_construct(root: Path) -> list[Violation]:
    """A connector module names ``KnownItems`` only in an annotation or as an ``isinstance`` class,
    and never imports or reaches the engine binding (``known_binding``, ``catalog.known``), by
    name, alias, attribute chain or ``getattr``."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = module_name(root, path).split(".")
        if not (len(parts) >= 3 and parts[1] == "connectors"):
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is not None and any(under(ref.name, m) for m in KNOWN_BINDING_MODULES):
                found.append(Violation(shown, ref.line, "known-construct", "imports the binding"))
        bound = import_bindings(tree)
        allowed = allowed_mirror_references(tree)  # annotations and isinstance classes
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name | ast.Attribute)
                and isinstance(node.ctx, ast.Load)
                and id(node) not in allowed
                and names_the_known_binding(node, bound)
            ):
                found.append(Violation(shown, node.lineno, "known-construct", "uses the class"))
            elif (
                isinstance(node, ast.Call)
                and called_name(node) in NAMED_ATTRIBUTE_CALLS
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in KNOWN_NAMES
            ):
                found.append(Violation(shown, node.lineno, "known-construct", "getattr"))
    return found


# M04-16 decision 4: a connector reads `source.local_roots`; only the core and `brain.testing`
# construct the operator's local roots, so a connector cannot widen them.
LOCAL_ROOTS_NAMES = ("LocalRoots", "no_local_roots", "allowed_local_roots", "local_roots_for")
LOCAL_ROOTS_MODULES = (
    "brain.core.local_roots",
    "brain.core.local_roots_config",
    "brain.core.local_roots_policy",
    "brain.testing.local_roots",
)


def names_the_local_roots(node: ast.expr, bound: dict[str, str]) -> bool:
    name = dotted(node, bound)
    if name is None:
        return False
    return name.rpartition(".")[2] in LOCAL_ROOTS_NAMES or any(
        under(name, module) for module in LOCAL_ROOTS_MODULES
    )


# M12-18 part 5 (decision 7): a view is not copied, rebuilt or written through either.
LOCAL_ROOTS_DUNDERS = ("__reduce__", "__reduce_ex__", "__init__")


def is_a_view(node: ast.expr) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "local_roots"


def names_a_view_dunder(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value in LOCAL_ROOTS_DUNDERS


def rebuilds_the_view(node: ast.AST, bound: dict[str, str]) -> bool:
    """``x.local_roots.__reduce__``, ``__reduce_ex__`` or ``__init__``, directly or through a
    call that takes the attribute's name; or ``object.__setattr__(x.local_roots, ...)``."""
    if isinstance(node, ast.Attribute):
        return node.attr in LOCAL_ROOTS_DUNDERS and is_a_view(node.value)
    if not isinstance(node, ast.Call):
        return False
    args = node.args
    name = called_name(node)
    if name == "__setattr__" and args and is_a_view(args[0]):
        return dotted(node.func, bound) in ("object.__setattr__", "builtins.object.__setattr__")
    named = name in NAMED_ATTRIBUTE_CALLS
    if named and len(args) >= 2 and is_a_view(args[0]) and names_a_view_dunder(args[1]):
        return True
    # ``x.local_roots.__getattribute__("__reduce__")``
    method_of_a_view = isinstance(node.func, ast.Attribute) and is_a_view(node.func.value)
    if named and method_of_a_view and args and names_a_view_dunder(args[0]):
        return True
    # ``attrgetter("__reduce__")(x.local_roots)``
    return (
        isinstance(node.func, ast.Call)
        and called_name(node.func) == "attrgetter"
        and any(names_a_view_dunder(argument) for argument in node.func.args)
        and any(is_a_view(argument) for argument in args)
    )


def check_local_roots_construct(root: Path) -> list[Violation]:
    """A connector module names ``LocalRoots`` only in an annotation or as an ``isinstance`` class:
    never called, re-bound or reached for an attribute, by name, alias, attribute chain or
    ``getattr``; it never names ``no_local_roots`` or the constructor helpers, and never imports
    the modules that build the view (``source.local_roots`` is the core's). On an expression that
    ends in ``.local_roots`` it also refuses ``__reduce__``, ``__reduce_ex__`` and ``__init__``
    and ``object.__setattr__``. A view held in a local variable of another name is not seen."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = module_name(root, path).split(".")
        if not (len(parts) >= 3 and parts[1] == "connectors"):
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is not None and any(under(ref.name, m) for m in LOCAL_ROOTS_MODULES):
                found.append(
                    Violation(shown, ref.line, "local-roots-construct", "imports the builder")
                )
        bound = import_bindings(tree)
        allowed = allowed_mirror_references(tree)  # annotations and isinstance classes
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name | ast.Attribute)
                and isinstance(node.ctx, ast.Load)
                and id(node) not in allowed
                and names_the_local_roots(node, bound)
            ):
                found.append(
                    Violation(shown, node.lineno, "local-roots-construct", "uses the class")
                )
            elif (
                isinstance(node, ast.Call)
                and called_name(node) in NAMED_ATTRIBUTE_CALLS
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in LOCAL_ROOTS_NAMES
            ):
                found.append(Violation(shown, node.lineno, "local-roots-construct", "getattr"))
            elif isinstance(node, ast.Call | ast.Attribute) and reaches_the_view_class(node, bound):
                found.append(
                    Violation(shown, node.lineno, "local-roots-construct", "the view's class")
                )
            if isinstance(node, ast.Call | ast.Attribute) and rebuilds_the_view(node, bound):
                found.append(
                    Violation(shown, node.lineno, "local-roots-construct", "rebuilds the view")
                )
    return found


def reaches_the_view_class(node: ast.AST, bound: dict[str, str]) -> bool:
    """``type(x.local_roots)`` or ``x.local_roots.__class__``: the class reached from a view."""
    if isinstance(node, ast.Call) and called_name(node) == "type" and len(node.args) == 1:
        name = dotted(node.args[0], bound)
        return name is not None and name.rpartition(".")[2] == "local_roots"
    if isinstance(node, ast.Attribute) and node.attr == "__class__":
        name = dotted(node.value, bound)
        return name is not None and name.rpartition(".")[2] == "local_roots"
    return False


# M08-1 criterion 14: the embeddings wire format lives in one module and the HTTP adapter is built
# only by the composition root (`worker/`), the readiness registration, the local stand-in,
# `evaluation/embedding_main.py` (M11-5) and `api/search_engines.py` (M10-3). The `evaluation` row
# of the package table does not lift this rule: `evaluation` may import `core`, but the adapter is
# named only in these paths.
WIRE_LITERAL = "v1/embeddings"
WIRE_MODULES = ("brain.core.http_embedder", "brain.core.embeddings_wire")
WIRE_LITERAL_PATHS = (("core", "embeddings_wire.py"), ("testing", "embeddings_stand_in.py"))
WIRE_IMPORT_PATHS = (
    ("core", "http_embedder.py"),
    ("core", "embeddings_wire.py"),
    ("core", "health.py"),
    ("testing", "embeddings_stand_in.py"),
    ("evaluation", "embedding_main.py"),  # M11-5: the one entry point that builds the adapter
    ("api", "search_engines.py"),  # M10-3: the read API's own query embedder
)


def check_embeddings_wire(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = path.relative_to(root).parts
        if parts not in WIRE_LITERAL_PATHS:
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and WIRE_LITERAL in node.value
                ):
                    found.append(
                        Violation(shown, node.lineno, "embeddings-wire", "the wire path literal")
                    )
        if parts in WIRE_IMPORT_PATHS or parts[0] == "worker":
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name and any(under(ref.name, module) for module in WIRE_MODULES):
                found.append(Violation(shown, ref.line, "embeddings-wire", f"imports {ref.name}"))
    return found


def mentions_coverage(name: str) -> bool:
    """A name that can stand for the raw counts (the pure ``coverage_policy`` is allowed)."""
    lowered = name.lower()
    return "coverage" in lowered and lowered != "coverage_policy"


def check_coverage_counts(root: Path) -> list[Violation]:
    """Only ``brain.core``, ``brain.permissions`` and ``brain.testing`` may reach the raw counts.

    Every other module (``api``, ``config``, any package added later) may not import
    ``brain.core.coverage``, import ``brain`` or ``brain.core`` as a package (which would let
    ``core.coverage`` be reached by attribute), use a dynamic import without a literal name, use
    a name, attribute or import alias that mentions coverage (``from brain.core.item_writes import
    coverage as c`` included: a module may re-export it), or hold a string that mentions coverage
    (a query, a name given to ``getattr``). A name built from pieces that each avoid the word is
    not caught here; review reads the diff of any caller-facing module for it.
    """
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if path.relative_to(root).parts[0] in COUNTS_ALLOWED:
            continue
        names_only = path.relative_to(root).parts in GRANTS_POLICY

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "coverage-counts", detail))

        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                add(ref.line, "dynamic import without a literal name")
            elif under(ref.name, RAW_COVERAGE_MODULE):
                add(ref.line, f"imports {ref.name}")
            elif ref.name in PACKAGE_IMPORTS or ref.name == "brain.core.*":
                add(ref.line, f"imports {ref.name}, which reaches {RAW_COVERAGE_MODULE}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and mentions_coverage(node.attr):
                add(node.lineno, f"attribute {node.attr}")
            elif isinstance(node, ast.Name) and mentions_coverage(node.id):
                add(node.lineno, f"name {node.id}")
            elif isinstance(node, ast.ImportFrom) and any(
                mentions_coverage(part) for part in (node.module or "").split(".")
            ):
                add(node.lineno, f"imports from {node.module}")
            elif isinstance(node, ast.alias) and any(
                mentions_coverage(part)
                for part in [*node.name.split("."), *(node.asname or "").split(".")]
            ):
                add(getattr(node, "lineno", 0), f"imports {node.name} as {node.asname}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "coverage" in node.value.lower()
                and not names_only
            ):
                add(node.lineno, "a string that mentions coverage")
        if names_only:
            found.extend(grants_queries(path, shown, "coverage-counts", "coverage"))
            continue
        for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for name in RAW_COVERAGE_NAMES:
                if name in text:
                    add(number, name)
    return found


def is_type_call(node: ast.expr) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type"


def import_bindings(tree: ast.AST) -> dict[str, str]:
    """Each name an absolute import binds, mapped to the dotted name it stands for."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                bound[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return bound


def dotted(node: ast.expr, bound: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return bound.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = dotted(node.value, bound)
        return None if base is None else f"{base}.{node.attr}"
    return None


def class_arguments(node: ast.expr) -> Iterator[ast.expr]:
    """The classes an ``isinstance`` argument names: a bare class, tuple members, ``|`` members."""
    if isinstance(node, ast.Tuple):
        for element in node.elts:
            yield from class_arguments(element)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        yield from class_arguments(node.left)
        yield from class_arguments(node.right)
    else:
        yield node


def from_abc_origin(name: str | None) -> bool:
    return name is not None and any(name.startswith(origin + ".") for origin in ABC_ORIGINS)


def check_exact_type(root: Path) -> list[Violation]:
    """No exact-type check that a metaclass, a property or a protocol could answer differently,
    in the modules that check connector- or adapter-supplied values (``core/connector_*.py`` and
    the modules of ``EXACT_TYPE_MODULES``, directly under ``core/``, and every module of
    ``brain.extraction``). Refused, with file and line: ``type(...)`` compared with ``==``, ``!=``,
    ``in`` or ``not in``, or reached through ``__name__``, ``__qualname__`` or ``__module__`` in a
    comparison, or ``type(...).__eq__``, ``__ne__`` or ``__contains__``; ``isinstance`` or
    ``issubclass`` (bare, or through ``builtins``) against a class from ``collections.abc``,
    ``typing``, ``numbers`` or ``abc``, also through a name assigned such a class (``=``, ``:=``,
    an annotated assignment, a ``type`` statement); any assignment of ``isinstance`` or
    ``issubclass``; a ``match`` class pattern against such a class; any read of ``__class__``;
    ``getattr`` of ``collections``, ``collections.abc``, ``typing``, ``numbers`` or ``abc``, or a
    dynamic import of one of them; an ``operator`` comparison function given a ``type(...)``
    argument; the name ``runtime_checkable``. ``type(x) is C``, ``is_exactly`` and ``isinstance``
    or a class pattern with a concrete class are allowed.

    It does NOT catch: a name built at run time; an alias imported from another module (``from
    brain.core.x import M`` where ``x`` holds ``M = Mapping``); an alias made by tuple unpacking;
    ``functools.partial(isinstance, ...)``; ``__builtins__``; ``vars()`` or ``dir()`` of an ABC
    module; a metaclass on a concrete class.
    """
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if not in_exact_type_scope(root, path):
            continue
        bound = import_bindings(tree)
        aliases = abc_aliases(tree, bound)
        scope = {**bound, **aliases}
        for line, detail in exact_type_problems(tree, scope):
            found.append(Violation(shown, line, "exact-type", detail))
    return found


def in_exact_type_scope(root: Path, path: Path) -> bool:
    parts = path.relative_to(root).parts
    if parts[0] == "extraction" and len(parts) >= 2:
        return True
    return (
        len(parts) == 2
        and parts[0] == "core"
        and (parts[1].startswith("connector_") or parts[1] in EXACT_TYPE_MODULES)
    )


def assignments(tree: ast.AST) -> Iterator[tuple[ast.AST, str, ast.expr]]:
    """(node, name, value) of each assignment to a plain name: ``=``, ``:=``, ``x: T = v`` and
    ``type X = v``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    yield node, target.id, node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.value is not None:
                yield node, node.target.id, node.value
        elif isinstance(node, ast.NamedExpr):
            yield node, node.target.id, node.value
        elif isinstance(node, ast.TypeAlias):
            yield node, node.name.id, node.value


def abc_aliases(tree: ast.AST, bound: dict[str, str]) -> dict[str, str]:
    """Names assigned a class that resolves to an ABC origin, to a fixed point (``M2 = M``)."""
    aliases: dict[str, str] = {}
    changed = True
    while changed:
        changed = False
        scope = {**bound, **aliases}
        for _, name, value in assignments(tree):
            origin = dotted(value, scope)
            if from_abc_origin(origin) and aliases.get(name) != origin and origin is not None:
                aliases[name] = origin
                changed = True
    return aliases


def is_type_attribute(node: ast.expr, names: tuple[str, ...]) -> bool:
    return isinstance(node, ast.Attribute) and node.attr in names and is_type_call(node.value)


def exact_type_problems(tree: ast.AST, scope: dict[str, str]) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            for index, op in enumerate(node.ops):
                pair = (operands[index], operands[index + 1])
                if isinstance(op, TYPE_COMPARISONS) and any(is_type_call(o) for o in pair):
                    yield line, "type(...) compared"
            if any(is_type_attribute(o, TYPE_NAME_ATTRIBUTES) for o in operands):
                yield line, "type(...) name compared"
        elif isinstance(node, ast.Attribute):
            if node.attr == "__class__":
                yield line, "reads __class__"
            elif is_type_attribute(node, TYPE_COMPARE_METHODS):
                yield line, f"type(...).{node.attr}"
            elif node.attr == "runtime_checkable":
                yield line, "runtime_checkable"
        elif isinstance(node, ast.Name):
            if node.id == "runtime_checkable":
                yield line, "runtime_checkable"
        elif isinstance(node, ast.ImportFrom):
            if any(alias.name == "runtime_checkable" for alias in node.names):
                yield line, "imports runtime_checkable"
        elif isinstance(node, ast.MatchClass):
            name = dotted(node.cls, scope)
            if from_abc_origin(name):
                yield line, f"match class pattern {name}"
        elif isinstance(node, ast.Call):
            yield from exact_type_call_problems(node, scope)
    for node, _, value in assignments(tree):
        if dotted(value, scope) in TYPE_CHECK_FUNCTIONS:
            yield getattr(node, "lineno", 0), f"aliases {dotted(value, scope)}"


def exact_type_call_problems(node: ast.Call, scope: dict[str, str]) -> Iterator[tuple[int, str]]:
    function = dotted(node.func, scope)
    if function in TYPE_CHECK_FUNCTIONS and len(node.args) >= 2:
        for argument in class_arguments(node.args[1]):
            name = dotted(argument, scope)
            if from_abc_origin(name):
                yield node.lineno, f"{function} {name}"
    elif function == "getattr" and node.args and dotted(node.args[0], scope) in ABC_MODULES:
        yield node.lineno, f"getattr of {dotted(node.args[0], scope)}"
    elif (
        function is not None
        and under(function, "operator")
        and function.rpartition(".")[2] in OPERATOR_COMPARISONS
        and any(is_type_call(argument) for argument in node.args)
    ):
        yield node.lineno, f"{function} of type(...)"
    is_dynamic, literal = dynamic_target(node)
    if is_dynamic and literal in ABC_MODULES:
        yield node.lineno, f"dynamic import of {literal}"


# --- M12-7 criterion 8: only the operator writes secret bindings; one file reader -------------

BINDINGS_MODULE = "brain.core.catalog.secret_bindings"
BINDINGS_TABLE = "source_secret_bindings"
BINDINGS_PATH = ("core", "catalog", "secret_bindings.py")
BINDINGS_WRITERS = ("brain.operations", "brain.testing")  # M12-8's package, ahead of it
BINDINGS_READER = "brain.core.engine_source"  # may import `get` only
BINDINGS_REMOVER = "brain.core.catalog.source_removal"  # of the writers, `unbind` only (M13-4)
BINDINGS_BARRED = ("brain.api", "brain.permissions", "brain.extraction", "brain.connectors")
BINDINGS_WRITES = ("bind", "unbind")
BINDINGS_STRING = re.compile(r"[\w.]*secret_bindings[\w.]*")
READER_FUNCTIONS = {
    "file_secret_reader": ("brain.core.secret_refs", "brain.core.engine_source"),
    "read_secret_file": ("brain.core.secret_refs", "brain.core.engine_source"),
    "settings_secret": ("brain.core.secret_refs", "brain.core.http_embedder"),
    "read_source_secret_file": ("brain.core.secret_refs",),  # M13-2
    "open_source_secrets": (  # the directory both the reader and the writer work in
        "brain.core.source_secret_dir",
        "brain.core.secret_refs",
        "brain.core.source_secret_listing",  # what the writer opens it with too (M13-41)
    ),
}
READ_SECRET = "brain.config.read_secret"


def binding_import_problem(module: str, ref: str) -> str | None:
    """Why ``module`` may not import ``ref`` (a dotted name under the bindings module), or None."""
    if any(under(module, barred) for barred in BINDINGS_BARRED):
        return f"imports {ref}"
    if module == BINDINGS_READER:
        return None if ref == f"{BINDINGS_MODULE}.get" else f"imports {ref} (only get)"
    if module == BINDINGS_REMOVER and ref == f"{BINDINGS_MODULE}.unbind":
        return None
    if ref == BINDINGS_MODULE or ref.rpartition(".")[2] in (*BINDINGS_WRITES, "*"):
        return f"imports {ref}"
    return None


def check_secret_bindings(root: Path) -> list[Violation]:
    """``bind`` and ``unbind`` are reached only by the module itself, ``brain.operations`` and
    ``brain.testing``, and ``unbind`` by the removal of a source; the engine imports ``get`` alone;
    ``api``, ``permissions``, ``extraction``
    and the connectors import nothing of it; nobody reaches it through ``brain.core.catalog``
    (a ``*`` import, the ``secret_bindings`` attribute or a string naming it) or by a dynamic
    import without a literal name; only the module itself names its table."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        rel = path.relative_to(root).parts
        if rel in GRANTS_POLICY:
            found.extend(grants_queries(path, shown, "secret-bindings-write", BINDINGS_TABLE))
        elif rel != BINDINGS_PATH:
            for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if BINDINGS_TABLE in text:
                    found.append(Violation(shown, number, "secret-bindings-write", BINDINGS_TABLE))
        module = module_name(root, path)
        if module == BINDINGS_MODULE or any(under(module, w) for w in BINDINGS_WRITERS):
            continue

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "secret-bindings-write", detail))

        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                add(ref.line, "dynamic import without a literal name")
            elif ref.name == "brain.core.catalog.*":
                add(ref.line, f"imports {ref.name}, which reaches {BINDINGS_MODULE}")
            elif under(ref.name, BINDINGS_MODULE):
                problem = binding_import_problem(module, ref.name)
                if problem is not None:
                    add(ref.line, problem)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "secret_bindings":
                add(node.lineno, "attribute secret_bindings")
            elif isinstance(node, ast.Name) and node.id == "secret_bindings":
                add(node.lineno, "name secret_bindings")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and BINDINGS_STRING.fullmatch(node.value)
            ):
                add(node.lineno, "a string naming secret_bindings")
    return found


# M13-2 decision 12: only the operator's path stores, lists or deletes entered credentials. The
# listing is a module of its own since M13-41.
SOURCE_SECRETS_NAMES = ("source_secrets", "source_secret_listing")
SOURCE_SECRETS_MODULES = tuple(f"brain.core.{name}" for name in SOURCE_SECRETS_NAMES)
SOURCE_SECRETS_WRITERS = ("brain.operations", "brain.testing")
SOURCE_SECRETS_STRING = re.compile(r"([\w.]*\.)?(source_secrets|source_secret_listing)(\.[\w.]*)?")


def check_source_secrets(root: Path) -> list[Violation]:
    """``brain.core.source_secrets`` and ``brain.core.source_secret_listing`` are reached only by
    ``brain.operations``, ``brain.testing`` and each other: nobody else imports one or a name in it,
    reaches it through ``brain.core`` (a ``*`` import, the attribute of its name or a string naming
    it), or has a dynamic import without a literal name."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        if any(under(module, ok) for ok in (*SOURCE_SECRETS_MODULES, *SOURCE_SECRETS_WRITERS)):
            continue

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "source-secrets-write", detail))

        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                add(ref.line, "dynamic import without a literal name")
            elif ref.name == "brain.core.*" or any(
                under(ref.name, each) for each in SOURCE_SECRETS_MODULES
            ):
                add(ref.line, f"imports {ref.name}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in SOURCE_SECRETS_NAMES:
                add(node.lineno, f"attribute {node.attr}")
            elif isinstance(node, ast.Name) and node.id in SOURCE_SECRETS_NAMES:
                add(node.lineno, f"name {node.id}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and SOURCE_SECRETS_STRING.fullmatch(node.value)
            ):
                add(node.lineno, "a string naming the source secrets")
    return found


# M13-3 decision 9: only the composition root builds the operator token authenticator, for the
# console's token and for that of the operator MCP server (M13-15 decision 10).
OPERATOR_TOKEN_MODULE = "brain.core.operator_token"
OPERATOR_TOKEN_USER = "brain.worker"
OPERATOR_TOKEN_NAMES = frozenset({"operator_token", "operator_mcp_token"})
OPERATOR_TOKEN_STRING = re.compile(r"([\w.]*\.)?operator_(mcp_)?token(\.[\w.]*)?")
PLATFORM_NAMES_MODULE = "brain.core.secret_binding_policy"


def platform_name_strings(tree: ast.Module) -> set[int]:
    """The string nodes inside the value of ``PLATFORM_SECRET_NAMES`` (by ``id``)."""
    return {
        id(node)
        for statement in tree.body
        if isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
        and statement.target.id == "PLATFORM_SECRET_NAMES"
        and statement.value is not None
        for node in ast.walk(statement.value)
        if isinstance(node, ast.Constant)
    }


# M10-19 decision 4: only the two processes that serve callers check the callers' tokens.
CALLER_TOKENS_MODULE = "brain.core.caller_tokens"
CALLER_TOKENS_USERS = ("brain.api.__main__", "brain.mcp.__main__")
CALLER_TOKENS_THROUGH = ("*", "CallerTokenAuthenticator", "caller_tokens")
CALLER_TOKENS_STRING = re.compile(r"([\w.]*\.)?caller_tokens(\.[\w.]*)?")


def check_operator_token(root: Path) -> list[Violation]:
    """``brain.core.operator_token`` is reached only by ``brain.worker`` and itself: nobody else
    imports it or a name in it, reaches it through ``brain.core`` (a ``*`` import, the
    ``operator_token`` attribute or a string naming it), or has a dynamic import without a literal
    name. The same for ``operator_mcp_token``, the name of its second file. The two names in
    ``PLATFORM_SECRET_NAMES`` are the only such strings allowed."""
    return _closed_module(
        root,
        "operator-token",
        OPERATOR_TOKEN_MODULE,
        (OPERATOR_TOKEN_USER,),
        OPERATOR_TOKEN_NAMES,
        OPERATOR_TOKEN_STRING,
    )


def check_caller_tokens(root: Path) -> list[Violation]:
    """``brain.core.caller_tokens`` is reached only by the two entry points that serve callers and
    itself, in any of the ways that ``check_operator_token`` refuses; and what an entry point has
    imported is not imported from it either."""
    found = _closed_module(
        root,
        "caller-tokens",
        CALLER_TOKENS_MODULE,
        CALLER_TOKENS_USERS,
        frozenset({"caller_tokens", "CallerTokenAuthenticator"}),
        CALLER_TOKENS_STRING,
    )
    through = {f"{user}.{name}" for user in CALLER_TOKENS_USERS for name in CALLER_TOKENS_THROUGH}
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        if any(under(module, ok) for ok in (CALLER_TOKENS_MODULE, *CALLER_TOKENS_USERS)):
            continue
        found += [
            Violation(shown, ref.line, "caller-tokens", f"imports {ref.name}")
            for ref in imports_of(tree, package_of(root, path))
            if ref.name in through
        ]
    return found


def _closed_module(
    root: Path,
    rule: str,
    closed: str,
    users: tuple[str, ...],
    names: frozenset[str],
    named: re.Pattern[str],
) -> list[Violation]:
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        if any(under(module, ok) for ok in (closed, *users)):
            continue
        allowed = platform_name_strings(tree) if module == PLATFORM_NAMES_MODULE else set()

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, rule, detail))

        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                add(ref.line, "dynamic import without a literal name")
            elif ref.name == "brain.core.*" or under(ref.name, closed):
                add(ref.line, f"imports {ref.name}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in names:
                add(node.lineno, f"attribute {node.attr}")
            elif isinstance(node, ast.Name) and node.id in names:
                add(node.lineno, f"name {node.id}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in allowed
                and named.fullmatch(node.value)
            ):
                add(node.lineno, "a string naming an operator token")
    return found


# M13-4 decision 9: only the operator's path sees every source or removes one. M12-3 decision 4:
# only it reads the unfiltered counts and reasons of a source. M13-20 decision 1: and the name of
# any source, and the extraction stalls of all.
SOURCE_OVERVIEW_MODULES = (
    "brain.core.catalog.gap_counts",
    "brain.core.catalog.source_names",
    "brain.core.catalog.source_overview",
    "brain.core.catalog.source_removal",
    "brain.core.catalog.stall_list",
)
SOURCE_OVERVIEW_USERS = ("brain.operations", "brain.testing")
SOURCE_OVERVIEW_NAMES = frozenset(
    {"gap_counts", "source_names", "source_overview", "source_removal", "stall_list"}
)
# M12-50 decision 3: one function of the evidence module gives an unfiltered count. Only
# ``gap_counts`` calls it, so ``brain.operations`` is not among its users.
UNREADABLE_COUNT = "count_unreadable"
UNREADABLE_COUNT_MODULE = "brain.core.catalog.evidence"
UNREADABLE_COUNT_USERS = ("brain.core.catalog.gap_counts", "brain.testing")


def check_source_overview(root: Path) -> list[Violation]:
    """The modules of :data:`SOURCE_OVERVIEW_MODULES` are reached only by ``brain.operations``,
    ``brain.testing`` and, each, itself: nobody else imports one or a name in
    it, reaches it through ``brain.core.catalog`` (a ``*`` import, the attribute or a string naming
    it), or has a dynamic import without a literal name. In the same forms,
    ``evidence.count_unreadable`` is reached only by ``gap_counts`` and ``brain.testing``."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        operator = any(under(module, user) for user in SOURCE_OVERVIEW_USERS)
        counts = any(under(module, user) for user in UNREADABLE_COUNT_USERS)
        barred = [] if operator else [name for name in SOURCE_OVERVIEW_MODULES if name != module]
        names = frozenset() if operator else SOURCE_OVERVIEW_NAMES
        if not counts:
            names |= {UNREADABLE_COUNT}

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "source-overview", detail))

        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                if not operator:
                    add(ref.line, "dynamic import without a literal name")
            elif (
                (ref.name == "brain.core.catalog.*" and not operator)
                or any(under(ref.name, b) for b in barred)
                or (ref.name == f"{UNREADABLE_COUNT_MODULE}.*" and not counts)
                or (UNREADABLE_COUNT in ref.name.split(".") and not counts)
            ):
                add(ref.line, f"imports {ref.name}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in names:
                add(node.lineno, f"attribute {node.attr}")
            elif isinstance(node, ast.Name) and node.id in names:
                add(node.lineno, f"name {node.id}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and re.fullmatch(r"[\w.]+", node.value)
                and not names.isdisjoint(node.value.split("."))
            ):
                add(node.lineno, "a string naming a source-overview module or function")
    return found


# M12-81 decision 5: a reconcile knows a deleted item by the number of its last change
# (``catalog.snapshot``), so whoever writes the change log, or ``deleted_at`` of an asset, holds the
# source's checkpoint lock. These are the functions that write it and the modules that use them,
# each looked at for that. A new user needs the lock, and then a line here.
CHANGE_LOG_WRITERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "apply_change": (
        "brain.core.catalog.assets",
        (
            "brain.core.ingest_apply",  # the batch's transaction, which holds the lock
            "brain.core.ingest_writes",
            "brain.core.reconcile_apply",  # the reconcile's write transaction, likewise
            "brain.core.reconcile_removal",
        ),
    ),
    "record_failed": ("brain.core.catalog.failures", ("brain.core.item_writes",)),
    "record_failure": (
        "brain.core.item_writes",
        (
            "brain.core.ingest_apply",
            "brain.core.ingest_item",
            "brain.core.reconcile_apply",
            "brain.core.reconcile_removal",
        ),
    ),
    "purge_items": ("brain.core.catalog.purge", ("brain.operations.purge_run",)),
}
CHANGE_LOG_FREE = "brain.testing"
CHANGE_LOG_TABLE_MODULES = frozenset(
    {"brain.core.catalog.assets", "brain.core.catalog.failures", "brain.core.catalog.purge"}
)
DELETED_AT_MODULES = frozenset({"brain.core.catalog.assets", "brain.core.catalog.purge"})
# M12-66: the table's name alone, which a statement put together elsewhere could take, and the
# private writers of ``assets``: each writes without the checks of ``apply_change``.
CHANGE_LOG_NAME = re.compile(r'\s*(?:"?\w+"?\s*\.\s*)?"?asset_changes"?\s*')
CHANGE_LOG_NAMERS = frozenset(
    {*CHANGE_LOG_TABLE_MODULES, "brain.operations.database_grants_tables_policy"}
)
ASSETS_MODULE = "brain.core.catalog.assets"
ASSETS_PRIVATE = frozenset({"_apply", "_lock", "_log"})
SQL_COMMENT = re.compile(r"/\*(?:(?!/\*|\*/).)*\*/|--[^\n]*", re.DOTALL)


def _without_comments(text: str) -> str:
    """A folded text without its SQL comments, the innermost of nested ones first."""
    while (less := SQL_COMMENT.sub(" ", text)) != text:
        text = less
    return text


def _writes_table(text: str, table: str) -> bool:
    """Whether a folded text has a statement that writes the table, with or without its schema,
    quotes or ``ONLY``, behind an SQL comment, or as any table of a ``TRUNCATE``. The text is read
    with its comments too: what looks like one can be part of a string."""
    named = r'(?:only\s+)?(?:"?\w+"?\s*\.\s*)?"?' + table + r"\b"
    statement = re.compile(
        r"\b(?:(?:insert\s+into|update|delete\s+from|merge\s+into|copy|alter\s+table)\s+|"
        r'truncate(?:\s+table)?\s+(?:[\w."*\s]+,)*\s*)' + named
    )
    return any(statement.search(LOCKING.sub(" ", each)) for each in {text, _without_comments(text)})


def _reaches_assets(refs: Sequence[Ref], tree: ast.Module) -> bool:
    """Whether a module imports ``assets`` of the catalog, or has an attribute of that name."""
    return any(ref.name is not None and "assets" in ref.name.split(".") for ref in refs) or any(
        isinstance(node, ast.Attribute) and node.attr == "assets" for node in ast.walk(tree)
    )


def _private_writers(refs: Sequence[Ref], tree: ast.Module) -> list[tuple[int, str]]:
    """Where a module reaches ``ASSETS_PRIVATE``: an import; an attribute of anything but ``self``
    and ``cls``, or a string, in a module that has ``assets``; or a dotted string that names it."""
    found = [
        (ref.line, f"imports {ref.name}")
        for ref in refs
        if ref.name is not None
        and ref.name in {f"{ASSETS_MODULE}.{name}" for name in ASSETS_PRIVATE}
    ]
    has_it = _reaches_assets(refs, tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in ASSETS_PRIVATE:
            if has_it and not receiver_is(node.value, ("self", "cls")):
                found.append((node.lineno, f"attribute {node.attr} of assets"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            *before, last = node.value.split(".")
            if last in ASSETS_PRIVATE and (before[-1:] == ["assets"] or (has_it and not before)):
                found.append((node.lineno, "a string naming a private writer of assets"))
    return found


def check_change_log_writers(root: Path) -> list[Violation]:
    """Each function of ``CHANGE_LOG_WRITERS`` is reached only by its own module, by the modules
    named there and by ``brain.testing``, in every form that ``source-overview`` knows: nobody else
    imports it (a ``*`` import of its module too), has it as an attribute, a name or a string, and
    none of the others has a dynamic import without a literal name. A text, folded as
    ``collection-states`` does, that writes rows of ``asset_changes`` is only in ``assets``,
    ``failures`` and ``purge`` of the catalog, and so is a text that is exactly the table's name,
    but for the policy of the database roles; one that writes ``assets`` and names ``deleted_at``
    only in ``assets`` and ``purge``. The private writers of ``assets`` are reached by nobody
    else."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        if under(module, CHANGE_LOG_FREE):
            continue
        barred = {
            name: home
            for name, (home, users) in CHANGE_LOG_WRITERS.items()
            if module != home and module not in users
        }

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "change-log-writers", detail))

        refs = list(imports_of(tree, package_of(root, path)))
        if module != ASSETS_MODULE:
            for line, detail in _private_writers(refs, tree):
                add(line, detail)
        for ref in refs:
            if ref.name is None:
                add(ref.line, "dynamic import without a literal name")
            elif not barred.keys().isdisjoint(ref.name.split(".")) or ref.name in {
                f"{home}.*" for home in barred.values()
            }:
                add(ref.line, f"imports {ref.name}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in barred:
                add(node.lineno, f"attribute {node.attr}")
            elif isinstance(node, ast.Name) and node.id in barred:
                add(node.lineno, f"name {node.id}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and re.fullmatch(r"[\w.]+", node.value)
                and not barred.keys().isdisjoint(node.value.split("."))
            ):
                add(node.lineno, "a string naming a function that writes the change log")
        try:
            folded = texts(path.read_bytes()).folded
        except Unreadable as exc:
            add(exc.line, "cannot be read as Python reads it")
            continue
        for line, text in folded:
            if module not in CHANGE_LOG_TABLE_MODULES and _writes_table(text, "asset_changes"):
                add(line, "a statement that writes asset_changes")
            if module not in CHANGE_LOG_NAMERS and CHANGE_LOG_NAME.fullmatch(text):
                add(line, "a string that is the name of asset_changes")
            if (
                module not in DELETED_AT_MODULES
                and "deleted_at" in text
                and _writes_table(text, "assets")
            ):
                add(line, "a statement that writes deleted_at of assets")
    return found


# M13-16 decision 11: only the operator's path asks for, confirms and carries out requests. The
# other modules are parts of the first.
OPERATOR_REQUESTS_MODULES = (
    "brain.core.operator_requests",
    "brain.core.operator_request_bounds",
    "brain.core.operator_request_reads",
    "brain.core.operator_request_row",
    # M13-21: the loop that carries them out, and its pure part.
    "brain.core.operator_request_loop",
    "brain.core.operator_request_steps_policy",
    # M13-22: what the worker and the request runner have around the loop.
    "brain.core.operator_request_process",
    # M13-38: what ends the requests that would undo a switching off.
    "brain.core.operator_request_stop",
)
OPERATOR_REQUESTS_USERS = (
    *OPERATOR_REQUESTS_MODULES,
    *("brain.operations", "brain.worker", "brain.testing"),
)
OPERATOR_REQUESTS_NAMES = frozenset(name.rpartition(".")[2] for name in OPERATOR_REQUESTS_MODULES)


def check_operator_requests(root: Path) -> list[Violation]:
    """The modules of :data:`OPERATOR_REQUESTS_MODULES` are reached only by each other and by
    ``brain.operations``, ``brain.worker`` and ``brain.testing``, in every form that
    ``source-overview`` knows: nobody else imports one or a name in it, reaches it through
    ``brain.core`` (a ``*`` import, the attribute, a name or a string naming it), or has a dynamic
    import without a literal name. The read API, the MCP server of the callers, the connectors and
    every other part of the core are among the others."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        if any(under(module, user) for user in OPERATOR_REQUESTS_USERS):
            continue

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "operator-requests", detail))

        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                add(ref.line, "dynamic import without a literal name")
            elif ref.name == "brain.core.*" or any(
                under(ref.name, barred) for barred in OPERATOR_REQUESTS_MODULES
            ):
                add(ref.line, f"imports {ref.name}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in OPERATOR_REQUESTS_NAMES:
                add(node.lineno, f"attribute {node.attr}")
            elif isinstance(node, ast.Name) and node.id in OPERATOR_REQUESTS_NAMES:
                add(node.lineno, f"name {node.id}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and re.fullmatch(r"[\w.]+", node.value)
                and not OPERATOR_REQUESTS_NAMES.isdisjoint(node.value.split("."))
            ):
                add(node.lineno, "a string naming the module of the operator requests")
    return found


# M13-29: the tools of the operator MCP server reach the requests through the routes only, or a
# client could confirm one: the server has a connection to the catalog, and the table's trigger
# knows two names, not a person.
OPERATIONS = "brain.operations"
MCP_REQUESTS_FREE = "brain.operations.request_body_policy"  # pure: names of states, no request
MCP_REQUESTS_COMMAND = ("brain.operations.operator_tools_policy", "brain.operations.request_runner")
"""The table of the tools has a line for this command, by its name."""
OPERATOR_REQUESTS_TABLE = "operator_requests"
OPERATOR_REQUESTS_TABLE_USERS = (*OPERATOR_REQUESTS_MODULES, "brain.testing")


def _is_mcp_module(module: str) -> bool:
    package, _, name = module.rpartition(".")
    return package == OPERATIONS and (name.startswith("mcp_") or name == "operator_tools_policy")


def _is_request_module(name: str) -> bool:
    """Whether a dotted name is, or is in, a module ``request_*`` of ``brain.operations``."""
    return name.startswith(f"{OPERATIONS}.request_") and not under(name, MCP_REQUESTS_FREE)


def _within_operations(name: str, known: Collection[str]) -> Iterator[str]:
    """The modules of ``brain.operations`` that importing ``name`` runs."""
    while under(name, OPERATIONS):
        if name in known:
            yield name
        name = name.rpartition(".")[0]


def check_mcp_requests(root: Path) -> list[Violation]:
    """The modules ``mcp_*`` of ``brain.operations`` and ``operator_tools_policy``, and every
    module of that package that they import, directly or not, reach none of
    :data:`OPERATOR_REQUESTS_MODULES` and no module ``request_*`` of the package but
    ``request_body_policy``, in every form that ``source-overview`` knows, but for the name of a
    command (:data:`MCP_REQUESTS_COMMAND`). And a text, folded as
    ``collection-states`` does, that names the table of the requests stands only in those modules
    of the core, in the grants and in ``brain.testing``, a docstring too."""
    found: list[Violation] = []
    trees = {module_name(root, path): (path, shown, tree) for path, shown, tree in modules(root)}
    barred = {
        *OPERATOR_REQUESTS_NAMES,
        *(name.rpartition(".")[2] for name in trees if _is_request_module(name)),
    }

    def add(shown: str, line: int, detail: str) -> None:
        found.append(Violation(shown, line, "mcp-requests", detail))

    left = [module for module in trees if _is_mcp_module(module)]
    seen = set(left)
    while left:
        module = left.pop()
        path, shown, tree = trees[module]
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                add(shown, ref.line, "dynamic import without a literal name")
            elif (
                ref.name in ("brain.core.*", f"{OPERATIONS}.*")
                or _is_request_module(ref.name)
                or any(under(ref.name, each) for each in OPERATOR_REQUESTS_MODULES)
            ):
                add(shown, ref.line, f"imports {ref.name}")
            else:
                new = set(_within_operations(ref.name, trees)) - seen
                seen |= new
                left += new
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in barred:
                add(shown, node.lineno, f"attribute {node.attr}")
            elif isinstance(node, ast.Name) and node.id in barred:
                add(shown, node.lineno, f"name {node.id}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and re.fullmatch(r"[\w.]+", node.value)
                and (module, node.value) != MCP_REQUESTS_COMMAND
                and not barred.isdisjoint(node.value.split("."))
            ):
                add(shown, node.lineno, "a string naming a module of the operator requests")
    for module, (path, shown, _) in trees.items():
        if any(under(module, user) for user in OPERATOR_REQUESTS_TABLE_USERS) or module.startswith(
            f"{OPERATIONS}.database_grants_"
        ):
            continue
        try:
            folded = texts(path.read_bytes()).folded
        except Unreadable as exc:
            add(shown, exc.line, "cannot be read as Python reads it")
            continue
        for line, text in folded:
            if OPERATOR_REQUESTS_TABLE in text:
                add(shown, line, "a text that names the table of the operator requests")
    return found


# M13-29 decision 3: an operator without a token, for a name that a stored request holds.
OPERATOR_READ = "brain.operations.operator_read"
STORED_OPERATOR = "stored_operator"
STORED_OPERATOR_USERS = (OPERATOR_READ, "brain.operations.request_performer")
OPERATOR_CLASS = "Operator"
OPERATOR_IS = ("name", "door")  # what makes it another operator; ``stops`` does not


def _operators_made(
    tree: ast.AST, names: Collection[str], replaces: Collection[str]
) -> Iterator[tuple[int, str]]:
    """Where a module that imports from ``operator_read`` makes an ``Operator``, or has something as
    a value that can make one. ``names``: what the class is called there. ``replaces``: the names of
    ``replace`` of ``dataclasses`` or ``copy``.

    The class stands in types alone: an annotation, or between the brackets of ``Callable[...]``.
    ``type(x)`` is compared, or gives its ``__name__``. ``replace`` is called where it is named."""
    types: set[int] = set()
    made: set[int] = set()  # what is in a call there is no type
    named: set[int] = set()  # a ``type(x)`` that is looked at and not kept
    called: set[int] = set()
    for node in ast.walk(tree):
        held: list[ast.AST | None] = []
        if isinstance(node, ast.arg | ast.AnnAssign):
            held = [node.annotation]
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            held = [node.returns]
        elif isinstance(node, ast.Subscript):
            held = [node.slice]
        elif isinstance(node, ast.Attribute) and node.attr == "__name__":
            named.add(id(node.value))
        elif isinstance(node, ast.Compare):
            named |= {id(each) for each in (node.left, *node.comparators)}
        elif isinstance(node, ast.Call):
            called.add(id(node.func))
        parts = [part for each in held if each is not None for part in ast.walk(each)]
        calls = [part for part in parts if isinstance(part, ast.Call)]
        types |= {id(part) for part in parts}
        made |= {id(part) for each in calls for part in ast.walk(each)}
    types -= made
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        name = node.id if isinstance(node, ast.Name) else None
        attribute = node.attr if isinstance(node, ast.Attribute) else None
        if (name in names or attribute == OPERATOR_CLASS) and id(node) not in types:
            yield line, "has the class Operator as a value"
        elif isinstance(node, ast.Constant) and node.value == OPERATOR_CLASS:
            yield line, "names the class Operator in a string"
        elif attribute in ("__class__", "__replace__"):
            yield line, f"reaches {attribute}, which makes another one of an object"
        elif isinstance(node, ast.Call) and _is_type_of(node) and id(node) not in named:
            yield line, "has the class of an object as a value"
        elif (name in replaces or attribute == "replace") and id(node) not in called:
            yield line, "has replace as a value"
        elif (
            isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Name) and node.func.id in replaces)
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "replace")
            )
            and any(each.arg in (None, *OPERATOR_IS) for each in node.keywords)
        ):
            yield line, "copies an object with another name or door"


def _is_type_of(node: ast.Call) -> bool:
    return isinstance(node.func, ast.Name) and node.func.id == "type"


def check_stored_operator(root: Path) -> list[Violation]:
    """``OperatorReads.stored_operator`` is reached only by ``brain.operations.request_performer``:
    nobody else has it as an attribute, a name or a string. And only ``operator_read`` makes an
    ``Operator``. A module that imports from it, by whatever name, has nothing as a value that could
    (:func:`_operators_made`), and copies no object with another ``name`` or ``door``. Every other
    module takes the class from nowhere: one that has it from a third module is refused
    (``docs/work/M13-38.md`` decision 8)."""
    found: list[Violation] = []
    own = {
        module_name(root, path)
        for path, _, tree in modules(root)
        if any(isinstance(node, ast.ClassDef) and node.name == OPERATOR_CLASS for node in tree.body)
    }
    for path, shown, tree in modules(root):
        module = module_name(root, path)

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "stored-operator", detail))

        if module not in STORED_OPERATOR_USERS:
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr == STORED_OPERATOR:
                    add(node.lineno, f"attribute {STORED_OPERATOR}")
                elif isinstance(node, ast.Name) and node.id == STORED_OPERATOR:
                    add(node.lineno, f"name {STORED_OPERATOR}")
                elif isinstance(node, ast.Constant) and node.value == STORED_OPERATOR:
                    add(node.lineno, "a string naming it")
        if module == OPERATOR_READ:
            continue
        refs = list(imports_of(tree, package_of(root, path)))
        for ref in refs:
            giver, _, name = (ref.name or "").rpartition(".")
            if name == OPERATOR_CLASS and under(giver, root.name) and giver not in own:
                add(ref.line, f"has the class Operator from {giver}")
        if not any(ref.name is not None and under(ref.name, OPERATOR_READ) for ref in refs):
            if module not in own:
                for node in ast.walk(tree):
                    if isinstance(node, ast.Attribute) and node.attr == OPERATOR_CLASS:
                        add(node.lineno, "has the class Operator from another module")
            continue
        names, replaces = {OPERATOR_CLASS}, set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == OPERATOR_CLASS:
                        names.add(alias.asname or alias.name)
                    elif alias.name == "replace" and node.module in ("copy", "dataclasses"):
                        replaces.add(alias.asname or alias.name)
        for line, detail in _operators_made(tree, names, replaces):
            add(line, detail)
    return found


TAKING_REQUESTS = ("take", "start")
ABANDON_QUEUED = "abandon_queued"


def check_restored_requests(root: Path) -> list[Violation]:
    """While a module takes a request out of the queue (``take`` or ``start`` of
    ``brain.core.operator_requests``, imported or as an attribute in a module that imports it),
    that module has ``abandon_queued``: what empties a queue that a restore of the database brought
    back (``docs/work/M13-18.md``, amendment 3, point 8)."""
    home = "brain.core.operator_requests"
    users: list[Violation] = []
    for path, shown, tree in modules(root):
        if module_name(root, path) == home:
            if any(
                isinstance(node, ast.AsyncFunctionDef) and node.name == ABANDON_QUEUED
                for node in tree.body
            ):
                return []
            continue
        names = {ref.name: ref.line for ref in imports_of(tree, package_of(root, path))}
        lines = [names[name] for name in (f"{home}.{t}" for t in TAKING_REQUESTS) if name in names]
        if f"{home}.*" in names:
            lines.append(names[f"{home}.*"])
        if home in names:
            lines += [
                node.lineno
                for node in ast.walk(tree)
                if isinstance(node, ast.Attribute) and node.attr in TAKING_REQUESTS
            ]
        detail = f"takes a request, and {home} has no {ABANDON_QUEUED}"
        users += [Violation(shown, line, "restored-requests", detail) for line in lines]
    return users


# M13-28 decision 1 and its second amendment of 2026-12-25: a person's act alone takes away the mark
# of a source whose settings nobody has confirmed. No database right protects the column, and its
# default says "a person has confirmed", so the statements are looked at too.
SOURCE_CONFIRMATION = "brain.core.catalog.source_confirmation"
SOURCE_CONFIRMATION_NAME = "source_confirmation"
SOURCE_CONFIRMATION_USERS = (SOURCE_CONFIRMATION, "brain.operations", "brain.testing")
SOURCES_WRITER = "brain.core.catalog.sources"
UNCONFIRMED = re.compile(r"\bunconfirmed\b", re.IGNORECASE)
# A statement that can make a row of ``sources``.
_ADDS_A_SOURCE = re.compile(
    r"\b(?:insert\s+into|merge\s+into|copy)\s+(?:only\s+)?"
    r'(?:"?\w+"?\s*\.\s*)?"?sources\b',
    re.IGNORECASE,
)


def check_source_confirmed(root: Path) -> list[Violation]:
    """``source_confirmation`` is reached only by itself, ``brain.operations`` and
    ``brain.testing``, in every form that ``source-overview`` knows. A text, folded as
    ``collection-states`` does, that writes ``sources`` and names ``unconfirmed`` stands only in
    that module and in ``sources`` of the catalog; one that can add a row to ``sources``, whether it
    names the column or not, only in ``sources``. ``brain.testing`` may do all of it."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        if under(module, "brain.testing"):
            continue

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "source-confirmed", detail))

        if not any(under(module, user) for user in SOURCE_CONFIRMATION_USERS):
            for ref in imports_of(tree, package_of(root, path)):
                if ref.name is None:
                    add(ref.line, "dynamic import without a literal name")
                elif ref.name == "brain.core.catalog.*" or under(ref.name, SOURCE_CONFIRMATION):
                    add(ref.line, f"imports {ref.name}")
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr == SOURCE_CONFIRMATION_NAME:
                    add(node.lineno, f"attribute {node.attr}")
                elif isinstance(node, ast.Name) and node.id == SOURCE_CONFIRMATION_NAME:
                    add(node.lineno, f"name {node.id}")
                elif (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and re.fullmatch(r"[\w.]+", node.value)
                    and SOURCE_CONFIRMATION_NAME in node.value.split(".")
                ):
                    add(node.lineno, "a string naming the module that confirms a source")
        try:
            folded = texts(path.read_bytes()).folded
        except Unreadable as exc:
            add(exc.line, "cannot be read as Python reads it")
            continue
        for line, text in folded:
            if (
                module not in (SOURCE_CONFIRMATION, SOURCES_WRITER)
                and UNCONFIRMED.search(text)
                and _writes_table(text, "sources")
            ):
                add(line, "a statement that writes sources and names unconfirmed")
            if module != SOURCES_WRITER and _ADDS_A_SOURCE.search(text):
                add(line, "a statement that can add a row to sources")
    return found


# M13-39: a step of a request is no person's act, although a person confirmed the request. The
# operator of a confirmed request has the door of the console, and an `Ask` with that door takes
# the mark `unconfirmed` away. M13-25 adds its modules.
STEP_MODULES = (
    f"{OPERATIONS}.request_steps",
    f"{OPERATIONS}.request_source_steps",
    f"{OPERATIONS}.request_operator_steps",
)
# M13-25: the one field by which a step says that a person confirmed the settings.
CONFIRMED_FIELD = "confirmed_by_a_person"
CONFIRMED_HOLDER = f"{OPERATIONS}.console_actions"  # which holds it, false
CONFIRMED_SETTER = f"{OPERATIONS}.request_source_steps"
STEP_PERFORMER = f"{OPERATIONS}.request_performer"


def _annotated(tree: ast.AST) -> set[int]:
    """The nodes that stand in an annotation."""
    found: set[int] = set()
    for node in ast.walk(tree):
        notes: list[ast.expr | None] = []
        if isinstance(node, ast.arg | ast.AnnAssign):
            notes = [node.annotation]
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            notes = [node.returns]
        for note in notes:
            if note is not None:
                found |= {id(each) for each in ast.walk(note)}
    return found


def _is_channel_of_request(value: ast.expr) -> bool:
    return (
        isinstance(value, ast.Attribute)
        and value.attr == "channel"
        and isinstance(value.value, ast.Name)
        and value.value.id == "request"
    )


def _is_ask(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "Ask") or (
        isinstance(node, ast.Attribute) and node.attr == "Ask"
    )


def _sets_confirmed(tree: ast.AST, module: str) -> Iterator[int]:
    """The lines that give the field a value that they may not: any but ``console_actions``'s
    False and, in the step ``edit``, a value that is no literal."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value = node.value
        if not any(isinstance(t, ast.Attribute) and t.attr == CONFIRMED_FIELD for t in targets):
            continue
        literal = isinstance(value, ast.Constant)
        false = isinstance(value, ast.Constant) and value.value is False
        if not (module == CONFIRMED_HOLDER and false) and not (
            module == CONFIRMED_SETTER and not literal
        ):
            yield node.lineno


def check_request_steps(root: Path) -> list[Violation]:
    """``request_performer`` and the modules of its steps (``request_steps*``) make an ``Ask``
    only as a call with ``door=request.channel``, give no ``person=`` a value but ``False``, set no
    ``door``, and do not reach ``source_confirmation``. Over all modules: ``confirmed_by_a_person``
    is set by the step ``edit`` alone, and never to a literal."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        for line in _sets_confirmed(tree, module):
            found.append(Violation(shown, line, "request-steps", f"sets {CONFIRMED_FIELD}"))
        if module != STEP_PERFORMER and not module.startswith(STEP_MODULES):
            continue

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "request-steps", detail))

        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                add(ref.line, "dynamic import without a literal name")
            elif ref.name == "brain.core.catalog.*" or under(ref.name, SOURCE_CONFIRMATION):
                add(ref.line, f"imports {ref.name}")
        allowed = _annotated(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if _is_ask(node.func):
                    allowed.add(id(node.func))
                    given = {word.arg: word.value for word in node.keywords}
                    door = given.get("door")
                    spread = None in given or any(isinstance(a, ast.Starred) for a in node.args)
                    if spread or door is None or not _is_channel_of_request(door):
                        add(node.lineno, "an Ask whose door is not the request's channel")
                for word in node.keywords:
                    value = word.value
                    if word.arg == "person" and not (
                        isinstance(value, ast.Constant) and value.value is False
                    ):
                        add(node.lineno, "person= that is not False")
                if isinstance(node.func, ast.Name) and node.func.id in ("setattr", "replace"):
                    add(node.lineno, f"calls {node.func.id}")
        for node in ast.walk(tree):
            if _is_ask(node) and id(node) not in allowed:
                add(getattr(node, "lineno", 1), "Ask used as anything but a call or a type")
            elif isinstance(node, ast.alias) and node.name == "Ask" and node.asname is not None:
                add(getattr(node, "lineno", 1), "Ask under another name")
            elif isinstance(node, ast.Attribute) and node.attr == SOURCE_CONFIRMATION_NAME:
                add(node.lineno, f"attribute {node.attr}")
            elif isinstance(node, ast.Name) and node.id == SOURCE_CONFIRMATION_NAME:
                add(node.lineno, f"name {node.id}")
            elif (
                isinstance(node, ast.Attribute)
                and node.attr in ("door", "person")
                and isinstance(node.ctx, ast.Store)
            ):
                add(node.lineno, f"sets {node.attr}")
    return found


def check_file_secret_reader(root: Path) -> list[Violation]:
    """The core's file readers are named (imported, called, passed or spelled in a string) only
    in the modules allowed for each."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        barred = {name for name, allowed in READER_FUNCTIONS.items() if module not in allowed}
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Name):
                names = [node.id]
            elif isinstance(node, ast.Attribute):
                names = [node.attr]
            elif isinstance(node, ast.alias):
                names = [node.name.rpartition(".")[2]]
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                names = [node.value]
            for name in names:
                if name in barred:
                    line = getattr(node, "lineno", 0)
                    found.append(Violation(shown, line, "file-secret-reader", f"uses {name}"))
    return found


def module_constants(tree: ast.Module) -> dict[str, object]:
    """Module-level names bound exactly once in the whole module, by ``NAME = <constant>``."""
    top: dict[int, ast.expr | None] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                top[id(target)] = statement.value
        elif isinstance(statement, ast.AnnAssign):
            top[id(statement.target)] = statement.value
    stores: dict[str, list[ast.Name]] = {}
    for node in ast.walk(tree):  # every binding: top level, in a function, a loop, augmented
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            stores.setdefault(node.id, []).append(node)
    constants: dict[str, object] = {}
    for name, nodes in stores.items():
        value = top.get(id(nodes[0])) if len(nodes) == 1 else None
        if isinstance(value, ast.Constant):
            constants[name] = value.value
    return constants


def name_bindings(tree: ast.AST, package: str) -> dict[str, str]:
    """Each name an import binds (relative imports resolved), mapped to its dotted name."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                bound[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom):
            base = resolve_from(package, node.level, node.module)
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{base}.{alias.name}"
    return bound


def check_platform_secrets(root: Path) -> list[Violation]:
    """Every call of ``brain.config.read_secret`` passes a module-level constant whose value is a
    name in ``PLATFORM_SECRET_NAMES``; the function is not passed around, imported with ``*`` or
    named in a string."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "platform-secrets", detail))

        bound = name_bindings(tree, package_of(root, path))
        constants = module_constants(tree)
        called: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = resolve_from(package_of(root, path), node.level, node.module)
                if base == "brain.config" and any(a.name == "*" for a in node.names):
                    add(node.lineno, "imports brain.config.*")
            elif isinstance(node, ast.Constant) and node.value == "read_secret":
                add(node.lineno, "a string naming read_secret")
            elif isinstance(node, ast.Call) and dotted(node.func, bound) == READ_SECRET:
                called.add(id(node.func))
                argument = node.args[0] if node.args else None
                argument = argument or next(
                    (k.value for k in node.keywords if k.arg == "name"), None
                )
                value = constants.get(argument.id, None) if isinstance(argument, ast.Name) else None
                if value not in PLATFORM_SECRET_NAMES:
                    add(node.lineno, "read_secret without a platform secret name constant")
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name | ast.Attribute)
                and id(node) not in called
                and module != "brain.config"
                and dotted(node, bound) == READ_SECRET
            ):
                add(node.lineno, "read_secret used other than called")
    return found


# M12-18 part 1: a connector opens no file itself (decision 2). ``os.environ`` stays allowed.
FILE_MODULES = (
    "posixpath",
    "ntpath",
    "shutil",
    "tempfile",
    "glob",
    "mmap",
    "fcntl",
    "fileinput",
    "linecache",
    "zipfile",
    "tarfile",
    "sqlite3",
    "ctypes",
)
# Modules that are allowed for some of their names only.
PARTLY_FILE_MODULES = ("os", "pathlib", "io", "codecs", "builtins", "__builtins__")
# The contained reads of the file-share connector, by exact path (decision 2 and the amendment of
# 2026-12-24 for ``local_listing.py``).
FILE_ACCESS_EXEMPT = tuple(
    ("connectors", "files", f"local_{name}.py")
    for name in ("access", "backend", "fs", "listing", "proc", "read", "volume")
)


def opens_files(name: str) -> bool:
    """Whether the dotted ``name``, resolved through the imports, can reach a file."""
    parts = name.split(".")
    for index, part in enumerate(parts):
        following = parts[index + 1] if index + 1 < len(parts) else None
        if part in FILE_MODULES:
            return True
        if following is None:
            continue
        if part == "os" and following != "environ":
            return True
        if part == "pathlib" and not following.startswith("Pure"):
            return True
        if part in ("io", "codecs", "builtins", "__builtins__") and following in ("open", "*"):
            return True
    return False


def reaches_a_file_module(name: str) -> bool:
    """A literal dynamic import: the module object itself is handed out."""
    return name.split(".")[0] in PARTLY_FILE_MODULES or opens_files(name)


def file_access_uses(tree: ast.AST, package: str) -> Iterator[tuple[int, str]]:
    """(line, detail) of each import or use that lets the module open a file."""
    for ref in imports_of(tree, package):
        if ref.name is not None and opens_files(ref.name):
            yield ref.line, f"imports {ref.name}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            is_dynamic, literal = dynamic_target(node)
            if is_dynamic and literal is not None and reaches_a_file_module(literal):
                yield node.lineno, f"dynamic import of {literal}"
    bound = name_bindings(tree, package)
    bases = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            root: ast.expr = node
            while isinstance(root, ast.Attribute):
                root = root.value
            if not isinstance(root, ast.Name) or not (
                root.id in bound or root.id == "__builtins__"
            ):
                continue  # ``source.mirrors.open``: a method of another object
            name = dotted(node, bound)
            if name is not None and opens_files(name):
                yield node.lineno, f"uses {name}"
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            name = bound.get(node.id, node.id)
            if name == "open":
                yield node.lineno, f"uses {name}"
            elif name in PARTLY_FILE_MODULES and id(node) not in bases:
                yield node.lineno, f"uses the module {name} as a value"


def check_connector_files(root: Path) -> list[Violation]:
    """A module under ``brain.connectors`` opens no file itself (M12-18 decision 2): it reads
    what the core hands it. Refused, as an import, a ``from`` import, an alias, an attribute or a
    literal dynamic import: the builtin ``open``; ``io.open`` and ``codecs.open``; ``pathlib``
    except its ``Pure*`` classes; every name of ``os`` except ``environ``; and the modules of
    ``FILE_MODULES``. The modules ``os``, ``pathlib``, ``io``, ``codecs`` and ``builtins`` are not
    used as values. ``open`` of another object, ``codecs.lookup``, ``errno`` and ``stat`` are
    allowed. ``FILE_ACCESS_EXEMPT`` names the exempt files by exact path.

    It guards against mistakes, not against hostile code. It does NOT catch: a name built at run
    time; an aliased importer (``import_module as im``); ``posix``, ``_io``, ``io.FileIO``,
    ``io.open_code`` or ``tokenize.open``; ``gzip``, ``bz2`` or ``lzma``; ``sys.modules``,
    ``pkgutil`` or ``importlib.resources``; ``logging.FileHandler`` or ``configparser.read``; or a
    file opened by another library on the connector's behalf."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = module_name(root, path).split(".")
        if len(parts) < 2 or parts[1] != "connectors":
            continue
        if path.relative_to(root).parts in FILE_ACCESS_EXEMPT:
            continue
        uses = set(file_access_uses(tree, package_of(root, path)))
        for line, detail in sorted(uses):
            found.append(Violation(shown, line, "connector-files", detail))
    return found


# M12-18 part 2: tests connect to PostgreSQL only with a fixture's URL (standing rule 1).
DATABASE_VARIABLE = "BRAIN_TEST_DATABASE_URL"
CONNECT_OWNERS = ("psycopg", "Connection", "AsyncConnection")
SERVER_KEYWORDS = ("host", "hostaddr", "port", "service", "user", "password", "dbname")
CONNINFO_BUILDER = "make_conninfo"
CONNINFO_PATH = ("testing", "postgres.py")
DATABASE_VARIABLE_PATH = ("testing", "services.py")
ENVIRON_READS = ("get", "pop", "setdefault", "__getitem__")


def without_subscripts(node: ast.expr) -> ast.expr:
    """``a.B[C].d`` as ``a.B.d``."""
    if isinstance(node, ast.Subscript):
        return without_subscripts(node.value)
    if isinstance(node, ast.Attribute):
        return ast.Attribute(without_subscripts(node.value), node.attr)
    return node


def opens_a_connection(node: ast.Call, bound: dict[str, str]) -> bool:
    name = dotted(without_subscripts(node.func), bound)
    if name is None:
        return False
    parts = name.split(".")
    if parts[-1].endswith("ConnectionPool"):
        return True
    return len(parts) > 1 and parts[-1] == "connect" and parts[-2] in CONNECT_OWNERS


Values = dict[str, list[ast.expr]]


def assigned_values(nodes: Iterator[ast.AST]) -> Values:
    """Each name assigned among ``nodes``, with every value given to it (``+=`` as a ``+``)."""
    values: Values = {}
    for node in nodes:
        pairs: list[tuple[ast.expr, ast.expr | None]] = []
        if isinstance(node, ast.Assign):
            pairs = [(target, node.value) for target in node.targets]
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr):
            pairs = [(node.target, node.value)]
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
            pairs = [(node.target, ast.BinOp(node.target, node.op, node.value))]
        elif isinstance(node, ast.arguments):
            positional = [*node.posonlyargs, *node.args]
            defaults = zip(positional[::-1], node.defaults[::-1], strict=False)
            keyword_only = zip(node.kwonlyargs, node.kw_defaults, strict=True)
            for argument, default in [*defaults, *keyword_only]:
                if default is not None:
                    values.setdefault(argument.arg, []).append(default)
        for target, value in pairs:
            if isinstance(target, ast.Name) and value is not None:
                values.setdefault(target.id, []).append(value)
    return values


def module_level(node: ast.AST) -> Iterator[ast.AST]:
    """The nodes of a module outside every function and class."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        yield child
        yield from module_level(child)


def calls_with_values(tree: ast.Module) -> Iterator[tuple[ast.Call, Values]]:
    """Each call, with the values of the names assigned at module level and in the functions
    around it."""

    def walk(node: ast.AST, values: Values) -> Iterator[tuple[ast.Call, Values]]:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            merged = {name: list(found) for name, found in values.items()}
            for name, found in assigned_values(ast.walk(node)).items():
                merged.setdefault(name, []).extend(found)
            values = merged
        if isinstance(node, ast.Call):
            yield node, values
        for child in ast.iter_child_nodes(node):
            yield from walk(child, values)

    yield from walk(tree, assigned_values(module_level(tree)))


def built_by_hand(node: ast.expr, values: Values, bound: dict[str, str], seen: set[str]) -> bool:
    """Whether a connection string is missing or written in the code, not handed over."""

    def again(inner: ast.expr) -> bool:
        return built_by_hand(inner, values, bound, seen)

    if isinstance(node, ast.Constant):
        return node.value is None or isinstance(node.value, str | bytes)
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp):
        return isinstance(node.op, ast.Add | ast.Mod)
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and (
            func.attr in ("format", "format_map")
            or (func.attr == "join" and isinstance(func.value, ast.Constant))
        ):
            return True
        last = (dotted(func, bound) or called_name(node)).rpartition(".")[2]
        if last == CONNINFO_BUILDER:
            return True
        return last == "check_conninfo" and bool(node.args) and again(node.args[0])
    if isinstance(node, ast.IfExp):
        return again(node.body) or again(node.orelse)
    if isinstance(node, ast.BoolOp):
        return any(again(value) for value in node.values)
    if isinstance(node, ast.NamedExpr):
        return again(node.value)
    if isinstance(node, ast.Name) and node.id not in seen:
        seen.add(node.id)
        return any(again(value) for value in values.get(node.id, []))
    return False


def server_keywords(node: ast.Call) -> Iterator[str]:
    """The keywords of a connecting call that name the server or the login, also inside a pool's
    ``kwargs=`` or a ``**`` dictionary written out."""
    for keyword in node.keywords:
        if keyword.arg in SERVER_KEYWORDS:
            yield keyword.arg
        elif keyword.arg in (None, "kwargs") and isinstance(keyword.value, ast.Dict):
            for key in keyword.value.keys:
                if isinstance(key, ast.Constant) and key.value in SERVER_KEYWORDS:
                    yield str(key.value)


def connection_problems(tree: ast.Module, bound: dict[str, str]) -> Iterator[tuple[int, str]]:
    if not any(isinstance(n, ast.Call) and opens_a_connection(n, bound) for n in ast.walk(tree)):
        return  # collecting every function's values is the costly part
    for node, values in calls_with_values(tree):
        if not opens_a_connection(node, bound):
            continue
        conninfo = node.args[0] if node.args else None
        conninfo = conninfo or next((k.value for k in node.keywords if k.arg == "conninfo"), None)
        if conninfo is None:
            yield node.lineno, "connects without a connection string"
        elif built_by_hand(conninfo, values, bound, set()):
            yield node.lineno, "connects with a connection string built by hand"
        for name in server_keywords(node):
            yield node.lineno, f"connects with the keyword {name}"


def conninfo_builder_uses(tree: ast.AST) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        if (
            (isinstance(node, ast.Name) and node.id == CONNINFO_BUILDER)
            or (isinstance(node, ast.Attribute) and node.attr == CONNINFO_BUILDER)
            or (isinstance(node, ast.alias) and node.name == CONNINFO_BUILDER)
            or (
                isinstance(node, ast.Call)
                and called_name(node) == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == CONNINFO_BUILDER
            )
        ):
            yield getattr(node, "lineno", 1), f"uses {CONNINFO_BUILDER}"


def database_variable_reads(tree: ast.Module, bound: dict[str, str]) -> Iterator[tuple[int, str]]:
    """Each read of the variable from the environment (``environ[...]``, ``environ.get``,
    ``getenv``); setting and deleting it are not reads."""
    constants: Values | None = None

    def names_it(node: ast.expr, seen: set[str]) -> bool:
        if isinstance(node, ast.Constant):
            return node.value == DATABASE_VARIABLE
        if (dotted(node, bound) or "").endswith(".services.DATABASE_URL"):
            return True
        if isinstance(node, ast.Name) and node.id not in seen:
            seen.add(node.id)
            nonlocal constants
            if constants is None:
                constants = assigned_values(ast.walk(tree))
            return any(names_it(value, seen) for value in constants.get(node.id, []))
        return False

    def is_environ(node: ast.expr) -> bool:
        return (dotted(node, bound) or "").rpartition(".")[2] == "environ"

    for node in ast.walk(tree):
        key: ast.expr | None = None
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            key = node.slice if is_environ(node.value) else None
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            if called_name(node) == "getenv" or (
                isinstance(func, ast.Attribute)
                and func.attr in ENVIRON_READS
                and is_environ(func.value)
            ):
                key = node.args[0]
        if key is not None and names_it(key, set()):
            yield getattr(node, "lineno", 1), f"reads {DATABASE_VARIABLE}"


def helper_and_test_modules(root: Path) -> Iterator[tuple[tuple[str, ...], str, ast.Module]]:
    """(path under ``brain`` or ``()`` for a test, shown path, tree) of every module under
    ``brain/testing`` and under the repository's ``tests``."""
    for path, shown, tree in modules(root / "testing"):  # no other file of ``brain`` is parsed
        yield path.relative_to(root).parts, f"{root.name}/{shown}", tree
    repository = root.parent.parent if root.parent.name == "src" else root.parent
    if (repository / "tests").is_dir():
        for _, shown, tree in modules(repository / "tests"):
            yield (), shown, tree


def check_test_database(root: Path) -> list[Violation]:
    """Under ``tests/`` and ``brain.testing``, a PostgreSQL connection is opened only with a
    connection string handed to the call (a fixture, an attribute, ``services.database_url()``):
    the socket guard cannot see libpq. At ``psycopg.connect``, ``Connection.connect``,
    ``AsyncConnection.connect`` and a connection pool, refused: no connection string; a literal,
    an f-string, a concatenation, a ``%`` or ``.format`` result or a ``make_conninfo`` call,
    directly or through a name assigned so in the function or at module level; and a keyword that
    names the server or the login. ``make_conninfo`` is used only in ``testing/postgres.py``;
    ``BRAIN_TEST_DATABASE_URL`` is read only in ``testing/services.py``. A connection string that
    no call opens is allowed.

    It does NOT catch: a string that comes from another function or module; an aliased class or
    function (``C = psycopg.Connection``); ``url.replace(...)``; ``**dict(...)``,
    ``kwargs=dict(...)`` or other ``**`` arguments not written out;
    ``functools.partial(psycopg.connect, ...)``; a value unpacked from a tuple or a loop; or the
    environment reached other than by the forms above."""
    found: list[Violation] = []
    for parts, shown, tree in helper_and_test_modules(root):
        bound = import_bindings(tree)
        problems = list(connection_problems(tree, bound))
        if parts != CONNINFO_PATH:
            problems += conninfo_builder_uses(tree)
        if parts != DATABASE_VARIABLE_PATH:
            problems += database_variable_reads(tree, bound)
        for line, detail in sorted(set(problems)):
            found.append(Violation(shown, line, "test-database", detail))
    return found


# --- M08-2 criterion 11, moved here by M12-18: search entry points --------------------------------
# No module outside ``brain.permissions`` and ``brain.testing`` reaches the rule, the decisions or
# the reference match itself. Search code narrows candidates with
# ``index_terms_policy.query_filter`` and keeps hits only through ``hit_verification.verify_hits``;
# it never calls ``permission_policy.decide``, the evaluator's decisions, ``matches`` or
# ``terms_for``. Every name of ``FORBIDDEN`` is refused imported from, and as an attribute or
# ``getattr`` of, anything under ``brain.permissions``, whichever module lists it (M12-46, M12-60),
# and so is a star import from there. A dynamic import of anything under ``brain.permissions``, or
# of a name that cannot be read, is refused too; a relative literal is resolved first.
PERMISSIONS = "brain.permissions"
ENTRY_POINT_ALLOWED = ("permissions", "testing")
# The names that decide, or stand for a decision, per module.
FORBIDDEN: dict[str, frozenset[str]] = {
    "brain.permissions.permission_policy": frozenset(
        {"decide", "remaining", "invisible", "VISIBLE", "AssetFacts", "Decision"}
    ),
    "brain.permissions.evaluator": frozenset({"decide", "visible", "visible_until", "facts_for"}),
    "brain.permissions.index_terms_policy": frozenset({"matches", "terms_for"}),
    "brain.permissions.decision_cache": frozenset({"key_for"}),
}
FORBIDDEN_ATTRIBUTES = frozenset[str]().union(*FORBIDDEN.values())


def bindings(tree: ast.AST, package: str) -> dict[str, str]:
    """Each name an import binds (relative imports resolved), mapped to its dotted name."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                bound[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom):
            base = resolve_from(package, node.level, node.module)
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{base}.{alias.name}"
    return bound


def bound_dotted(node: ast.expr, bound: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return bound.get(node.id)
    if isinstance(node, ast.Attribute):
        base = bound_dotted(node.value, bound)
        return None if base is None else f"{base}.{node.attr}"
    return None


def forbidden_import(name: str) -> bool:
    module, _, attribute = name.rpartition(".")
    return under(module, PERMISSIONS) and (attribute in FORBIDDEN_ATTRIBUTES or attribute == "*")


def resolved_target(node: ast.Call, literal: str, package: str) -> str | None:
    """The absolute module a dynamic import's literal stands for; None when it cannot be read.
    A leading dot is relative to the ``package`` argument of ``import_module``. A ``level`` above 0
    is ``__import__``'s, relative to ``package`` (the caller's own) when its globals are
    ``globals()``."""
    keywords = {k.arg: k.value for k in node.keywords}
    level = node.args[4] if len(node.args) > 4 else keywords.get("level")
    if level is not None and not (isinstance(level, ast.Constant) and level.value == 0):
        given = node.args[1] if len(node.args) > 1 else keywords.get("globals")
        own = (
            isinstance(given, ast.Call)
            and isinstance(given.func, ast.Name)
            and given.func.id == "globals"
        )
        if own and isinstance(level, ast.Constant) and type(level.value) is int:
            return resolve_from(package, level.value, literal or None)
        return None
    if not literal.startswith("."):
        return literal
    anchor = node.args[1] if len(node.args) > 1 else keywords.get("package")
    if not isinstance(anchor, ast.Constant) or not isinstance(anchor.value, str):
        return None
    rest = literal.lstrip(".")
    return resolve_from(anchor.value, len(literal) - len(rest), rest or None)


def check_search_entry_points(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if path.relative_to(root).parts[0] in ENTRY_POINT_ALLOWED:
            continue

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "search-entry-points", detail))

        package = package_of(root, path)
        for ref in imports_of(tree, package):
            if ref.name is not None and forbidden_import(ref.name):
                add(ref.line, f"imports {ref.name}")
        bound = bindings(tree, package)
        aliases = frozenset(_importer_names(tree))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_ATTRIBUTES:
                base = bound_dotted(node.value, bound)
                if base is not None and under(base, PERMISSIONS):
                    add(node.lineno, f"uses {base}.{node.attr}")
            elif isinstance(node, ast.Call):
                is_dynamic, literal = dynamic_target(node, aliases)
                if literal is not None:
                    literal = resolved_target(node, literal, package)
                if is_dynamic and (literal is None or under(literal, PERMISSIONS)):
                    add(node.lineno, f"dynamic import of {literal or 'a computed name'}")
                elif (
                    isinstance(node.func, ast.Name)
                    and node.func.id == "getattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value in FORBIDDEN_ATTRIBUTES
                ):
                    base = bound_dotted(node.args[0], bound)
                    if base is not None and under(base, PERMISSIONS):
                        add(node.lineno, f"getattr {base} {node.args[1].value}")
    return found


# --- M12-12 criterion 8, moved here by M12-18: callers of the collection state ------------------
# M12-12 criterion 8 (decision 6): who may reach ``brain.permissions.collection_states``, and who
# may name or write ``collections.retired_at``. An ``ast`` scan over ``src/brain/`` (tests are not
# scanned), modelled on ``check_coverage_counts`` in ``tests/test_architecture.py``.
#
# - Rule (a): the module is operator-only. Outside ``operations/``, ``testing/`` and
#   ``permissions/`` no module imports it in any form, imports ``brain`` or ``brain.permissions`` as
#   a package, imports dynamically without a literal name, or has a name, attribute, import alias or
#   string that mentions ``collection_states``.
# - Rule (b): a folded constant holding ``retired_at`` appears only in ``permissions/evaluator.py``,
#   ``permissions/collection_states.py`` and under ``core/``; the raw text may also hold it under
#   ``operations/`` and ``testing/``.
# - Rule (c): under ``core/``, a folded constant holding ``retired_at`` holds no write word (the
#   locking clauses ``FOR UPDATE`` and ``FOR NO KEY UPDATE`` removed first).
#
# The texts of a module are read the way Python reads them (decision 6, "Texts of a module"); a file
# that cannot be read so is a violation (rule ``texts``), never a skip. The scan is a tripwire over
# the text of the code, not a proof: its residual is listed in ``docs/work/M12-12.md``.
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
class StateViolation:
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


def _part(part: ast.AST, specs: bool) -> str:
    """What one part of an f-string contributes to its fold; with ``specs``, its format
    specification too."""
    if _is_text(part):
        return fold(part, specs)
    if not isinstance(part, ast.FormattedValue):
        return ""
    value = fold(part.value, specs) if foldable(part.value) else ""
    spec = fold(part.format_spec, specs) if specs and part.format_spec else ""
    return value + spec


def fold(node: ast.AST, specs: bool = False) -> str:
    """The text of a foldable expression; the parts that are not foldable contribute nothing."""
    if isinstance(node, ast.Constant) and isinstance(node.value, bytes):
        return node.value.decode("latin-1")
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_part(part, specs) for part in node.values)
    if _is_plus(node):
        operands = _operands(node)
        return "".join(fold(part, specs) if foldable(part) else "" for part in operands)
    return ""


def texts(raw: bytes) -> Module:
    text, tree = read_module(raw)
    # Each expression folded without and with its format specifications: either can violate.
    folded = [
        (getattr(node, "lineno", 1), value)
        for node in ast.walk(tree)
        if foldable(node)
        for value in dict.fromkeys((_norm(fold(node)), _norm(fold(node, specs=True))))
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


def _importer_names(tree: ast.AST) -> set[str]:
    """``import_module``, ``__import__`` and every name either is imported as or assigned to."""
    names = set(DYNAMIC)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(a.asname for a in node.names if a.name in DYNAMIC and a.asname)
    values = assigned_values(ast.walk(tree))
    changed = True
    while changed:
        changed = False
        for name, found in values.items():
            if name not in names and any(
                (isinstance(v, ast.Name) and v.id in names)
                or (isinstance(v, ast.Attribute) and v.attr in DYNAMIC)
                for v in found
            ):
                names.add(name)
                changed = True
    return names


def _dynamic_import(node: ast.AST, importers: set[str]) -> bool:
    """A call of a dynamic importer without a literal name, or with a fenced one."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        if func.id not in importers:
            return False
    elif getattr(func, "attr", None) not in DYNAMIC:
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


def _reaches_the_package(node: ast.AST, bases: set[int]) -> bool:
    """An unaliased ``import brain.permissions.<x>`` (it binds ``brain``), the expression
    ``brain.permissions``, or the name ``brain`` used as a value."""
    if isinstance(node, ast.Import):
        return any(
            not alias.asname and alias.name.startswith("brain.permissions.") for alias in node.names
        )
    if isinstance(node, ast.Attribute):
        return node.attr == "permissions" and receiver_is(node.value, ("brain",))
    return (
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id == "brain"
        and id(node) not in bases
    )


def rule_a(rel: Path, module: Module) -> list[StateViolation]:
    if rel.parts[0] in OPERATOR_PACKAGES:
        return []
    path = rel.as_posix()
    found = []
    importers = _importer_names(module.tree)
    bases = {id(n.value) for n in ast.walk(module.tree) if isinstance(n, ast.Attribute)}
    for node in ast.walk(module.tree):
        line = getattr(node, "lineno", 1)
        if _reaches_the_package(node, bases):
            found.append(StateViolation("a", path, line))
        if any(_fenced_import(target) for target in _imported(node, rel)):
            found.append(StateViolation("a", path, line))
        if _dynamic_import(node, importers):
            found.append(StateViolation("a", path, line))
        if any(FENCED_WORD in _norm(name) for name in _identifiers(node)):
            found.append(StateViolation("a", path, line))
    found += [
        StateViolation("a", path, line) for line, value in module.folded if FENCED_WORD in value
    ]
    return found


# ---- rules (b) and (c) -----------------------------------------------------------------------


def rule_b(rel: Path, module: Module) -> list[StateViolation]:
    constants_ok = rel.parts[0] in CONSTANT_PACKAGES or rel.parts in CONSTANT_FILES
    raw_ok = constants_ok or rel.parts[0] in RAW_PACKAGES
    path = rel.as_posix()
    found = []
    if not raw_ok:
        lines = module.raw.split("\n")
        found += [StateViolation("b", path, n) for n, text in enumerate(lines, 1) if COLUMN in text]
    if rel.parts in GRANTS_POLICY:
        found += [StateViolation("b", path, n) for n in more_than_a_name(module.folded, COLUMN)]
    elif not constants_ok:
        found += [
            StateViolation("b", path, line) for line, value in module.folded if COLUMN in value
        ]
    return found


def rule_c(rel: Path, module: Module) -> list[StateViolation]:
    if rel.parts[0] != "core":
        return []
    found = []
    for line, value in module.folded:
        if COLUMN not in value:
            continue
        if WRITE_WORDS.search(LOCKING.sub(" ", value)):
            found.append(StateViolation("c", rel.as_posix(), line))
    return found


def scan(root: Path) -> list[StateViolation]:
    """Every violation of rules (a), (b) and (c) under ``root`` (a ``brain`` package)."""
    found: list[StateViolation] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        try:
            module = texts(path.read_bytes())
        except Unreadable as exc:
            found.append(StateViolation("texts", rel.as_posix(), exc.line))
            continue
        found += rule_a(rel, module) + rule_b(rel, module) + rule_c(rel, module)
    return sorted(set(found))


def check_collection_states(root: Path) -> list[Violation]:
    """:func:`scan` as a rule of ``RULES``; the detail names rule (a), (b), (c) or ``texts``."""
    return [
        Violation(f"{root.name}/{v.path}", v.line, "collection-states", f"rule {v.rule}")
        for v in scan(root)
    ]


# --- M09-1: the package table and the rules the new packages need -----------------------------

ALL_PACKAGES = frozenset(
    {
        "config",
        "core",
        "permissions",
        "testing",
        "connectors",
        "extraction",
        "references",
        "search",
        "relationships",
        "api",
        "mcp",
        "operations",
        "worker",
        "evaluation",
    }
)
# ADR 0003 as amended by M09-1: the packages each package may import besides itself. A package
# missing here fails the rule (fail closed). ``brain`` is ``brain/__init__.py``; ``config`` is
# ``brain/config.py``; ``brain.__version__`` is allowed to every package but ``connectors``.
ALLOWED_PACKAGES: dict[str, frozenset[str]] = {
    "brain": frozenset(),
    "config": frozenset({"core"}),  # only the modules of CONFIG_CORE_MODULES (rule `config`)
    "core": frozenset({"config", "permissions"}),
    "permissions": frozenset({"config", "core"}),
    "testing": frozenset({"config", "core", "permissions"}),
    "connectors": frozenset({"core"}),  # only connector_api, never another connector
    "extraction": frozenset({"config", "core"}),
    "references": frozenset({"core", "extraction"}),  # narrowed by rule `references`
    "search": frozenset({"config", "core", "permissions", "extraction"}),
    "relationships": frozenset({"config", "core", "permissions", "extraction", "references"}),
    "api": frozenset({"config", "core", "permissions", "extraction", "search", "relationships"}),
    "mcp": frozenset({"config", "core", "api"}),
    "operations": frozenset(
        {"config", "core", "permissions", "extraction", "search", "relationships"}
    ),
    "worker": ALL_PACKAGES - {"worker", "testing", "evaluation"},
    "evaluation": ALL_PACKAGES - {"evaluation"},
}
VERSION_MODULE = "brain.__version__"
FAKE_MODULES = ("brain.testing", "brain.extraction.fake_extractor")
FAKE_IMPORTERS = ("brain.testing", "brain.evaluation")
EXTRACTION_MODEL_MODULES = (
    "__init__.py",
    "anchor_calc.py",
    "anchors.py",
    "document.py",
    "document_codec.py",
    "document_policy.py",
    "errors.py",
    "extractor.py",
    "extractor_guard.py",
    "fake_extractor.py",
    "result.py",
)
EXTRACTION_ASYNCIO_MODULES = ("extractor_guard.py", "fake_extractor.py")
EXTRACTION_CORE_NAMES = (
    "brain.core.exact_types",
    "brain.core.media_types",
    "brain.core.content_store.hash_bytes",
    "brain.core.content_store.validate_hash",
)
REFERENCES_CORE_NAMES = (
    "brain.core.exact_types",
    "brain.core.media_types",
    "brain.core.text_policy",
)
REFERENCES_BARRED_MODULES = ("extractor_guard", "fake_extractor")
BARE_BUILTIN_CALLS = ("open", "print", "input", "eval", "exec", "compile")
XML_MODULES = (
    "xml",
    "lxml",
    "pyexpat",
    "_elementtree",
    "xmltodict",
    "xmlrpc",
    "plistlib",
    "defusedxml.lxml",
    "defusedxml.cElementTree",
)
XML_SAFETY_KEYWORDS = ("forbid_dtd", "forbid_entities", "forbid_external")
# The `brain.core` modules `brain.config` imports (the settings types the fetch layer and the
# embeddings adapter validate); no module they reach may import `brain.config`.
CONFIG_CORE_MODULES = frozenset(
    {
        "brain.core.embeddings_config",
        "brain.core.embeddings_endpoint",
        "brain.core.fetch_config",
        "brain.core.git_mirror_config",
        "brain.core.local_roots_config",
        "brain.core.operator_config",
        "brain.core.search_config",
        "brain.core.trusted_proxy_policy",
    }
)
REGISTRY_NAMES = ("get", "Registry", "CheckedConnector", "register", "registered_types")
REFUSALS_MODULE = "brain.core.connector_refusals"
NO_LITERAL = "dynamic import without a literal name"


def package_key(root: Path, path: Path) -> str:
    """The key of ``ALLOWED_PACKAGES`` a file lies in: ``brain`` for ``brain/__init__.py``, the
    module name for a top-level module (``config``), else the first name under ``brain``."""
    parts = module_name(root, path).split(".")
    return parts[1] if len(parts) > 1 else "brain"


def package_import_problem(own: str, name: str | None) -> str | None:
    """Why a module of package ``own`` may not import ``name``, or None."""
    if name is None:
        return NO_LITERAL
    if name.startswith("<beyond-top-level>"):
        return "relative import climbs above brain"
    if not under(name, "brain"):
        return None
    parts = name.split(".")
    if len(parts) == 1 or parts[1] == "*":
        if ALL_PACKAGES - {own} <= ALLOWED_PACKAGES[own]:
            return None
        return f"imports {name}, which reaches every package"
    target = parts[1]
    if name == VERSION_MODULE or under(name, VERSION_MODULE):
        return "imports brain.__version__" if own == "connectors" else None
    if target not in ALL_PACKAGES:
        return f"imports {name}: brain.{target} is not a package of ALLOWED_PACKAGES"
    if target == own or target in ALLOWED_PACKAGES[own]:
        return None
    return f"imports {name}: {own} may not import {target}"


def check_packages(root: Path) -> list[Violation]:
    """Every module imports only the packages its row of ``ALLOWED_PACKAGES`` allows (ADR 0003 as
    amended by M09-1), at any depth, relative imports resolved. Refused with file and line: an
    import of another package, ``import brain`` or ``from brain import *`` unless the row is every
    package, a relative import above ``brain``, an import of ``brain.<name>`` that is no package of
    the table, a dynamic import without a literal name, and a module in a package without a row.
    It does NOT catch: a name built at run time, or a module reached through an attribute of an
    allowed package (the ``core`` row is narrowed by the rules ``config`` and ``connectors``)."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        own = package_key(root, path)
        if own not in ALLOWED_PACKAGES:
            found.append(Violation(shown, 1, "packages", f"{own} has no row in ALLOWED_PACKAGES"))
            continue
        for ref in imports_of(tree, package_of(root, path)):
            problem = package_import_problem(own, ref.name)
            if problem is not None:
                found.append(Violation(shown, ref.line, "packages", problem))
    return found


def check_fakes(root: Path) -> list[Violation]:
    """``brain.testing`` and ``brain.extraction.fake_extractor`` are imported only by
    ``brain.testing`` and ``brain.evaluation``: no production path runs on a fake. It does NOT
    catch a fake reached through a ``*`` import of a package that re-exports it, or a name built
    at run time."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if any(under(module_name(root, path), importer) for importer in FAKE_IMPORTERS):
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                found.append(Violation(shown, ref.line, "fakes", NO_LITERAL))
            elif any(under(ref.name, fake) for fake in FAKE_MODULES):
                found.append(Violation(shown, ref.line, "fakes", f"imports the fake {ref.name}"))
    return found


def bare_calls(tree: ast.AST, names: tuple[str, ...]) -> Iterator[tuple[int, str]]:
    """(line, name) of each call of a builtin by its bare name (``re.compile`` is not one)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in names:
            yield node.lineno, node.func.id


def io_import(name: str) -> bool:
    return any(under(name, banned) for banned in IO_MODULES)


def check_extraction_model(root: Path) -> list[Violation]:
    """The M07-1 modules of ``brain.extraction`` (``EXTRACTION_MODEL_MODULES``) import from
    ``brain`` only ``brain.extraction``, ``brain.core.exact_types``, ``brain.core.media_types`` and
    ``hash_bytes``/``validate_hash`` of ``brain.core.content_store``; import none of ``IO_MODULES``
    (``asyncio`` only in ``EXTRACTION_ASYNCIO_MODULES``); and call none of ``open``, ``print``,
    ``input``, ``eval``, ``exec`` or ``compile`` by name. The other modules of the package are
    bound by the rule ``packages`` only. It does NOT catch I/O through a name built at run time or
    through an attribute of an allowed import."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        rel = path.relative_to(root).parts
        if len(rel) != 2 or rel[0] != "extraction" or rel[1] not in EXTRACTION_MODEL_MODULES:
            continue
        asyncio_ok = rel[1] in EXTRACTION_ASYNCIO_MODULES
        for ref in imports_of(tree, package_of(root, path)):
            name = ref.name
            if name is None:
                found.append(Violation(shown, ref.line, "extraction-model", NO_LITERAL))
            elif under(name, "brain"):
                if not (
                    under(name, "brain.extraction")
                    or any(under(name, allowed) for allowed in EXTRACTION_CORE_NAMES)
                ):
                    found.append(Violation(shown, ref.line, "extraction-model", f"imports {name}"))
            elif io_import(name) and not (
                asyncio_ok and under(name, "asyncio") and not under(name, "asyncio.subprocess")
            ):
                found.append(Violation(shown, ref.line, "extraction-model", f"imports {name}"))
        for line, called in bare_calls(tree, BARE_BUILTIN_CALLS):
            found.append(Violation(shown, line, "extraction-model", f"calls {called}()"))
    return found


def extraction_module_exists(root: Path, name: str) -> bool:
    base = root / "extraction" / name
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def references_import_problem(root: Path, name: str) -> str | None:
    if under(name, "brain.references") or any(under(name, ok) for ok in REFERENCES_CORE_NAMES):
        return None
    if name == "brain.extraction":
        return None
    if under(name, "brain.extraction"):
        first = name.split(".")[2]
        if first in REFERENCES_BARRED_MODULES:
            return f"imports {name}"
        if f"{first}.py" in EXTRACTION_MODEL_MODULES or not extraction_module_exists(root, first):
            return None  # a model module, or a name the package root exports
    return f"imports {name}"


def check_references(root: Path) -> list[Violation]:
    """``brain.references`` is pure: every module (``__init__.py`` too) imports none of
    ``IO_MODULES``, calls none of ``open``, ``print``, ``input``, ``eval``, ``exec`` or ``compile``
    by name, and imports from ``brain`` only ``brain.references``, ``brain.core.exact_types``,
    ``brain.core.media_types``, ``brain.core.text_policy`` and ``brain.extraction`` (the package
    root or a model module other than ``extractor_guard`` and ``fake_extractor``). It does NOT
    catch I/O through a third-party library's own file or network access."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if not under(module_name(root, path), "brain.references"):
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                found.append(Violation(shown, ref.line, "references", NO_LITERAL))
                continue
            if under(ref.name, "brain"):
                problem = references_import_problem(root, ref.name)
            else:
                problem = f"imports {ref.name}" if io_import(ref.name) else None
            if problem is not None:
                found.append(Violation(shown, ref.line, "references", problem))
        for line, called in bare_calls(tree, BARE_BUILTIN_CALLS):
            found.append(Violation(shown, line, "references", f"calls {called}()"))
    return found


def soup_xml_argument(node: ast.Call) -> bool:
    arguments = [*node.args[1:], *(k.value for k in node.keywords if k.arg == "features")]
    return any(
        isinstance(a, ast.Constant) and isinstance(a.value, str) and "xml" in a.value.lower()
        for a in arguments
    )


def check_xml(root: Path) -> list[Violation]:
    """XML is parsed only through ``defusedxml`` (spec D11). Under ``src/brain``, an import (static,
    or dynamic with a literal name) of ``xml``, ``lxml``, ``pyexpat``, ``_elementtree``,
    ``xmltodict``, ``xmlrpc``, ``plistlib``, ``defusedxml.lxml`` or ``defusedxml.cElementTree`` is
    refused, as is a dynamic import without a literal name, a call with ``forbid_dtd``,
    ``forbid_entities`` or ``forbid_external`` set to anything but the constant ``True``, and a
    ``BeautifulSoup`` call whose parser argument (second positional or ``features=``) is a string
    containing ``xml``. It does NOT catch an XML parser reached through a third-party library's
    own XML support, or a parser name built at run time."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                found.append(Violation(shown, ref.line, "xml", NO_LITERAL))
            elif any(under(ref.name, banned) for banned in XML_MODULES):
                found.append(Violation(shown, ref.line, "xml", f"imports {ref.name}"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                value = keyword.value
                if keyword.arg in XML_SAFETY_KEYWORDS and not (
                    isinstance(value, ast.Constant) and value.value is True
                ):
                    found.append(Violation(shown, node.lineno, "xml", f"{keyword.arg} turned off"))
            if called_name(node) == "BeautifulSoup" and soup_xml_argument(node):
                found.append(
                    Violation(shown, node.lineno, "xml", "BeautifulSoup with an XML parser")
                )
    return found


def module_graph(root: Path) -> dict[str, tuple[str, list[Ref]]]:
    """Each module of the tree by dotted name: (shown path, its imports)."""
    graph: dict[str, tuple[str, list[Ref]]] = {}
    for path, shown, tree in modules(root):
        graph[module_name(root, path)] = (shown, list(imports_of(tree, package_of(root, path))))
    return graph


def known_module(graph: dict[str, tuple[str, list[Ref]]], name: str) -> str | None:
    """The longest prefix of a dotted import name that is a module of the tree."""
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        candidate = ".".join(parts[:end])
        if candidate in graph:
            return candidate
    return None


def config_violations(root: Path, core_modules: frozenset[str]) -> list[Violation]:
    found: list[Violation] = []
    graph = module_graph(root)
    if "brain.config" in graph:
        shown, refs = graph["brain.config"]
        for ref in refs:
            if ref.name is None:
                found.append(Violation(shown, ref.line, "config", NO_LITERAL))
            elif under(ref.name, "brain") and not (
                ref.name == VERSION_MODULE or any(under(ref.name, m) for m in core_modules)
            ):
                found.append(Violation(shown, ref.line, "config", f"imports {ref.name}"))
    chains: dict[str, list[str]] = {}
    for start in sorted(core_modules):
        parts = start.split(".")  # importing a module runs its parent packages first
        for end in range(len(parts), 0, -1):
            step = ".".join(parts[:end])
            if start in graph and step in graph:
                chains.setdefault(step, [step])
    queue = list(chains)
    while queue:
        current = queue.pop(0)
        shown, refs = graph[current]
        for ref in refs:
            if ref.name is None or not under(ref.name, "brain"):
                continue
            if under(ref.name, "brain.config"):
                chain = " -> ".join([*chains[current], "brain.config"])
                found.append(Violation(shown, ref.line, "config", f"reaches brain.config: {chain}"))
                continue
            reached = known_module(graph, ref.name)
            if reached is None:
                continue
            parts = reached.split(".")  # importing a module runs its parent packages first
            for end in range(len(parts), 0, -1):
                step = ".".join(parts[:end])
                if step in graph and step not in chains:
                    chains[step] = [*chains[current], step]
                    queue.append(step)
    return found


def check_config(root: Path) -> list[Violation]:
    """``brain.config`` imports from ``brain`` only ``brain.__version__`` and the modules of
    ``CONFIG_CORE_MODULES`` (a name imported from one counts as the module); and no module reached
    from those, following every ``brain`` import within the tree transitively, imports
    ``brain.config``: there is no cycle and no setting is read at import time. It does NOT follow
    an import made through a name built at run time."""
    return config_violations(root, CONFIG_CORE_MODULES)


def check_connector_registry(root: Path) -> list[Violation]:
    """A connector module uses none of ``get``, ``Registry``, ``CheckedConnector``, ``register``,
    ``registered_types`` of ``brain.core.connector_api`` (imported, a ``*`` import, an attribute of
    the module under any alias, or ``getattr`` of the module with such a name or a computed one):
    registration is the composition root's. ``brain.core.connector_api`` itself imports nothing from
    ``brain.core.connector_refusals``. It does NOT catch a name built at run time."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        module = module_name(root, path)
        package = package_of(root, path)
        if module == CONNECTOR_API:
            for ref in imports_of(tree, package):
                if ref.name is None:
                    found.append(Violation(shown, ref.line, "connector-registry", NO_LITERAL))
                elif under(ref.name, REFUSALS_MODULE):
                    found.append(
                        Violation(shown, ref.line, "connector-registry", f"imports {ref.name}")
                    )
        if not under(module, "brain.connectors"):
            continue

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "connector-registry", detail))

        for ref in imports_of(tree, package):
            if ref.name is None:
                add(ref.line, NO_LITERAL)
            elif under(ref.name, CONNECTOR_API) and ref.name != CONNECTOR_API:
                last = ref.name.rpartition(".")[2]
                if ref.name.count(".") == CONNECTOR_API.count(".") + 1 and (
                    last in REGISTRY_NAMES or last == "*"
                ):
                    add(ref.line, f"imports {ref.name}")
        bound = name_bindings(tree, package)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in REGISTRY_NAMES:
                if dotted(node, bound) == f"{CONNECTOR_API}.{node.attr}":
                    add(node.lineno, f"uses connector_api.{node.attr}")
            elif isinstance(node, ast.Call) and called_name(node) == "getattr" and node.args:
                if dotted(node.args[0], bound) != CONNECTOR_API:
                    continue
                name = node.args[1] if len(node.args) > 1 else None
                literal = name.value if isinstance(name, ast.Constant) else None
                if literal is None or literal in REGISTRY_NAMES:
                    add(node.lineno, "getattr of connector_api with a registry or computed name")
    return found


# M10-7: the MCP server is a facade over the read API inside its own process. Its SDK stays in it,
# and it asks nothing over a network: no HTTP client, the SDK's own included. M13-15: the same for
# the operator MCP server, a facade over the operator app: the modules ``operations/mcp_*.py``.
MCP_SDK = ("mcp", "mcp_types")
MCP_SDK_USED = ("mcp.server", "mcp.types")
MCP_CLIENTS = (
    *(name for name in NETWORK_MODULES if name != "uvicorn"),
    "httpx2",
    "httpcore2",
    "http.cookiejar",
    "fastapi.testclient",
    "starlette.testclient",
)
MCP_ENTRY = ("mcp", "__main__.py")
OPERATOR_MCP = re.compile(r"mcp_\w+\.py")


def is_mcp_module(parts: tuple[str, ...]) -> bool:
    """A module of one of the two MCP servers, by its path under the root."""
    operator = len(parts) == 2 and parts[0] == "operations" and OPERATOR_MCP.fullmatch(parts[1])
    return parts[0] == "mcp" or bool(operator)


def check_mcp_sdk(root: Path) -> list[Violation]:
    """Only ``brain.mcp`` and ``brain/operations/mcp_*.py`` import the MCP SDK (``mcp``,
    ``mcp_types``)."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if is_mcp_module(path.relative_to(root).parts):
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is not None and any(under(ref.name, name) for name in MCP_SDK):
                found.append(Violation(shown, ref.line, "mcp-sdk", f"imports {ref.name}"))
    return found


def check_mcp_client(root: Path) -> list[Violation]:
    """``brain.mcp`` and ``brain/operations/mcp_*.py`` open no connection. They import none of
    :data:`MCP_CLIENTS`, use none of :data:`NETWORK_CALLS`, and take from the SDK only
    ``mcp.server`` and ``mcp.types`` (``mcp`` itself has the client at its top level). Only the
    ``__main__`` of ``brain.mcp`` imports ``uvicorn``. It does NOT catch a client that another
    library opens inside itself."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = path.relative_to(root).parts
        if not is_mcp_module(parts):
            continue
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                found.append(Violation(shown, ref.line, "mcp-client", NO_LITERAL))
            elif (
                any(under(ref.name, banned) for banned in MCP_CLIENTS)
                or (under(ref.name, "uvicorn") and parts != MCP_ENTRY)
                or (
                    any(under(ref.name, name) for name in MCP_SDK)
                    and not any(under(ref.name, name) for name in MCP_SDK_USED)
                )
            ):
                found.append(Violation(shown, ref.line, "mcp-client", f"imports {ref.name}"))
        for line, name in network_calls(tree):
            found.append(Violation(shown, line, "mcp-client", f"uses {name}"))
    return found


# M13-15 decision 3: the key of the scope that says through which door a request to the operator app
# came. Whoever else could write it could open the door of the other token.
OPERATOR_DOOR_MODULE = "brain.core.asgi_call"
OPERATOR_DOOR_USERS = (OPERATOR_DOOR_MODULE, "brain.operations")
OPERATOR_DOOR_NAME = "OPERATOR_DOOR"
OPERATOR_DOOR_KEY = "brain.core.asgi_call.operator_door"


def check_operator_door(root: Path) -> list[Violation]:
    """``OPERATOR_DOOR`` of ``brain.core.asgi_call`` is named there and in ``brain.operations``
    only: nobody else imports it (a ``*`` import included), reaches it as an attribute, a name or a
    string, writes the key itself in a text, or gives a call the keyword ``door``."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if any(under(module_name(root, path), user) for user in OPERATOR_DOOR_USERS):
            continue

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "operator-door", detail))

        for ref in imports_of(tree, package_of(root, path)):
            if ref.name in {f"{OPERATOR_DOOR_MODULE}.{name}" for name in (OPERATOR_DOOR_NAME, "*")}:
                add(ref.line, f"imports {ref.name}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == OPERATOR_DOOR_NAME:
                add(node.lineno, f"attribute {OPERATOR_DOOR_NAME}")
            elif isinstance(node, ast.Name) and node.id == OPERATOR_DOOR_NAME:
                add(node.lineno, f"name {OPERATOR_DOOR_NAME}")
            elif isinstance(node, ast.keyword) and node.arg == "door":
                add(node.value.lineno, "the keyword door")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and (OPERATOR_DOOR_KEY in node.value or node.value == OPERATOR_DOOR_NAME)
            ):
                add(node.lineno, "a string naming the door")
    return found


RULES: dict[str, Callable[[Path], list[Violation]]] = {
    "connectors": check_connectors,
    "private-access": check_private_access,
    "core": check_core,
    "permissions": check_permissions_imports,
    "evidence": check_evidence_table,
    "database-grants": check_database_grants,
    "pure": check_pure_modules,
    "line-cap": check_line_cap,
    "s3-client": check_s3_client,
    "network": check_network,
    "h11-patterns": check_h11_patterns,
    "listeners": check_listeners,
    "git": check_git_process,
    "mirror-construct": check_mirror_construct,
    "known-construct": check_known_construct,
    "local-roots-construct": check_local_roots_construct,
    "coverage-counts": check_coverage_counts,
    "exact-type": check_exact_type,
    "embeddings-wire": check_embeddings_wire,
    "secret-bindings-write": check_secret_bindings,
    "source-secrets-write": check_source_secrets,
    "operator-token": check_operator_token,
    "caller-tokens": check_caller_tokens,
    "operator-door": check_operator_door,
    "source-overview": check_source_overview,
    "change-log-writers": check_change_log_writers,
    "operator-requests": check_operator_requests,
    "restored-requests": check_restored_requests,
    "mcp-requests": check_mcp_requests,
    "stored-operator": check_stored_operator,
    "source-confirmed": check_source_confirmed,
    "request-steps": check_request_steps,
    "file-secret-reader": check_file_secret_reader,
    "platform-secrets": check_platform_secrets,
    "packages": check_packages,
    "fakes": check_fakes,
    "extraction-model": check_extraction_model,
    "references": check_references,
    "xml": check_xml,
    "config": check_config,
    "connector-registry": check_connector_registry,
    "mcp-sdk": check_mcp_sdk,
    "mcp-client": check_mcp_client,
    "connector-files": check_connector_files,
    "test-database": check_test_database,
    "search-entry-points": check_search_entry_points,
    "collection-states": check_collection_states,
}


def build_tree(base: Path, files: dict[str, str]) -> Path:
    root = base / "brain"
    root.mkdir()
    (root / "__init__.py").write_text("", encoding="utf-8")
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


# --- the real tree ---------------------------------------------------------------------------


@pytest.mark.parametrize("rule", sorted(RULES))
def test_real_tree_satisfies_rule(rule: str) -> None:
    assert SRC_ROOT.is_dir()
    violations = RULES[rule](SRC_ROOT)
    assert not violations, "\n" + "\n".join(str(v) for v in violations)


def test_real_tree_is_scanned() -> None:
    names = {module_name(SRC_ROOT, p) for p, _, _ in modules(SRC_ROOT)}
    assert {"brain", "brain.core.db", "brain.api.app", "brain.config"} <= names


# --- 1. connectors ---------------------------------------------------------------------------

CONNECTOR_BAD = {
    "from brain.core import db": "from brain.core import db\n",
    "import brain.core.db": "import brain.core.db\n",
    "relative into core": "from ...core import db\n",
    "relative module into core": "from ...core.db import connect\n",
    "other connector": "from brain.connectors.other import x\n",
    "relative other connector": "from ..other import x\n",
    "permissions": "from brain.permissions import x\n",
    "bare brain": "import brain\n",
    "star from core": "from brain.core import *\n",
    "import_module literal": 'import importlib\nimportlib.import_module("brain.core.db")\n',
    "from importlib import import_module": (
        'from importlib import import_module\nimport_module("brain.api")\n'
    ),
    "__import__ literal": '__import__("brain.core.db")\n',
    "import_module keyword": 'import importlib\nimportlib.import_module(name="brain.core.db")\n',
    "relative dynamic": 'import importlib\nimportlib.import_module(".x", package="brain")\n',
    "dynamic non-literal": "import importlib\nimportlib.import_module(name_from_config)\n",
    "inside a function": "def f() -> None:\n    from brain.core import db\n",
    "TYPE_CHECKING": (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from brain.search import x\n"
    ),
    "beyond top level": "from .......x import y\n",
}


@pytest.mark.parametrize("source", CONNECTOR_BAD.values(), ids=CONNECTOR_BAD.keys())
def test_connector_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/github/client.py": source})
    assert check_connectors(root)


CONNECTOR_GOOD = {
    "connector_api module": "from brain.core.connector_api import Source\n",
    "connector_api as name": "from brain.core import connector_api\n",
    "connector_api submodule": "import brain.core.connector_api.types\n",
    "own package absolute": "from brain.connectors.github import models\n",
    "own package relative": "from . import models\nfrom .models import X\nfrom ..github import y\n",
    "own package dynamic": (
        'import importlib\nimportlib.import_module("brain.connectors.github.models")\n'
    ),
    "third party and stdlib": "import json\nimport httpx\nfrom pydantic import BaseModel\n",
    "a name that only looks like brain": "import brainstorm\nfrom brain_extras import x\n",
}


@pytest.mark.parametrize("source", CONNECTOR_GOOD.values(), ids=CONNECTOR_GOOD.keys())
def test_connector_rule_allows(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/github/client.py": source})
    assert check_connectors(root) == []


def test_connector_rule_covers_every_module_of_a_connector(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "connectors/github/__init__.py": "from . import sync\n",
            "connectors/github/deep/pkg/mod.py": "from brain.core import db\n",
            "connectors/single.py": "from brain.core import db\n",
            "core/db.py": "",
        },
    )
    shown = {v.path for v in check_connectors(root)}
    assert shown == {"brain/connectors/github/deep/pkg/mod.py", "brain/connectors/single.py"}


def test_connector_rule_reports_file_and_line(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path, {"connectors/github/client.py": "import json\n\nfrom brain.core import db\n"}
    )
    assert check_connectors(root) == [
        Violation("brain/connectors/github/client.py", 3, "connectors", "imports brain.core.db")
    ]


def test_connector_rule_ignores_other_packages(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path, {"search/x.py": "from brain.core import db\n", "connectors/__init__.py": ""}
    )
    assert check_connectors(root) == []


# --- 1b. connectors reach no private attribute of another object (M02-7 criterion 7) ---------

PRIVATE_BAD = {
    "private attribute of a parameter": "def f(source):\n    return source.secrets._read\n",
    "private attribute of a local": "def f(reader):\n    return reader._allowed\n",
    "private attribute of a chain": "class C:\n    def f(self):\n        return self.x._inner\n",
    "private of a private": "class C:\n    def f(self):\n        return self._a._b\n",
    "name-mangled": "def f(x):\n    return x.__secret\n",
    "super()._x": "class C(B):\n    def f(self):\n        return super()._helper()\n",
    "assignment": "def f(x):\n    x._allowed = None\n",
    "deletion": "def f(x):\n    del x._allowed\n",
    "getattr literal": 'def f(x):\n    return getattr(x, "_read")\n',
    "getattr default": 'def f(x):\n    return getattr(x, "_read", None)\n',
    "setattr literal": 'def f(x):\n    setattr(x, "_allowed", 1)\n',
    "delattr literal": 'def f(x):\n    delattr(x, "_allowed")\n',
    "hasattr literal": 'def f(x):\n    return hasattr(x, "_read")\n',
    "getattr dunder dict": 'def f(x):\n    return getattr(x, "__dict__")\n',
    "object.__getattribute__": 'def f(x):\n    return object.__getattribute__(x, "_read")\n',
    "object.__setattr__": 'def f(x):\n    object.__setattr__(x, "_allowed", 1)\n',
    "bound __getattribute__": 'def f(x):\n    return x.__getattribute__("_read")\n',
    "attrgetter": 'import operator\nget = operator.attrgetter("_read")\n',
    "vars of another object": 'def f(x):\n    return vars(x)["_read"]\n',
    "vars without argument": "def f():\n    return vars()\n",
    "__dict__ of another object": 'def f(x):\n    return x.__dict__["_read"]\n',
    "__dict__ of cls": "class C:\n    @classmethod\n    def f(cls):\n        return cls.__dict__\n",
    "__dict__ of a type": "def f(x):\n    return type(x).__dict__\n",
    "__slots__ of another object": "def f(x):\n    return x.__slots__\n",
}


@pytest.mark.parametrize("source", PRIVATE_BAD.values(), ids=PRIVATE_BAD.keys())
def test_private_access_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/github/client.py": source})
    assert check_private_access(root)


PRIVATE_GOOD = {
    "self": "class C:\n    def f(self):\n        return self._x\n",
    "self assignment": "class C:\n    def __init__(self):\n        self._x = 1\n",
    "cls": "class C:\n    @classmethod\n    def f(cls):\n        return cls._registry\n",
    "public secret call": 'def f(source):\n    return source.secret("token_ref")\n',
    "own private function": "def _helper():\n    return 1\n\ndef f():\n    return _helper()\n",
    "dunder method defined and called": (
        "class C(B):\n    def __init__(self):\n        super().__init__()\n"
        "    def __repr__(self):\n        return 'C'\n"
    ),
    "public getattr": 'def f(x):\n    return getattr(x, "name", None)\n',
    "self __dict__ and vars": (
        "class C:\n    def f(self):\n        return self.__dict__, vars(self)\n"
    ),
    "private name of a module constant": "_LIMIT = 3\n\ndef f():\n    return _LIMIT\n",
}


@pytest.mark.parametrize("source", PRIVATE_GOOD.values(), ids=PRIVATE_GOOD.keys())
def test_private_access_rule_allows(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/github/client.py": source})
    assert check_private_access(root) == []


def test_private_access_rule_reports_file_and_line(tmp_path: Path) -> None:
    source = 'import json\n\n\ndef f(x):\n    return getattr(x, "_r")\n'
    root = build_tree(tmp_path, {"connectors/github/client.py": source})
    assert check_private_access(root) == [
        Violation(
            "brain/connectors/github/client.py",
            5,
            "private-access",
            "getattr with a private attribute name",
        )
    ]


def test_private_access_rule_covers_every_connector_module_and_only_those(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "connectors/github/deep/pkg/mod.py": "def f(x):\n    return x._a\n",
            "connectors/single.py": "def f(x):\n    return x._a\n",
            "core/registry.py": "def f(x):\n    return x._a\n",
            "testing/fake.py": "def f(x):\n    return x._a\n",
        },
    )
    shown = {v.path for v in check_private_access(root)}
    assert shown == {"brain/connectors/github/deep/pkg/mod.py", "brain/connectors/single.py"}


# --- 2. core imports nothing above it --------------------------------------------------------

LAYER_BAD = {
    "connectors": "from brain.connectors.github import x\n",
    "search": "import brain.search\n",
    "extraction": "from brain import extraction\n",
    "api": "from brain.api.app import create_app\n",
    "relationships": "import brain.relationships\n",
    "references": "from brain.references import parse_document\n",
    "mcp": "from brain import mcp\n",
    "evaluation": "from brain.evaluation import harness\n",
    "operations": "import brain.operations.onboard\n",
    "worker": "from brain.worker import main\n",
    "testing": "from brain.testing import fake_fetch\n",
    "relative": "from ...api import app\n",
    "relative from package root": "from ... import search\n",
    "TYPE_CHECKING": (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from brain.extraction import x\n"
    ),
    "function level": "def f() -> None:\n    import brain.connectors\n",
    "try block": "try:\n    import brain.search\nexcept ImportError:\n    pass\n",
    "dynamic": 'import importlib\nimportlib.import_module("brain.api")\n',
    "__import__": '__import__("brain.search.query")\n',
}


@pytest.mark.parametrize("source", LAYER_BAD.values(), ids=LAYER_BAD.keys())
def test_core_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"core/catalog/store.py": source})
    assert check_core(root)


def test_core_rule_allows_what_the_adr_allows(tmp_path: Path) -> None:
    source = (
        "from brain.config import Settings\nfrom brain.permissions import decide\n"
        "from . import db\nimport psycopg\n"
    )
    root = build_tree(
        tmp_path, {"core/store.py": source, "core/__init__.py": "from .store import x\n"}
    )
    assert check_core(root) == []


def test_core_rule_applies_to_init_with_relative_import(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"core/__init__.py": "from ..api import app\n"})
    assert [v.path for v in check_core(root)] == ["brain/core/__init__.py"]


def test_core_rule_ignores_other_packages(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"api/app.py": "from brain.search import x\n", "core/db.py": ""})
    assert check_core(root) == []


# --- 3. permissions is the only decider ------------------------------------------------------


@pytest.mark.parametrize("source", LAYER_BAD.values(), ids=LAYER_BAD.keys())
def test_permissions_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"permissions/deep/decide.py": source})
    assert check_permissions_imports(root)


def test_permissions_rule_allows_core_and_siblings(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path, {"permissions/decide.py": "from brain.core import db\nfrom . import model\n"}
    )
    assert check_permissions_imports(root) == []


@pytest.mark.parametrize(
    "rel",
    [
        "search/query.py",
        "api/routes.py",
        "core/other.py",
        "core/catalog/store.py",
        "connectors/github/x.py",
        "extraction/x.py",
        "config.py",
    ],
)
def test_evidence_table_rule_fails_outside_the_allowlist(tmp_path: Path, rel: str) -> None:
    root = build_tree(tmp_path, {rel: 'QUERY = "SELECT * FROM permission_evidence"\n'})
    assert [v.path for v in check_evidence_table(root)] == [f"brain/{rel}"]


def test_evidence_table_rule_catches_comments_and_other_forms(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "search/a.py": "x = 1  # reads permission_evidence\n",
            "search/b.py": "'''permission_evidence'''\n",
        },
    )
    assert {v.path for v in check_evidence_table(root)} == {
        "brain/search/a.py",
        "brain/search/b.py",
    }


@pytest.mark.parametrize(
    "rel", ["permissions/store.py", "permissions/deep/pkg/x.py", "core/catalog/evidence.py"]
)
def test_evidence_table_rule_allows_permissions_and_write_path(tmp_path: Path, rel: str) -> None:
    root = build_tree(tmp_path, {rel: 'T = "permission_evidence"\n'})
    assert check_evidence_table(root) == []


def test_evidence_table_rule_does_not_allow_lookalike_paths(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "core/evidence.py": "T = 'permission_evidence'\n",
            "core/catalog/evidence2.py": "T = 'permission_evidence'\n",
            "permissions_x/a.py": "T = 'permission_evidence'\n",
        },
    )
    assert len(check_evidence_table(root)) == 3


# --- raw coverage counts stay out of the packages that answer callers --------------------------


@pytest.mark.parametrize("package", CALLER_FACING)
@pytest.mark.parametrize(
    "source",
    [
        "from brain.core import coverage\n",
        "import brain.core.coverage\n",
        "from brain.core.coverage import counts\n",
        "from brain.core.coverage import CollectionCounts as C\n",
        "def f():\n    from brain.core import coverage\n",
    ],
)
def test_coverage_counts_rule_fails_on_an_import_of_the_recorder(
    tmp_path: Path, package: str, source: str
) -> None:
    root = build_tree(tmp_path, {f"{package}/x.py": source})
    found = check_coverage_counts(root)
    assert found
    assert {v.rule for v in found} == {"coverage-counts"}


@pytest.mark.parametrize("name", RAW_COVERAGE_NAMES)
def test_coverage_counts_rule_fails_on_a_query_of_the_raw_view_or_table(
    tmp_path: Path, name: str
) -> None:
    root = build_tree(tmp_path, {"api/x.py": f'QUERY = "SELECT * FROM {name}"\n'})
    found = check_coverage_counts(root)
    assert found
    assert {v.path for v in found} == {"brain/api/x.py"}


@pytest.mark.parametrize("package", CALLER_FACING)
@pytest.mark.parametrize(
    "source",
    [
        "from brain import core\nx = core.coverage.counts\n",
        "import brain\nx = brain.core.coverage\n",
        "import brain.core\nx = brain.core.coverage\n",
        "from brain.core import *\n",
        "x = core.coverage\n",
        "from brain.core.item_writes import coverage\n",
        "from brain.core.item_writes import coverage as c\nx = c.counts\n",
        "from brain.core import item_writes as coverage\n",
        "import brain.core.item_writes as coverage_module\n",
        "x = coverage_counts_for(1)\n",
        "x = coverage_summary(1)\n",
        "from brain.core.coverage_view import x\n",
        "x = something.coverage_items\n",
        'x = getattr(core, "coverage")\n',
        'q = "SELECT * FROM " + "coverage_" + "counts"\n',
        'q = f"SELECT * FROM coverage_{x}"\n',
        "import importlib\nm = importlib.import_module(name)\n",
        "m = __import__(name)\n",
    ],
)
def test_coverage_counts_rule_fails_on_the_bypasses(
    tmp_path: Path, package: str, source: str
) -> None:
    """Mutation: fall back to the first version of the rule (imports of the module, raw names)."""
    root = build_tree(tmp_path, {f"{package}/x.py": source})
    assert check_coverage_counts(root)


def test_coverage_counts_rule_covers_a_top_level_module_and_allows_testing(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {"config.py": "from brain import core\n", "testing/k.py": "from brain import core\n"},
    )
    assert {v.path for v in check_coverage_counts(root)} == {"brain/config.py"}


def test_coverage_counts_rule_allows_the_pure_rules_core_and_permissions(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "api/a.py": "from brain.core import coverage_policy\n",
            "api/b.py": "from brain.core.coverage_policy import STATES\n",
            "core/coverage.py": "T = 'coverage_counts'\n",
            "core/ingest.py": "from brain.core import coverage\n",
            "permissions/v.py": "from brain.core import coverage\nT = 'coverage_items'\n",
        },
    )
    assert check_coverage_counts(root) == []


# --- 4. pure rule modules do no I/O ----------------------------------------------------------

PURE_BAD = {name: f"import {name}\n" for name in IO_MODULES}
PURE_BAD |= {
    "from os import path": "from os import path\n",
    "import os.path": "import os.path\n",
    "from urllib.parse import quote": "from urllib.parse import quote\n",
    "from psycopg import sql": "from psycopg import sql\n",
    "from brain.core import db": "from brain.core import db\n",
    "from brain.core.db import connect": "from brain.core.db import connect\n",
    "relative db": "from . import db\n",
    "open call": 'with open("x") as f:\n    f.read()\n',
    "open in function": "def f() -> None:\n    open('x')\n",
    "dynamic import": 'import importlib\nimportlib.import_module("socket")\n',
    "dynamic non-literal": "__import__(name)\n",
}


@pytest.mark.parametrize("suffix", ["_policy.py", "_calc.py"])
@pytest.mark.parametrize("source", PURE_BAD.values(), ids=PURE_BAD.keys())
def test_pure_rule_fails_on(tmp_path: Path, suffix: str, source: str) -> None:
    root = build_tree(
        tmp_path, {f"core/some{suffix}": source, "core/__init__.py": "", "core/db.py": ""}
    )
    assert check_pure_modules(root)


def test_pure_rule_allows_pure_code(tmp_path: Path) -> None:
    source = (
        "import dataclasses\nimport re\nfrom typing import Final\n"
        "from brain.core.types import X\n\n\n"
        "def f(x: int) -> int:\n    return x + 1\n"
    )
    root = build_tree(
        tmp_path, {"permissions/rank_policy.py": source, "permissions/__init__.py": ""}
    )
    assert check_pure_modules(root) == []


def test_pure_rule_only_applies_to_policy_and_calc_files(tmp_path: Path) -> None:
    files = {
        "core/store.py": "import os\n",
        "core/policy.py": "import os\n",
        "core/x_policy_extra.py": "import os\n",
        "core/calc.py": "import os\n",
    }
    assert check_pure_modules(build_tree(tmp_path, files)) == []


def test_pure_rule_does_not_flag_methods_named_open(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"core/x_calc.py": "def f(box):\n    return box.open()\n"})
    assert check_pure_modules(root) == []


# --- 5. the 300-line cap ---------------------------------------------------------------------


def test_line_cap_allows_exactly_the_cap_and_flags_one_more(tmp_path: Path) -> None:
    files = {"core/at_cap.py": "x = 1\n" * MAX_LINES, "core/over.py": "x = 1\n" * (MAX_LINES + 1)}
    found = check_line_cap(build_tree(tmp_path, files))
    assert found == [
        Violation(
            "brain/core/over.py",
            MAX_LINES + 1,
            "line-cap",
            f"{MAX_LINES + 1} lines (max {MAX_LINES})",
        )
    ]


def test_line_cap_counts_physical_lines_including_blanks_and_comments(tmp_path: Path) -> None:
    text = "\n" * 150 + "# c\n" * 151
    assert check_line_cap(build_tree(tmp_path, {"api/long.py": text}))


def test_line_cap_has_no_exemption_for_special_files(tmp_path: Path) -> None:
    long = "x = 1\n" * (MAX_LINES + 5)
    files = {
        "__init__.py": long,
        "core/__init__.py": long,
        "testing/fixture.py": long,
        "api/__main__.py": long,
    }
    assert len(check_line_cap(build_tree(tmp_path, files))) == 4


def test_line_cap_lists_every_offender_with_its_count(tmp_path: Path) -> None:
    files = {"a.py": "\n" * 301, "core/b.py": "\n" * 450}
    shown = [str(v) for v in check_line_cap(build_tree(tmp_path, files))]
    assert shown == [
        "brain/a.py:301: [line-cap] 301 lines (max 300)",
        "brain/core/b.py:450: [line-cap] 450 lines (max 300)",
    ]


# --- 6. the S3 client library is confined to the S3 content store ---------------------------

S3_BAD = {
    "import boto3": "import boto3\n",
    "from boto3": "from boto3 import client\n",
    "botocore": "from botocore.config import Config\n",
    "aiobotocore": "import aiobotocore.session\n",
    "inside a function": "def f() -> None:\n    import boto3\n",
    "dynamic literal": 'import importlib\nimportlib.import_module("boto3")\n',
    "dynamic non-literal": "import importlib\nimportlib.import_module(name)\n",
}


@pytest.mark.parametrize("source", S3_BAD.values(), ids=S3_BAD.keys())
def test_s3_client_rule_fails_outside_the_adapter(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"core/other.py": source, "testing/fake.py": source})
    assert len(check_s3_client(root)) == 2


def test_s3_client_rule_allows_the_adapter_and_names_that_only_look_alike(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "core/s3_content_store.py": "import boto3\nfrom botocore.config import Config\n",
            "core/other.py": "import boto3_extras\nimport botocorex\nfrom brain.core import s3\n",
        },
    )
    assert check_s3_client(root) == []


# --- scanner properties ----------------------------------------------------------------------


def test_scanner_never_imports_the_scanned_modules(tmp_path: Path) -> None:
    marker = tmp_path / "executed"
    source = (
        f'from pathlib import Path\nPath({str(marker)!r}).write_text("x")\n'
        "import no_such_module_anywhere\n"
    )
    root = build_tree(tmp_path, {"connectors/github/boom.py": source})
    for check in RULES.values():
        check(root)
    assert not marker.exists()


_STEP = "from brain.operations.console_actions import Ask\n"


@pytest.mark.parametrize(
    "module",
    [
        "request_performer",
        "request_steps",
        "request_steps_x",
        "request_source_steps",
        "request_operator_steps",
    ],
)
@pytest.mark.parametrize(
    "text",
    [
        "Ask(operator, door=operator.door)\n",
        "Ask(operator, door='console')\n",
        "Ask(operator, door=ask.channel)\n",
        "Ask(operator)\n",
        "Ask(*parts, door=request.channel)\n",
        "Ask(operator, **more)\n",
        "made = Ask\n",
        "from brain.operations.console_actions import Ask as Other\n",
        "from brain.operations import console_actions\nconsole_actions.Ask(o, door=o.door)\n",
        "enable(conn, person=True)\n",
        "enable(conn, person=ask.person)\n",
        "ask.door = 'console'\n",
        "setattr(ask, name, 'console')\n",
        "from brain.core.catalog import source_confirmation\n",
        "from brain.core.catalog.source_confirmation import confirm\n",
        "import importlib\nimportlib.import_module(name)\n",
    ],
)
def test_a_step_that_could_act_as_a_person_is_flagged(
    tmp_path: Path, module: str, text: str
) -> None:
    root = build_tree(tmp_path, {f"operations/{module}.py": _STEP + text})
    assert check_request_steps(root)


def test_a_step_with_the_channel_of_its_request_passes(tmp_path: Path) -> None:
    text = (
        _STEP + "async def step(request, do: Callable[[Ask], None]) -> Ask:\n"
        "    ask: Ask = Ask(operator, door=request.channel)\n"
        "    onboard.enable(conn, person=False)\n"
        "    return ask\n"
    )
    root = build_tree(
        tmp_path,
        {"operations/request_steps_x.py": text, "operations/console_x.py": "Ask(o, door='x')\n"},
    )
    assert check_request_steps(root) == []


@pytest.mark.parametrize(
    ("module", "text"),
    [
        ("console_write_routes", "ask.confirmed_by_a_person = stored\n"),
        ("request_steps_setup", "ask.confirmed_by_a_person = confirmed\n"),
        ("request_source_steps", "ask.confirmed_by_a_person = True\n"),
        ("console_actions", "self.confirmed_by_a_person = True\n"),
    ],
)
def test_who_says_that_a_person_confirmed_is_bounded(
    tmp_path: Path, module: str, text: str
) -> None:
    assert check_request_steps(build_tree(tmp_path, {f"operations/{module}.py": text}))


def test_the_step_edit_says_that_a_person_confirmed(tmp_path: Path) -> None:
    files = {
        "operations/request_source_steps.py": "ask.confirmed_by_a_person = confirmed\n",
        "operations/console_actions.py": "self.confirmed_by_a_person = False\n",
    }
    assert check_request_steps(build_tree(tmp_path, files)) == []


def test_every_rule_can_fail(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "connectors/github/c.py": "from brain.core import db\n",
            "core/c.py": "import brain.api\n",
            "operations/lt.py": "import uvicorn\nuvicorn.run(None)\n",
            "permissions/p.py": "import brain.search\n",
            "search/s.py": "x = 'permission_evidence'\n",
            "core/z_policy.py": "import os\n",
            "core/long.py": "\n" * 400,
            "testing/s3.py": "import boto3\n",
            "connectors/github/p.py": "def f(source):\n    return source.secrets._read\n",
            "api/counts.py": "from brain.core import coverage\n",
            "core/connector_x.py": "def f(x: object) -> bool:\n    return type(x) == str\n",
            "connectors/github/n.py": "import socket\n",
            "search/index.py": "from brain.core import http_embedder\n",
            "core/ingest.py": "from brain.core.catalog.secret_bindings import bind\n",
            "core/other.py": "from brain.core.secret_refs import file_secret_reader\n",
            "worker/s.py": "from brain.core.source_secrets import store\n",
            "api/ov.py": "from brain.core.catalog.source_overview import overview\n",
            "core/cl.py": "from brain.core.catalog.assets import apply_change\n",
            "api/rq.py": "from brain.core.operator_requests import confirm\n",
            "worker/tk.py": "from brain.core.operator_requests import take\n",
            "operations/mcp_z.py": "from brain.operations import request_reads\n",
            "operations/so.py": "def f(reads):\n    return reads.stored_operator('operator')\n",
            "core/uc.py": "x = 'UPDATE sources SET unconfirmed = false'\n",
            "operations/request_steps_z.py": "Ask(operator, door=operator.door)\n",
            "api/dr.py": "from brain.operations import database_roles\n",
            "api/op.py": "from brain.core.operator_token import OperatorTokenAuthenticator\n",
            "core/ct.py": "from brain.core.caller_tokens import CallerTokenAuthenticator\n",
            "core/db.py": "from brain.config import read_secret\nx = read_secret('x')\n",
            "config.py": "from brain.core.engine import Engine\n",
            "mcp/f.py": "from brain.testing import fake_fetch\nimport httpx\n",
            "api/sdk.py": "import mcp.server\n",
            "api/door.py": "from brain.core.asgi_call import OPERATOR_DOOR\n",
            "extraction/document.py": "import logging\n",
            "references/m.py": "import os\n",
            "core/x.py": "import xml.etree.ElementTree\n",
            "connectors/github/r.py": "from brain.core.connector_api import get\n",
            "connectors/github/o.py": "x = open('/run/secrets/x')\n",
            "testing/d.py": "import psycopg\n\npsycopg.connect('dbname=x')\n",
            "api/se.py": "from brain.permissions.permission_policy import decide\n",
            "api/cs.py": "from brain.permissions import collection_states\n",
            "connectors/github/m.py": "from brain.core.connector_api import MirrorStore\n"
            "store = MirrorStore(None, None)\n",
            "connectors/github/k.py": "from brain.core.connector_api import KnownItems\n"
            "v = KnownItems()\n",
            "connectors/github/l.py": "from brain.core.connector_api import LocalRoots\n"
            "v = LocalRoots(['/srv'])\n",
            **{
                f"connectors/github/net_{i}.py": source
                for i, source in enumerate(ASYNC_NETWORK_FORMS.values())
            },
        },
    )
    assert {rule for rule, check in RULES.items() if check(root)} == set(RULES)
    flagged = {v.path for v in check_network(root)}
    for i in range(len(ASYNC_NETWORK_FORMS)):
        assert f"brain/connectors/github/net_{i}.py" in flagged


def test_a_clean_synthetic_tree_passes_every_rule(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "connectors/github/c.py": "from brain.core.connector_api import Source\n",
            "core/connector_api.py": "class Source: ...\n",
            "core/catalog/evidence.py": "T = 'permission_evidence'\n",
            "permissions/p.py": "from brain.core import db\n",
            "permissions/p_policy.py": "import re\n",
            "core/coverage.py": "T = 'coverage_counts'\n",
            "permissions/views.py": "from brain.core import coverage\nT = 'coverage_items'\n",
            "api/rules.py": "from brain.core import coverage_policy\n",
            # M09-1: a module in every package of the table, each importing a package it may.
            "config.py": "from brain.core.fetch_config import FetchAllow\n",
            "core/fetch_config.py": "FetchAllow = 1\n",
            "core/db.py": "",
            "testing/services.py": "from brain.core import db\n",
            "extraction/anchors.py": "x = 1\n",
            "extraction/extractor_guard.py": "import asyncio\n",
            "extraction/fake_extractor.py": "import asyncio\n",
            **{
                f"extraction/{name}": ""
                for name in EXTRACTION_MODEL_MODULES
                if name not in ("anchors.py", "extractor_guard.py", "fake_extractor.py")
            },
            "references/maven.py": (
                "from defusedxml.ElementTree import fromstring\n"
                "from brain.extraction.anchors import LineAnchor\n"
            ),
            "search/query.py": "from brain.permissions import p\n",
            "relationships/links.py": "from brain.references import maven\n",
            "mcp/server.py": "from mcp.types import Tool\nfrom brain.api import rules\n",
            "operations/metrics.py": "from brain.search import query\n",
            "worker/main.py": "from brain.connectors.web import c\n",
            "connectors/web/c.py": "from brain.core.connector_api import Source\n",
            "evaluation/run.py": "from brain.testing import services\n",
        },
    )
    assert {rule: check(root) for rule, check in RULES.items()} == {rule: [] for rule in RULES}
    assert {package_key(root, p) for p, _, _ in modules(root)} == set(ALLOWED_PACKAGES)


# --- M02-12 criterion 10: exact types in the modules that check connector values ----------------

EXACT_BAD = {
    "type ==": "def f(x):\n    return type(x) == str\n",
    "type !=": "def f(x):\n    return str != type(x)\n",
    "type in": "def f(x):\n    return type(x) in (str, int)\n",
    "type not in": "S = {str}\n\n\ndef f(x):\n    return type(x) not in S\n",
    "isinstance Mapping": (
        "from collections.abc import Mapping\n\n\ndef f(x):\n    return isinstance(x, Mapping)\n"
    ),
    "isinstance tuple member": (
        "from collections.abc import Sequence\n\n\n"
        "def f(x):\n    return isinstance(x, (str, Sequence))\n"
    ),
    "isinstance union member": (
        "from typing import Hashable\n\n\ndef f(x):\n    return isinstance(x, int | Hashable)\n"
    ),
    "isinstance abc.Iterable": (
        "import abc\n\n\ndef f(x):\n    return isinstance(x, abc.Iterable)\n"
    ),
    "isinstance collections abc": (
        "from collections import abc\n\n\ndef f(x):\n    return isinstance(x, abc.Iterable)\n"
    ),
    "isinstance collections.abc dotted": (
        "import collections.abc\n\n\ndef f(x):\n    return isinstance(x, collections.abc.Sized)\n"
    ),
    "issubclass numbers": (
        "import numbers as n\n\n\ndef f(t):\n    return issubclass(t, n.Number)\n"
    ),
    # M09-1 criterion 9: the forms of the PR #141 Security review.
    "alias": (
        "from collections.abc import Mapping\n\nM = Mapping\n\n\n"
        "def f(x):\n    return isinstance(x, M)\n"
    ),
    "alias dotted": (
        "import collections.abc\n\nM = collections.abc.Mapping\n\n\n"
        "def f(x):\n    return isinstance(x, (str, M))\n"
    ),
    "alias walrus": (
        "from collections.abc import Mapping\n\n\n"
        "def f(x):\n    return (M := Mapping) and isinstance(x, M)\n"
    ),
    "alias annotated": (
        "from collections.abc import Mapping\n\nM: type = Mapping\n\n\n"
        "def f(x):\n    return issubclass(x, M)\n"
    ),
    "alias of an alias": (
        "from collections.abc import Mapping\n\nA = Mapping\nB = A\n\n\n"
        "def f(x):\n    return isinstance(x, B)\n"
    ),
    "alias type statement": (
        "from collections.abc import Mapping\n\ntype M = Mapping\n\n\n"
        "def f(x):\n    return isinstance(x, M)\n"
    ),
    "isinstance alias": "check = isinstance\n",
    "issubclass alias": "check = issubclass\n",
    "match Mapping": (
        "from collections.abc import Mapping\n\n\ndef f(x):\n    match x:\n"
        "        case Mapping(): return 1\n"
    ),
    "match abc.Sequence": (
        "import abc\n\n\ndef f(x):\n    match x:\n        case abc.Sequence(): return 1\n"
    ),
    "match or-pattern": (
        "from collections.abc import Mapping\n\n\ndef f(x):\n    match x:\n"
        "        case None | Mapping(): return 1\n"
    ),
    "match alias": (
        "from collections.abc import Mapping\n\nM = Mapping\n\n\ndef f(x):\n    match x:\n"
        "        case M(): return 1\n"
    ),
    "__class__ ==": "def f(x):\n    return x.__class__ == str\n",
    "__class__ is": "def f(x):\n    return x.__class__ is str\n",
    "__class__ name": "def f(x):\n    return x.__class__.__name__\n",
    "type name": 'def f(x):\n    return type(x).__name__ == "str"\n',
    "type qualname": 'def f(x):\n    return "str" == type(x).__qualname__\n',
    "type module in": 'def f(x):\n    return type(x).__module__ in ("builtins",)\n',
    "type __eq__": "def f(x):\n    return type(x).__eq__(str)\n",
    "type __contains__": "def f(x, s):\n    return type(x).__contains__(s)\n",
    "builtins.isinstance": (
        "import builtins\nfrom collections.abc import Mapping\n\n\n"
        "def f(x):\n    return builtins.isinstance(x, Mapping)\n"
    ),
    "builtins alias": "import builtins as b\n\ncheck = b.isinstance\n",
    "builtins as b": (
        "import builtins as b\nfrom typing import Hashable\n\n\n"
        "def f(t):\n    return b.issubclass(t, Hashable)\n"
    ),
    "getattr abc": 'import collections.abc as cabc\n\nM = getattr(cabc, "Mapping")\n',
    "getattr typing": 'import typing\n\nP = getattr(typing, "Protocol")\n',
    "import_module abc": (
        'from importlib import import_module\n\nM = import_module("collections.abc")\n'
    ),
    "__import__ numbers": '__import__("numbers")\n',
    "operator.eq": "import operator\n\n\ndef f(x):\n    return operator.eq(type(x), str)\n",
    "operator.contains": (
        "import operator\n\n\ndef f(x):\n    return operator.contains((str,), type(x))\n"
    ),
    "from operator import eq": (
        "from operator import eq\n\n\ndef f(x):\n    return eq(type(x), str)\n"
    ),
    "runtime_checkable": "from typing import runtime_checkable\n",
    "typing.runtime_checkable": (
        "import typing\n\n\nclass P(typing.Protocol): ...\n\n\nQ = typing.runtime_checkable(P)\n"
    ),
}


@pytest.mark.parametrize("source", EXACT_BAD.values(), ids=EXACT_BAD.keys())
@pytest.mark.parametrize(
    "module",
    [
        "core/connector_values.py",
        "core/connector_new.py",
        "core/utc_times.py",
        "core/identity.py",
        "extraction/anchors.py",
        "extraction/document.py",
        "extraction/sub/x.py",
    ],
)
def test_exact_type_rule_fails_on(tmp_path: Path, module: str, source: str) -> None:
    root = build_tree(tmp_path, {module: source})
    violations = check_exact_type(root)
    assert [(v.path, v.line, v.rule) for v in violations] == [
        (f"brain/{module}", source.count("\n"), "exact-type")
    ]


EXACT_GOOD = {
    "type is": "def f(x):\n    return type(x) is str\n",
    "type is not": "def f(x):\n    return type(x) is not str\n",
    "is_exactly": (
        "from brain.core.exact_types import is_exactly\n\n\n"
        "def f(x):\n    return is_exactly(x, str, int)\n"
    ),
    "isinstance concrete": (
        "def f(x):\n    return isinstance(x, (dict, list)) or isinstance(x, str | int)\n"
    ),
    "isinstance own class": "class A: ...\n\n\ndef f(x):\n    return isinstance(x, A)\n",
    "typing in annotations": (
        "from collections.abc import Mapping\n\n\ndef f(x: Mapping[str, int]) -> bool:\n"
        "    return x == {}\n"
    ),
    "comparison without type()": "def f(x):\n    return x in (1, 2) and x == 3\n",
    "match str": "def f(x):\n    match x:\n        case str(): return 1\n",
    "match PageAnchor": (
        "def f(x):\n    match x:\n        case PageAnchor(): return 1\n"
        "        case PageAnchor() | LineAnchor(): return 2\n"
    ),
    "getattr with a field name": "def f(obj, field):\n    return getattr(obj, field.name)\n",
    "getattr with a literal": 'def f(c):\n    return getattr(c, "connector_type", None)\n',
    "a variable named match": "def f(text):\n    match = text.find('x')\n    return match\n",
    "a Protocol that is not runtime": (
        "from typing import Protocol\n\n\nclass P(Protocol):\n    def f(self) -> int: ...\n"
    ),
    "class compared": "def f(x):\n    return x == str\n",
    "an alias of a concrete class": "M = dict\n\n\ndef f(x):\n    return isinstance(x, M)\n",
    "dynamic import of another module": (
        'from importlib import import_module\n\nm = import_module("json")\n'
    ),
    "operator without type()": ("import operator\n\n\ndef f(x):\n    return operator.eq(x, 1)\n"),
    "__class__ in a docstring": 'def f(x):\n    """x.__class__ can lie."""\n    return x\n',
}


@pytest.mark.parametrize("source", EXACT_GOOD.values(), ids=EXACT_GOOD.keys())
@pytest.mark.parametrize("module", ["core/connector_values.py", "extraction/anchors.py"])
def test_exact_type_rule_allows(tmp_path: Path, module: str, source: str) -> None:
    assert check_exact_type(build_tree(tmp_path, {module: source})) == []


def test_exact_type_rule_covers_only_the_value_checking_modules(tmp_path: Path) -> None:
    bad = "def f(x):\n    return type(x) == str\n"
    files = {
        "core/catalog.py": bad,
        "core/sub/connector_x.py": bad,
        "api/connector_x.py": bad,
        "core/guard_exceptions.py": bad,
        "extraction/anchors.py": bad,
        "extraction/sub/deep/x.py": bad,
        "references/x.py": bad,  # brain.references is not in the scope (M09-1 criterion 8)
        "evaluation/x.py": bad,
        "connectors/web/connector_x.py": bad,
    }
    violations = check_exact_type(build_tree(tmp_path, files))
    assert [v.path for v in violations] == [
        "brain/core/guard_exceptions.py",
        "brain/extraction/anchors.py",
        "brain/extraction/sub/deep/x.py",
    ]


# --- M04-1 criterion 16: connectors open no connections of their own ------------------------

# The ordinary async ways to open a socket or run a process (B2 of the M04-1 security review).
ASYNC_NETWORK_FORMS = {
    "anyio.connect_tcp": "import anyio\n\n\nasync def f():\n    await anyio.connect_tcp('h', 1)\n",
    "anyio.run_process": "import anyio\n\n\nasync def f():\n    await anyio.run_process(['git'])\n",
    "anyio.open_process": "import anyio\n\n\nasync def f():\n    await anyio.open_process('x')\n",
    "from anyio import connect_tcp as c": "from anyio import connect_tcp as c\n",
    "asyncio.create_subprocess_exec": "import asyncio\n\n\nasync def f():\n"
    "    await asyncio.create_subprocess_exec('git', 'fetch')\n",
    "asyncio.create_subprocess_shell": "import asyncio\n\n\nasync def f():\n"
    "    await asyncio.create_subprocess_shell('git fetch')\n",
    "from asyncio import create_subprocess_exec as run": "from asyncio import "
    "create_subprocess_exec as run\n\n\nasync def f():\n    await run('git')\n",
    "asyncio.start_server": "import asyncio\n\n\nasync def f(h):\n"
    "    await asyncio.start_server(h, '0.0.0.0', 1)\n",
    "loop.create_server": "async def f(loop, p):\n    await loop.create_server(p, port=1)\n",
    "loop.sock_sendto": "async def f(loop, s):\n    await loop.sock_sendto(s, b'x', ('h', 1))\n",
    "loop.subprocess_exec": "async def f(loop, p):\n    await loop.subprocess_exec(p, 'git')\n",
    "import asyncio.subprocess": "import asyncio.subprocess\n",
    "from asyncio import subprocess": "from asyncio import subprocess\n",
    "socketserver": "import socketserver\n",
    "_socket": "import _socket\n",
    "multiprocessing.connection": "from multiprocessing.connection import Client\n",
    "concurrent process pool": "from concurrent.futures.process import ProcessPoolExecutor\n",
    "imaplib": "import imaplib\n",
    "psycopg": "import psycopg\n",
    "boto3": "import boto3\n",
    "os.fork": "import os\n\n\ndef f():\n    return os.fork()\n",
    "assigned then called": "import asyncio\n\nconnect = asyncio.open_connection\n",
    "import anyio": "import anyio\n",
    "from anyio import to_process": "from anyio import to_process\n",
    "anyio.connect_unix": "async def f(lib):\n    await lib.connect_unix('/run/x')\n",
    "loop.subprocess_shell": "async def f(loop, p):\n    await loop.subprocess_shell(p, 'x')\n",
    "loop.sock_sendall": "async def f(loop, s):\n    await loop.sock_sendall(s, b'x')\n",
    "concurrent.futures.ProcessPoolExecutor": (
        "from concurrent.futures import ProcessPoolExecutor\n"
    ),
    "concurrent.futures attribute": (
        "import concurrent.futures\n\npool = concurrent.futures.ProcessPoolExecutor()\n"
    ),
}
NETWORK_BAD = {f"import {name}": f"import {name}\n" for name in NETWORK_MODULES} | {
    f"from {name}": f"from {name} import x\n" for name in NETWORK_MODULES
}
NETWORK_BAD |= {
    "submodule": "import urllib3.util\n",
    "inside a function": "def f() -> None:\n    import socket\n",
    "dynamic literal": 'import importlib\nimportlib.import_module("socket")\n',
    "dynamic non-literal": "import importlib\nimportlib.import_module(name)\n",
    "__import__": '__import__("httpx")\n',
}
NETWORK_BAD |= {f"call .{name}": f"def f(x):\n    return x.{name}(1)\n" for name in NETWORK_CALLS}
NETWORK_BAD |= {f"call {name}": f"def f():\n    return {name}(1)\n" for name in NETWORK_CALLS}
NETWORK_BAD |= {
    f"from-import alias {name}": f"from x import {name} as harmless\n" for name in NETWORK_CALLS
}
NETWORK_BAD |= {f"reference .{name}": f"handle = x.{name}\n" for name in NETWORK_CALLS}
NETWORK_BAD |= {
    f"reference {name}": f"handles = [{name}]\n" for name in NETWORK_CALLS if name not in WORD_NAMES
}
NETWORK_BAD |= {f"getattr {name}": f"g = getattr(x, '{name}')\n" for name in NETWORK_CALLS}
NETWORK_BAD |= ASYNC_NETWORK_FORMS
NETWORK_BAD |= {
    "os.system": "import os\n\n\ndef f():\n    os.system('x')\n",
    "asyncio.open_connection": "import asyncio\n\n\nasync def f():\n"
    "    await asyncio.open_connection('h', 1)\n",
    "loop.getaddrinfo": "import asyncio\n\n\nasync def f():\n"
    "    await asyncio.get_running_loop().getaddrinfo('h', 1)\n",
    "getattr literal": "import os\n\n\ndef f():\n    getattr(os, 'popen')('x')\n",
}


# Written out here, not read from the rule's tuples, so that dropping a name from
# ``NETWORK_MODULES`` or ``NETWORK_CALLS`` turns a test red (security review B2 of PR #154).
WRITTEN_OUT_MODULES = (
    "socket",
    "_socket",
    "ssl",
    "http.client",
    "urllib.request",
    "urllib3",
    "httpx",
    "httpcore",
    "h11",
    "aiohttp",
    "requests",
    "subprocess",
    "asyncio.subprocess",
    "multiprocessing",
    "concurrent.futures.process",
    "socketserver",
    "ctypes",
    "pty",
    "anyio",
    "trio",
    "dns",
    "boto3",
    "psycopg",
    "urllib.robotparser",
    "xml.sax",
    "xml.dom.pulldom",
    "xml.dom.xmlbuilder",
    "defusedxml.sax",
    "defusedxml.pulldom",
    "defusedxml.expatreader",
    "lxml",
    "logging.handlers",
    "logging.config",
)
WRITTEN_OUT_CALLS = (
    # asyncio, module functions and loop methods
    "open_connection",
    "open_unix_connection",
    "start_server",
    "start_unix_server",
    "create_connection",
    "create_unix_connection",
    "create_datagram_endpoint",
    "create_server",
    "create_unix_server",
    "create_subprocess_exec",
    "create_subprocess_shell",
    "subprocess_exec",
    "subprocess_shell",
    "sock_connect",
    "sock_sendall",
    "sock_sendto",
    "sock_sendfile",
    "getaddrinfo",
    # anyio
    "connect_tcp",
    "connect_unix",
    "create_tcp_listener",
    "create_udp_socket",
    "run_process",
    "open_process",
    # os and processes
    "system",
    "popen",
    "fork",
    "execv",
    "spawnlp",
    "posix_spawn",
    "ProcessPoolExecutor",
    # URL opening and network log handlers
    "urlopen",
    "urlretrieve",
    "build_opener",
    "install_opener",
    "RobotFileParser",
    "HTTPHandler",
    "SocketHandler",
    "DatagramHandler",
    "SysLogHandler",
    "SMTPHandler",
)


@pytest.mark.parametrize("name", WRITTEN_OUT_MODULES)
def test_each_written_out_network_module_is_banned(tmp_path: Path, name: str) -> None:
    assert name in NETWORK_MODULES
    sources = (f"import {name}\n", f"from {name} import x\n", f"import {name}.sub as s\n")
    for i, source in enumerate(sources):
        (tmp_path / str(i)).mkdir()
        root = build_tree(tmp_path / str(i), {"connectors/web/client.py": source})
        assert check_network(root), source


@pytest.mark.parametrize("name", WRITTEN_OUT_CALLS)
def test_each_written_out_network_call_is_banned(tmp_path: Path, name: str) -> None:
    assert name in NETWORK_CALLS
    sources = (
        f"async def f(lib):\n    await lib.{name}('h', 1)\n",
        f"def f(loop):\n    return loop.{name}\n",
        f"from lib import {name} as harmless\n",
        f"def f():\n    return {name}(1)\n",
        f"def f(lib):\n    return getattr(lib, '{name}')\n",
    )
    for i, source in enumerate(sources):
        (tmp_path / str(i)).mkdir()
        root = build_tree(tmp_path / str(i), {"connectors/web/client.py": source})
        assert check_network(root), source


# The forms of security review B1 at 47272fb: modules that open a URL they are given.
URL_OPENING_FORMS = {
    "RobotFileParser.read": "from urllib.robotparser import RobotFileParser\n\n\n"
    "def f(url):\n    RobotFileParser(url).read()\n",
    "import urllib.robotparser": "import urllib.robotparser\n",
    "defusedxml.sax.parse": "import defusedxml.sax\n\n\ndef f(url, h):\n"
    "    defusedxml.sax.parse(url, h)\n",
    "from defusedxml import sax": "from defusedxml import sax\n",
    "xml.sax.parse": "import xml.sax\n\n\ndef f(url, h):\n    xml.sax.parse(url, h)\n",
    "xml.sax through import xml": "import xml\n\n\ndef f(url, h):\n    xml.sax.parse(url, h)\n",
    "xml.dom.pulldom.parse": "from xml.dom import pulldom\n\n\ndef f(url):\n"
    "    return pulldom.parse(url)\n",
    "defusedxml.pulldom": "import defusedxml.pulldom\n",
    "urlopen through import urllib": "import urllib\n\n\ndef f(url):\n"
    "    return urllib.request.urlopen(url)\n",
    "urllib.request through import urllib": "import urllib\n\nopener = urllib.request\n",
    "robotparser through import urllib": "import urllib\n\nparser = urllib.robotparser\n",
    "urlretrieve alias": "from somewhere import urlretrieve as get\n",
    "getattr build_opener": "def f(lib):\n    return getattr(lib, 'build_opener')()\n",
    "logging.handlers.HTTPHandler": "import logging\n\n\ndef f():\n"
    "    return logging.handlers.HTTPHandler('h.test', '/')\n",
    "from logging.handlers import SysLogHandler": "from logging.handlers import SysLogHandler\n",
    "logging.config.listen": "import logging.config\n\nt = logging.config.listen(9030)\n",
    "lxml": "from lxml import etree\n",
}


@pytest.mark.parametrize("source", URL_OPENING_FORMS.values(), ids=URL_OPENING_FORMS.keys())
def test_network_rule_fails_on_url_opening_modules(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/web/robots.py": source})
    assert check_network(root)


# A banned word used as a local name is not a use (open PR #149 loops over ``system``); the
# function itself is still caught in every form.
WORD_NAME_GOOD = {
    "loop variable": "def f(systems):\n    for system in systems:\n"
    "        if system.lower() == 'x':\n            return system\n",
    "assigned and read": "def f(config):\n    system = config['system']\n    return [system]\n",
    "parameter": "def f(system, fork):\n    return (system, fork)\n",
    "comprehension": "def f(rows):\n    return {system: 1 for system in rows}\n",
}
WORD_NAME_BAD = {
    "os.system": "import os\n\n\ndef f():\n    os.system('x')\n",
    "os.system reference": "import os\n\nrun = os.system\n",
    "from os import system": "from os import system\n",
    "from os import system as run": "from os import system as run\n\nrun('x')\n",
    "getattr system": "import os\n\nrun = getattr(os, 'system')\n",
    "bare call system": "def f():\n    system('x')\n",
    "os.fork": "import os\n\npid = os.fork()\n",
    "bare call fork": "def f():\n    return fork()\n",
}


@pytest.mark.parametrize("source", WORD_NAME_GOOD.values(), ids=WORD_NAME_GOOD.keys())
def test_a_banned_word_as_a_local_name_is_allowed(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/files/config.py": source})
    assert check_network(root) == []


@pytest.mark.parametrize("source", WORD_NAME_BAD.values(), ids=WORD_NAME_BAD.keys())
def test_the_word_functions_are_still_banned(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/files/config.py": source})
    assert check_network(root)


def test_word_names_are_the_two_words() -> None:
    assert WORD_NAMES == ("system", "fork")


@pytest.mark.parametrize("source", NETWORK_BAD.values(), ids=NETWORK_BAD.keys())
def test_network_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/web/client.py": source})
    assert check_network(root)


NETWORK_GOOD = {
    "the contract": "from brain.core.connector_api import Fetcher, Source\n",
    "the fetcher": "async def f(source, url):\n    return await source.fetcher.get(url)\n",
    "pin": "async def f(source):\n    return await source.fetcher.pin('files.test', 445)\n",
    "stdlib without network": "import json\nimport zlib\nimport urllib.parse\nimport http\n",
    "names that only look alike": "import sockets_extra\nimport requests_toolbelt_x\n",
    "a method named like no banned call": "def f(cursor):\n    return cursor.execute('x')\n",
    "a parameter named like a module": "def f(requests, dns):\n"
    "    return requests.append(dns.name)\n",
    "XML parsing from bytes": "import defusedxml.ElementTree\nimport xml.etree.ElementTree\n\n\n"
    "def f(data):\n    return defusedxml.ElementTree.fromstring(data)\n",
    "a logger": "import logging\n\nlog = logging.getLogger(__name__)\n",
}


@pytest.mark.parametrize("source", NETWORK_GOOD.values(), ids=NETWORK_GOOD.keys())
def test_network_rule_allows(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/web/client.py": source})
    assert check_network(root) == []


def test_network_rule_reports_file_and_line(tmp_path: Path) -> None:
    source = "import json\n\n\ndef f(x):\n    return x.create_connection(1)\n"
    root = build_tree(tmp_path, {"connectors/web/client.py": source})
    assert check_network(root) == [
        Violation("brain/connectors/web/client.py", 5, "network", "uses create_connection")
    ]


def test_network_rule_ignores_other_packages_for_connector_bans(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "core/fetch_resolver.py": "import socket\n\n\ndef f(loop):\n    loop.getaddrinfo()\n",
            "testing/netguard.py": "import socket\nimport subprocess\n",
            "connectors/__init__.py": "",
        },
    )
    assert check_network(root) == []


@pytest.mark.parametrize("library", TRANSPORT_LIBRARIES)
def test_transport_libraries_only_in_the_transport(tmp_path: Path, library: str) -> None:
    files = {
        "core/fetch_transport.py": f"import {library}\n",
        "core/fetch_client.py": f"import {library}\n",
        "testing/fake_fetch.py": f"from {library} import x\n",
        "api/app.py": f"import {library}.sub\n",
    }
    shown = {v.path for v in check_network(build_tree(tmp_path, files))}
    assert shown == {
        "brain/core/fetch_client.py",
        "brain/testing/fake_fetch.py",
        "brain/api/app.py",
    }


SMB_BAD = {
    "spnego elsewhere": ("connectors/files/smb_backend.py", "import spnego\n"),
    "smbprotocol elsewhere": ("connectors/files/smb_session.py", "from smbprotocol import x\n"),
    "smb elsewhere": ("connectors/files/backend.py", "from smb.SMBConnection import x\n"),
    "nmb elsewhere": ("connectors/web/client.py", "import nmb.NetBIOS\n"),
    "smbclient in the exempt module": ("connectors/files/smb_transport.py", "import smbclient\n"),
    "smbclient submodule in the exempt module": (
        "connectors/files/smb_transport.py",
        "from smbclient._pool import x\n",
    ),
    "socket in the exempt module": ("connectors/files/smb_transport.py", "import socket\n"),
    "the exempt name in another package": ("connectors/web/smb_transport.py", "import spnego\n"),
}


@pytest.mark.parametrize(("rel", "source"), SMB_BAD.values(), ids=SMB_BAD.keys())
def test_network_rule_smb_names(tmp_path: Path, rel: str, source: str) -> None:
    assert check_network(build_tree(tmp_path, {rel: source}))


def test_network_rule_exempts_only_the_smb_transport(tmp_path: Path) -> None:
    source = (
        "import spnego\nfrom smbprotocol.connection import Connection\n"
        "from smbprotocol.transport import Tcp\n"
    )
    root = build_tree(tmp_path, {"connectors/files/smb_transport.py": source})
    assert check_network(root) == []


def test_the_smb_names_are_written_out() -> None:
    for name in ("smbclient", "smbprotocol", "spnego", "smb", "nmb"):
        assert name in NETWORK_MODULES
    assert SMB_LIBRARIES == ("smbprotocol", "spnego")


# --- M12-102 decision 4: whoever brings h11 in brings its two patterns -------------------------

H11_LINE = "import brain.core.h11_patterns  # noqa: F401\n"
H11_FORMS = {
    "at the top": "import {0}\n",
    "a module below it": "import {0}.sub\n",
    "under an alias": "import {0} as web\n",
    "from": "from {0} import x\n",
    "from a module below it": "from {0}.sub import x as y\n",
    "inside a function": "def f() -> None:\n    import {0}\n",
    "inside a function, by from": "def f() -> None:\n    from {0} import x\n",
    "TYPE_CHECKING": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import {0}\n",
    "dynamic": 'import importlib\nimportlib.import_module("{0}")\n',
}
H11_NOT_AT_THE_TOP = {
    "none": "",
    "a comment": f"# {H11_LINE}",
    "inside a function": f"def g() -> None:\n    {H11_LINE}",
    "inside a condition": f"if True:\n    {H11_LINE}",
    "inside a try": f"try:\n    {H11_LINE}except ImportError:\n    pass\n",
    "inside a with": f"with x:\n    {H11_LINE}",
    "inside a class": f"class C:\n    {H11_LINE}",
    "another module": "import brain.core.h11_other\n",
    "the package alone": "import brain.core\n",
}


def test_the_libraries_that_bring_h11_are_written_out() -> None:
    assert H11_BRINGERS == ("httpx", "httpcore", "httpx2", "httpcore2", "uvicorn", "h11")


@pytest.mark.parametrize("library", H11_BRINGERS)
@pytest.mark.parametrize("form", H11_FORMS.values(), ids=H11_FORMS.keys())
def test_h11_rule_fails_without_the_import(tmp_path: Path, form: str, library: str) -> None:
    source = form.format(library)
    root = build_tree(tmp_path, {"search/client.py": source, "search/good.py": H11_LINE + source})
    assert [v.path for v in check_h11_patterns(root)] == ["brain/search/client.py"]
    assert h11_importers(root) == ["brain.search.client", "brain.search.good"]


@pytest.mark.parametrize("line", H11_NOT_AT_THE_TOP.values(), ids=H11_NOT_AT_THE_TOP.keys())
def test_h11_rule_wants_the_import_at_the_top_level(tmp_path: Path, line: str) -> None:
    root = build_tree(tmp_path, {"worker/console.py": f"import uvicorn\n{line}"})
    assert [(v.path, v.line, v.rule) for v in check_h11_patterns(root)] == [
        ("brain/worker/console.py", 1, "h11-patterns")
    ]


def test_h11_rule_allows_who_brings_no_h11(tmp_path: Path) -> None:
    files = {
        "core/h11_patterns.py": "from h11 import _readers\n",
        "core/names.py": "import httpx_like\nimport h11x\nimport http.client\n",
    }
    root = build_tree(tmp_path, files)
    assert check_h11_patterns(root) == []
    assert h11_importers(root) == []


@pytest.mark.parametrize("source", ["from h11 import _readers\n", "import h11._readers\n"])
def test_network_rule_lets_the_patterns_have_the_readers(tmp_path: Path, source: str) -> None:
    files = {"core/h11_patterns.py": source, "core/other.py": source, "api/h11_patterns.py": source}
    shown = {v.path for v in check_network(build_tree(tmp_path, files))}
    assert shown == {"brain/core/other.py", "brain/api/h11_patterns.py"}


@pytest.mark.parametrize(
    "source",
    [
        "import h11\n",
        "from h11 import _readers, _abnf\n",
        "from h11 import _connection\n",
        "from h11 import *\n",
        "from h11._readers import maybe_read_from_IDLE_client\n",
        "import httpcore\n",
        "import ssl\n",
    ],
)
def test_network_rule_gives_the_patterns_nothing_else(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"core/h11_patterns.py": source})
    assert len(check_network(root)) == 1


# --- M12-98 decision 4: no listener without the bounds of brain.core.http_reads -----------------

READS_LINE = "from brain.core.http_reads import BACKLOG, LISTENER, ReadsOnDemand\n"
OPTIONS_LINE = "from brain.api.__main__ import server_options\n"
LISTENERS_GOOD = {
    "the options in place": f"{OPTIONS_LINE}uvicorn.run(app, **server_options(s), ws='none')\n",
    "by a name": f"{OPTIONS_LINE}def f(s):\n    o = server_options(s)\n"
    "    uvicorn.Config(a, **o)\n",
    "of the operations": "from brain.operations import __main__ as entry\n"
    "uvicorn.run(app, **entry.server_options(s))\n",
    "the constant": f"{READS_LINE}uvicorn.run(app, **LISTENER)\n",
    "the class and the queue": f"{READS_LINE}"
    "uvicorn.Config(app, http=ReadsOnDemand, backlog=BACKLOG, **o)\n",
    "both in a dictionary": READS_LINE
    + "uvicorn.Config(a, **{**o, 'http': ReadsOnDemand, 'backlog': BACKLOG})\n",
    "the queue of the console's listeners": "from brain.worker import console_listeners as c\n"
    f"{OPTIONS_LINE}uvicorn.Config(a, **{{**server_options(s), 'backlog': c.BACKLOG}})\n",
    "a type": "def f(c: uvicorn.Config, d: list[uvicorn.Config] | None) -> uvicorn.Config: ...\n",
    "another part of uvicorn": "class S(uvicorn.Server): ...\n",
}
LISTENERS_BAD = {
    "no options": "uvicorn.run(app)\n",
    "others": "uvicorn.Config(app, **o)\n",
    "uvicorn's choice": "uvicorn.run(app, http='auto')\n",
    "a word for the class": f"{READS_LINE}uvicorn.run(app, http='ReadsOnDemand')\n",
    "another class": "from x import P\nuvicorn.run(app, http=P)\n",
    "other options of that name": "def server_options(s): ...\n"
    "uvicorn.run(a, **server_options(s))\n",
    "a name that is given others too": f"{OPTIONS_LINE}def f(s):\n    o = server_options(s)\n"
    "    o = {}\n    uvicorn.run(a, **o)\n",
    "taken away again": OPTIONS_LINE + "uvicorn.run(a, **{**server_options(s), 'http': 'auto'})\n",
    "others behind the class": READS_LINE + "uvicorn.run(a, **{'http': ReadsOnDemand, **o})\n",
    "others behind the options": f"{READS_LINE}uvicorn.run(a, **{{**LISTENER, **o}})\n",
    "handed on": "import functools\nfunctools.partial(uvicorn.run, app)\n",
    "under another name": "start = uvicorn.run\nstart(app)\n",
    "from": "from uvicorn import run\nrun(app)\n",
    "from the module below": "from uvicorn.config import Config as C\nC(app)\n",
    "an alias": "import uvicorn as web\nweb.run(app)\n",
    "the command": "from uvicorn.main import main\nmain(['x:app'])\n",
    "no queue": f"{READS_LINE}uvicorn.run(app, http=ReadsOnDemand)\n",
    "a number for the queue": f"{OPTIONS_LINE}uvicorn.run(a, **server_options(s), backlog=64)\n",
    "a number in the dictionary": OPTIONS_LINE
    + "uvicorn.run(a, **{**server_options(s), 'backlog': 2048})\n",
    "another name for the queue": f"{OPTIONS_LINE}BACKLOG = 64\n"
    "uvicorn.run(a, **server_options(s), backlog=BACKLOG)\n",
    "a queue of another module": f"from x import BACKLOG\n{OPTIONS_LINE}"
    "uvicorn.run(a, **{**server_options(s), 'backlog': BACKLOG})\n",
    "a queue of another module as the argument": "from x import BACKLOG\n"
    f"{OPTIONS_LINE}uvicorn.run(a, **server_options(s), backlog=BACKLOG)\n",
    "others behind the queue": READS_LINE
    + "uvicorn.run(a, **{'http': ReadsOnDemand, 'backlog': BACKLOG, **o})\n",
}


@pytest.mark.parametrize("source", LISTENERS_GOOD.values(), ids=LISTENERS_GOOD.keys())
def test_listeners_rule_allows(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"worker/console.py": f"import uvicorn\n{source}"})
    assert check_listeners(root) == []


@pytest.mark.parametrize("source", LISTENERS_BAD.values(), ids=LISTENERS_BAD.keys())
def test_listeners_rule_fails(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"worker/console.py": f"import uvicorn\n{source}"})
    assert {(v.path, v.rule) for v in check_listeners(root)} == {
        ("brain/worker/console.py", "listeners")
    }


@pytest.mark.parametrize("package", ["api", "operations"])
@pytest.mark.parametrize(
    ("returned", "good"),
    [
        ("{'port': 1, **LISTENER}", True),
        ("{'http': ReadsOnDemand, 'backlog': BACKLOG}", True),
        ("{'http': ReadsOnDemand}", False),
        ("{'port': 1}", False),
        ("{**LISTENER, 'http': 'auto'}", False),
        ("{**LISTENER, 'backlog': 2048}", False),
        ("{**LISTENER, **s.more}", False),
    ],
)
def test_listeners_rule_looks_at_the_options(
    tmp_path: Path, package: str, returned: str, good: bool
) -> None:
    source = f"{READS_LINE}def server_options(s):\n    return {returned}\n"
    root = build_tree(tmp_path, {f"{package}/__main__.py": source})
    assert (check_listeners(root) == []) is good


@pytest.mark.parametrize(
    ("given", "good"),
    [
        ("{'http': ReadsOnDemand, 'backlog': BACKLOG}", True),
        ("{'http': ReadsOnDemand}", False),
        ("{'http': ReadsOnDemand, 'backlog': 2048}", False),
    ],
)
def test_listeners_rule_looks_at_what_the_constant_holds(
    tmp_path: Path, given: str, good: bool
) -> None:
    source = f"LISTENER: Final = MappingProxyType({given})\n"
    root = build_tree(tmp_path, {"core/http_reads.py": source})
    assert (check_listeners(root) == []) is good


def test_the_real_listeners_are_seen() -> None:
    """The control: the rule finds each place that starts one."""
    starts = {
        shown
        for path, shown, tree in modules(SRC_ROOT)
        for call, _ in calls_with_values(tree)
        if bound_dotted(call.func, name_bindings(tree, package_of(SRC_ROOT, path)))
        in UVICORN_STARTS
    }
    assert starts == {
        "brain/api/__main__.py",
        "brain/extraction/office_service.py",
        "brain/mcp/__main__.py",
        "brain/operations/__main__.py",
        "brain/worker/console.py",
        "brain/worker/console_listeners.py",
    }


# M07-16: the service for Office files is a process without a secret or a database. It, what it is
# made of and its client take no more of the core than this (``brain.config`` is read for defaults).
OFFICE_MODULES = ("office_client.py", "office_service.py", "office_sweep.py")
OFFICE_CORE = ("h11_patterns", "http_reads.LISTENER", "log.configure", "library_logs")


def office_core_imports(tree: ast.Module) -> list[str]:
    return [
        ref.name
        for ref in imports_of(tree, "brain.extraction")
        if ref.name is not None
        and under(ref.name, "brain.core")
        and not any(under(ref.name, f"brain.core.{allowed}") for allowed in OFFICE_CORE)
    ]


def test_the_office_service_takes_little_of_the_core() -> None:
    found = [
        (name, taken)
        for name in OFFICE_MODULES
        for taken in office_core_imports(
            ast.parse((SRC_ROOT / "extraction" / name).read_text(encoding="utf-8"))
        )
    ]
    assert found == []
    assert office_core_imports(ast.parse("from brain.core import db")) == ["brain.core.db"]


# --- M07-17 decision 4: only the service's modules import docling ------------------------------

# Who may import each module of the parser, by file under ``src/brain``. Only the service starts
# the child, so nothing that the worker runs in its own process group parses an Office file.
DOCLING_IMPORTERS = {
    "docling": ("docling_child.py", "docling_word.py"),
    "docling_core": ("docling_child.py", "docling_word.py"),
    "brain.extraction.docling_word": ("docling_child.py",),
    "brain.extraction.docling_child": (),
    "brain.extraction.docling_extractor": ("office_service.py",),
}


def check_docling_imports(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = path.relative_to(root).parts
        for ref in imports_of(tree, package_of(root, path)):
            for module, importers in DOCLING_IMPORTERS.items():
                if ref.name is None or not under(ref.name, module):
                    continue
                if parts not in {("extraction", name) for name in importers}:
                    found.append(Violation(shown, ref.line, "docling", f"imports {ref.name}"))
    return found


def test_only_the_service_imports_docling() -> None:
    assert check_docling_imports(SRC_ROOT) == []


@pytest.mark.parametrize(
    "source",
    [
        "import docling\n",
        "from docling.document_converter import DocumentConverter\n",
        "def read():\n    from docling_core.types.doc.labels import GroupLabel\n",
        "from brain.extraction import docling_child\n",
        "from brain.extraction.docling_word import MarkingWordBackend\n",
        "from brain.extraction.docling_extractor import start_child\n",
        "from .docling_extractor import CHILD_COMMAND\n",
        "import importlib\nimportlib.import_module('docling')\n",
    ],
)
def test_an_import_of_docling_outside_the_service_is_found(source: str, tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"extraction/adapters.py": source})
    assert [each.rule for each in check_docling_imports(root)] == ["docling"]


# --- M05-7 decision 1: one core module starts processes ---------------------------------------

GIT_BAD = {
    "import subprocess": "import subprocess\n",
    "from subprocess import run": "from subprocess import run\n",
    "import subprocess as sp": "import subprocess as sp\n",
    "inside a function": "def f() -> None:\n    import subprocess\n",
    "dynamic literal": 'import importlib\nimportlib.import_module("subprocess")\n',
    "import asyncio.subprocess": "import asyncio.subprocess\n",
    "from asyncio import subprocess": "from asyncio import subprocess\n",
    "asyncio.subprocess attribute": "import asyncio\n\nPIPE = asyncio.subprocess.PIPE\n",
    "asyncio.create_subprocess_exec": "import asyncio\n\n\nasync def f():\n"
    "    await asyncio.create_subprocess_exec('git', 'fetch')\n",
    "asyncio.create_subprocess_shell": "import asyncio\n\n\nasync def f():\n"
    "    await asyncio.create_subprocess_shell('git fetch')\n",
    "from asyncio import create_subprocess_exec as run": "from asyncio import "
    "create_subprocess_exec as run\n",
    "loop.subprocess_exec": "async def f(loop, p):\n    await loop.subprocess_exec(p, 'git')\n",
    "getattr create_subprocess_exec": "import asyncio\n\n"
    "run = getattr(asyncio, 'create_subprocess_exec')\n",
    "os.system": "import os\n\n\ndef f():\n    os.system('git')\n",
    "os.popen": "import os\n\n\ndef f():\n    return os.popen('git')\n",
    "os.execv": "import os\n\n\ndef f():\n    os.execv('/usr/bin/git', ['git'])\n",
    "os.posix_spawn": "import os\n\n\ndef f():\n    os.posix_spawn('/usr/bin/git', [], {})\n",
    "os.fork": "import os\n\npid = os.fork()\n",
    "multiprocessing": "import multiprocessing\n",
    "process pool": "from concurrent.futures import ProcessPoolExecutor\n",
    "pty": "import pty\n",
    "anyio.run_process": "import anyio\n\n\nasync def f():\n    await anyio.run_process(['git'])\n",
}
GIT_PLACES = (
    "core/git_mirror.py",
    "core/git_sync.py",
    "testing/fake_git.py",
    "api/app.py",
    "extraction/docling_child.py",
    "extraction/docling_sandbox.py",
    "extraction/tika_extractor.py",
    "core/docling_extractor.py",
)


@pytest.mark.parametrize("place", GIT_PLACES)
@pytest.mark.parametrize("source", GIT_BAD.values(), ids=GIT_BAD.keys())
def test_git_rule_fails_on(tmp_path: Path, source: str, place: str) -> None:
    root = build_tree(tmp_path, {place: source})
    assert [v.path for v in check_git_process(root)] != []
    assert {v.rule for v in check_git_process(root)} == {"git"}


@pytest.mark.parametrize("source", GIT_BAD.values(), ids=GIT_BAD.keys())
def test_git_rule_allows_the_adapter(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"core/git_process.py": source})
    assert check_git_process(root) == []


# M07-5 decision 4: what the one call the `docling` adapter may make looks like.
DOCLING_ALLOWED = (
    "import asyncio.subprocess",
    "from asyncio import subprocess",
    "asyncio.subprocess attribute",
    "asyncio.create_subprocess_exec",
    "from asyncio import create_subprocess_exec as run",
    "getattr create_subprocess_exec",
)


@pytest.mark.parametrize("name", GIT_BAD)
def test_git_rule_allows_the_docling_adapter_one_call(tmp_path: Path, name: str) -> None:
    root = build_tree(tmp_path, {"extraction/docling_extractor.py": GIT_BAD[name]})
    assert (check_git_process(root) == []) is (name in DOCLING_ALLOWED)


DOCLING_REACHES_PAST = {
    "shell by attribute chain": "import asyncio.subprocess\n\n"
    "asyncio.subprocess.create_subprocess_shell('x')\n",
    "shell imported": "from asyncio.subprocess import create_subprocess_shell\n",
    "the stdlib module by chain": "import asyncio.subprocess\n\n"
    "asyncio.subprocess.subprocess.run(['x'])\n",
    "the stdlib module imported": "from asyncio.subprocess import subprocess\n",
}


@pytest.mark.parametrize("source", DOCLING_REACHES_PAST.values(), ids=DOCLING_REACHES_PAST.keys())
def test_git_rule_refuses_the_docling_adapter_anything_else(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"extraction/docling_extractor.py": source})
    assert check_git_process(root) != []


GIT_GOOD = {
    "the adapter's API": "from brain.core.git_process import ProcessRunner\n",
    "asyncio without processes": "import asyncio\n\n\nasync def f():\n    await asyncio.sleep(0)\n",
    "a word as a local name": "def f(systems):\n    for system in systems:\n"
    "        return system\n",
    "os without processes": "import os\n\nX = os.environ.get('X')\n",
}


@pytest.mark.parametrize("source", GIT_GOOD.values(), ids=GIT_GOOD.keys())
def test_git_rule_allows(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"core/git_sync.py": source})
    assert check_git_process(root) == []


def test_git_rule_reports_file_and_line(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"core/git_reads.py": "import json\nimport subprocess\n"})
    assert check_git_process(root) == [
        Violation("brain/core/git_reads.py", 2, "git", "imports subprocess")
    ]


def test_git_rule_names_only_the_adapter() -> None:
    assert GIT_PROCESS_PATH == ("core", "git_process.py")
    assert DOCLING_PROCESS_PATH == ("extraction", "docling_extractor.py")
    assert DOCLING_PROCESS_NAMES == ("asyncio.subprocess", "create_subprocess_exec")
    assert (SRC_ROOT / "extraction" / "docling_extractor.py").is_file()
    assert (SRC_ROOT / "core" / "git_process.py").is_file()


# --- M05-7 decision 11: connectors never build a mirror store or a mirror ----------------------

MIRROR_BAD = {
    "MirrorStore(...)": "from brain.core.connector_api import MirrorStore\n\n"
    "store = MirrorStore(None, None)\n",
    "connector_api.MirrorStore(...)": "from brain.core import connector_api\n\n"
    "store = connector_api.MirrorStore(None, None)\n",
    "module alias": "import brain.core.connector_api as api\n\nstore = api.MirrorStore(1, 2)\n",
    "name alias": "from brain.core.connector_api import MirrorStore as Store\n\n"
    "store = Store(None, None)\n",
    "Mirror(...)": "from brain.core.connector_api import Mirror\n\nm = Mirror(None, None)\n",
    "Mirror alias": "from brain.core.connector_api import Mirror as M\n\n\ndef f(c, p):\n"
    "    return M(c, p)\n",
    "re-bound then called": "from brain.core.connector_api import MirrorStore\n\n"
    "make = MirrorStore\nstore = make(None, None)\n",
    "class method": "from brain.core.connector_api import MirrorStore\n\n"
    "store = MirrorStore.__new__(MirrorStore)\n",
    "__init__": "from brain.core.connector_api import Mirror\n\n\ndef f(m, c, p):\n"
    "    Mirror.__init__(m, c, p)\n",
    "getattr": "from brain.core import connector_api\n\n"
    "cls = getattr(connector_api, 'MirrorStore')\n",
    "attribute of the store": "from brain.core.connector_api import MirrorStore\n\n"
    "x = MirrorStore.sync\n",
    "in a default value": "from brain.core.connector_api import Mirror\n\n\n"
    "def f(cls=Mirror):\n    return cls\n",
}


@pytest.mark.parametrize("source", MIRROR_BAD.values(), ids=MIRROR_BAD.keys())
def test_mirror_construct_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/github/sync.py": source})
    found = check_mirror_construct(root)
    assert found
    assert {v.rule for v in found} == {"mirror-construct"}


MIRROR_GOOD = {
    "import": "from brain.core.connector_api import Mirror, MirrorStore\n",
    "annotations": "from brain.core.connector_api import Mirror, MirrorStore, Source\n\n\n"
    "async def f(source: Source, store: MirrorStore) -> Mirror | None:\n"
    "    m: Mirror | None = await source.mirrors.open('k')\n    return m\n",
    "isinstance": "from brain.core.connector_api import Mirror, MirrorStore\n\n\n"
    "def f(x: object, y: object) -> bool:\n"
    "    return isinstance(x, Mirror) and isinstance(y, (MirrorStore, int))\n",
    "aliased isinstance": "from brain.core import connector_api as api\n\n\n"
    "def f(x: object) -> bool:\n    return isinstance(x, api.MirrorStore)\n",
    "the source's store": "async def f(source):\n"
    "    await source.mirrors.sync('k', 'https://g.test/r.git', branches=('main',))\n"
    "    return await source.mirrors.open('k')\n",
    "a lower-case word": "def f(mirror, mirrors):\n    return mirror, mirrors\n",
}


@pytest.mark.parametrize("source", MIRROR_GOOD.values(), ids=MIRROR_GOOD.keys())
def test_mirror_construct_rule_allows(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/github/sync.py": source})
    assert check_mirror_construct(root) == []


def test_mirror_construct_rule_is_for_connectors_only(tmp_path: Path) -> None:
    source = "from brain.core.git_mirror import MirrorStore\n\nstore = MirrorStore(None, None)\n"
    root = build_tree(tmp_path, {"core/git_mirror_x.py": source, "testing/fake_git.py": source})
    assert check_mirror_construct(root) == []


def test_mirror_construct_rule_reports_file_and_line(tmp_path: Path) -> None:
    source = "from brain.core.connector_api import MirrorStore as S\n\n\nstore = S(1, 2)\n"
    root = build_tree(tmp_path, {"connectors/web/m.py": source})
    assert check_mirror_construct(root) == [
        Violation("brain/connectors/web/m.py", 4, "mirror-construct", "uses the class")
    ]


# --- M04-15 criterion 11: connectors never build the known-items view or reach its binding ------

KNOWN_BAD = {
    "KnownItems(...)": "from brain.core.connector_api import KnownItems\n\nv = KnownItems()\n",
    "connector_api.KnownItems(...)": "from brain.core import connector_api\n\n"
    "v = connector_api.KnownItems()\n",
    "module alias": "import brain.core.connector_api as api\n\nv = api.KnownItems()\n",
    "name alias": "from brain.core.connector_api import KnownItems as K\n\nv = K()\n",
    "re-bound then called": "from brain.core.connector_api import KnownItems\n\n"
    "make = KnownItems\nv = make()\n",
    "getattr": "from brain.core import connector_api\n\nv = getattr(connector_api, 'KnownItems')\n",
    "attribute chain": "from brain.core import connector_api\n\n"
    "v = connector_api.connector_known.no_known_items()\n",
    "import the binding": "from brain.core import known_binding\n",
    "import from the binding": "from brain.core.known_binding import viewing\n",
    "import the binding module": "import brain.core.known_binding as b\n\nx = b.viewing\n",
    "binding by chain": "import brain.core\n\nx = brain.core.known_binding.viewing\n",
    "the catalog read": "from brain.core.catalog import known\n",
    "catalog read by chain": "import brain.core\n\nx = brain.core.catalog.known.lookup\n",
    "no_known_items": "from brain.core.connector_known import no_known_items\n\n"
    "v = no_known_items()\n",
}


@pytest.mark.parametrize("source", KNOWN_BAD.values(), ids=KNOWN_BAD.keys())
def test_known_construct_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/files/walk.py": source})
    found = check_known_construct(root)
    assert found
    assert {v.rule for v in found} == {"known-construct"}


KNOWN_GOOD = {
    "annotations": "from brain.core.connector_api import KnownItem, KnownItems, Source\n\n\n"
    "async def f(source: Source, view: KnownItems) -> dict[str, KnownItem]:\n"
    "    found: KnownItems = source.known\n    return dict(await found.lookup(['a']))\n",
    "isinstance": "from brain.core.connector_api import KnownItems\n\n\n"
    "def f(x: object) -> bool:\n    return isinstance(x, KnownItems)\n",
    "the source's view": "async def f(source):\n"
    "    return await source.known.live_after(None, 10)\n",
}


@pytest.mark.parametrize("source", KNOWN_GOOD.values(), ids=KNOWN_GOOD.keys())
def test_known_construct_rule_allows(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/files/walk.py": source})
    assert check_known_construct(root) == []


def test_known_construct_rule_is_for_connectors_only(tmp_path: Path) -> None:
    source = "from brain.core.connector_known import KnownItems\n\nv = KnownItems()\n"
    root = build_tree(tmp_path, {"core/x.py": source, "testing/y.py": source})
    assert check_known_construct(root) == []


# --- M04-16 criterion 5: connectors never construct the operator's local roots ---------------

LOCAL_ROOTS_BAD = {
    "LocalRoots(...)": "from brain.core.connector_api import LocalRoots\n\nv = LocalRoots(['/'])\n",
    "connector_api.LocalRoots(...)": "from brain.core import connector_api\n\n"
    "v = connector_api.LocalRoots(['/srv'])\n",
    "module alias": "import brain.core.connector_api as api\n\nv = api.LocalRoots(['/srv'])\n",
    "name alias": "from brain.core.connector_api import LocalRoots as L\n\nv = L(['/srv'])\n",
    "re-bound then called": "from brain.core.connector_api import LocalRoots\n\n"
    "make = LocalRoots\nv = make(['/srv'])\n",
    "class method": "from brain.core.connector_api import LocalRoots\n\n"
    "v = LocalRoots.__new__(LocalRoots)\n",
    "__init__": "from brain.core.connector_api import LocalRoots\n\n\ndef f(v):\n"
    "    LocalRoots.__init__(v, ['/srv'])\n",
    "in a default value": "from brain.core.connector_api import LocalRoots\n\n\n"
    "def f(cls=LocalRoots):\n    return cls(['/srv'])\n",
    "getattr": "from brain.core import connector_api\n\n"
    "cls = getattr(connector_api, 'LocalRoots')\n",
    "getattr of the default": "from brain.core import connector_api\n\n"
    "f = getattr(connector_api, 'no_local_roots')\n",
    "no_local_roots": "from brain.core.connector_api import no_local_roots\n\n"
    "v = no_local_roots()\n",
    "attribute chain": "from brain.core import connector_api\n\n"
    "v = connector_api.local_roots.allowed_local_roots(['/srv'])\n",
    "import the module": "from brain.core import local_roots\n",
    "import from the module": "from brain.core.local_roots import allowed_local_roots\n",
    "module by chain": "import brain.core\n\nx = brain.core.local_roots.LocalRoots\n",
    "the settings mixin": "from brain.core.local_roots_config import LocalRootFields\n",
    "the testing helper": "from brain.testing.local_roots import local_roots_for\n",
    "type of the view": "def f(source):\n    return type(source.local_roots)(['/srv'])\n",
    "__class__ of the view": "def f(source):\n    return source.local_roots.__class__(['/srv'])\n",
    "__reduce__ of the view": "def f(source):\n    return source.local_roots.__reduce__()\n",
    "__reduce_ex__ of the view": "def f(source):\n    return source.local_roots.__reduce_ex__(4)\n",
    "__init__ of the view": "def f(source):\n    source.local_roots.__init__(['/'])\n",
    "__init__ not called": "def f(source):\n    return source.local_roots.__init__\n",
    "getattr of a view dunder": "def f(source):\n    "
    "return getattr(source.local_roots, '__reduce__')\n",
    "object.__getattribute__ of the view": "def f(source):\n    "
    "return object.__getattribute__(source.local_roots, '__init__')\n",
    "the view's own __getattribute__": "def f(source):\n    "
    "return source.local_roots.__getattribute__('__reduce_ex__')\n",
    "attrgetter of a view dunder": "from operator import attrgetter\n\n\ndef f(source):\n    "
    "return attrgetter('__reduce__')(source.local_roots)\n",
    "object.__setattr__ on the view": "def f(source):\n    "
    "object.__setattr__(source.local_roots, '_roots', ('/',))\n",
    "builtins.object.__setattr__": "import builtins\n\n\ndef f(source):\n    "
    "builtins.object.__setattr__(source.local_roots, 'x', 1)\n",
}


@pytest.mark.parametrize("source", LOCAL_ROOTS_BAD.values(), ids=LOCAL_ROOTS_BAD.keys())
def test_local_roots_construct_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/files/local.py": source})
    found = check_local_roots_construct(root)
    assert found
    assert {v.rule for v in found} == {"local-roots-construct"}


LOCAL_ROOTS_GOOD = {
    "annotations": "from brain.core.connector_api import LocalRoots, Source\n\n\n"
    "def f(source: Source, view: LocalRoots) -> LocalRoots:\n"
    "    found: LocalRoots = source.local_roots\n    return found\n",
    "isinstance": "from brain.core.connector_api import LocalRoots\n\n\n"
    "def f(x: object) -> bool:\n    return isinstance(x, LocalRoots)\n",
    "the source's view": "def f(source, root):\n"
    "    source.local_roots.check(root)\n    return source.local_roots.allows(root)\n",
    "the refusal": "from brain.core.connector_api import LocalRootRefused\n\n\n"
    "def f(source, root):\n    try:\n        source.local_roots.check(root)\n"
    "    except LocalRootRefused:\n        raise\n",
    "a local variable": "def f(source):\n    local_roots = source.local_roots\n"
    "    return local_roots\n",
    "super().__init__()": "class C(B):\n    def __init__(self):\n        super().__init__()\n",
    "dunders of another object": "def f(source):\n    source.cache.__init__()\n"
    "    return source.other.__reduce__(), getattr(source, '__init__')\n",
    "object.__setattr__ on another object": "class C:\n    def f(self, source):\n"
    "        object.__setattr__(self, 'view', source.local_roots)\n",
    "another dunder of the view": "def f(source):\n    return source.local_roots.__repr__()\n",
}


@pytest.mark.parametrize("source", LOCAL_ROOTS_GOOD.values(), ids=LOCAL_ROOTS_GOOD.keys())
def test_local_roots_construct_rule_allows(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/files/local.py": source})
    assert check_local_roots_construct(root) == []


def test_local_roots_construct_rule_is_for_connectors_only(tmp_path: Path) -> None:
    source = "from brain.core.local_roots import LocalRoots\n\nv = LocalRoots(['/srv'])\n"
    root = build_tree(tmp_path, {"core/x.py": source, "testing/y.py": source})
    assert check_local_roots_construct(root) == []


def test_local_roots_construct_rule_reports_file_and_line(tmp_path: Path) -> None:
    source = "from brain.core.connector_api import LocalRoots as L\n\n\nv = L(['/srv'])\n"
    root = build_tree(tmp_path, {"connectors/web/m.py": source})
    assert check_local_roots_construct(root) == [
        Violation("brain/connectors/web/m.py", 4, "local-roots-construct", "uses the class")
    ]


# --- M08-1 criterion 14: one embeddings adapter, no wire format elsewhere ---------------------

WIRE_IMPORT_BAD = {
    "from brain.core import": "from brain.core import http_embedder\n",
    "import": "import brain.core.http_embedder\n",
    "from module import": "from brain.core.http_embedder import HttpEmbedder\n",
    "the wire module": "from brain.core import embeddings_wire\n",
    "relative": "from ..core import http_embedder\n",
    "TYPE_CHECKING": (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
        "    from brain.core.http_embedder import HttpEmbedder\n"
    ),
    "dynamic": 'import importlib\nimportlib.import_module("brain.core.http_embedder")\n',
    "inside a function": "def f() -> None:\n    import brain.core.embeddings_wire\n",
}


@pytest.mark.parametrize("source", WIRE_IMPORT_BAD.values(), ids=WIRE_IMPORT_BAD.keys())
def test_embeddings_rule_fails_on_an_import_outside_its_modules(
    tmp_path: Path, source: str
) -> None:
    root = build_tree(tmp_path, {"search/index.py": source, "core/other.py": source})
    shown = {v.path for v in check_embeddings_wire(root)}
    assert shown == {"brain/search/index.py", "brain/core/other.py"}


def test_embeddings_rule_fails_on_a_relative_import_inside_core(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"core/other.py": "from . import http_embedder\n"})
    assert [v.path for v in check_embeddings_wire(root)] == ["brain/core/other.py"]


def test_embeddings_rule_gives_the_read_api_one_module(tmp_path: Path) -> None:
    source = "from brain.core.http_embedder import HttpEmbedder\n"
    files = {"api/search_engines.py": source, "api/search_route.py": source}
    shown = [v.path for v in check_embeddings_wire(build_tree(tmp_path, files))]
    assert shown == ["brain/api/search_route.py"]


def test_embeddings_rule_allows_the_adapter_its_users_and_the_port(tmp_path: Path) -> None:
    files = {
        "core/http_embedder.py": "from brain.core import embeddings_wire\n",
        "core/health.py": "from brain.core.http_embedder import embeddings_check\n",
        "core/embeddings_wire.py": 'PATH = "/v1/embeddings"\n',
        "testing/embeddings_stand_in.py": (
            'from brain.core import embeddings_wire\nPATH = "/v1/embeddings"\n'
        ),
        "worker/registry.py": "from brain.core.http_embedder import HttpEmbedder\n",
        "worker/sub/more.py": "from brain.core import http_embedder\n",
        "search/index.py": (
            "from brain.core.embeddings import embed\nfrom brain.core import embeddings\n"
        ),
        "core/embeddings_policy.py": "x = 1\n",
    }
    assert check_embeddings_wire(build_tree(tmp_path, files)) == []


@pytest.mark.parametrize(
    "source",
    [
        'PATH = "/v1/embeddings"\n',
        'URL = "http://h/v1/embeddings?x"\n',
        'P = f"{base}/v1/embeddings"\n',
    ],
)
def test_embeddings_rule_fails_on_the_path_literal_anywhere_else(
    tmp_path: Path, source: str
) -> None:
    root = build_tree(tmp_path, {"core/other.py": source, "search/s.py": source})
    assert {v.path for v in check_embeddings_wire(root)} == {
        "brain/core/other.py",
        "brain/search/s.py",
    }


def test_embeddings_rule_allows_the_evaluation_entry_point_and_no_other_module(
    tmp_path: Path,
) -> None:
    source = "from brain.core.http_embedder import HttpEmbedder\n"
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    allowed = build_tree(tmp_path / "a", {"evaluation/embedding_main.py": source})
    assert check_embeddings_wire(allowed) == []
    others = ("embedding_run.py", "embedding_retriever.py", "harness.py")
    files = {f"evaluation/{name}": source for name in others}
    shown = {v.path for v in check_embeddings_wire(build_tree(tmp_path / "b", files))}
    assert shown == {f"brain/evaluation/{name}" for name in others}


def test_the_evaluation_entry_point_may_not_hold_the_wire_literal(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"evaluation/embedding_main.py": 'PATH = "/v1/embeddings"\n'})
    (violation,) = check_embeddings_wire(root)
    assert violation.path == "brain/evaluation/embedding_main.py"


def test_embeddings_rule_reports_file_and_line(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"core/other.py": "x = 1\nPATH = '/v1/embeddings'\n"})
    (violation,) = check_embeddings_wire(root)
    assert str(violation) == "brain/core/other.py:2: [embeddings-wire] the wire path literal"


# --- M12-7 criterion 8: secret bindings, the file reader, platform secrets ---------------------

BINDINGS_BAD = {
    "import bind": "from brain.core.catalog.secret_bindings import bind\n",
    "import unbind as": "from brain.core.catalog.secret_bindings import unbind as u\n",
    "import the module": "from brain.core.catalog import secret_bindings\n",
    "import the dotted module": "import brain.core.catalog.secret_bindings\n",
    "import the module as": "import brain.core.catalog.secret_bindings as sb\n",
    "star": "from brain.core.catalog.secret_bindings import *\n",
    "package star": "from brain.core.catalog import *\n",
    "through the package": "from brain.core import catalog\nx = catalog.secret_bindings.bind\n",
    "through brain": "import brain\nx = brain.core.catalog.secret_bindings\n",
    "getattr": 'from brain.core import catalog\nx = getattr(catalog, "secret_bindings")\n',
    "dynamic literal": (
        'import importlib\nimportlib.import_module("brain.core.catalog.secret_bindings")\n'
    ),
    "dynamic name": "import importlib\nm = importlib.import_module(name)\n",
    "__import__ name": "m = __import__(name)\n",
    "in a function": "def f():\n    from brain.core.catalog.secret_bindings import bind\n",
    "TYPE_CHECKING": (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
        "    from brain.core.catalog import secret_bindings\n"
    ),
    "relative": "from .catalog.secret_bindings import bind\n",
    "the table": 'Q = "DELETE FROM source_secret_bindings"\n',
    "the table in a comment": "# source_secret_bindings\n",
}


@pytest.mark.parametrize("source", BINDINGS_BAD.values(), ids=BINDINGS_BAD.keys())
@pytest.mark.parametrize("module", ["core/reconcile.py", "core/engine_source.py", "config.py"])
def test_secret_bindings_rule_fails_on(tmp_path: Path, module: str, source: str) -> None:
    if module == "config.py" and source.startswith("from ."):
        source = source.replace("from .catalog", "from .core.catalog")
    root = build_tree(tmp_path, {module: source})
    found = check_secret_bindings(root)
    assert found
    assert {v.rule for v in found} == {"secret-bindings-write"}


@pytest.mark.parametrize("package", ["api", "permissions", "extraction", "connectors/github"])
@pytest.mark.parametrize(
    "source",
    [
        "from brain.core.catalog.secret_bindings import get\n",
        "from brain.core.catalog.secret_bindings import Binding\n",
    ],
)
def test_secret_bindings_rule_bars_these_packages_from_the_module(
    tmp_path: Path, package: str, source: str
) -> None:
    root = build_tree(tmp_path, {f"{package}/x.py": source})
    assert [v.path for v in check_secret_bindings(root)] == [f"brain/{package}/x.py"]


def test_secret_bindings_rule_lets_the_engine_import_get_only(tmp_path: Path) -> None:
    good = "from brain.core.catalog.secret_bindings import get as get_binding\n"
    (tmp_path / "a").mkdir()
    assert check_secret_bindings(build_tree(tmp_path / "a", {"core/engine_source.py": good})) == []
    for name in ("Binding", "bind"):
        bad = f"from brain.core.catalog.secret_bindings import {name}\n"
        (tmp_path / name).mkdir()
        root = build_tree(tmp_path / name, {"core/engine_source.py": bad})
        assert check_secret_bindings(root)


def test_secret_bindings_rule_allows_the_module_the_operator_and_testing(tmp_path: Path) -> None:
    writes = (
        "from brain.core.catalog import secret_bindings\n"
        "from brain.core.catalog.secret_bindings import bind, unbind\n"
        "x = secret_bindings.bind\n"
    )
    files = {
        "core/catalog/secret_bindings.py": 'T = "source_secret_bindings"\n',
        "operations/onboard.py": writes,
        "operations/sub/more.py": writes,
        "testing/bindings.py": writes,
        "core/other.py": "from brain.core.catalog.secret_bindings import Binding, get\n",
        "core/note.py": '"""The operator binds secrets (catalog bindings)."""\n',
    }
    assert check_secret_bindings(build_tree(tmp_path, files)) == []


def test_secret_bindings_rule_does_not_allow_lookalike_paths(tmp_path: Path) -> None:
    files = {
        "operations_x/a.py": "from brain.core.catalog.secret_bindings import bind\n",
        "core/catalog/secret_bindings2.py": 'T = "source_secret_bindings"\n',
        "testing/t.py": 'T = "source_secret_bindings"\n',  # the table: the module alone
    }
    shown = {v.path for v in check_secret_bindings(build_tree(tmp_path, files))}
    assert shown == {
        "brain/operations_x/a.py",
        "brain/core/catalog/secret_bindings2.py",
        "brain/testing/t.py",
    }


REMOVAL_FILE = "core/catalog/source_removal.py"


def test_secret_bindings_rule_lets_the_removal_import_unbind_only(tmp_path: Path) -> None:
    """M13-4 criterion 11."""
    good = "from brain.core.catalog.secret_bindings import unbind\n"
    (tmp_path / "good").mkdir()
    assert check_secret_bindings(build_tree(tmp_path / "good", {REMOVAL_FILE: good})) == []
    for i, bad in enumerate(
        (
            "from brain.core.catalog.secret_bindings import bind\n",
            "from brain.core.catalog.secret_bindings import bind, unbind\n",
            "from brain.core.catalog.secret_bindings import *\n",
            "from brain.core.catalog import secret_bindings\n",
            "import brain.core.catalog.secret_bindings\n",
            "from .secret_bindings import bind\n",
        )
    ):
        (tmp_path / str(i)).mkdir()
        assert check_secret_bindings(build_tree(tmp_path / str(i), {REMOVAL_FILE: bad})), bad
    (tmp_path / "other").mkdir()
    others = {"core/catalog/sources.py": good, "core/catalog/source_removal2.py": good}
    shown = {v.path for v in check_secret_bindings(build_tree(tmp_path / "other", others))}
    assert shown == {f"brain/{path}" for path in others}


READER_BAD = {
    "call": (
        "from brain.core.secret_refs import file_secret_reader\nfile_secret_reader(s, bound=b)\n"
    ),
    "module attribute": "from brain.core import secret_refs\nsecret_refs.read_secret_file(d, n)\n",
    "alias": "from brain.core.secret_refs import read_secret_file as r\n",
    "passed": "from brain.core import secret_refs\nf = secret_refs.file_secret_reader\n",
    "getattr": 'from brain.core import secret_refs\nf = getattr(secret_refs, "read_secret_file")\n',
    "settings secret": "from brain.core.secret_refs import settings_secret\n",
    "source secret file": "from brain.core.secret_refs import read_source_secret_file\n",
    "source secret file attribute": (
        "from brain.core import secret_refs\nf = secret_refs.read_source_secret_file\n"
    ),
    "source secret directory": "from brain.core.source_secret_dir import open_source_secrets\n",
}


@pytest.mark.parametrize("source", READER_BAD.values(), ids=READER_BAD.keys())
def test_file_secret_reader_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"core/ingest.py": source, "testing/t.py": source})
    shown = {v.path for v in check_file_secret_reader(root)}
    assert shown == {"brain/core/ingest.py", "brain/testing/t.py"}


def test_file_secret_reader_rule_allows_its_modules(tmp_path: Path) -> None:
    files = {
        "core/secret_refs.py": (
            "def read_secret_file(d, n): ...\ndef file_secret_reader(s, *, bound): ...\n"
            "def settings_secret(s, n): ...\ndef read_source_secret_file(s, i, n): ...\n"
            "from brain.core.source_secret_dir import open_source_secrets\n"
        ),
        "core/source_secret_dir.py": "def open_source_secrets(s): ...\n",
        "core/source_secret_listing.py": (
            "from brain.core.source_secret_dir import open_source_secrets\n"
        ),
        "core/engine_source.py": (
            "from brain.core.secret_refs import file_secret_reader\n"
            "file_secret_reader(s, bound=b)\n"
        ),
        "core/http_embedder.py": (
            "from brain.core.secret_refs import settings_secret\nsettings_secret(s, n)\n"
        ),
    }
    assert check_file_secret_reader(build_tree(tmp_path, files)) == []
    swapped = {
        "core/engine_source.py": "from brain.core.secret_refs import settings_secret\n",
        "core/http_embedder.py": "from brain.core.secret_refs import file_secret_reader\n",
        "core/source_secret_listing.py": (
            "from brain.core.secret_refs import read_source_secret_file\n"
        ),
        "core/source_secrets.py": "from brain.core.source_secret_dir import open_source_secrets\n",
        "operations/o.py": "from brain.core.source_secret_dir import open_source_secrets\n",
    }
    (tmp_path / "b").mkdir()
    shown = {v.path for v in check_file_secret_reader(build_tree(tmp_path / "b", swapped))}
    assert shown == {
        "brain/core/engine_source.py",
        "brain/core/http_embedder.py",
        "brain/core/source_secret_listing.py",
        "brain/core/source_secrets.py",
        "brain/operations/o.py",
    }


# --- M13-2 criterion 11: only the operator's path stores entered credentials -------------------

SOURCE_SECRETS_BAD = {
    "import store": "from brain.core.source_secrets import store\n",
    "import as": "from brain.core.source_secrets import delete_all as d\n",
    "import the error": "from brain.core.source_secrets import SourceSecretsUnavailable\n",
    "import the module": "from brain.core import source_secrets\n",
    "import the module as": "from brain.core import source_secrets as s\n",
    "import the dotted module": "import brain.core.source_secrets\n",
    "import the dotted module as": "import brain.core.source_secrets as s\n",
    "star": "from brain.core.source_secrets import *\n",
    "package star": "from brain.core import *\n",
    "through the package": "from brain import core\nx = core.source_secrets.store\n",
    "through brain": "import brain\nx = brain.core.source_secrets\n",
    "getattr": 'from brain import core\nx = getattr(core, "source_secrets")\n',
    "sys.modules": 'import sys\nx = sys.modules["brain.core.source_secrets"]\n',
    "dynamic literal": 'import importlib\nimportlib.import_module("brain.core.source_secrets")\n',
    "dynamic relative": (
        'import importlib\nimportlib.import_module(".source_secrets", "brain.core")\n'
    ),
    "dynamic name": "import importlib\nm = importlib.import_module(name)\n",
    "__import__ name": "m = __import__(name)\n",
    "in a function": "def f():\n    from brain.core.source_secrets import store\n",
    "TYPE_CHECKING": (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
        "    from brain.core import source_secrets\n"
    ),
    "relative": "from ..core.source_secrets import store\n",
}


@pytest.mark.parametrize("name", SOURCE_SECRETS_NAMES)
@pytest.mark.parametrize("source", SOURCE_SECRETS_BAD.values(), ids=SOURCE_SECRETS_BAD.keys())
@pytest.mark.parametrize("module", ["core/ingest.py", "api/app.py", "worker/engine.py"])
def test_source_secrets_rule_fails_on(tmp_path: Path, module: str, source: str, name: str) -> None:
    root = build_tree(tmp_path, {module: source.replace("source_secrets", name)})
    found = check_source_secrets(root)
    assert found
    assert {v.rule for v in found} == {"source-secrets-write"}


def test_source_secrets_rule_allows_the_module_the_operator_and_testing(tmp_path: Path) -> None:
    writes = (
        "from brain.core import source_secrets\n"
        "from brain.core.source_secrets import store, stored_fields, delete_all\n"
        "x = source_secrets.store\n"
    )
    files = {
        "core/source_secrets.py": "from brain.core.source_secret_listing import held\n",
        "core/source_secret_listing.py": "source_secret_listing = 1\n",
        "operations/console.py": writes,
        "operations/sub/more.py": writes,
        "testing/credentials.py": writes,
        "core/note.py": '"""The console stores source_secrets there."""\n',
        "core/reader.py": "from brain.core.source_secret_names_policy import is_reserved\n",
        "config.py": 'F = "source_secrets_dir"\n',
    }
    assert check_source_secrets(build_tree(tmp_path, files)) == []


def test_source_secrets_rule_does_not_allow_lookalike_paths(tmp_path: Path) -> None:
    source = "from brain.core.source_secrets import store\n"
    root = build_tree(tmp_path, {"operations_x/a.py": source, "core/source_secrets2.py": source})
    shown = {v.path for v in check_source_secrets(root)}
    assert shown == {"brain/operations_x/a.py", "brain/core/source_secrets2.py"}


# --- M13-4 criterion 11: only the operator's path sees every source or removes one --------------

SOURCE_OVERVIEW_BAD = {
    f"{name}: {form}": source.replace("from brain import core", "from brain.core import catalog")
    .replace("core.source_secrets.store", "catalog.source_secrets.store")
    .replace("getattr(core,", "getattr(catalog,")
    .replace("..core.source_secrets", "..core.catalog.source_secrets")
    .replace("brain.core.source_secrets", "brain.core.catalog.source_secrets")
    .replace(
        "from brain.core import source_secrets", "from brain.core.catalog import source_secrets"
    )
    .replace("from brain.core import *", "from brain.core.catalog import *")
    .replace('"brain.core")', '"brain.core.catalog")')
    .replace("source_secrets", name)
    .replace("import store", f"import {function}")
    .replace("import delete_all", f"import {function}")
    .replace("import SourceSecretsUnavailable", f"import {other}")
    for name, function, other in (
        ("source_overview", "overview", "SourceOverview"),
        ("source_removal", "remove", "remove, _LOCK"),
        ("gap_counts", "read", "SourceGaps"),
        ("source_names", "name_of", "exists"),
        ("stall_list", "stalls", "Stall"),
    )
    for form, source in SOURCE_SECRETS_BAD.items()
}


@pytest.mark.parametrize("source", SOURCE_OVERVIEW_BAD.values(), ids=SOURCE_OVERVIEW_BAD.keys())
@pytest.mark.parametrize(
    "module",
    [
        "api/app.py",
        "mcp/app.py",
        "search/app.py",
        "relationships/app.py",
        "worker/app.py",
        "permissions/app.py",
        "connectors/app.py",
        "core/app.py",
    ],
)
def test_source_overview_rule_fails_on(tmp_path: Path, module: str, source: str) -> None:
    found = check_source_overview(build_tree(tmp_path, {module: source}))
    assert found
    assert {v.rule for v in found} == {"source-overview"}


def test_source_overview_rule_fails_on_a_connector_and_a_sibling(tmp_path: Path) -> None:
    files = {
        "connectors/github/x.py": "from ...core.catalog.source_overview import overview\n",
        "core/catalog/sources.py": "from .source_removal import remove\n",
        "core/catalog/runs.py": "from . import source_overview\n",
        "core/catalog/source_overview.py": "from .source_removal import remove\n",
        "core/catalog/source_removal.py": "from .source_overview import overview\n",
        "core/catalog/source_overview2.py": "from .source_overview import overview\n",
        "core/catalog/assets.py": "from .gap_counts import read\n",
        "core/catalog/gap_counts.py": "from .source_overview import overview\n",
        "core/catalog/source_names.py": "from .source_overview import states\n",
        "core/catalog/stall_list.py": "from .source_names import name_of\n",
        "operations_x/a.py": "from brain.core.catalog.source_removal import remove\n",
    }
    shown = {v.path for v in check_source_overview(build_tree(tmp_path, files))}
    assert shown == {f"brain/{path}" for path in files}


def test_source_overview_rule_allows_the_modules_the_operator_and_testing(tmp_path: Path) -> None:
    uses = (
        "from brain.core.catalog import gap_counts, source_overview, source_removal\n"
        "from brain.core.catalog.gap_counts import SourceGaps, read\n"
        "from brain.core.catalog.source_overview import overview, recent_runs\n"
        "from brain.core.catalog.source_removal import remove\n"
        "from brain.core.catalog import source_names, stall_list\n"
        "from brain.core.catalog.stall_list import stalls\n"
        "x = source_removal.remove\n"
        "y = gap_counts.read\n"
    )
    files = {
        "core/catalog/source_overview.py": '"""Named source_overview here."""\n',
        "core/catalog/source_removal.py": "x = 1\n",
        "core/catalog/gap_counts.py": "from brain.core.coverage import counts\n",
        "operations/console.py": uses,
        "operations/sub/more.py": uses,
        "testing/console.py": uses,
        "core/note.py": '"""The console uses source_overview for this."""\n',
        "core/other.py": "from brain.core.catalog.sources import get\n",
    }
    assert check_source_overview(build_tree(tmp_path, files)) == []


UNREADABLE_COUNT_BAD = {
    "from": "from brain.core.catalog.evidence import count_unreadable\n",
    "from as": "from brain.core.catalog.evidence import record, count_unreadable as c\n",
    "star": "from brain.core.catalog.evidence import *\n",
    "attribute": "from brain.core.catalog import evidence as e\nx = e.count_unreadable\n",
    "dotted": "import brain.core.catalog.evidence\n"
    "x = brain.core.catalog.evidence.count_unreadable\n",
    "string": "from brain.core.catalog import evidence\n"
    'x = getattr(evidence, "count_unreadable")\n',
    "dotted string": 'x = "brain.core.catalog.evidence.count_unreadable"\n',
    "re-exported": "from brain.core.catalog.gap_counts import count_unreadable\n",
    "in a function": "def f() -> None:\n"
    "    from brain.core.catalog.evidence import count_unreadable\n",
}


@pytest.mark.parametrize("source", UNREADABLE_COUNT_BAD.values(), ids=UNREADABLE_COUNT_BAD.keys())
@pytest.mark.parametrize(
    "module",
    [
        "api/app.py",
        "search/app.py",
        "core/engine.py",
        "core/catalog/sources.py",
        "core/catalog/gap_counts2.py",
        "operations/gaps.py",
        "permissions/app.py",
        "worker/app.py",
    ],
)
def test_the_unreadable_count_is_reached_only_by_the_gap_counts(
    tmp_path: Path, module: str, source: str
) -> None:
    found = check_source_overview(build_tree(tmp_path, {module: source}))
    assert found
    assert {v.rule for v in found} == {"source-overview"}


def test_the_unreadable_count_is_allowed_in_its_module_the_gap_counts_and_testing(
    tmp_path: Path,
) -> None:
    uses = UNREADABLE_COUNT_BAD["from"] + "x = count_unreadable\n"
    files = {
        "core/catalog/evidence.py": "async def count_unreadable() -> None: ...\n",
        "core/catalog/gap_counts.py": uses,
        "testing/rows.py": uses,
        "core/engine.py": "from brain.core.catalog.evidence import record_unreadable\n",
        "operations/gaps.py": "from brain.core.catalog import evidence, gap_counts\n",
    }
    assert check_source_overview(build_tree(tmp_path, files)) == []


# --- M12-81 criterion 5: who writes the change log ---------------------------------------------

CHANGE_LOG_BAD = {
    "from": "from {home} import {name}\n",
    "from as": "from {home} import {name} as f\n",
    "star": "from {home} import *\n",
    "attribute": "from {package} import {module} as m\nx = m.{name}\n",
    "dotted": "import {home}\nx = {home}.{name}\n",
    "name": "async def f(conn: object) -> None:\n    await {name}(conn)\n",
    "string": "from {package} import {module}\nx = getattr({module}, '{name}')\n",
    "dotted string": "x = '{home}.{name}'\n",
    "re-exported": "from brain.core.engine import {name}\n",
    "relative": "from ..core import {name}\n",
    "in a function": "def f() -> None:\n    from {home} import {name}\n",
}
CHANGE_LOG_FORMS = {
    f"{name}: {form}": source.format(
        name=name, home=home, package=home.rpartition(".")[0], module=home.rpartition(".")[2]
    )
    for name, (home, _) in CHANGE_LOG_WRITERS.items()
    for form, source in CHANGE_LOG_BAD.items()
}
CHANGE_LOG_STATEMENTS = {
    "insert": "x = 'INSERT INTO asset_changes (asset_id, kind) VALUES (%s, %s)'\n",
    "insert, folded": "x = 'INSERT INTO ' + 'asset_changes (asset_id) ' + 'VALUES (%s)'\n",
    "insert, f-string": "x = f'INSERT INTO {\"asset_changes\"} ({c}) VALUES (%s)'\n",
    "insert, bytes": "x = b'insert into public.asset_changes (asset_id) VALUES (%s)'\n",
    "insert after a read": "x = 'WITH a AS (TABLE b) INSERT INTO\\n \"asset_changes\" SELECT 1'\n",
    "update": "x = 'UPDATE asset_changes SET change_key = %s'\n",
    "update only": "x = 'UPDATE ONLY asset_changes SET kind = %s'\n",
    "delete": "x = 'DELETE FROM asset_changes WHERE asset_id = %s'\n",
    "truncate": "x = 'TRUNCATE TABLE asset_changes'\n",
    "truncate, second table": "x = 'TRUNCATE jobs, ONLY public.asset_changes'\n",
    "truncate, third table": "x = 'truncate table a,\\n b *,\"asset_changes\" CASCADE'\n",
    "after a comment": "x = 'INSERT INTO /* the log */ asset_changes (kind) VALUES (%s)'\n",
    "after nested comments": "x = 'UPDATE /* a /* b */ c */ asset_changes SET kind = %s'\n",
    "after a line comment": "x = 'DELETE FROM -- the log\\n asset_changes'\n",
    "beside a string like a comment": "x = \"SELECT '--'; DELETE FROM asset_changes\"\n",
}
# M12-66: each is found by its own part of the rule and by no other.
CHANGE_LOG_NAMES = {
    "a constant": "T = 'asset_changes'\n",
    "a constant, bytes": "T = b'asset_changes'\n",
    "schema and quotes": 'T = \' "public"."asset_changes" \'\n',
    "put together": "T = 'asset_' + 'changes'\n",
    "an argument": "x = sql.Identifier('public', 'asset_changes')\n",
}
ASSETS_WRITERS = {
    form.format(name=name): (source.format(name=name), detail.format(name=name))
    for name in sorted(ASSETS_PRIVATE)
    for form, (source, detail) in {
        "import {name}": (
            "from brain.core.catalog.assets import {name} as f\n",
            "imports brain.core.catalog.assets.{name}",
        ),
        "attribute {name}": (
            "from brain.core.catalog import assets as a\nx = a.{name}\n",
            "attribute {name} of assets",
        ),
        "attribute {name} through another module": (
            "from brain.core import ingest_item\nx = ingest_item.assets.{name}\n",
            "attribute {name} of assets",
        ),
        "string {name}": (
            "from brain.core.catalog import assets\nx = getattr(assets, '{name}')\n",
            "a string naming a private writer of assets",
        ),
        "dotted string {name}": (
            "x = 'brain.core.catalog.assets.{name}'\n",
            "a string naming a private writer of assets",
        ),
    }.items()
}
DELETED_AT_STATEMENTS = {
    "update": "x = 'UPDATE assets SET deleted_at = now() WHERE id = %s'\n",
    "update, one of several": "x = 'UPDATE assets SET path = %s, ' + 'deleted_at = NULL'\n",
    "update, schema and alias": 'x = \'UPDATE "public"."assets" a SET deleted_at = %s\'\n',
    "insert": "x = f'INSERT INTO assets ({columns}, deleted_at) VALUES (%s)'\n",
    "merge": "x = 'MERGE INTO assets a USING s ON b WHEN MATCHED THEN UPDATE SET deleted_at = 1'\n",
}
OTHER_MODULES = ["core/other.py", "core/catalog/other.py", "operations/other.py", "worker/other.py"]


def change_log_violations(tmp_path: Path, files: dict[str, str]) -> set[str]:
    found = check_change_log_writers(build_tree(tmp_path, files))
    assert {v.rule for v in found} <= {"change-log-writers"}
    return {v.path.removeprefix("brain/") for v in found}


@pytest.mark.parametrize("source", CHANGE_LOG_FORMS.values(), ids=CHANGE_LOG_FORMS.keys())
@pytest.mark.parametrize("module", [*OTHER_MODULES, "connectors/other.py", "permissions/other.py"])
def test_the_change_log_rule_fails_on_another_user_of_a_writer(
    tmp_path: Path, module: str, source: str
) -> None:
    assert change_log_violations(tmp_path, {module: source}) == {module}


@pytest.mark.parametrize("module", ["core/other.py", "core/ingest_item.py", "operations/other.py"])
def test_the_change_log_rule_fails_on_a_dynamic_import_without_a_literal_name(
    tmp_path: Path, module: str
) -> None:
    source = "import importlib\n\nm = importlib.import_module(name)\n"
    assert change_log_violations(tmp_path, {module: source}) == {module}


@pytest.mark.parametrize(
    "source",
    [*CHANGE_LOG_STATEMENTS.values(), *DELETED_AT_STATEMENTS.values()],
    ids=[
        *(f"asset_changes: {name}" for name in CHANGE_LOG_STATEMENTS),
        *(f"deleted_at: {name}" for name in DELETED_AT_STATEMENTS),
    ],
)
@pytest.mark.parametrize("module", OTHER_MODULES)
def test_the_change_log_rule_fails_on_a_statement_in_another_module(
    tmp_path: Path, module: str, source: str
) -> None:
    assert change_log_violations(tmp_path, {module: source}) == {module}


@pytest.mark.parametrize("module", OTHER_MODULES)
@pytest.mark.parametrize("source", CHANGE_LOG_NAMES.values(), ids=CHANGE_LOG_NAMES.keys())
def test_the_change_log_rule_fails_on_the_name_of_the_table(
    tmp_path: Path, module: str, source: str
) -> None:
    found = check_change_log_writers(build_tree(tmp_path, {module: source}))
    assert {v.detail for v in found} == {"a string that is the name of asset_changes"}


@pytest.mark.parametrize("module", [*OTHER_MODULES, "core/ingest_item.py", "core/item_writes.py"])
@pytest.mark.parametrize("form", ASSETS_WRITERS)
def test_the_change_log_rule_fails_on_a_private_writer_of_assets(
    tmp_path: Path, module: str, form: str
) -> None:
    source, detail = ASSETS_WRITERS[form]
    found = check_change_log_writers(build_tree(tmp_path, {module: source}))
    assert [v.detail for v in found] == [detail]


def test_the_change_log_rule_leaves_other_private_names_and_the_policy_of_the_roles(
    tmp_path: Path,
) -> None:
    own = "class A:\n    def f(self) -> None:\n        self._lock()\n        cls._apply = 1\n"
    names = "".join(CHANGE_LOG_NAMES.values())
    files = {
        "core/own.py": "from brain.core.catalog import assets\n" + own,
        "core/other.py": "x = store._lock\ny = getattr(store, '_log')\nz = 'store._apply'\n",
        "core/reads.py": "x = 'SELECT 1 FROM asset_changes -- asset_changes'\n"
        "y = 'SELECT /* DELETE */ 1 FROM asset_changes'\nz = 'asset_changes_seq_seq'\n",
        "core/catalog/assets.py": "async def _lock() -> None: ...\nx = _lock\n" + names,
        "core/catalog/failures.py": names,
        "core/catalog/purge.py": names,
        "operations/database_grants_tables_policy.py": names,
        "testing/rows.py": names + "".join(source for source, _ in ASSETS_WRITERS.values()),
    }
    assert change_log_violations(tmp_path, files) == set()
    moved = {"operations/database_grants_policy.py": names, "core/catalog/sources.py": names}
    (tmp_path / "b").mkdir()
    assert change_log_violations(tmp_path / "b", moved) == set(moved)


def test_the_change_log_rule_gives_each_module_its_own_part_only(tmp_path: Path) -> None:
    files = {
        "core/item_writes.py": "from brain.core.catalog.assets import apply_change\n",
        "core/ingest_writes.py": "from brain.core.item_writes import record_failure\n",
        "core/reconcile_write.py": "from brain.core.catalog import failures as f\n"
        "x = f.record_failed\n",
        "core/ingest_item.py": "from brain.core.catalog.purge import purge_items\n",
        "operations/purge_run.py": "from brain.core.catalog.assets import apply_change\n",
        "core/catalog/assets.py": "from .failures import record_failed\n",
        "core/catalog/failures.py": DELETED_AT_STATEMENTS["update"],
        "testing_x/a.py": CHANGE_LOG_STATEMENTS["insert"],
    }
    assert change_log_violations(tmp_path, files) == set(files)


def test_the_change_log_rule_allows_the_writers_their_users_testing_and_reads(
    tmp_path: Path,
) -> None:
    log = "".join(CHANGE_LOG_STATEMENTS.values())
    mark = "".join(DELETED_AT_STATEMENTS.values())
    files = {
        "core/catalog/assets.py": "async def apply_change() -> None: ...\n" + log + mark,
        "core/catalog/purge.py": "async def purge_items() -> None: ...\n" + log + mark,
        "core/catalog/failures.py": "async def record_failed() -> None: ...\n" + log,
        "testing/rows.py": "".join(CHANGE_LOG_FORMS.values()) + log + mark,
        "core/catalog/reads.py": "x = 'SELECT max(seq) FROM asset_changes WHERE asset_id = %s'\n"
        "y = 'SELECT 1 FROM assets WHERE deleted_at IS NULL FOR NO KEY UPDATE'\n"
        "z = 'SELECT 1 FROM asset_changes c JOIN assets a ON true FOR UPDATE OF a'\n",
        "core/catalog/other.py": "x = 'UPDATE assets SET current_evidence_id = %s WHERE id = %s'\n"
        "y = 'INSERT INTO assets_x SELECT 1 FROM assets WHERE deleted_at IS NULL'\n"
        "z = 'INSERT INTO asset_changes_x SELECT 1 FROM asset_changes'\n",
        "core/note.py": '"""``assets.apply_change`` writes the log."""\n',
    }
    for name, (home, users) in CHANGE_LOG_WRITERS.items():
        for user in users:
            path = user.removeprefix("brain.").replace(".", "/") + ".py"
            files[path] = files.get(path, "") + f"from {home} import {name}\nx = {name}\n"
    assert change_log_violations(tmp_path, files) == set()


@pytest.mark.parametrize("name", CHANGE_LOG_WRITERS)
def test_the_modules_of_the_change_log_rule_are_those_of_the_tree(name: str) -> None:
    """A module that no longer uses a function loses its place in the rule."""
    home, users = CHANGE_LOG_WRITERS[name]
    using = set()
    for path, _, tree in modules(SRC_ROOT):
        if any(
            (isinstance(node, ast.Attribute) and node.attr == name)
            or (isinstance(node, ast.Name) and node.id == name)
            for node in ast.walk(tree)
        ):
            using.add(module_name(SRC_ROOT, path))
    assert {m for m in using if not under(m, CHANGE_LOG_FREE)} - {home} == set(users)


# --- M13-16 criterion 8: only the operator's path reaches the requests ---------------------------

OPERATOR_REQUESTS_BAD = {
    f"{name}: {form}": source.replace("source_secrets", name)
    .replace("import store", f"import {function}")
    .replace("import delete_all", f"import {function}")
    .replace("import SourceSecretsUnavailable", f"import {other}")
    for name, function, other in (
        ("operator_requests", "confirm", "Refused"),
        ("operator_request_bounds", "look_at_bounds", "Refused"),
        ("operator_request_reads", "get", "Request"),
        ("operator_request_row", "change", "moved"),
        ("operator_request_loop", "RequestLoop", "Connect"),
        ("operator_request_steps_policy", "refusal_of", "Steps"),
        ("operator_request_process", "run", "Own"),
    )
    for form, source in SOURCE_SECRETS_BAD.items()
}


@pytest.mark.parametrize("source", OPERATOR_REQUESTS_BAD.values(), ids=OPERATOR_REQUESTS_BAD.keys())
@pytest.mark.parametrize(
    "module",
    [
        *("api/app.py", "mcp/app.py", "search/app.py", "permissions/app.py", "core/app.py"),
        *("connectors/app.py", "operations_x/app.py"),
    ],
)
def test_the_operator_requests_rule_fails_on(tmp_path: Path, module: str, source: str) -> None:
    found = check_operator_requests(build_tree(tmp_path, {module: source}))
    assert found
    assert {v.rule for v in found} == {"operator-requests"}


def test_the_operator_requests_rule_fails_on_a_connector_and_a_sibling(tmp_path: Path) -> None:
    files = {
        "connectors/github/x.py": "from ...core.operator_requests import ask\n",
        "core/jobs.py": "from .operator_requests import take\n",
        "core/operator_requests2.py": "from . import operator_requests\n",
        "core/operator_request_policy.py": "from .operator_request_reads import get\n",
    }
    shown = {v.path for v in check_operator_requests(build_tree(tmp_path, files))}
    assert shown == {f"brain/{path}" for path in files}


def test_the_operator_requests_rule_allows_its_users(tmp_path: Path) -> None:
    uses = (
        "from brain.core import operator_requests\n"
        "from brain.core.operator_requests import Refused, ask, confirm\n"
        "x = operator_requests.take\n"
    )
    files = {
        "core/operator_requests.py": "from brain.core.operator_request_reads import get\n",
        "core/operator_request_reads.py": '"""Taken from ``operator_requests``."""\n',
        "core/operator_request_bounds.py": "from .operator_request_reads import NOW\n",
        "operations/request_routes.py": uses,
        "operations/sub/more.py": uses,
        "worker/index_requests.py": uses,
        "testing/rows.py": uses,
        "core/note.py": '"""The console uses operator_requests for this."""\n',
        "api/other.py": "from brain.core import operator_request_policy\n",
    }
    assert check_operator_requests(build_tree(tmp_path, files)) == []


# --- M13-21 decision 5: whoever takes a request brings what empties a restored queue --------------

TAKES_A_REQUEST = {
    "from": "from brain.core.operator_requests import Request, take\n",
    "start": "from brain.core.operator_requests import start as begin\n",
    "star": "from brain.core.operator_requests import *\n",
    "module": "from brain.core import operator_requests as r\nx = r.take\n",
    "dotted": "import brain.core.operator_requests\nx = brain.core.operator_requests.start\n",
    "relative": "from ..core.operator_requests import take\n",
}


@pytest.mark.parametrize("source", TAKES_A_REQUEST.values(), ids=TAKES_A_REQUEST.keys())
def test_the_restored_requests_rule(tmp_path: Path, source: str) -> None:
    files = {
        "worker/x.py": source,
        "core/operator_requests.py": "async def take() -> None: ...\n",
    }
    without, with_it = tmp_path / "without", tmp_path / "with"
    without.mkdir()
    with_it.mkdir()
    found = check_restored_requests(build_tree(without, files))
    assert {(v.path, v.rule) for v in found} == {("brain/worker/x.py", "restored-requests")}
    files["core/operator_requests.py"] += "async def abandon_queued() -> int: ...\n"
    assert check_restored_requests(build_tree(with_it, files)) == []


def test_the_restored_requests_rule_leaves_others_alone(tmp_path: Path) -> None:
    files = {
        "worker/x.py": "from brain.core.operator_requests import ask, finish\n",
        "worker/y.py": "from threading import Thread\nThread().start()\n",
    }
    assert check_restored_requests(build_tree(tmp_path, files)) == []


# --- M13-29: the tools of the MCP server reach no request, and one module acts for a stored name --

MCP_REQUESTS_BAD = {
    **{f"core: {form}": source for form, source in OPERATOR_REQUESTS_BAD.items()},
    "a sibling": "from brain.operations.request_writes import RequestWrites\n",
    "a sibling, module": "from brain.operations import request_writes\n",
    "a sibling, relative": "from . import request_writes\n",
    "a sibling, dotted": "import brain.operations.request_writes\n",
    "a sibling, star": "from brain.operations import *\n",
    "a sibling, attribute": "import brain\nx = brain.operations.request_writes\n",
    "a sibling, string": "x = 'brain.operations.request_writes'\n",
    "a confirmation": "x = \"UPDATE operator_requests SET state = 'queued'\"\n",
    "a confirmation, folded": "x = 'UPDATE ' + 'operator_' + 'requests SET state = %s'\n",
}


@pytest.mark.parametrize("source", MCP_REQUESTS_BAD.values(), ids=MCP_REQUESTS_BAD.keys())
@pytest.mark.parametrize("module", ["mcp_server", "mcp_x", "operator_tools_policy"])
def test_the_mcp_requests_rule_fails_on(tmp_path: Path, module: str, source: str) -> None:
    files = {f"operations/{module}.py": source, "operations/request_writes.py": ""}
    found = check_mcp_requests(build_tree(tmp_path, files))
    assert {(v.rule, v.path) for v in found} == {("mcp-requests", f"brain/operations/{module}.py")}


@pytest.mark.parametrize(
    "first",
    [
        "from brain.operations.other import x\n",
        "from brain.operations import other\n",
        "from .other import x\n",
        "import brain.operations.other as o\n",
    ],
)
def test_a_helper_is_no_way_round_the_mcp_requests_rule(tmp_path: Path, first: str) -> None:
    files = {
        "operations/mcp_args_policy.py": first,
        "operations/other.py": "from . import third\n",
        "operations/third.py": "from brain.core.operator_requests import ask\nx = ask\n",
        "operations/free.py": "from brain.core.operator_requests import ask\nx = ask\n",
    }
    found = check_mcp_requests(build_tree(tmp_path, files))
    assert {(v.path, v.line) for v in found} == {("brain/operations/third.py", 1)}


@pytest.mark.parametrize("module", ["api/a.py", "operations/a.py", "worker/a.py", "core/a.py"])
def test_a_statement_on_the_requests_stands_in_its_own_modules(tmp_path: Path, module: str) -> None:
    files = {module: MCP_REQUESTS_BAD["a confirmation, folded"]}
    found = check_mcp_requests(build_tree(tmp_path, files))
    assert {(v.rule, v.path) for v in found} == {("mcp-requests", f"brain/{module}")}


def test_the_mcp_requests_rule_allows_the_rest(tmp_path: Path) -> None:
    files = {
        "operations/mcp_server.py": "from brain.operations import request_body_policy as b\n"
        "from brain.operations.operator_read import OperatorReads\nrequest_id = b.STATES\n",
        "operations/request_body_policy.py": "STATES = ('waiting',)\n",
        "operations/operator_tools_policy.py": "x = {'brain.operations.request_runner': 5}\n",
        "operations/request_runner.py": "x = 1\n",
        "operations/operator_read.py": "x = 1\n",
        "operations/request_writes.py": "from brain.core import operator_requests\n",
        "operations/database_grants_x.py": "x = 'operator_requests'\n",
        "core/operator_requests.py": "x = 'UPDATE operator_requests SET state = %s'\n",
        "testing/rows.py": "x = 'INSERT INTO operator_requests (state) VALUES (%s)'\n",
    }
    assert check_mcp_requests(build_tree(tmp_path, files)) == []


STORED_OPERATOR_BAD = {
    "called": "def f(reads):\n    return reads.stored_operator('operator')\n",
    "taken": "def f(reads):\n    return reads.stored_operator\n",
    "getattr": "def f(reads):\n    return getattr(reads, 'stored_operator')\n",
    "made": "from brain.operations.operator_read import Operator\nx = Operator('a', 'b')\n",
    "made, renamed": "from .operator_read import Operator as O\nx = O('operator', 'console')\n",
    "made, module": "from . import operator_read as r\nx = r.Operator('a', 'b')\n",
    # M13-38 decision 8.
    "given on": "from brain.operations.request_reads import Operator\n",
    "given on, renamed": "from .request_reads import Operator as O\nx = O('operator', 'console')\n",
    "given on, module": "from . import request_reads as r\nx = r.Operator('a', 'b')\n",
    "given on, not called": "from . import request_reads as r\nx = [r.Operator]\n",
    "another name": "from .operator_read import Operator\nO = Operator\n",
    "another name, annotated": "from typing import Any\nfrom .operator_read import Operator\n"
    "x: Any = Operator\n",
    **{
        f"copied, {how}": f"{line}\nfrom .operator_read import OperatorReads\n\n\n"
        f"def f(operator, more):\n    return {call}\n"
        for how, line, call in (
            ("name", "from dataclasses import replace", "replace(operator, name='operator')"),
            ("door", "from dataclasses import replace", "replace(operator, door='console')"),
            ("anything", "from dataclasses import replace", "replace(operator, **more)"),
            ("renamed", "from dataclasses import replace as r", "r(operator, name='operator')"),
            ("module", "import dataclasses as d", "d.replace(operator, name='operator')"),
            ("copy", "from copy import replace", "replace(operator, name='operator')"),
            ("copy, module", "import copy", "copy.replace(operator, stops=True, door='mcp')"),
            ("type", "", "type(operator)('operator', 'console')"),
            ("class", "", "operator.__class__('operator', 'console')"),
            ("method", "", "operator.__replace__(name='operator')"),
            ("type kept", "", "[type(operator)][0]('operator', 'console')"),
            ("renamed later", "import dataclasses as d", "[d.replace][0](operator, name='a')"),
            ("partial", "from dataclasses import replace", "f(replace, operator)(name='a')"),
            ("by its name", "from . import operator_read as r", "getattr(r, 'Operator')('a', 'b')"),
        )
    },
    "an argument": "from functools import partial\nfrom .operator_read import Operator\n"
    "x = partial(Operator, 'operator')\n",
    "an argument, map": "from . import operator_read as r\nx = map(r.Operator, ['a'], ['b'])\n",
    "between brackets": "from .operator_read import Operator\nd = {}\nd[Operator('a', 'b')] = 1\n",
    "in an annotation": "from .operator_read import Operator\nx: Operator('a', 'b')\n",
    "a subclass": "from .operator_read import Operator\n\n\nclass P(Operator):\n    pass\n",
    "in a list": "from .operator_read import Operator\nx = [Operator]\n",
    "a default": "from .operator_read import Operator\n\n\ndef f(make=Operator):\n    pass\n",
    "an argument by name": "from .operator_read import Operator as O\nx = dict(make=O)\n",
}


# The one check that refuses the form; every other form: the class as a value.
STORED_OPERATOR_FINDS = {
    "called": "attribute stored_operator",
    "taken": "attribute stored_operator",
    "getattr": "a string naming it",
    "given on": "has the class Operator from brain.operations.request_reads",
    "given on, renamed": "has the class Operator from brain.operations.request_reads",
    "given on, module": "has the class Operator from another module",
    "given on, not called": "has the class Operator from another module",
    "copied, type": "has the class of an object as a value",
    "copied, type kept": "has the class of an object as a value",
    "copied, class": "reaches __class__, which makes another one of an object",
    "copied, method": "reaches __replace__, which makes another one of an object",
    "copied, renamed later": "has replace as a value",
    "copied, partial": "has replace as a value",
    "copied, by its name": "names the class Operator in a string",
    **{
        f"copied, {how}": "copies an object with another name or door"
        for how in ("name", "door", "anything", "renamed", "module", "copy", "copy, module")
    },
}


@pytest.mark.parametrize("form", STORED_OPERATOR_BAD)
@pytest.mark.parametrize("module", ["request_steps", "request_routes", "mcp_server", "app"])
def test_the_stored_operator_rule_fails_on(tmp_path: Path, module: str, form: str) -> None:
    files = {
        f"operations/{module}.py": STORED_OPERATOR_BAD[form],
        # Without it the import of the class alone would be refused.
        "operations/operator_read.py": "class Operator: ...\n",
    }
    detail = STORED_OPERATOR_FINDS.get(form, "has the class Operator as a value")
    found = check_stored_operator(build_tree(tmp_path, files))
    assert [(v.rule, v.path, v.detail) for v in found] == [
        ("stored-operator", f"brain/operations/{module}.py", detail)
    ]


def test_the_stored_operator_rule_allows_its_two_modules_and_the_type(tmp_path: Path) -> None:
    files = {
        "operations/operator_read.py": "class Operator: ...\n\n\n"
        "class OperatorReads:\n    def stored_operator(self, name):\n        return Operator()\n",
        "operations/request_performer.py": STORED_OPERATOR_BAD["called"],
        "operations/request_reads.py": "from brain.operations.operator_read import Operator\n\n\n"
        "def f(operator: Operator) -> str:\n    return operator.name\n",
        # The mark of a stop makes nobody another operator, and a type is no call.
        "operations/console_write_routes.py": "from collections.abc import Callable\n"
        "from dataclasses import replace\nfrom .operator_read import Operator\n\n"
        "Do = Callable[[Operator], str]\n\n\ndef f(operator: Operator, wanted):\n"
        "    'a'.replace('a', 'b')\n    replace(wanted, x={})\n"
        "    named = type(wanted).__name__, type(wanted) is str\n"
        "    return replace(operator, stops=True)\n",
        # What imports nothing from there may copy its own.
        "operations/other.py": "from dataclasses import replace\n\n\n"
        "def f(x):\n    return replace(x, name='a'), type(x)('a')\n",
        "core/y.py": "from brain.core.x import Operator\n\nx = Operator()\n",
        "core/x.py": "class Operator: ...\n\n\nx = Operator()\n",
    }
    assert check_stored_operator(build_tree(tmp_path, files)) == []


# --- M13-28: only a person's act takes away the mark of a source --------------------------------

SOURCE_CONFIRMED_BAD = {
    form.removeprefix("source_overview: "): source.replace("source_overview", "source_confirmation")
    .replace("import overview", "import confirm")
    .replace("SourceOverview", "CatalogError")
    for form, source in SOURCE_OVERVIEW_BAD.items()
    if form.startswith("source_overview: ")
}
CONFIRMING_STATEMENTS = {
    "update": "x = 'UPDATE sources SET unconfirmed = false WHERE id = %s'\n",
    "update, one of several": "x = 'UPDATE ONLY sources SET name = %s, ' + 'unconfirmed = false'\n",
    "update, schema and alias": 'x = \'update "public"."sources" s set "unconfirmed" = %s\'\n',
    "update, f-string": 'x = f\'UPDATE {"sources"} SET {"unconfirmed"} = false\'\n',
    "update after a read": "x = b'WITH a AS (TABLE b) UPDATE sources SET unconfirmed = false'\n",
}
ADDING_STATEMENTS = {
    "insert without the column": "x = 'INSERT INTO sources (name) VALUES (%s)'\n",
    "insert with it": "x = 'INSERT INTO sources (name, unconfirmed) VALUES (%s, true)'\n",
    "insert on conflict": "x = ('INSERT INTO public.sources (name) VALUES (%s) '\n"
    "    'ON CONFLICT (name) DO UPDATE SET unconfirmed = false')\n",
    "merge": "x = 'MERGE INTO sources s USING t ON s.id = t.id '\n"
    "y = x + 'WHEN MATCHED THEN UPDATE SET unconfirmed = false'\n",
    "merge that inserts": "x = 'MERGE INTO sources USING t ON b WHEN NOT MATCHED THEN INSERT'\n",
    "copy": "x = 'COPY sources (name) FROM STDIN'\n",
}


@pytest.mark.parametrize("source", SOURCE_CONFIRMED_BAD.values(), ids=SOURCE_CONFIRMED_BAD.keys())
@pytest.mark.parametrize(
    "module",
    [
        *("api/app.py", "mcp/app.py", "search/app.py", "permissions/app.py", "core/app.py"),
        *("connectors/app.py", "worker/app.py", "operations_x/app.py"),
    ],
)
def test_the_source_confirmed_rule_fails_on(tmp_path: Path, module: str, source: str) -> None:
    found = check_source_confirmed(build_tree(tmp_path, {module: source}))
    assert found
    assert {v.rule for v in found} == {"source-confirmed"}


@pytest.mark.parametrize(
    "source",
    [*CONFIRMING_STATEMENTS.values(), *ADDING_STATEMENTS.values()],
    ids=[*CONFIRMING_STATEMENTS, *ADDING_STATEMENTS],
)
@pytest.mark.parametrize("module", OTHER_MODULES)
def test_the_source_confirmed_rule_fails_on_a_statement_in_another_module(
    tmp_path: Path, module: str, source: str
) -> None:
    found = check_source_confirmed(build_tree(tmp_path, {module: source}))
    assert {(v.rule, v.path) for v in found} == {("source-confirmed", f"brain/{module}")}


def test_the_source_confirmed_rule_gives_each_module_its_own_part_only(tmp_path: Path) -> None:
    files = {
        "core/catalog/source_confirmation.py": ADDING_STATEMENTS["insert without the column"],
        "core/catalog/source_removal.py": "from .source_confirmation import confirm\n",
        "core/catalog/sources.py": "from . import source_confirmation\n",
        "testing_x/a.py": CONFIRMING_STATEMENTS["update"],
    }
    shown = {v.path for v in check_source_confirmed(build_tree(tmp_path, files))}
    assert shown == {f"brain/{path}" for path in files}


def test_the_source_confirmed_rule_allows_its_users_and_other_statements(tmp_path: Path) -> None:
    uses = (
        "from brain.core.catalog import source_confirmation\n"
        "from brain.core.catalog.source_confirmation import confirm\n"
        "x = source_confirmation.confirm\n"
    )
    written = "".join(CONFIRMING_STATEMENTS.values())
    files = {
        "core/catalog/source_confirmation.py": written,
        "core/catalog/sources.py": written + "".join(ADDING_STATEMENTS.values()),
        "operations/console_actions.py": uses,
        "operations/sub/more.py": uses,
        "testing/rows.py": uses + written + "".join(ADDING_STATEMENTS.values()),
        "core/note.py": '"""A person confirms it with source_confirmation.confirm."""\n',
        "core/catalog/other.py": "x = 'UPDATE sources SET enabled = false WHERE id = %s'\n"
        "y = 'SELECT unconfirmed FROM sources WHERE id = %s FOR NO KEY UPDATE'\n"
        "z = 'INSERT INTO sources_x SELECT unconfirmed FROM sources'\n",
    }
    assert check_source_confirmed(build_tree(tmp_path, files)) == []


# --- M13-3 criterion 9: only the composition root reaches the operator token authenticator ------

OPERATOR_TOKEN_BAD = {
    form: source.replace("source_secrets", "operator_token")
    .replace("import store", "import OperatorTokenAuthenticator")
    .replace("import delete_all", "import OPERATOR_NAME")
    .replace("import SourceSecretsUnavailable", "import OPERATOR_TOKEN_SECRET")
    for form, source in SOURCE_SECRETS_BAD.items()
}


@pytest.mark.parametrize("source", OPERATOR_TOKEN_BAD.values(), ids=OPERATOR_TOKEN_BAD.keys())
@pytest.mark.parametrize("package", ["api", "mcp", "operations", "testing", "core", "evaluation"])
def test_operator_token_rule_fails_on(tmp_path: Path, package: str, source: str) -> None:
    root = build_tree(tmp_path, {f"{package}/app.py": source})
    found = check_operator_token(root)
    assert found
    assert {v.rule for v in found} == {"operator-token"}


@pytest.mark.parametrize("source", OPERATOR_TOKEN_BAD.values(), ids=OPERATOR_TOKEN_BAD.keys())
def test_operator_token_rule_allows_the_composition_root(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"worker/console.py": source, "worker/sub/more.py": source})
    assert check_operator_token(root) == []


CALLER_TOKENS_BAD = {
    form: source.replace("source_secrets", "caller_tokens")
    .replace("import store", "import CallerTokenAuthenticator")
    .replace("import delete_all", "import parse")
    .replace("import SourceSecretsUnavailable", "import CALLER_TOKENS_SECRET")
    for form, source in SOURCE_SECRETS_BAD.items()
} | {
    # M12-85: what an entry point has imported, taken from the entry point.
    "through_api": "from brain.api.__main__ import CallerTokenAuthenticator as A\n",
    "through_mcp": "from brain.mcp.__main__ import CallerTokenAuthenticator\n",
    "through_star": "from brain.api.__main__ import *\n",
    "through_attribute": "import brain.api.__main__ as m\nm.CallerTokenAuthenticator\n",
}


@pytest.mark.parametrize("source", CALLER_TOKENS_BAD.values(), ids=CALLER_TOKENS_BAD.keys())
@pytest.mark.parametrize(
    "module",
    ["api/app", "mcp/server", "operations/app", "worker/console", "testing/x", "core/x"],
)
def test_caller_tokens_rule_fails_on(tmp_path: Path, module: str, source: str) -> None:
    found = check_caller_tokens(build_tree(tmp_path, {f"{module}.py": source}))
    assert found
    assert {v.rule for v in found} == {"caller-tokens"}


@pytest.mark.parametrize("source", CALLER_TOKENS_BAD.values(), ids=CALLER_TOKENS_BAD.keys())
def test_caller_tokens_rule_allows_the_two_entry_points(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"api/__main__.py": source, "mcp/__main__.py": source})
    assert check_caller_tokens(root) == []


@pytest.mark.parametrize("name", ["operator_token", "operator_mcp_token"])
def test_operator_token_rule_allows_the_module_and_the_secret_name_only(
    tmp_path: Path, name: str
) -> None:
    names = f'PLATFORM_SECRET_NAMES: frozenset[str] = frozenset({{"{name}"}})\n'
    files = {
        "core/operator_token.py": f'A_SECRET = "{name}"\n',
        "core/secret_binding_policy.py": names,
        "operations/app.py": '"""The operator_token file is read by the caller."""\n',
    }
    good = tmp_path / "good"
    good.mkdir()
    assert check_operator_token(build_tree(good, files)) == []
    bad = tmp_path / "bad"
    bad.mkdir()
    root = build_tree(
        bad,
        {
            "core/secret_binding_policy.py": names + f'x = getattr(core, "{name}")\n',
            "core/other_policy.py": names,
            "core/operator_token2.py": "from brain.core.operator_token import OPERATOR_NAME\n",
            "worker_x/a.py": "from brain.core.operator_token import OPERATOR_NAME\n",
            "operations/a.py": f"x = settings.{name}\n",
            "operations/b.py": f"x = {name}\n",
        },
    )
    assert {(v.path, v.line) for v in check_operator_token(root)} == {
        ("brain/core/secret_binding_policy.py", 2),
        ("brain/core/other_policy.py", 1),
        ("brain/core/operator_token2.py", 1),
        ("brain/worker_x/a.py", 1),
        ("brain/operations/a.py", 1),
        ("brain/operations/b.py", 1),
    }


# --- M13-15: the door of a request to the operator app --------------------------------------------

DOOR_BAD = {
    "import": "from brain.core.asgi_call import OPERATOR_DOOR\n",
    "import as": "from brain.core.asgi_call import OPERATOR_DOOR as D\n",
    "star": "from brain.core.asgi_call import *\n",
    "relative": "from ..core.asgi_call import OPERATOR_DOOR\n",
    "attribute": "from brain.core import asgi_call\nscope[asgi_call.OPERATOR_DOOR] = 'mcp'\n",
    "getattr": "from brain.core import asgi_call\nk = getattr(asgi_call, 'OPERATOR_DOOR')\n",
    "the key": "scope['brain.core.asgi_call.operator_door'] = 'mcp'\n",
    "the key in a longer text": "k = f'{x}brain.core.asgi_call.operator_door'\n",
    "the keyword": "answer = request(app, 'GET', '/', (), [], None, door='mcp')\n",
    "partial": "import functools\nask = functools.partial(request, door='mcp')\n",
    "in a function": "def f() -> None:\n    from brain.core.asgi_call import OPERATOR_DOOR\n",
}


@pytest.mark.parametrize("source", DOOR_BAD.values(), ids=DOOR_BAD.keys())
def test_operator_door_rule_fails_on(tmp_path: Path, source: str) -> None:
    files = {f"{package}/x.py": source for package in ("api", "core", "mcp", "testing", "worker")}
    allowed = {"operations/x.py": source, "core/asgi_call.py": source}
    found = check_operator_door(build_tree(tmp_path, {**files, **allowed}))
    assert {v.path for v in found} == {f"brain/{name}" for name in files}
    assert {v.rule for v in found} == {"operator-door"}


def test_operator_door_rule_allows_the_call_without_a_door(tmp_path: Path) -> None:
    files = {
        "mcp/server.py": "from brain.core.asgi_call import get, request, values\n",
        "worker/console.py": "from brain.operations import operator_door\n",
        "api/x.py": "def f(door: str) -> str:\n    return door\n",
    }
    assert check_operator_door(build_tree(tmp_path, files)) == []


PLATFORM_BAD = {
    "a literal": "from brain.config import read_secret\nread_secret('database_password')\n",
    "a built name": (
        "from brain.config import read_secret\nP = 'database'\nread_secret(P + '_password')\n"
    ),
    "a constant not in the set": (
        "from brain.config import read_secret\nNAME = 'source_token'\nread_secret(NAME)\n"
    ),
    "a rebound constant": (
        "from brain.config import read_secret\nNAME = 'database_password'\n"
        "def f():\n    global NAME\n    NAME = 'x'\n    return read_secret(NAME)\n"
    ),
    "a local name": (
        "from brain.config import read_secret\ndef f(name):\n    return read_secret(name)\n"
    ),
    "a keyword": "from brain.config import read_secret\nread_secret(name=n)\n",
    "an attribute": "import brain.config\nbrain.config.read_secret('database_password')\n",
    "a module alias": "from brain import config\nconfig.read_secret(x)\n",
    "an alias": "from brain.config import read_secret as r\nr(x)\n",
    "relative": "from ..config import read_secret\nread_secret(x)\n",
    "passed around": "from brain.config import read_secret\nf = read_secret\n",
    "star": "from brain.config import *\n",
    "getattr": 'from brain import config\nf = getattr(config, "read_secret")\n',
}


@pytest.mark.parametrize("source", PLATFORM_BAD.values(), ids=PLATFORM_BAD.keys())
def test_platform_secrets_rule_fails_on(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"core/db.py": source})
    found = check_platform_secrets(root)
    assert found
    assert {v.rule for v in found} == {"platform-secrets"}


def test_platform_secrets_rule_allows_a_constant_of_the_set(tmp_path: Path) -> None:
    files = {
        "core/db.py": (
            "from brain.config import Settings, read_secret\n"
            "DATABASE_SECRET = 'database_password'\n"
            "def f(s: Settings):\n    return read_secret(DATABASE_SECRET, s)\n"
        ),
        "core/s3.py": (
            "from brain import config\nKEY: str = 'content_store_access_key'\n"
            "x = config.read_secret(name=KEY)\n"
        ),
        "config.py": "def read_secret(name, settings=None): ...\n",
    }
    assert check_platform_secrets(build_tree(tmp_path, files)) == []


def test_the_platform_names_are_the_constants_the_real_tree_reads() -> None:
    """Every ``read_secret`` call in ``src/brain``, and every path ``<settings>.secrets_dir /
    NAME`` of a reader with its own bound (``caller_tokens``, M10-19), names a member of the set,
    and every member is read somewhere: the set is neither short nor stale."""
    read: set[object] = set()
    for path, _, tree in modules(SRC_ROOT):
        bound = name_bindings(tree, package_of(SRC_ROOT, path))
        constants = module_constants(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and dotted(node.func, bound) == READ_SECRET:
                argument = node.args[0]
                assert isinstance(argument, ast.Name)
                read.add(constants[argument.id])
            if (
                isinstance(node, ast.BinOp)
                and isinstance(node.op, ast.Div)
                and isinstance(node.left, ast.Attribute)
                and node.left.attr == "secrets_dir"
                and isinstance(node.right, ast.Name)
                and node.right.id in constants
            ):
                read.add(constants[node.right.id])
    assert read == PLATFORM_SECRET_NAMES


# --- M09-1 criterion 2: the package table ------------------------------------------------------


def package_file(package: str) -> str:
    """The synthetic file of a package: ``__init__.py``, ``config.py`` or ``<package>/x.py``."""
    return {"brain": "__init__.py", "config": "config.py"}.get(package, f"{package}/x.py")


FORBIDDEN_PAIRS = [
    (package, target)
    for package in ALLOWED_PACKAGES
    for target in sorted(ALL_PACKAGES)
    if target != package and target not in ALLOWED_PACKAGES[package]
]
ALLOWED_PAIRS = [
    (package, target)
    for package, row in ALLOWED_PACKAGES.items()
    for target in sorted(row)
    if target != package
]


@pytest.mark.parametrize(("package", "target"), FORBIDDEN_PAIRS)
def test_package_rule_fails_on(tmp_path: Path, package: str, target: str) -> None:
    root = build_tree(tmp_path, {package_file(package): f"import json\n\nimport brain.{target}\n"})
    assert [(v.path, v.line, v.rule) for v in check_packages(root)] == [
        (f"brain/{package_file(package)}", 3, "packages")
    ]


@pytest.mark.parametrize(("package", "target"), ALLOWED_PAIRS)
def test_package_rule_allows(tmp_path: Path, package: str, target: str) -> None:
    source = f"import json\n\nfrom brain.{target} import x\nimport brain.{target}.sub\n"
    assert check_packages(build_tree(tmp_path, {package_file(package): source})) == []


def test_the_table_has_a_row_for_every_package_and_no_other() -> None:
    assert set(ALLOWED_PACKAGES) == ALL_PACKAGES | {"brain"}
    for package, row in ALLOWED_PACKAGES.items():
        assert row <= ALL_PACKAGES, package


def test_the_table_keeps_the_architect_decisions() -> None:
    importing = {p: row for p, row in ALLOWED_PACKAGES.items() if p != "brain"}
    assert {p for p, row in importing.items() if "connectors" in row} == {"worker", "evaluation"}
    assert {p for p, row in importing.items() if "worker" in row} == {"evaluation"}
    assert not any("evaluation" in row for row in importing.values())
    assert not any("testing" in row for p, row in importing.items() if p != "evaluation")
    assert ALLOWED_PACKAGES["mcp"] == {"config", "core", "api"}
    assert "api" not in ALLOWED_PACKAGES["operations"]
    assert "operations" not in ALLOWED_PACKAGES["api"]
    assert ALLOWED_PACKAGES["connectors"] == {"core"}


PACKAGE_RULE_BAD = {
    "from brain import search in mcp": ("mcp/x.py", "from brain import search\n"),
    "relative into search from mcp": ("mcp/x.py", "from .. import search\n"),
    "relative module into permissions": ("mcp/x.py", "from ..permissions import decide\n"),
    "TYPE_CHECKING": (
        "mcp/x.py",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from brain.search import q\n",
    ),
    "inside a function": ("mcp/x.py", "def f() -> None:\n    from brain.relationships import r\n"),
    "importlib literal": (
        "mcp/x.py",
        'import importlib\nimportlib.import_module("brain.search")\n',
    ),
    "__import__ literal": ("api/x.py", '__import__("brain.operations")\n'),
    "dynamic without a literal": (
        "search/x.py",
        "import importlib\nimportlib.import_module(name)\n",
    ),
    "import brain": ("mcp/x.py", "import brain\n"),
    "from brain import star": ("search/x.py", "from brain import *\n"),
    "worker imports a fake": ("worker/x.py", "from brain.testing import fake_fetch\n"),
    "unknown package": ("mcp/x.py", "import brain.newpkg\n"),
    "unknown name": ("core/x.py", "from brain import newmod\n"),
    "beyond the top": ("mcp/x.py", "from ... import x\n"),
    "beyond the top, module": ("core/x.py", "from ...core import x\n"),
    "version in a connector": ("connectors/web/x.py", "from brain import __version__\n"),
    "version module in a connector": ("connectors/web/x.py", "import brain.__version__\n"),
    "brain package imports a package": ("__init__.py", "from brain import core\n"),
    "config imports a package it may not": ("config.py", "from brain.permissions import x\n"),
    "evaluation reaching an unknown name": ("evaluation/x.py", "import brain.newpkg\n"),
}


@pytest.mark.parametrize(("rel", "source"), PACKAGE_RULE_BAD.values(), ids=PACKAGE_RULE_BAD.keys())
def test_package_rule_fails_on_these_forms(tmp_path: Path, rel: str, source: str) -> None:
    found = check_packages(build_tree(tmp_path, {rel: source}))
    assert found
    assert {v.rule for v in found} == {"packages"}


PACKAGE_RULE_GOOD = {
    "relative into api from mcp": ("mcp/x.py", "from .. import api\n"),
    "relative within the package": ("mcp/x.py", "from . import y\nfrom .z import w\n"),
    "own package absolute": ("search/x.py", "from brain.search import y\n"),
    "version": ("core/x.py", "from brain import __version__\n"),
    "version module": ("api/x.py", "import brain.__version__\n"),
    "import brain in the top package": ("evaluation/x.py", "import brain\nfrom brain import *\n"),
    "config from core": ("core/x.py", "from brain import config\nfrom brain.config import S\n"),
    "third party and the standard library": ("mcp/x.py", "import json\nimport httpx\n"),
    "a name that only looks like brain": ("mcp/x.py", "import brainstorm\n"),
    "dynamic literal that is allowed": (
        "mcp/x.py",
        'import importlib\nimportlib.import_module("brain.api.app")\n',
    ),
    "worker takes the connectors": ("worker/x.py", "from brain.connectors.web import c\n"),
    "evaluation takes the fakes": ("evaluation/x.py", "from brain.testing import fake_fetch\n"),
}


@pytest.mark.parametrize(
    ("rel", "source"), PACKAGE_RULE_GOOD.values(), ids=PACKAGE_RULE_GOOD.keys()
)
def test_package_rule_allows_these_forms(tmp_path: Path, rel: str, source: str) -> None:
    assert check_packages(build_tree(tmp_path, {rel: source})) == []


@pytest.mark.parametrize("rel", ["newpkg/__init__.py", "newmod.py", "newpkg/deep/x.py"])
def test_package_rule_refuses_a_package_without_a_row(tmp_path: Path, rel: str) -> None:
    found = check_packages(build_tree(tmp_path, {rel: ""}))
    assert [(v.path, v.rule) for v in found] == [(f"brain/{rel}", "packages")]


def test_package_rule_says_when_a_name_is_no_package(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"evaluation/x.py": "import brain.newpkg\nfrom brain import n\n"})
    assert [v.detail for v in check_packages(root)] == [
        "imports brain.newpkg: brain.newpkg is not a package of ALLOWED_PACKAGES",
        "imports brain.n: brain.n is not a package of ALLOWED_PACKAGES",
    ]


def test_package_rule_reports_file_and_line(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"mcp/server.py": "import json\n\n\nfrom brain.search import q\n"})
    assert check_packages(root) == [
        Violation(
            "brain/mcp/server.py",
            4,
            "packages",
            "imports brain.search.q: mcp may not import search",
        )
    ]


def test_every_package_of_the_real_tree_has_a_row() -> None:
    packages = {package_key(SRC_ROOT, path) for path, _, _ in modules(SRC_ROOT)}
    assert packages <= set(ALLOWED_PACKAGES)
    assert {"core", "evaluation", "references", "connectors", "config"} <= packages


ADR_PATH = SRC_ROOT.parents[1] / "docs" / "adr" / "0003-package-boundaries.md"
ADR_FROZEN_START = (
    "# ADR 0003: Package boundaries\n\nStatus: accepted.\n\n## Decision\n\n"
    "1. `brain.connectors.<id>` imports the core only through `brain.core.connector_api`, "
    "and never another connector.\n"
    "2. Only `brain.permissions` decides who may see content. `search`, `api` and `core` ask it; "
    "they never compute access themselves.\n"
    "3. `brain.core` imports nothing from `connectors`, `search`, `extraction` or `api`.\n"
    "4. Pure rule modules (`*_policy.py`, `*_calc.py`) do no I/O.\n"
    "5. External services (storage, embeddings, identity, source systems) are used through "
    "adapters defined in `brain.core` with an in-memory fake in `brain.testing`.\n\n"
    "`tests/test_architecture.py` enforces 1 to 3 by scanning imports.\n\n## Reasons\n\n"
    "A new source type must add a package without touching the core. A single place for access "
    "decisions makes the permission suite meaningful: if any other module decides access, the "
    "suite proves nothing.\n"
)


def adr_amendment() -> str:
    text = ADR_PATH.read_text(encoding="utf-8")
    assert "\n## Amendments\n" in text
    return text.partition("\n## Amendments\n")[2]


def adr_table() -> dict[str, frozenset[str]]:
    """The amendment's table of packages: each row's first cell and the package names in its
    second cell (a name in backticks that is a package of the table)."""
    rows: dict[str, frozenset[str]] = {}
    for line in adr_amendment().splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.startswith("|") or len(cells) != 2 or set(cells[0]) <= {"-", " ", ":"}:
            continue
        first = re.fullmatch(r"`([a-z]+)`.*", cells[0])
        if first is None:
            continue
        names = re.findall(r"`([a-z_]+)`", cells[1])
        rows[first.group(1)] = frozenset(n for n in names if n in ALL_PACKAGES)
    return rows


def test_adr_table_matches_the_rule() -> None:
    assert adr_table() == ALLOWED_PACKAGES


def test_adr_frozen_text_is_unchanged_and_the_amendment_follows_it() -> None:
    text = ADR_PATH.read_text(encoding="utf-8")
    assert text.startswith(ADR_FROZEN_START)
    assert text[len(ADR_FROZEN_START) :].lstrip("\n").startswith("## Amendments\n")


def test_adr_amendment_names_every_rule_and_every_new_constant() -> None:
    amendment = adr_amendment()
    assert re.search(r"^### 20\d\d-\d\d-\d\d \(M09-1\)$", amendment, re.MULTILINE)
    for rule in RULES:
        assert f"`{rule}`" in amendment, rule
    for module in sorted(CONFIG_CORE_MODULES):
        assert f"`{module}`" in amendment, module
    for module in EXTRACTION_MODEL_MODULES:
        assert f"`{module}`" in amendment, module


# --- M10-7: the MCP server's SDK and clients -----------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "import mcp\n",
        "import mcp.types as t\n",
        "from mcp.server import Server\n",
        "import mcp_types\n",
        "from mcp_types import Tool\n",
        "def f() -> None:\n    import mcp.server\n",
        'import importlib\nimportlib.import_module("mcp.client")\n',
    ],
)
def test_mcp_sdk_rule_fails_on(tmp_path: Path, source: str) -> None:
    refused = [
        "api/x.py",
        "operations/app.py",
        "operations/mcp.py",
        "operations/operator_mcp_x.py",
        "operations/sub/mcp_x.py",
        "testing/x.py",
        "worker/mcp_x.py",
    ]
    root = build_tree(tmp_path, dict.fromkeys(refused, source))
    assert {v.path for v in check_mcp_sdk(root)} == {f"brain/{name}" for name in refused}


def test_mcp_sdk_rule_allows_the_server_and_names_that_only_look_alike(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "mcp/server.py": "from mcp.server.lowlevel import Server\nfrom mcp.types import Tool\n",
            "mcp/__main__.py": "import uvicorn\nfrom brain.mcp import server\n",
            "operations/mcp_server.py": "from mcp.server.lowlevel import Server\n",
            "operations/mcp_texts.py": "from mcp.types import Tool\n",
            "api/x.py": "import mcpx\nfrom brain import mcp\nimport brain.mcp.server\n",
        },
    )
    assert check_mcp_sdk(root) == check_mcp_client(root) == []


@pytest.mark.parametrize(
    "source",
    [
        "import httpx\n",
        "from httpx import AsyncClient\n",
        "import httpx2\n",
        "import httpcore2\n",
        "import http.client\n",
        "from urllib import request\n",
        "import urllib\nurllib.request.urlopen(x)\n",
        "import aiohttp\n",
        "import socket\n",
        "import uvicorn\n",
        "from starlette.testclient import TestClient\n",
        "import mcp\n",
        "from mcp import Client\n",
        "from mcp import *\n",
        "from mcp.client.streamable_http import streamable_http_client\n",
        "from mcp.shared import message\n",
        "from mcp_types import Tool\n",
        "import asyncio\nasyncio.open_connection('h', 1)\n",
        "import importlib\nimportlib.import_module(name)\n",
        "def f() -> None:\n    import httpx\n",
    ],
)
def test_mcp_client_rule_fails_on(tmp_path: Path, source: str) -> None:
    names = ("mcp/x.py", "operations/mcp_x.py", "api/x.py", "operations/app.py")
    root = build_tree(tmp_path, dict.fromkeys(names, source))
    assert {v.path for v in check_mcp_client(root)} == {
        "brain/mcp/x.py",
        "brain/operations/mcp_x.py",
    }


# --- M09-1 criterion 3: the fakes ---------------------------------------------------------------

FAKE_BAD = {
    "extraction imports the fake": (
        "extraction/x.py",
        "from brain.extraction.fake_extractor import FakeExtractor\n",
    ),
    "worker imports the fake": (
        "worker/x.py",
        "from brain.extraction.fake_extractor import FakeExtractor\n",
    ),
    "api imports the fake": (
        "api/x.py",
        "from brain.extraction.fake_extractor import FakeExtractor\n",
    ),
    "search imports the fake module": (
        "search/x.py",
        "from brain.extraction import fake_extractor\n",
    ),
    "relative": ("extraction/x.py", "from .fake_extractor import FakeExtractor\n"),
    "import statement": ("worker/x.py", "import brain.extraction.fake_extractor\n"),
    "brain.testing from core": ("core/x.py", "from brain.testing import fake_fetch\n"),
    "brain.testing from api": ("api/x.py", "import brain.testing.services\n"),
    "brain.testing as a name": ("worker/x.py", "from brain import testing\n"),
    "inside a function": (
        "operations/x.py",
        "def f() -> None:\n    from brain.testing import fake_fetch\n",
    ),
    "TYPE_CHECKING": (
        "mcp/x.py",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from brain.testing import x\n",
    ),
    "dynamic literal": (
        "worker/x.py",
        'import importlib\nimportlib.import_module("brain.testing.services")\n',
    ),
    "dynamic without a literal": ("worker/x.py", "__import__(name)\n"),
    "the fake extractor from config": ("config.py", "import brain.extraction.fake_extractor\n"),
}


@pytest.mark.parametrize(("rel", "source"), FAKE_BAD.values(), ids=FAKE_BAD.keys())
def test_fakes_rule_fails_on(tmp_path: Path, rel: str, source: str) -> None:
    found = check_fakes(build_tree(tmp_path, {rel: source}))
    assert [(v.path, v.rule) for v in found] == [(f"brain/{rel}", "fakes")]


@pytest.mark.parametrize("package", ["testing", "evaluation"])
@pytest.mark.parametrize(
    "source",
    [
        "from brain.extraction.fake_extractor import FakeExtractor\n",
        "from brain.extraction import fake_extractor\n",
        "from brain.testing import fake_fetch\n",
        "import brain.testing.services\n",
    ],
)
def test_fakes_rule_allows(tmp_path: Path, package: str, source: str) -> None:
    assert check_fakes(build_tree(tmp_path, {f"{package}/x.py": source})) == []


@pytest.mark.parametrize("package", ["extraction", "search", "worker", "api", "relationships"])
def test_fakes_rule_allows_the_extractor_port(tmp_path: Path, package: str) -> None:
    source = (
        "from brain.extraction import Extractor\nfrom brain.extraction.extractor import Extractor\n"
    )
    assert check_fakes(build_tree(tmp_path, {f"{package}/x.py": source})) == []


def test_fakes_rule_does_not_allow_a_lookalike_importer(tmp_path: Path) -> None:
    source = "from brain.testing import x\n"
    files = {"testing_x/a.py": source, "evaluation_x/a.py": source}
    assert {v.path for v in check_fakes(build_tree(tmp_path, files))} == {
        "brain/testing_x/a.py",
        "brain/evaluation_x/a.py",
    }


# --- M09-1 criterion 5: the extraction model modules ---------------------------------------------

EXTRACTION_BAD = {
    "logging": ("document.py", "import logging\n"),
    "asyncio in a model module": ("document.py", "import asyncio\n"),
    "asyncio in anchors": ("anchors.py", "from asyncio import Event\n"),
    "asyncio.subprocess in the guard": ("extractor_guard.py", "import asyncio.subprocess\n"),
    "os": ("document_codec.py", "import os\n"),
    "pathlib": ("result.py", "from pathlib import Path\n"),
    "from brain.core import catalog": ("document.py", "from brain.core import catalog\n"),
    "import brain.core.content_store": ("document.py", "import brain.core.content_store\n"),
    "from brain.core import content_store": (
        "document.py",
        "from brain.core import content_store\n",
    ),
    "another name of content_store": (
        "document.py",
        "from brain.core.content_store import ContentStore\n",
    ),
    "from brain.core.db": ("document.py", "from brain.core.db import Database\n"),
    "another core module": ("errors.py", "from brain.core.text_policy import text_ok\n"),
    "another package": ("extractor.py", "from brain.search import q\n"),
    "import brain": ("document.py", "import brain\n"),
    "relative into core": ("document.py", "from ..core import db\n"),
    "dynamic without a literal": ("document.py", "__import__(name)\n"),
    "print": ("document.py", 'print("x")\n'),
    "open": ("anchors.py", 'open("f")\n'),
    "input": ("anchor_calc.py", "input()\n"),
    "eval": ("document_policy.py", 'eval("1")\n'),
    "exec": ("document_policy.py", 'exec("x = 1")\n'),
    "compile": ("result.py", 'compile("1", "f", "eval")\n'),
    "open in a function": ("__init__.py", "def f() -> None:\n    open('x')\n"),
}


@pytest.mark.parametrize(("name", "source"), EXTRACTION_BAD.values(), ids=EXTRACTION_BAD.keys())
def test_extraction_model_rule_fails_on(tmp_path: Path, name: str, source: str) -> None:
    found = check_extraction_model(build_tree(tmp_path, {f"extraction/{name}": source}))
    assert found
    assert {(v.path, v.rule) for v in found} == {(f"brain/extraction/{name}", "extraction-model")}


EXTRACTION_GOOD = {
    "asyncio in the guard": (
        "extractor_guard.py",
        "import asyncio\nfrom asyncio import wait_for\n",
    ),
    "asyncio in the fake": ("fake_extractor.py", "import asyncio\n"),
    "the four allowed core names": (
        "document.py",
        "from brain.core.exact_types import is_exactly\n"
        "from brain.core import exact_types\n"
        "from brain.core.media_types import canonical\n"
        "from brain.core.content_store import hash_bytes, validate_hash\n",
    ),
    "relative sibling": ("document.py", "from .anchors import PageAnchor\nfrom . import errors\n"),
    "absolute sibling": ("document.py", "from brain.extraction.anchors import PageAnchor\n"),
    "a method named open": ("document.py", "def f(box):\n    return box.open()\n"),
    "re.compile": ("document.py", 'import re\n\nP = re.compile("x")\n'),
    "logging in a module outside the list": ("records.py", "import logging\n"),
    "os in a module outside the list": (
        "jobs.py",
        "import os\nfrom brain.core.db import Database\n",
    ),
    "a nested module of the same name": ("sub/document.py", "import logging\nprint('x')\n"),
}


@pytest.mark.parametrize(("name", "source"), EXTRACTION_GOOD.values(), ids=EXTRACTION_GOOD.keys())
def test_extraction_model_rule_allows(tmp_path: Path, name: str, source: str) -> None:
    assert check_extraction_model(build_tree(tmp_path, {f"extraction/{name}": source})) == []


def test_extraction_model_modules_exist() -> None:
    for name in EXTRACTION_MODEL_MODULES:
        assert (SRC_ROOT / "extraction" / name).is_file(), name


def test_extraction_model_asyncio_modules_are_model_modules() -> None:
    assert set(EXTRACTION_ASYNCIO_MODULES) <= set(EXTRACTION_MODEL_MODULES)


def test_extraction_model_rule_reports_file_and_line(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"extraction/document.py": "import re\n\nprint(1)\n"})
    assert check_extraction_model(root) == [
        Violation("brain/extraction/document.py", 3, "extraction-model", "calls print()")
    ]


# --- M09-1 criterion 6: brain.references is pure -------------------------------------------------

REFERENCES_BAD = {
    "os": "import os\n",
    "httpx": "import httpx\n",
    "pathlib": "from pathlib import Path\n",
    "logging": "import logging\n",
    "db": "from brain.core import db\n",
    "connector_api": "from brain.core.connector_api import Source\n",
    "extractor_guard": "from brain.extraction.extractor_guard import run\n",
    "fake_extractor": "from brain.extraction import fake_extractor\n",
    "a module outside the model": "from brain.extraction.records import Record\n",
    "import brain": "import brain\n",
    "another package": "from brain.search import q\n",
    "dynamic without a literal": "__import__(name)\n",
    "open": 'open("pom.xml")\n',
    "print": "print(1)\n",
    "input": "input()\n",
    "eval": 'eval("1")\n',
    "exec": 'exec("x")\n',
    "compile": 'compile("1", "f", "eval")\n',
}


@pytest.mark.parametrize("source", REFERENCES_BAD.values(), ids=REFERENCES_BAD.keys())
def test_references_rule_fails_on(tmp_path: Path, source: str) -> None:
    (tmp_path / "x").mkdir()
    root = build_tree(tmp_path / "x", {"references/maven.py": source, "extraction/records.py": ""})
    found = check_references(root)
    assert [(v.path, v.rule) for v in found] == [("brain/references/maven.py", "references")]


REFERENCES_GOOD = {
    "a line anchor": "from brain.extraction.anchors import LineAnchor\n",
    "the package root": "from brain.extraction import Document\n",
    "exact types": "from brain.core.exact_types import is_exactly\n",
    "media types": "from brain.core.media_types import canonical\n",
    "text policy": "from brain.core.text_policy import MAX_KEY_BYTES, text_ok\n",
    "own package": "from brain.references.reference import Reference\nfrom . import url_calc\n",
    "a model module": "from brain.extraction.document import Document\n",
    "re": "import re\n\nP = re.compile('x')\n",
    "defusedxml": "from defusedxml.ElementTree import fromstring\n",
    "a method named open": "def f(box):\n    return box.open()\n",
}


@pytest.mark.parametrize("source", REFERENCES_GOOD.values(), ids=REFERENCES_GOOD.keys())
def test_references_rule_allows(tmp_path: Path, source: str) -> None:
    files = {"references/maven.py": source, "extraction/records.py": ""}
    assert check_references(build_tree(tmp_path, files)) == []


def test_references_rule_covers_the_package_init(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"references/__init__.py": "import os\n"})
    assert [v.path for v in check_references(root)] == ["brain/references/__init__.py"]


def test_references_rule_covers_nested_modules_and_only_the_package(tmp_path: Path) -> None:
    files = {
        "references/sub/deep/x.py": "import os\n",
        "references_x/y.py": "import os\n",
        "relationships/z.py": "import os\n",
    }
    assert [v.path for v in check_references(build_tree(tmp_path, files))] == [
        "brain/references/sub/deep/x.py"
    ]


def test_references_rule_covers_the_real_package() -> None:
    names = {module_name(SRC_ROOT, p) for p, _, _ in modules(SRC_ROOT)}
    assert {"brain.references", "brain.references.text_refs", "brain.references.url_calc"} <= names
    assert check_references(SRC_ROOT) == []


# --- M09-1 criterion 7: XML only through defusedxml -----------------------------------------------

XML_BAD = {
    "from xml.etree import ElementTree": "from xml.etree import ElementTree\n",
    "import xml.etree.ElementTree": "import xml.etree.ElementTree as ET\n",
    "import xml.dom.minidom": "import xml.dom.minidom\n",
    "from xml.sax import make_parser": "from xml.sax import make_parser\n",
    "import xml": "import xml\n",
    "import lxml": "import lxml.etree\n",
    "from lxml import etree": "from lxml import etree\n",
    "pyexpat": "import pyexpat\n",
    "_elementtree": "import _elementtree\n",
    "xmltodict": "import xmltodict\n",
    "xmlrpc": "import xmlrpc.client\n",
    "plistlib": "import plistlib\n",
    "defusedxml.lxml": "import defusedxml.lxml\n",
    "from defusedxml import lxml": "from defusedxml import lxml\n",
    "defusedxml.cElementTree": "from defusedxml.cElementTree import fromstring\n",
    "import_module lxml": (
        'from importlib import import_module\n\nm = import_module("lxml.etree")\n'
    ),
    "__import__ xml": '__import__("xml.dom.minidom")\n',
    "dynamic without a literal": "import importlib\nm = importlib.import_module(name)\n",
    "forbid_dtd=False": (
        "from defusedxml.ElementTree import fromstring\n\nfromstring(d, forbid_dtd=False)\n"
    ),
    "forbid_entities=False": (
        "from defusedxml.ElementTree import fromstring\n\nfromstring(data, forbid_entities=False)\n"
    ),
    "forbid_external=False": (
        "from defusedxml.minidom import parseString\n\nparseString(d, forbid_external=False)\n"
    ),
    "forbid_dtd not constant": (
        "from defusedxml.ElementTree import fromstring\n\nfromstring(d, forbid_dtd=flag)\n"
    ),
    "BeautifulSoup features": (
        'from bs4 import BeautifulSoup\n\nBeautifulSoup(data, features="lxml-xml")\n'
    ),
    "BeautifulSoup positional": 'from bs4 import BeautifulSoup\n\nBeautifulSoup(data, "xml")\n',
    "bs4.BeautifulSoup": 'import bs4\n\nbs4.BeautifulSoup(data, "lxml-xml")\n',
}


@pytest.mark.parametrize("rel", ["references/x.py", "connectors/web/x.py"])
@pytest.mark.parametrize("source", XML_BAD.values(), ids=XML_BAD.keys())
def test_xml_rule_fails_on(tmp_path: Path, rel: str, source: str) -> None:
    found = check_xml(build_tree(tmp_path, {rel: source}))
    assert found
    assert {(v.path, v.rule) for v in found} == {(f"brain/{rel}", "xml")}


XML_GOOD = {
    "defusedxml": "import defusedxml\n",
    "defusedxml.ElementTree": (
        "import defusedxml.ElementTree as ET\nfrom defusedxml.ElementTree import fromstring\n"
    ),
    "defusedxml.minidom": "from defusedxml.minidom import parseString\n",
    "defusedxml.sax": "import defusedxml.sax\n",
    "defusedxml.expatbuilder": "from defusedxml import expatbuilder\n",
    "forbid_dtd=True": (
        "from defusedxml.ElementTree import fromstring\n\nfromstring(d, forbid_dtd=True)\n"
    ),
    "BeautifulSoup html": 'from bs4 import BeautifulSoup\n\nBeautifulSoup(data, "html.parser")\n',
    "BeautifulSoup markup that says xml": (
        'from bs4 import BeautifulSoup\n\nBeautifulSoup("<xml/>", "html.parser")\n'
    ),
    "BeautifulSoup without a parser": "from bs4 import BeautifulSoup\n\nBeautifulSoup(data)\n",
    "a name that only looks like xml": "import xmlx\nimport lxmlx\n",
    "a method named fromstring": "def f(x):\n    return x.fromstring(1)\n",
}


@pytest.mark.parametrize("rel", ["references/x.py", "connectors/web/x.py", "core/x.py"])
@pytest.mark.parametrize("source", XML_GOOD.values(), ids=XML_GOOD.keys())
def test_xml_rule_allows(tmp_path: Path, rel: str, source: str) -> None:
    assert check_xml(build_tree(tmp_path, {rel: source})) == []


def test_xml_rule_reports_file_and_line(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"references/x.py": "import json\n\nimport xml.etree\n"})
    assert check_xml(root) == [Violation("brain/references/x.py", 3, "xml", "imports xml.etree")]


# --- M09-1 criterion 10: what brain.config imports --------------------------------------------

CONFIG_BAD = {
    "from brain.core.db import Database": "from brain.core.db import Database\n",
    "from brain import core": "from brain import core\n",
    "import brain.permissions": "import brain.permissions\n",
    "a core module not in the set": "from brain.core.engine import Engine\n",
    "import brain.core": "import brain.core\n",
    "relative": "from .core.db import Database\n",
    "inside a function": "def f() -> None:\n    from brain.core.db import Database\n",
    "dynamic without a literal": "__import__(name)\n",
    "dynamic literal": 'import importlib\nimportlib.import_module("brain.core.db")\n',
}


@pytest.mark.parametrize("source", CONFIG_BAD.values(), ids=CONFIG_BAD.keys())
def test_config_rule_fails_on(tmp_path: Path, source: str) -> None:
    found = check_config(build_tree(tmp_path, {"config.py": source}))
    assert found
    assert {(v.path, v.rule) for v in found} == {("brain/config.py", "config")}


CONFIG_GOOD = (
    "from brain import __version__\n"
    "from brain.core import trusted_proxy_policy\n"
    "from brain.core.fetch_config import FetchAllow\n"
    "import brain.core.embeddings_config\n"
    "from . import __version__ as v\n"
)


def test_config_rule_allows(tmp_path: Path) -> None:
    files = {
        "config.py": CONFIG_GOOD,
        "core/fetch_config.py": "",
        "core/x.py": "from brain import config\n",
    }
    root = build_tree(tmp_path, files)
    assert config_violations(root, CONFIG_CORE_MODULES) == []


def test_config_rule_follows_the_imports_of_the_named_modules(tmp_path: Path) -> None:
    files = {
        "core/fetch_config.py": "from brain.core import x\n",
        "core/x.py": "from brain import config\n",
    }
    found = config_violations(build_tree(tmp_path, files), frozenset({"brain.core.fetch_config"}))
    assert found == [
        Violation(
            "brain/core/x.py",
            1,
            "config",
            "reaches brain.config: brain.core.fetch_config -> brain.core.x -> brain.config",
        )
    ]


@pytest.mark.parametrize(
    "source",
    [
        "from brain import config\n",
        "import brain.config\n",
        "from brain.config import Settings\n",
        "from . import config\n",
        "def f() -> None:\n    from brain.config import Settings\n",
    ],
)
def test_config_rule_finds_a_cycle_of_any_depth(tmp_path: Path, source: str) -> None:
    files = {
        "core/fetch_config.py": "from brain.core.a import A\n",
        "core/a.py": "from brain.core import b\n",
        "core/b.py": "import brain.core.c.d\n",
        "core/c/d.py": source.replace("from . import", "from ... import"),
    }
    found = config_violations(build_tree(tmp_path, files), frozenset({"brain.core.fetch_config"}))
    assert [(v.path, v.line) for v in found] == [("brain/core/c/d.py", source.count("\n"))]
    assert "brain.core.a -> brain.core.b -> brain.core.c.d -> brain.config" in found[0].detail


def test_config_rule_follows_the_parent_package_that_an_import_runs(tmp_path: Path) -> None:
    files = {
        "core/fetch_config.py": "",
        "core/__init__.py": "from brain import config\n",
    }
    found = config_violations(build_tree(tmp_path, files), frozenset({"brain.core.fetch_config"}))
    assert [v.path for v in found] == ["brain/core/__init__.py"]


def test_config_rule_ignores_modules_the_named_ones_do_not_reach(tmp_path: Path) -> None:
    files = {
        "core/fetch_config.py": "from brain.core import a\nimport json\n",
        "core/a.py": "from brain import __version__\n",
        "core/other.py": "from brain import config\n",
        "api/app.py": "from brain import config\n",
    }
    root = build_tree(tmp_path, files)
    assert config_violations(root, frozenset({"brain.core.fetch_config"})) == []


def test_config_core_modules_exist() -> None:
    for module in CONFIG_CORE_MODULES:
        assert under(module, "brain.core")
        assert (SRC_ROOT / "core" / f"{module.rpartition('.')[2]}.py").is_file(), module


def test_config_core_modules_are_what_config_imports() -> None:
    """The set neither lacks a module `config.py` imports nor names one it does not."""
    tree = ast.parse((SRC_ROOT / "config.py").read_text(encoding="utf-8"))
    imported = {
        ref.name for ref in imports_of(tree, "brain") if ref.name and under(ref.name, "brain.core")
    }
    assert {m for m in CONFIG_CORE_MODULES if any(under(i, m) for i in imported)} == (
        CONFIG_CORE_MODULES
    )
    assert all(any(under(i, m) for m in CONFIG_CORE_MODULES) for i in imported)


# --- M09-1 criterion 11: connectors never reach the registry ----------------------------------

REGISTRY_BAD = {
    f"from import {name}": f"from brain.core.connector_api import {name}\n"
    for name in REGISTRY_NAMES
}
REGISTRY_BAD |= {
    f"attribute {name}": f"from brain.core import connector_api\n\nx = connector_api.{name}\n"
    for name in REGISTRY_NAMES
}
REGISTRY_BAD |= {
    f"alias attribute {name}": (f"import brain.core.connector_api as api\n\nx = api.{name}\n")
    for name in REGISTRY_NAMES
}
REGISTRY_BAD |= {
    "from import as": "from brain.core.connector_api import get as g\n",
    "star": "from brain.core.connector_api import *\n",
    "dotted attribute": (
        "import brain.core.connector_api\n\nx = brain.core.connector_api.Registry\n"
    ),
    "relative": "from ...core.connector_api import get\n",
    "module alias": "from brain.core import connector_api as c\n\nx = c.register\n",
    "call": "from brain.core import connector_api\n\nconnector_api.get('github')\n",
    "inside a function": "def f() -> None:\n    from brain.core.connector_api import Registry\n",
    "getattr literal": (
        'from brain.core import connector_api\n\nx = getattr(connector_api, "registered_types")\n'
    ),
    "getattr computed": (
        "from brain.core import connector_api\n\nx = getattr(connector_api, name)\n"
    ),
    "dynamic without a literal": "import importlib\nimportlib.import_module(name)\n",
}


@pytest.mark.parametrize("source", REGISTRY_BAD.values(), ids=REGISTRY_BAD.keys())
def test_connector_registry_rule_fails_on(tmp_path: Path, source: str) -> None:
    found = check_connector_registry(build_tree(tmp_path, {"connectors/web/x.py": source}))
    assert found
    assert {(v.path, v.rule) for v in found} == {
        ("brain/connectors/web/x.py", "connector-registry")
    }


def test_connector_registry_rule_fails_on_a_refusals_import_in_connector_api(
    tmp_path: Path,
) -> None:
    for i, source in enumerate(
        (
            "from brain.core.connector_refusals import RefusedChange\n",
            "from brain.core import connector_refusals\n",
            "import brain.core.connector_refusals\n",
            "from .connector_refusals import RefusedChange\n",
            "def f() -> None:\n    from brain.core.connector_refusals import RefusedChange\n",
        )
    ):
        (tmp_path / str(i)).mkdir()
        root = build_tree(tmp_path / str(i), {"core/connector_api.py": source})
        found = check_connector_registry(root)
        assert [(v.path, v.rule) for v in found] == [
            ("brain/core/connector_api.py", "connector-registry")
        ]


REGISTRY_GOOD = {
    "the contract": "from brain.core import connector_api\n\nx = connector_api.InvalidValue\n",
    "text_ok": "from brain.core import connector_api\n\nok = connector_api.text_ok('x')\n",
    "names": "from brain.core.connector_api import Source, Secret, ConnectorError\n",
    "limits": "from brain.core.connector_api import MAX_ITEM_BYTES\n",
    "a method named get": "def f(d):\n    return d.get('k')\n",
    "an own function named register": "def register() -> None: ...\n\n\nregister()\n",
    "getattr of something else": "def f(o):\n    return getattr(o, 'get')\n",
    "another module's get": "from brain.core.engine import get\n",
}


@pytest.mark.parametrize("source", REGISTRY_GOOD.values(), ids=REGISTRY_GOOD.keys())
def test_connector_registry_rule_allows(tmp_path: Path, source: str) -> None:
    root = build_tree(tmp_path, {"connectors/web/x.py": source})
    assert check_connector_registry(root) == []


def test_connector_registry_rule_does_not_scan_the_composition_root(tmp_path: Path) -> None:
    source = (
        "from brain.core import connector_api\n"
        "from brain.core.connector_api import get, Registry\n\n"
        "x = connector_api.get('github')\n"
    )
    files = {"worker/x.py": source, "core/connector_registry.py": source, "testing/x.py": source}
    assert check_connector_registry(build_tree(tmp_path, files)) == []


def test_connector_registry_rule_reports_file_and_line(tmp_path: Path) -> None:
    source = "import json\n\nfrom brain.core.connector_api import get\n"
    root = build_tree(tmp_path, {"connectors/web/x.py": source})
    assert check_connector_registry(root) == [
        Violation(
            "brain/connectors/web/x.py",
            3,
            "connector-registry",
            "imports brain.core.connector_api.get",
        )
    ]


# M04-13: one import name per test module. A test directory without `__init__.py` makes pytest
# (prepend import mode) import its modules as a top-level package named after the directory.
TESTS_ROOT = Path(__file__).resolve().parent
TEST_MODULE_GLOBS = ("test_*.py", "*_test.py")


def _holds_test_module(directory: Path) -> bool:
    return any(path.is_file() for glob in TEST_MODULE_GLOBS for path in directory.glob(glob))


def check_test_package_parents(
    root: Path, *, leaves: bool = True, parents: bool = True
) -> list[str]:
    """Paths of the missing `__init__.py` files of a test tree, sorted.

    Every directory with a test module (a leaf), and every directory between it and `root`
    (inclusive), needs one. A `__pycache__` or `fixtures` directory with no test module needs
    none. `leaves` and `parents` switch each half off, for the mutation checks.
    """
    needed: set[Path] = set()
    for directory in [root, *(p for p in root.rglob("*") if p.is_dir())]:
        if "__pycache__" in directory.relative_to(root).parts or not _holds_test_module(directory):
            continue
        if leaves:
            needed.add(directory)
        if parents:
            needed.update(p for p in directory.parents if p == root or root in p.parents)
            needed.add(root)
    return sorted(
        str((d / "__init__.py").relative_to(root.parent))
        for d in needed
        if not (d / "__init__.py").is_file()
    )


def test_test_packages_have_parents() -> None:
    assert check_test_package_parents(TESTS_ROOT) == []


def _make_tests_tree(base: Path, files: tuple[str, ...]) -> Path:
    root = base / "tests"
    for rel in files:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    return root


def test_test_package_check_accepts_a_complete_tree(tmp_path: Path) -> None:
    root = _make_tests_tree(
        tmp_path,
        (
            "__init__.py",
            "connectors/__init__.py",
            "connectors/web/__init__.py",
            "connectors/web/test_a.py",
            "connectors/web/fixtures/data.json",
            "connectors/web/__pycache__/x.pyc",
        ),
    )
    assert check_test_package_parents(root) == []


def test_test_package_check_flags_a_missing_parent_two_levels_up(tmp_path: Path) -> None:
    root = _make_tests_tree(
        tmp_path,
        ("__init__.py", "connectors/web/__init__.py", "connectors/web/test_a.py"),
    )
    assert check_test_package_parents(root) == ["tests/connectors/__init__.py"]
    assert check_test_package_parents(root, parents=False) == []


def test_test_package_check_flags_a_missing_leaf_init(tmp_path: Path) -> None:
    root = _make_tests_tree(
        tmp_path,
        ("__init__.py", "connectors/__init__.py", "connectors/web/test_a.py"),
    )
    assert check_test_package_parents(root) == ["tests/connectors/web/__init__.py"]
    assert check_test_package_parents(root, leaves=False) == []


def test_test_package_check_flags_the_root_and_every_missing_file(tmp_path: Path) -> None:
    root = _make_tests_tree(tmp_path, ("a/b/c_test.py", "x/test_y.py"))
    assert check_test_package_parents(root) == [
        "tests/__init__.py",
        "tests/a/__init__.py",
        "tests/a/b/__init__.py",
        "tests/x/__init__.py",
    ]


def test_test_package_check_skips_directories_without_test_modules(tmp_path: Path) -> None:
    root = _make_tests_tree(
        tmp_path, ("__init__.py", "data/sample.txt", "fixtures/case.json", "helpers/h.py")
    )
    assert check_test_package_parents(root) == []


# --- M12-18 part 1: a connector opens no file itself ------------------------------------------

FILES_BAD = {
    "open": "x = open('/run/secrets/x')\n",
    "open as a value": "reader = open\n",
    "builtins.open": "import builtins\n\nx = builtins.open('/x')\n",
    "from builtins import open": "from builtins import open as read\n",
    "__builtins__": "x = __builtins__.open('/x')\n",
    "builtins as a value": "import builtins\n\nf = getattr(builtins, 'open')\n",
    "io.open": "import io\n\nx = io.open('/x')\n",
    "from io import open": "from io import open\n",
    "from io import *": "from io import *\n",
    "io alias": "import io as streams\n\nx = streams.open('/x')\n",
    "io as a value": "import io\n\nf = getattr(io, 'open')\n",
    "codecs.open": "import codecs\n\nx = codecs.open('/x')\n",
    "from codecs import open": "from codecs import open as copen\n",
    "codecs.builtins.open": "import codecs\n\nx = codecs.builtins.open('/x')\n",
    "pathlib.Path": "import pathlib\n\np = pathlib.Path('/x')\n",
    "from pathlib import Path": "from pathlib import Path\n",
    "from pathlib import PosixPath": "from pathlib import PosixPath as P\n",
    "from pathlib import *": "from pathlib import *\n",
    "pathlib alias": "import pathlib as p\n\nx = p.Path\n",
    "pathlib as a value": "import pathlib\n\nm = pathlib\n",
    "os.open": "import os\n\nfd = os.open('/x', 0)\n",
    "os.path": "import os\n\nx = os.path.exists('/x')\n",
    "import os.path": "import os.path\n",
    "from os import path": "from os import path\n",
    "from os import fdopen": "from os import fdopen as f\n",
    "from os import *": "from os import *\n",
    "os alias": "import os as system_os\n\nx = system_os.listdir('/x')\n",
    "os as a value": "import os\n\nf = getattr(os, 'open')\n",
    "os through another module": "import pathlib\n\nx = pathlib.os.open('/x', 0)\n",
    **{f"import {name}": f"import {name}\n" for name in FILE_MODULES},
    **{f"from {name}": f"from {name} import thing\n" for name in FILE_MODULES},
    "submodule of a file module": "import ctypes.util\n",
    "file module through a package": "from brain.core import connector_api\n\n"
    "x = connector_api.shutil.rmtree\n",
    **{
        f"import_module {name}": f'import importlib\nm = importlib.import_module("{name}")\n'
        for name in ("os", "pathlib", "io", "codecs", "builtins", "shutil")
    },
    "__import__": 'm = __import__("tempfile")\n',
}

FILES_GOOD = {
    "open of another object": "def f(source):\n    return source.mirrors.open('r')\n",
    "a method named open": "class C:\n    def open(self):\n        return self.open\n",
    "codecs.lookup": "import codecs\n\nname = codecs.lookup('utf-8').name\n",
    "from codecs import lookup": "from codecs import lookup\n",
    "errno and stat": "import errno\nimport stat\n\nx = errno.ENOENT, stat.S_ISDIR\n",
    "io.BytesIO": "import io\nfrom io import BytesIO\n\nb = io.BytesIO()\n",
    "os.environ": "import os\n\nx = os.environ.get('X')\n",
    "from os import environ": "from os import environ\n\nx = environ['X']\n",
    "pure paths": "import pathlib\nfrom pathlib import PurePosixPath\n\n"
    "p = pathlib.PureWindowsPath('a'), PurePosixPath('b')\n",
    "an attribute named like a module": "def f(config):\n    return config.glob, config.tarfile\n",
}

CONNECTOR_PLACES = ("connectors/web/client.py", "connectors/web/deep/nested/mod.py")


@pytest.mark.parametrize("place", CONNECTOR_PLACES)
@pytest.mark.parametrize("source", FILES_BAD.values(), ids=FILES_BAD.keys())
def test_connector_files_rule_fails_on(tmp_path: Path, place: str, source: str) -> None:
    root = build_tree(tmp_path, {place: source})
    found = check_connector_files(root)
    assert found
    assert {(v.path, v.rule) for v in found} == {(f"brain/{place}", "connector-files")}


@pytest.mark.parametrize("place", CONNECTOR_PLACES)
@pytest.mark.parametrize("source", FILES_GOOD.values(), ids=FILES_GOOD.keys())
def test_connector_files_rule_allows(tmp_path: Path, place: str, source: str) -> None:
    root = build_tree(tmp_path, {place: source})
    assert check_connector_files(root) == []


def test_the_file_modules_are_pinned() -> None:
    assert set(FILE_MODULES) == {
        "posixpath",
        "ntpath",
        "shutil",
        "tempfile",
        "glob",
        "mmap",
        "fcntl",
        "fileinput",
        "linecache",
        "zipfile",
        "tarfile",
        "sqlite3",
        "ctypes",
    }


def test_connector_files_rule_reports_file_and_line(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"connectors/web/m.py": "import os\n\n\nfd = os.open('x', 0)\n"})
    assert check_connector_files(root) == [
        Violation("brain/connectors/web/m.py", 4, "connector-files", "uses os.open")
    ]


def test_connector_files_rule_is_for_connectors_and_covers_their_root(tmp_path: Path) -> None:
    source = "x = open('x')\n"
    root = build_tree(
        tmp_path, {"core/a.py": source, "testing/b.py": source, "connectors/__init__.py": source}
    )
    assert [v.path for v in check_connector_files(root)] == ["brain/connectors/__init__.py"]


@pytest.mark.parametrize("exempt", FILE_ACCESS_EXEMPT, ids=lambda parts: parts[-1])
def test_an_exempt_name_in_another_connector_is_not_exempt(
    tmp_path: Path, exempt: tuple[str, ...]
) -> None:
    source = "import os\n\nfd = os.open('x', 0)\n"
    root = build_tree(
        tmp_path,
        {
            "/".join(exempt): source,
            f"connectors/web/{exempt[-1]}": source,
            f"connectors/files/deep/{exempt[-1]}": source,
        },
    )
    assert {v.path for v in check_connector_files(root)} == {
        f"brain/connectors/web/{exempt[-1]}",
        f"brain/connectors/files/deep/{exempt[-1]}",
    }


def test_the_exempt_files_are_pinned_and_each_needs_its_exemption() -> None:
    assert {"/".join(parts) for parts in FILE_ACCESS_EXEMPT} == {
        "connectors/files/local_access.py",
        "connectors/files/local_backend.py",
        "connectors/files/local_fs.py",
        "connectors/files/local_listing.py",
        "connectors/files/local_proc.py",
        "connectors/files/local_read.py",
        "connectors/files/local_volume.py",
    }
    for parts in FILE_ACCESS_EXEMPT:
        path = SRC_ROOT.joinpath(*parts)
        assert path.is_file(), parts
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert list(file_access_uses(tree, package_of(SRC_ROOT, path))), parts


# --- M12-18 part 2: tests build no connection string ------------------------------------------

PG = "import psycopg\n\n\n"
POOL = "from psycopg_pool import AsyncConnectionPool, ConnectionPool\n\n\n"

DATABASE_BAD = {
    "no argument": PG + "psycopg.connect()\n",
    "only autocommit": PG + "psycopg.connect(autocommit=True)\n",
    "conninfo None": PG + "psycopg.connect(None)\n",
    "literal": PG + "psycopg.connect('postgresql://u@localhost/x')\n",
    "bytes literal": PG + "psycopg.connect(b'dbname=x')\n",
    "conninfo keyword": PG + "psycopg.connect(conninfo='dbname=x')\n",
    "f-string": PG + "def f(port):\n    psycopg.connect(f'port={port}')\n",
    "concatenation": PG + "def f(url):\n    psycopg.connect(url + '/other')\n",
    "percent": PG + "def f(x):\n    psycopg.connect('dbname=%s' % x)\n",
    "format": PG + "def f(t):\n    psycopg.connect(t.format('x'))\n",
    "format_map": PG + "def f(t):\n    psycopg.connect(t.format_map({}))\n",
    "join": PG + "def f(p):\n    psycopg.connect(' '.join(p))\n",
    "make_conninfo": PG + "from psycopg.conninfo import make_conninfo as mk\n"
    "def f(url):\n    psycopg.connect(mk(url))\n",
    "checked literal": PG + "psycopg.connect(check_conninfo('dbname=x'))\n",
    "either branch": PG + "def f(url):\n    psycopg.connect(url if url else 'dbname=x')\n",
    "or a literal": PG + "def f(url):\n    psycopg.connect(url or 'dbname=x')\n",
    "walrus": PG + "psycopg.connect(u := 'dbname=x')\n",
    "name in the function": PG + "def f():\n    url = 'dbname=x'\n    psycopg.connect(url)\n",
    "name at module level": PG + "URL = 'dbname=x'\n\ndef f():\n    psycopg.connect(URL)\n",
    "annotated name": PG + "URL: str = 'dbname=x'\npsycopg.connect(URL)\n",
    "name of a name": PG + "A = 'dbname=x'\nB = A\npsycopg.connect(B)\n",
    "augmented name": PG + "def f(url):\n    url += '/x'\n    psycopg.connect(url)\n",
    "default value": PG + "def f(url='dbname=x'):\n    psycopg.connect(url)\n",
    "keyword default": PG + "def f(*, url='dbname=x'):\n    psycopg.connect(url)\n",
    "enclosing function": PG + "def f():\n    url = 'dbname=x'\n\n    def g():\n"
    "        psycopg.connect(url)\n",
    "Connection": PG + "psycopg.Connection.connect('dbname=x')\n",
    "AsyncConnection": PG + "async def f():\n    await psycopg.AsyncConnection.connect('a=b')\n",
    "subscripted class": PG + "psycopg.Connection[tuple].connect('dbname=x')\n",
    "imported connect": "from psycopg import connect as dial\n\ndial('dbname=x')\n",
    "imported class": "from psycopg import AsyncConnection as A\n\nA.connect('dbname=x')\n",
    "pool": POOL + "ConnectionPool('dbname=x')\n",
    "async pool": POOL + "AsyncConnectionPool[object](conninfo='dbname=x')\n",
    "pool without a string": POOL + "ConnectionPool(min_size=1)\n",
    **{
        f"keyword {name}": PG + f"def f(url):\n    psycopg.connect(url, {name}='x')\n"
        for name in SERVER_KEYWORDS
    },
    "pool kwargs": POOL + "def f(url):\n    ConnectionPool(url, kwargs={'dbname': 'x'})\n",
    "unpacked dictionary": PG + "def f(url):\n    psycopg.connect(url, **{'host': 'h'})\n",
    "make_conninfo imported": "from psycopg.conninfo import make_conninfo\n",
    "make_conninfo by name": "from psycopg.conninfo import *\n\nm = make_conninfo\n",
    "make_conninfo attribute": "from psycopg import conninfo\n\nm = conninfo.make_conninfo\n",
    "make_conninfo getattr": "def f(m):\n    return getattr(m, 'make_conninfo')\n",
    "environ item": "import os\n\nu = os.environ['BRAIN_TEST_DATABASE_URL']\n",
    "environ get": "import os\n\nu = os.environ.get('BRAIN_TEST_DATABASE_URL')\n",
    "environ pop": "from os import environ\n\nu = environ.pop('BRAIN_TEST_DATABASE_URL')\n",
    "getenv": "import os\n\nu = os.getenv('BRAIN_TEST_DATABASE_URL')\n",
    "from getenv": "from os import getenv\n\nu = getenv('BRAIN_TEST_DATABASE_URL')\n",
    "read by the constant": "import os\nfrom brain.testing import services\n\n"
    "u = os.environ[services.DATABASE_URL]\n",
    "read by an imported constant": "import os\nfrom brain.testing.services import "
    "DATABASE_URL\n\nu = os.environ.get(DATABASE_URL)\n",
    "read by a name": "import os\n\nNAME = 'BRAIN_TEST_DATABASE_URL'\nu = os.getenv(NAME)\n",
}

DATABASE_GOOD = {
    "a fixture": PG + "def test(url):\n    psycopg.connect(url, autocommit=True)\n",
    "an attribute": PG + "def test(rig):\n    psycopg.connect(rig.url)\n",
    "database_url()": PG + "from brain.testing import services\n"
    "def f():\n    psycopg.connect(services.database_url())\n",
    "a name handed over": PG + "def f(rig):\n    url = rig.url\n    psycopg.connect(url)\n",
    "a name that assigns itself": PG + "def f(url):\n    url = url\n    psycopg.connect(url)\n",
    "a literal in another function": PG + "def g():\n    url = 'dbname=x'\n\n"
    "def f(url):\n    psycopg.connect(url)\n",
    "a pool": POOL + "def f(url):\n    ConnectionPool(url, kwargs={'autocommit': True})\n",
    "a pool annotation": POOL + "pool: AsyncConnectionPool[object]\n",
    "a string no call opens": "URL = 'postgresql://u:p@192.0.2.9:5432/db'\n",
    "another object's connect": "def f(world):\n    world.connect()\n",
    "setting the variable": "def f(monkeypatch):\n"
    "    monkeypatch.setenv('BRAIN_TEST_DATABASE_URL', 'x')\n",
    "storing and deleting it": "import os\n\nos.environ['BRAIN_TEST_DATABASE_URL'] = 'x'\n"
    "del os.environ['BRAIN_TEST_DATABASE_URL']\n",
    "naming the variable": "from brain.testing import services\n\n"
    "services.require(services.DATABASE_URL, {})\n",
    "another variable": "import os\n\nu = os.environ.get('BRAIN_TEST_S3_ENDPOINT')\n",
    "a dictionary of the same key": "def f(env):\n    return env['BRAIN_TEST_DATABASE_URL']\n",
}

DATABASE_PLACES = ("tests/api/test_x.py", "brain/testing/deep/helper.py")


def database_tree(tmp_path: Path, place: str, source: str) -> Path:
    root = build_tree(tmp_path, {})
    path = tmp_path / place
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return root


@pytest.mark.parametrize("place", DATABASE_PLACES)
@pytest.mark.parametrize("source", DATABASE_BAD.values(), ids=DATABASE_BAD.keys())
def test_database_rule_fails_on(tmp_path: Path, place: str, source: str) -> None:
    found = check_test_database(database_tree(tmp_path, place, source))
    assert found
    assert {(v.path, v.rule) for v in found} == {(place, "test-database")}


@pytest.mark.parametrize("place", DATABASE_PLACES)
@pytest.mark.parametrize("source", DATABASE_GOOD.values(), ids=DATABASE_GOOD.keys())
def test_database_rule_allows(tmp_path: Path, place: str, source: str) -> None:
    assert check_test_database(database_tree(tmp_path, place, source)) == []


def test_the_server_keywords_and_environ_reads_are_pinned() -> None:
    assert set(SERVER_KEYWORDS) == {
        "host",
        "hostaddr",
        "port",
        "service",
        "user",
        "password",
        "dbname",
    }
    assert set(ENVIRON_READS) == {"get", "pop", "setdefault", "__getitem__"}


def test_database_rule_reports_file_and_line(tmp_path: Path) -> None:
    root = database_tree(tmp_path, "tests/test_x.py", PG + "psycopg.connect('dbname=x')\n")
    assert check_test_database(root) == [
        Violation(
            "tests/test_x.py",
            4,
            "test-database",
            "connects with a connection string built by hand",
        )
    ]


@pytest.mark.parametrize(
    ("source", "allowed"),
    [
        ("from psycopg.conninfo import make_conninfo\n", "brain/testing/postgres.py"),
        (
            "import os\n\nu = os.environ['BRAIN_TEST_DATABASE_URL']\n",
            "brain/testing/services.py",
        ),
    ],
)
def test_database_rule_names_one_file_for_each(tmp_path: Path, source: str, allowed: str) -> None:
    others = ("brain/testing/other.py", "tests/testing/postgres.py", "tests/testing/services.py")
    for n, place in enumerate((allowed, *others)):
        base = tmp_path / str(n)
        base.mkdir()
        found = check_test_database(database_tree(base, place, source))
        assert bool(found) == (place != allowed), place


def test_database_rule_reads_only_tests_and_helpers(tmp_path: Path) -> None:
    source = PG + "psycopg.connect('dbname=x')\n"
    root = build_tree(tmp_path, {"core/db.py": source})
    assert check_test_database(root) == []


def test_database_rule_sees_the_real_tests_and_helpers() -> None:
    shown = {shown for _, shown, _ in helper_and_test_modules(SRC_ROOT)}
    assert {"tests/conftest.py", "tests/test_architecture.py", "brain/testing/postgres.py"} <= shown


# --- M08-2 criterion 11: search entry points --------------------------------------------------

FLAGGED = {
    "policy decide": "from brain.permissions.permission_policy import decide\n",
    "policy remaining": "from brain.permissions.permission_policy import remaining\n",
    "policy invisible": "from brain.permissions.permission_policy import invisible\n",
    "policy VISIBLE": "from brain.permissions.permission_policy import VISIBLE\n",
    "policy AssetFacts": "from brain.permissions.permission_policy import AssetFacts\n",
    "policy Decision": "from brain.permissions.permission_policy import Decision\n",
    "policy decide aliased": "from brain.permissions.permission_policy import decide as allowed\n",
    "policy star": "from brain.permissions.permission_policy import *\n",
    "evaluator decide": "from brain.permissions.evaluator import decide\n",
    "evaluator visible": "from brain.permissions.evaluator import visible\n",
    "evaluator visible_until": "from brain.permissions.evaluator import visible_until\n",
    "evaluator facts_for": "from brain.permissions.evaluator import facts_for\n",
    "terms matches": "from brain.permissions.index_terms_policy import matches\n",
    "terms terms_for": "from brain.permissions.index_terms_policy import terms_for\n",
    "cache key_for": "from brain.permissions.decision_cache import key_for\n",
    "module attribute decide": (
        "from brain.permissions import permission_policy\n\n"
        "def f(*a, **k):\n    return permission_policy.decide(*a, **k)\n"
    ),
    "module attribute remaining": (
        "from brain.permissions import permission_policy as p\n\nr = p.remaining\n"
    ),
    "evaluator attribute visible": (
        "from brain.permissions import evaluator\n\n"
        "async def f(*a, **k):\n    return await evaluator.visible(*a, **k)\n"
    ),
    "evaluator attribute visible_until": (
        "from brain.permissions import evaluator as ev\n\nv = ev.visible_until\n"
    ),
    "evaluator attribute facts_for": (
        "import brain.permissions.evaluator as ev\n\nf = ev.facts_for\n"
    ),
    "evaluator attribute decide": (
        "from brain.permissions import evaluator\n\nd = evaluator.decide\n"
    ),
    "terms attribute matches": (
        "from brain.permissions import index_terms_policy\n\nm = index_terms_policy.matches\n"
    ),
    "terms attribute terms_for": (
        "from brain.permissions import index_terms_policy as t\n\nm = t.terms_for\n"
    ),
    "package attribute": "from brain import permissions\n\nd = permissions.evaluator.decide\n",
    "dotted attribute": (
        "import brain.permissions.evaluator\n\nd = brain.permissions.evaluator.visible\n"
    ),
    "relative import": "from ..permissions.permission_policy import decide\n",
    "relative module attribute": "from ..permissions import evaluator\n\nd = evaluator.decide\n",
    "getattr": "from brain.permissions import evaluator\n\nd = getattr(evaluator, 'decide')\n",
    "dynamic import": (
        "import importlib\n\nm = importlib.import_module('brain.permissions.permission_policy')\n"
    ),
    "dynamic dunder import": "m = __import__('brain.permissions.evaluator')\n",
    "dynamic computed import": (
        "import importlib\n\ndef load(name):\n    return importlib.import_module(name)\n"
    ),
    # M12-60: a name the module only imports itself, and a relative literal.
    "name another module imports": (
        "from brain.permissions.evaluator import invisible, key_for, Decision\n"
    ),
    "name from the package": "from brain.permissions import decide\n",
    "relative name another module imports": "from ..permissions.evaluator import key_for\n",
    "star of another module": "from brain.permissions.views import *\n",
    "relative dynamic": (
        "from importlib import import_module\n\n"
        "m = import_module('.evaluator', 'brain.permissions')\n"
    ),
    "relative dynamic keywords": (
        "import importlib\n\n"
        "m = importlib.import_module(name='.evaluator', package='brain.permissions')\n"
    ),
    "relative dynamic aliased": (
        "from importlib import import_module as im\n\nm = im('.permissions', 'brain')\n"
    ),
    "relative dynamic two dots": (
        "import importlib\n\nm = importlib.import_module('..permissions', 'brain.search')\n"
    ),
    "relative dynamic computed package": (
        "import importlib\n\nm = importlib.import_module('.evaluator', __package__)\n"
    ),
    "relative dunder import": "m = __import__('permissions', globals(), None, ['views'], 2)\n",
    "relative dunder import keywords": (
        "m = __import__('permissions.evaluator', globals=globals(), level=2)\n"
    ),
    "relative dunder import computed globals": "m = __import__('x', scope, None, [], 1)\n",
    "relative dunder import computed level": "m = __import__('x', globals(), level=depth)\n",
}

ALLOWED = {
    "freshness": "from brain.permissions.permission_policy import Freshness\n",
    "entitlement": (
        "from brain.permissions import evaluator\n\n"
        "async def f(conn, subject):\n    return await evaluator.user_entitlement(conn, subject)\n"
    ),
    "surfaces": (
        "from brain.permissions import hit_verification, index_terms, views\n\n"
        "async def f(conn, s, sc, hits, fr):\n"
        "    return await hit_verification.verify_hits(conn, s, sc, hits, freshness=fr)\n"
    ),
    "query filter": (
        "from brain.permissions.index_terms_policy import query_filter, QueryFilter, IndexTerms,"
        " FIELD_TERMS\n"
    ),
    "freshness attribute": (
        "from brain.permissions import permission_policy\n\nf = permission_policy.Freshness\n"
    ),
    "aliased import of another module": (
        "from importlib import import_module as im\n\nload = __import__\n"
        "a = im('json')\nb = load('json')\n"
    ),
    "own attribute of the same name": (
        "class Search:\n    def visible(self):\n        return self.matches\n"
    ),
    "permitted names of the deciding modules": (
        "from brain.permissions.evaluator import user_entitlement as entitled\n"
        "from brain.permissions.permission_policy import Freshness\n"
    ),
    "relative dynamic of another package": (
        "import importlib\n\nm = importlib.import_module('.db', 'brain.core')\n"
    ),
    "relative dunder import of another package": (
        "m = __import__('core.db', globals(), None, [], 2)\n"
    ),
    "absolute dunder import with level 0": "m = __import__('json', None, None, [], 0)\n",
}


# Written out, never taken from ``ENTRY_POINT_ALLOWED``: the cases guard the exemption.
NOT_CALLERS = ("permissions", "testing")
CALLER_PACKAGES = tuple(sorted(ALL_PACKAGES - set(NOT_CALLERS)))


@pytest.mark.parametrize("package", CALLER_PACKAGES)
@pytest.mark.parametrize("case", sorted(FLAGGED))
def test_every_flagged_form_is_flagged(tmp_path: Path, package: str, case: str) -> None:
    root = build_tree(
        tmp_path, {f"{package}/__init__.py": "", f"{package}/caller.py": FLAGGED[case]}
    )
    found = check_search_entry_points(root)
    assert found, case
    assert {v.path for v in found} == {f"brain/{package}/caller.py"}


@pytest.mark.parametrize("package", CALLER_PACKAGES)
@pytest.mark.parametrize("case", sorted(ALLOWED))
def test_every_allowed_form_passes(tmp_path: Path, package: str, case: str) -> None:
    root = build_tree(
        tmp_path, {f"{package}/__init__.py": "", f"{package}/caller.py": ALLOWED[case]}
    )
    assert check_search_entry_points(root) == []


@pytest.mark.parametrize("package", NOT_CALLERS)
def test_permissions_and_testing_are_not_scanned(tmp_path: Path, package: str) -> None:
    root = build_tree(
        tmp_path,
        {f"{package}/__init__.py": "", f"{package}/inside.py": FLAGGED["policy decide"]},
    )
    assert check_search_entry_points(root) == []


# M12-46: generated from ``FORBIDDEN``, so a name added there is covered without a new case.
def import_forms(module: str, name: str) -> dict[str, tuple[str, str]]:
    """Each way to reach ``name`` of ``module``, with its source and the refusal expected."""
    short = module.rpartition(".")[2]
    imports = f"imports {module}.{name}"
    uses = f"uses {module}.{name}"
    return {
        "import": (f"from {module} import {name}\n", imports),
        "import aliased": (f"from {module} import {name} as other\n", imports),
        "attribute": (f"from brain.permissions import {short}\n\nx = {short}.{name}\n", uses),
        "attribute of alias": (f"from brain.permissions import {short} as m\nm.{name}\n", uses),
        "attribute dotted": (f"import {module}\n\nx = {module}.{name}\n", uses),
        "attribute relative": (f"from ..permissions import {short}\n\nx = {short}.{name}\n", uses),
        "getattr": (
            f"from brain.permissions import {short}\n\nx = getattr({short}, '{name}')\n",
            f"getattr {module} {name}",
        ),
    }


def refused(tmp_path: Path, package: str, cases: dict[str, tuple[str, str]]) -> None:
    """Each case is a module of its own in ``package``; each must be refused with its detail."""
    files = {f"{package}/c{n}.py": source for n, (source, _) in enumerate(cases.values())}
    root = build_tree(tmp_path, {f"{package}/__init__.py": "", **files})
    found: dict[str, set[str]] = {}
    for violation in check_search_entry_points(root):
        found.setdefault(violation.path, set()).add(violation.detail)
    for n, (case, (_, detail)) in enumerate(cases.items()):
        assert found.get(f"brain/{package}/c{n}.py") == {detail}, case


@pytest.mark.parametrize("package", CALLER_PACKAGES)
def test_every_forbidden_name_is_refused_in_every_form(tmp_path: Path, package: str) -> None:
    cases = {
        f"{module} {name} {form}": case
        for module, names in FORBIDDEN.items()
        for name in sorted(names)
        for form, case in import_forms(module, name).items()
    }
    refused(tmp_path, package, cases)


@pytest.mark.parametrize("package", CALLER_PACKAGES)
def test_a_forbidden_name_is_refused_on_any_permissions_module(
    tmp_path: Path, package: str
) -> None:
    cases = {}
    for module in (*FORBIDDEN, "brain.permissions.views"):
        for name in sorted(FORBIDDEN_ATTRIBUTES - FORBIDDEN.get(module, frozenset())):
            forms = import_forms(module, name)
            for form in ("import", "import aliased", "attribute", "getattr"):
                cases[f"{module} {name} {form}"] = forms[form]
    refused(tmp_path, package, cases)


@pytest.mark.parametrize("package", CALLER_PACKAGES)
def test_an_aliased_importer_is_followed(tmp_path: Path, package: str) -> None:
    importers = {
        "imported as": ("from importlib import import_module as im\n", "im"),
        "dunder assigned": ("load = __import__\n", "load"),
        "function assigned": ("import importlib\n\nim = importlib.import_module\n", "im"),
        "assigned twice": ("load = __import__\nagain = load\n", "again"),
    }
    cases = {}
    for how, (header, call) in importers.items():
        for module in FORBIDDEN:
            cases[f"{how} {module}"] = (
                f"{header}m = {call}('{module}')\n",
                f"dynamic import of {module}",
            )
        cases[f"{how} computed"] = (
            f"{header}\ndef f(name):\n    return {call}(name)\n",
            "dynamic import of a computed name",
        )
    refused(tmp_path, package, cases)


@pytest.mark.parametrize("package", CALLER_PACKAGES)
def test_the_same_name_on_another_object_passes(tmp_path: Path, package: str) -> None:
    files = {
        f"{package}/c{n}.py": (
            f"from brain.core import catalog\n\nclass C:\n    def f(self):\n"
            f"        return self.{name}, catalog.{name}, getattr(catalog, '{name}')\n"
        )
        for n, name in enumerate(sorted(FORBIDDEN_ATTRIBUTES))
    }
    root = build_tree(tmp_path, {f"{package}/__init__.py": "", **files})
    assert check_search_entry_points(root) == []


def test_the_exempt_packages_are_pinned() -> None:
    assert set(ENTRY_POINT_ALLOWED) == {"permissions", "testing"}
    assert set(OPERATOR_PACKAGES) == {"operations", "testing", "permissions"}


def test_the_real_tree_has_no_violation() -> None:
    found = check_search_entry_points(SRC_ROOT)
    assert not found, "\n" + "\n".join(str(v) for v in found)


def test_the_real_tree_is_scanned() -> None:
    scanned = [path for path, _, _ in modules(SRC_ROOT)]
    assert any(path.parts[-2:] == ("api", "run_identity.py") for path in scanned)


# --- M12-12 criterion 8: callers of the collection state --------------------------------------
# The synthetic trees below are made-up modules, written to a temporary directory and parsed only,
# never imported or run.


def tree_of(tmp_path: Path, rel: str, source: str | bytes) -> Path:
    """A ``brain`` tree holding one module at ``rel``."""
    root = tmp_path / "brain"
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(source.encode() if isinstance(source, str) else source)
    return root


def violations(tmp_path: Path, rel: str, source: str | bytes) -> list[StateViolation]:
    return scan(tree_of(tmp_path, rel, source))


def test_real_tree() -> None:
    assert (SRC_ROOT / "permissions" / "collection_states.py").is_file()
    assert scan(SRC_ROOT) == []
    for name in ("evaluator.py", "collection_states.py"):  # the scan sees the real column
        module = texts((SRC_ROOT / "permissions" / name).read_bytes())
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
    assert StateViolation("a", f"{package}/case.py", line) in found, found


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


# --- M12-18 part 4: notes 1 to 3 of the PR #227 Security review -------------------------------

WORKER = "import brain.worker.main\n\n"
PACKAGE_REACHES = {
    "unaliased-submodule": ("import brain.permissions.evaluator\n", 1),
    "vars-after-submodule": (
        "import brain.permissions.evaluator\n\nx = vars(brain.permissions)\n",
        3,
    ),
    "vars-after-worker": (WORKER + "x = vars(brain.permissions)\n", 3),
    "expression": (WORKER + "d = brain.permissions.evaluator.decide\n", 3),
    "bare-brain": (WORKER + "x = vars(brain)\n", 3),
    "brain-assigned": (WORKER + "top = brain\n", 3),
}
IMPORTER_ALIASES = {
    "from-alias": ("from importlib import import_module as im\n\nm = im(name)\n", 3),
    "dunder-alias": ("from builtins import __import__ as load\n\nm = load(name)\n", 3),
    "assigned": ("import importlib\nload = importlib.import_module\nm = load(name)\n", 3),
    "assigned-dunder": ("load = __import__\nm = load(name)\n", 2),
    "assigned-twice": ("a = __import__\nb = a\nm = b(name)\n", 3),
    "annotated": ("import importlib\nf: object = importlib.import_module\nm = f(name)\n", 3),
    "assigned-before-its-source": ("b = a\na = __import__\nm = b(name)\n", 3),
    "walrus": ("(load := __import__)\nm = load(name)\n", 2),
    "default": ("def f(name, load=__import__):\n    return load(name)\n", 2),
    "alias-of-the-package": (
        'from importlib import import_module as im\n\nm = im("brain.permissions")\n',
        3,
    ),
}
NOTE_FORMS = {**PACKAGE_REACHES, **IMPORTER_ALIASES}


@pytest.mark.parametrize("form", list(NOTE_FORMS))
def test_module_rule_fails_on_the_notes(tmp_path: Path, form: str) -> None:
    source, line = NOTE_FORMS[form]
    found = violations(tmp_path, "api/case.py", source)
    assert StateViolation("a", "api/case.py", line) in found, found


@pytest.mark.parametrize("package", ["operations", "testing", "permissions"])
def test_module_rule_allows_the_notes_to_operators(tmp_path: Path, package: str) -> None:
    for n, (source, _) in enumerate(NOTE_FORMS.values()):
        assert violations(tmp_path / str(n), f"{package}/case.py", source) == [], source


@pytest.mark.parametrize(
    ("rel", "source"),
    [
        ("worker/__main__.py", WORKER + "brain.worker.main.main()\n"),
        ("api/case.py", "import brain.permissions_like.thing\n"),
        ("api/case.py", "from importlib import import_module as im\n\nm = im('json')\n"),
        ("api/case.py", "load = print\nload(name)\n"),
        ("api/case.py", "def f(x):\n    return x.permissions\n"),
    ],
)
def test_module_rule_allows_beside_the_notes(tmp_path: Path, rel: str, source: str) -> None:
    assert violations(tmp_path, rel, source) == []


SPEC_WRITES = {
    "nested-spec": """Q = f'UPDATE c SET {"x":{"retired_at"}}'\n""",
    "spec-of-a-value": """Q = f'UPDATE c SET {x:{"retired_at"}}'\n""",
    "literal-spec": 'Q = f"UPDATE c SET {x:retired_at}"\n',
    "spec-splits-the-column": 'Q = f"UPDATE c SET {x:retired_}at"\n',
    "words-in-a-spec": """Q = f'{x:{"UPDATE c SET "}}retired_at'\n""",
    "spec-in-a-plus-chain": """Q = "UPDATE c SET " + f'{x:{"retired_at"}}'\n""",
    "spec-in-a-nested-f-string": """Q = f"UPDATE c SET {f'{x:retired_at}'}"\n""",
    # Caught without the specifications, and not with them alone.
    "plain-fold-still-counts": """Q = f"UPDATE c SET ret{'ired':s}_at"\n""",
}


@pytest.mark.parametrize("form", list(SPEC_WRITES))
def test_core_write_rule_reads_format_specs(tmp_path: Path, form: str) -> None:
    found = violations(tmp_path, "core/case.py", SPEC_WRITES[form])
    assert StateViolation("c", "core/case.py", 1) in found, found


@pytest.mark.parametrize(
    "source", ["""Q = f"ret{'ired':s}_at"\n""", 'Q = f"UPDATE c SET {x:retired_}at"\n']
)
def test_literal_rule_reads_both_folds(tmp_path: Path, source: str) -> None:
    found = violations(tmp_path, "api/case.py", source)
    assert StateViolation("b", "api/case.py", 1) in found, found


def test_database_rule_reads_make_conninfo_where_it_may_be_used(tmp_path: Path) -> None:
    source = PG + "def f(url):\n    psycopg.connect(make_conninfo(url))\n"
    found = check_test_database(database_tree(tmp_path, "brain/testing/postgres.py", source))
    assert [v.detail for v in found] == ["connects with a connection string built by hand"]


# --- M12-36: the names in the rights of the database roles -------------------------------------

GRANTS = tuple("/".join(each) for each in GRANTS_POLICY)
GRANTED_NAMES = {
    "permission_evidence": "evidence",
    "coverage_items": "coverage-counts",
    "coverage_counts": "coverage-counts",
    "coverage_sources": "coverage-counts",
    "source_secret_bindings": "secret-bindings-write",
    "retired_at": "collection-states",
}
GRANTS_USES = {
    "a query": 'Q = "SELECT 1 FROM {name}"\n',
    "bytes": 'Q = b"SELECT 1 FROM {name}"\n',
    "a concatenation": 'Q = "SELECT 1 FROM " + "{name}"\n',
    "an f-string": 'T = "x"\nQ = f"SELECT {{T}} FROM {name}"\n',
    "a docstring": '"""Reads {name}."""\n',
    "two names": 'Q = "id, {name}"\n',
}


def rules_of(root: Path) -> set[str]:
    return {violation.rule for check in RULES.values() for violation in check(root)}


def test_the_rights_of_the_database_roles_are_where_the_exemption_is() -> None:
    assert all(SRC_ROOT.joinpath(*each).is_file() for each in GRANTS_POLICY)
    for name in GRANTS_MODULES:
        assert (SRC_ROOT / "operations" / f"{name}.py").is_file()


@pytest.mark.parametrize("name", GRANTED_NAMES)
@pytest.mark.parametrize("rights", GRANTS)
def test_the_rights_hold_a_bare_name(tmp_path: Path, rights: str, name: str) -> None:
    source = f'TABLES = {{"{name}": ("{name}",), "{name}_refuse(text[])": ()}}\n'
    assert rules_of(build_tree(tmp_path, {rights: source})) == set()


@pytest.mark.parametrize("use", GRANTS_USES)
@pytest.mark.parametrize("name", GRANTED_NAMES)
@pytest.mark.parametrize("rights", GRANTS)
def test_the_rights_hold_no_query(tmp_path: Path, rights: str, name: str, use: str) -> None:
    root = build_tree(tmp_path, {rights: GRANTS_USES[use].format(name=name)})
    assert rules_of(root) == {GRANTED_NAMES[name]}


@pytest.mark.parametrize(
    "rel",
    [
        "operations/gap_reads.py",
        "operations/database_access_policy.py",
        "operations/database_roles.py",
        "operations/sub/database_grants_policy.py",
        "operations/sub/database_grants_tables_policy.py",
        "search/database_grants_policy.py",
        "database_grants_policy.py",
    ],
)
@pytest.mark.parametrize("name", GRANTED_NAMES)
def test_no_other_file_holds_the_names(tmp_path: Path, name: str, rel: str) -> None:
    root = build_tree(tmp_path, {rel: f'T = "{name}"\n'})
    assert GRANTED_NAMES[name] in rules_of(root)


@pytest.mark.parametrize(
    "source",
    [
        "from brain.core.coverage import counts\n",
        "from brain.core import coverage as c\n",
        "x.coverage_items\n",
        "coverage_items = 1\n",
        "import importlib\nm = importlib.import_module(name)\n",
    ],
)
@pytest.mark.parametrize("rights", GRANTS)
def test_the_rights_reach_no_counts(tmp_path: Path, rights: str, source: str) -> None:
    root = build_tree(tmp_path, {rights: source})
    assert "coverage-counts" in {violation.rule for violation in check_coverage_counts(root)}


@pytest.mark.parametrize(
    ("source", "allowed"),
    [
        ("from __future__ import annotations\nfrom typing import Final\n", True),
        ("from collections.abc import Mapping\nimport enum, dataclasses\n", True),
        ("import psycopg\n", False),
        ("from psycopg import sql\n", False),
        ("from brain.core.db import Database\n", False),
        ("from brain.core import coverage\n", False),
        ("from brain.operations import database_roles\n", False),
        ("from . import read_snapshot\n", False),
        ("import collections\n", False),
        ("import importlib\n", False),
        ("m = __import__(name)\n", False),
    ],
)
@pytest.mark.parametrize("rights", GRANTS)
def test_the_rights_import_five_modules(
    tmp_path: Path, rights: str, source: str, allowed: bool
) -> None:
    found = check_database_grants(build_tree(tmp_path, {rights: source}))
    assert (found == []) == allowed
    assert {violation.rule for violation in found} <= {"database-grants"}


def test_the_rest_of_the_rights_imports_the_rows_and_not_the_other_way(tmp_path: Path) -> None:
    tables, rest = GRANTS
    rows = "from brain.operations.database_grants_tables_policy import TABLES\n"
    others = "from brain.operations.database_grants_policy import NAMES\n"
    allowed = [(rest, rows)]
    for number, (path, source) in enumerate([*allowed, (tables, others), (tables, rows)]):
        base = tmp_path / str(number)
        base.mkdir()
        found = check_database_grants(build_tree(base, {path: source}))
        assert (found == []) == ((path, source) in allowed), (path, source)


GRANTS_REACHED = {
    "from": "from brain.operations.{name} import x\n",
    "module": "from brain.operations import {name}\n",
    "import": "import brain.operations.{name} as x\n",
    "in a function": "def f():\n    from brain.operations import {name}\n",
    "dynamic": 'import importlib\nm = importlib.import_module("brain.operations.{name}")\n',
    "attribute": "import brain.operations\nx = brain.operations.{name}\n",
    "getattr": 'from brain import operations\nx = getattr(operations, "{name}")\n',
}


@pytest.mark.parametrize("form", GRANTS_REACHED)
@pytest.mark.parametrize("name", GRANTS_MODULES)
@pytest.mark.parametrize(
    "rel", ["operations/gaps.py", "operations/fact_routes.py", "api/app.py", "worker/main.py"]
)
def test_nobody_else_reaches_the_rights(tmp_path: Path, rel: str, name: str, form: str) -> None:
    source = GRANTS_REACHED[form].format(name=name)
    found = check_database_grants(build_tree(tmp_path, {rel: source}))
    assert {violation.rule for violation in found} == {"database-grants"}


ROLE_CHECK = "operations/role_check_read.py"
ROLE_CHECK_REFUSED = {
    "apply": "from brain.operations.database_roles import apply\n",
    "execute": "from brain.operations.database_roles import execute\n",
    "the blocking check": "from brain.operations.database_roles import check\n",
    "one beside the four": "from .database_roles import PREFIX, apply as printable\n",
    "everything": "from brain.operations.database_roles import *\n",
    "the privileges": "from brain.operations.database_grants_policy import TABLES\n",
    "the reads": "from brain.operations.database_role_reads import blocking\n",
    "through the module": "import brain.operations\nx = brain.operations.database_roles.apply\n",
    "a name of the check, by string": 'x = "brain.operations.database_roles"\n',
}


def test_one_module_takes_over_the_check_of_the_roles(tmp_path: Path) -> None:
    names = ", ".join(name.rpartition(".")[2] for name in ROLE_CHECK_NAMES)
    source = f"from brain.operations.database_roles import {names}\n"
    allowed = build_tree(tmp_path, {ROLE_CHECK: source + "x = printable(PREFIX)\n"})
    assert check_database_grants(allowed) == []


@pytest.mark.parametrize("source", ROLE_CHECK_REFUSED.values(), ids=ROLE_CHECK_REFUSED)
def test_it_takes_over_nothing_else(tmp_path: Path, source: str) -> None:
    assert check_database_grants(build_tree(tmp_path, {ROLE_CHECK: source}))


@pytest.mark.parametrize("form", GRANTS_REACHED)
@pytest.mark.parametrize("name", GRANTS_MODULES)
def test_it_reaches_no_module_of_the_roles(tmp_path: Path, name: str, form: str) -> None:
    source = GRANTS_REACHED[form].format(name=name)
    assert check_database_grants(build_tree(tmp_path, {ROLE_CHECK: source}))


@pytest.mark.parametrize("name", [name.rpartition(".")[2] for name in ROLE_CHECK_NAMES])
@pytest.mark.parametrize(
    "rel",
    [
        "operations/fact_routes.py",
        "operations/sub/role_check_read.py",
        "operations/role_check_read2.py",
        "operations/mcp_server.py",
        "worker/role_check_read.py",
        "api/app.py",
    ],
)
def test_no_other_module_takes_over_the_check(tmp_path: Path, rel: str, name: str) -> None:
    source = f"from brain.operations.database_roles import {name}\n"
    assert check_database_grants(build_tree(tmp_path, {rel: source}))


def test_the_modules_of_the_rights_use_each_other(tmp_path: Path) -> None:
    source = "from brain.operations import database_grants_policy\nfrom . import database_roles\n"
    files = {f"operations/{name}.py": source for name in GRANTS_MODULES[2:]}
    assert check_database_grants(build_tree(tmp_path, files)) == []
