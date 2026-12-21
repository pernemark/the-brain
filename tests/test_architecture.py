"""Architecture tests: ADR 0003 package boundaries and AGENTS.md code rules 1, 3 and 4.

The scanner reads ``src/brain`` as text and parses it with ``ast``; it never imports the
scanned modules. Every rule is also run against synthetic package trees in ``tmp_path`` so a
rule that cannot fail is caught. No service is needed.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

from brain.core.secret_binding_policy import PLATFORM_SECRET_NAMES

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "brain"
MAX_LINES = 300
CONNECTOR_API = "brain.core.connector_api"
# Packages that `brain.core` and `brain.permissions` must not depend on.
HIGHER_LAYERS = ("brain.connectors", "brain.search", "brain.extraction", "brain.api")
EVIDENCE_TABLE = "permission_evidence"
EVIDENCE_WRITE_PATH = ("core", "catalog", "evidence.py")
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


def dynamic_target(node: ast.Call) -> tuple[bool, str | None]:
    """(is a dynamic import call, its literal module name or None)."""
    func = node.func
    called = (
        func.id
        if isinstance(func, ast.Name)
        else func.attr
        if isinstance(func, ast.Attribute)
        else ""
    )
    if called not in DYNAMIC_IMPORTERS:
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


def check_evidence_table(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).parts
        if rel[0] == "permissions" or rel == EVIDENCE_WRITE_PATH:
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
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            chain = attribute_chain(node)
            if chain is not None and any(under(chain, m) for m in DOTTED_MODULES):
                yield node.lineno, chain
            elif node.attr in NETWORK_CALLS:
                yield node.lineno, node.attr
        elif (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in NETWORK_CALLS
            and (node.id not in WORD_NAMES or id(node) in called)
        ):
            yield node.lineno, node.id
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in NETWORK_CALLS:
                    yield node.lineno, alias.name
        elif (
            isinstance(node, ast.Call)
            and called_name(node) in NAMED_ATTRIBUTE_CALLS
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in NETWORK_CALLS
        ):
            yield node.lineno, str(node.args[1].value)


def check_network(root: Path) -> list[Violation]:
    """Connectors open no network connection or process of their own (M04-1 criterion 16).

    A module under ``brain.connectors`` imports none of :data:`NETWORK_MODULES` and uses none of
    :data:`NETWORK_CALLS` (on anything, by name, imported under any alias or through
    ``getattr``, called or not); it reaches HTTP through
    ``source.fetcher`` and other protocols through ``Fetcher.pin``'s addresses. Under
    ``src/brain``, ``httpcore``, ``h11`` and ``ssl`` are imported only by the fetch transport.
    The rule guards against mistakes, not against hostile in-process code (as the private-access
    rule says): code that builds a name at run time is out of its reach.
    """
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        parts = module_name(root, path).split(".")
        connector = len(parts) >= 3 and parts[1] == "connectors"
        transport = path.relative_to(root).parts == TRANSPORT_PATH
        for ref in imports_of(tree, package_of(root, path)):
            if ref.name is None:
                if connector:
                    detail = "dynamic import without a literal name"
                    found.append(Violation(shown, ref.line, "network", detail))
                continue
            if (connector and any(under(ref.name, banned) for banned in NETWORK_MODULES)) or (
                not transport and any(under(ref.name, lib) for lib in TRANSPORT_LIBRARIES)
            ):
                found.append(Violation(shown, ref.line, "network", f"imports {ref.name}"))
        if connector:
            for line, name in network_calls(tree):
                found.append(Violation(shown, line, "network", f"uses {name}"))
    return found


# M08-1 criterion 14: the embeddings wire format lives in one module and the HTTP adapter is built
# only by the composition root (`worker/`), the readiness registration and the local stand-in.
WIRE_LITERAL = "v1/embeddings"
WIRE_MODULES = ("brain.core.http_embedder", "brain.core.embeddings_wire")
WIRE_LITERAL_PATHS = (("core", "embeddings_wire.py"), ("testing", "embeddings_stand_in.py"))
WIRE_IMPORT_PATHS = (
    ("core", "http_embedder.py"),
    ("core", "embeddings_wire.py"),
    ("core", "health.py"),
    ("testing", "embeddings_stand_in.py"),
    ("evaluation", "embedding_main.py"),  # M11-5: the one entry point that builds the adapter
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
            ):
                add(node.lineno, "a string that mentions coverage")
        for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for name in RAW_COVERAGE_NAMES:
                if name in text:
                    add(number, name)
    return found


def in_exact_type_scope(root: Path, path: Path) -> bool:
    parts = path.relative_to(root).parts
    return (
        len(parts) == 2
        and parts[0] == "core"
        and (parts[1].startswith("connector_") or parts[1] in EXACT_TYPE_MODULES)
    )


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
    """No ``type(...)`` compared with ``==``/``!=``/``in``/``not in``, and no ``isinstance`` or
    ``issubclass`` against a class from ``collections.abc``, ``typing``, ``numbers`` or ``abc``,
    in the modules that check connector- or adapter-supplied values (a metaclass can answer
    both). ``type(x) is C``, ``is_exactly`` and ``isinstance`` with concrete classes are allowed.
    """
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if not in_exact_type_scope(root, path):
            continue
        bound = import_bindings(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare):
                operands = [node.left, *node.comparators]
                for index, op in enumerate(node.ops):
                    pair = (operands[index], operands[index + 1])
                    if isinstance(op, TYPE_COMPARISONS) and any(is_type_call(o) for o in pair):
                        found.append(
                            Violation(shown, node.lineno, "exact-type", "type(...) compared")
                        )
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in TYPE_CHECK_CALLS
                and len(node.args) >= 2
            ):
                for argument in class_arguments(node.args[1]):
                    name = dotted(argument, bound)
                    if from_abc_origin(name):
                        found.append(
                            Violation(shown, node.lineno, "exact-type", f"{node.func.id} {name}")
                        )
    return found


# --- M12-7 criterion 8: only the operator writes secret bindings; one file reader -------------

BINDINGS_MODULE = "brain.core.catalog.secret_bindings"
BINDINGS_TABLE = "source_secret_bindings"
BINDINGS_PATH = ("core", "catalog", "secret_bindings.py")
BINDINGS_WRITERS = ("brain.operations", "brain.testing")  # M12-8's package, ahead of it
BINDINGS_READER = "brain.core.engine_source"  # may import `get` only
BINDINGS_BARRED = ("brain.api", "brain.permissions", "brain.extraction", "brain.connectors")
BINDINGS_WRITES = ("bind", "unbind")
BINDINGS_STRING = re.compile(r"[\w.]*secret_bindings[\w.]*")
READER_FUNCTIONS = {
    "file_secret_reader": ("brain.core.secret_refs", "brain.core.engine_source"),
    "read_secret_file": ("brain.core.secret_refs", "brain.core.engine_source"),
    "settings_secret": ("brain.core.secret_refs", "brain.core.http_embedder"),
}
READ_SECRET = "brain.config.read_secret"


def binding_import_problem(module: str, ref: str) -> str | None:
    """Why ``module`` may not import ``ref`` (a dotted name under the bindings module), or None."""
    if any(under(module, barred) for barred in BINDINGS_BARRED):
        return f"imports {ref}"
    if module == BINDINGS_READER:
        return None if ref == f"{BINDINGS_MODULE}.get" else f"imports {ref} (only get)"
    if ref == BINDINGS_MODULE or ref.rpartition(".")[2] in (*BINDINGS_WRITES, "*"):
        return f"imports {ref}"
    return None


def check_secret_bindings(root: Path) -> list[Violation]:
    """``bind`` and ``unbind`` are reached only by the module itself, ``brain.operations`` and
    ``brain.testing``; the engine imports ``get`` alone; ``api``, ``permissions``, ``extraction``
    and the connectors import nothing of it; nobody reaches it through ``brain.core.catalog``
    (a ``*`` import, the ``secret_bindings`` attribute or a string naming it) or by a dynamic
    import without a literal name; only the module itself names its table."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        rel = path.relative_to(root).parts
        if rel != BINDINGS_PATH:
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


RULES: dict[str, Callable[[Path], list[Violation]]] = {
    "connectors": check_connectors,
    "private-access": check_private_access,
    "core": check_core,
    "permissions": check_permissions_imports,
    "evidence": check_evidence_table,
    "pure": check_pure_modules,
    "line-cap": check_line_cap,
    "s3-client": check_s3_client,
    "network": check_network,
    "coverage-counts": check_coverage_counts,
    "exact-type": check_exact_type,
    "embeddings-wire": check_embeddings_wire,
    "secret-bindings-write": check_secret_bindings,
    "file-secret-reader": check_file_secret_reader,
    "platform-secrets": check_platform_secrets,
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


def test_every_rule_can_fail(tmp_path: Path) -> None:
    root = build_tree(
        tmp_path,
        {
            "connectors/github/c.py": "from brain.core import db\n",
            "core/c.py": "import brain.api\n",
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
            "core/db.py": "from brain.config import read_secret\nx = read_secret('x')\n",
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
        },
    )
    assert {rule: check(root) for rule, check in RULES.items()} == {rule: [] for rule in RULES}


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
}


@pytest.mark.parametrize("source", EXACT_BAD.values(), ids=EXACT_BAD.keys())
@pytest.mark.parametrize(
    "module", ["connector_values.py", "connector_new.py", "utc_times.py", "identity.py"]
)
def test_exact_type_rule_fails_on(tmp_path: Path, module: str, source: str) -> None:
    root = build_tree(tmp_path, {f"core/{module}": source})
    violations = check_exact_type(root)
    assert [(v.path, v.line, v.rule) for v in violations] == [
        (f"brain/core/{module}", source.count("\n"), "exact-type")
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
}


@pytest.mark.parametrize("source", EXACT_GOOD.values(), ids=EXACT_GOOD.keys())
def test_exact_type_rule_allows(tmp_path: Path, source: str) -> None:
    assert check_exact_type(build_tree(tmp_path, {"core/connector_values.py": source})) == []


def test_exact_type_rule_covers_only_the_value_checking_modules(tmp_path: Path) -> None:
    bad = "def f(x):\n    return type(x) == str\n"
    files = {
        "core/catalog.py": bad,
        "core/sub/connector_x.py": bad,
        "api/connector_x.py": bad,
        "core/guard_exceptions.py": bad,
    }
    violations = check_exact_type(build_tree(tmp_path, files))
    assert [v.path for v in violations] == ["brain/core/guard_exceptions.py"]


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


READER_BAD = {
    "call": (
        "from brain.core.secret_refs import file_secret_reader\nfile_secret_reader(s, bound=b)\n"
    ),
    "module attribute": "from brain.core import secret_refs\nsecret_refs.read_secret_file(d, n)\n",
    "alias": "from brain.core.secret_refs import read_secret_file as r\n",
    "passed": "from brain.core import secret_refs\nf = secret_refs.file_secret_reader\n",
    "getattr": 'from brain.core import secret_refs\nf = getattr(secret_refs, "read_secret_file")\n',
    "settings secret": "from brain.core.secret_refs import settings_secret\n",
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
            "def settings_secret(s, n): ...\n"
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
    }
    (tmp_path / "b").mkdir()
    shown = {v.path for v in check_file_secret_reader(build_tree(tmp_path / "b", swapped))}
    assert shown == {"brain/core/engine_source.py", "brain/core/http_embedder.py"}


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
    """Every ``read_secret`` call in ``src/brain`` names a member of the set, and every member
    is read somewhere: the set is neither short nor stale."""
    read: set[object] = set()
    for path, _, tree in modules(SRC_ROOT):
        bound = name_bindings(tree, package_of(SRC_ROOT, path))
        constants = module_constants(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and dotted(node.func, bound) == READ_SECRET:
                argument = node.args[0]
                assert isinstance(argument, ast.Name)
                read.add(constants[argument.id])
    assert read == PLATFORM_SECRET_NAMES
