"""Block every non-loopback socket connection for the whole test run (AGENTS.md, "Tests").

``install`` wraps ``socket.socket.connect``, ``connect_ex``, ``sendto`` and ``sendmsg``. A target
is allowed only when it is a loopback IP literal (``127.0.0.0/8``, ``::1``, or an IPv4-mapped
loopback) or a Unix socket path. Any other target raises :class:`NetworkAccessBlocked` before a
packet is sent. The guard never resolves a name: a host that is not an IP literal is blocked, and
there is no allowance for any host, including the ``BRAIN_TEST_*`` endpoints.

It also wraps the name lookups ``socket.getaddrinfo``, ``gethostbyname`` and
``gethostbyname_ex`` (a lookup of anything but an IP literal, or ``None``, is blocked: the C
resolver would send it to the system's DNS server) and ``gethostbyaddr`` (a reverse lookup of
anything but a loopback literal is blocked). The event loop's ``getaddrinfo`` calls
``socket.getaddrinfo``, so it is covered.

Limit: the socket guard sees Python sockets only. libpq (psycopg) opens its own sockets, so it
is not intercepted. PostgreSQL is covered a different way: :func:`check_conninfo` inspects the
connection string before any connection is made, and ``brain.testing.services.database_url`` and
``brain.testing.postgres`` apply it to every test connection that comes from
``BRAIN_TEST_DATABASE_URL``. A connection a test builds by hand from another string is not
checked. Other C-level network clients, if one is added, need their own check.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from collections.abc import Callable
from typing import Any

from psycopg.conninfo import conninfo_to_dict


class NetworkAccessBlocked(RuntimeError):
    """A test tried to reach a non-loopback address."""


_METHODS = ("connect", "connect_ex", "sendto", "sendmsg")
_LOOKUPS = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr")
_originals: dict[str, Callable[..., Any]] = {}
_lookup_originals: dict[str, Callable[..., Any]] = {}


def is_loopback_host(host: str) -> bool:
    """True for a loopback IP literal. Never resolves a name."""
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def is_loopback_address(address: object) -> bool:
    """True for a loopback IP literal or a Unix socket path. Never resolves anything."""
    if isinstance(address, (str, bytes)):  # AF_UNIX path (the caller checks the family)
        return True
    if not isinstance(address, tuple) or not address:
        return False
    host = address[0]
    if not isinstance(host, str):
        return False
    return is_loopback_host(host)


def is_ip_literal(host: object) -> bool:
    """True for an IPv4 or IPv6 literal (``str`` or ``bytes``). A zone identifier is allowed
    on an IPv6 literal only: the C resolver takes ``127.0.0.1%x`` for a name and asks DNS."""
    if isinstance(host, bytes):
        try:
            host = host.decode("ascii")
        except UnicodeDecodeError:
            return False
    if not isinstance(host, str):
        return False
    try:
        ipaddress.ip_address(host)  # accepts ``%zone`` on IPv6 only
    except ValueError:
        return False
    return True


def _lookup_allowed(name: str, host: object) -> bool:
    if name == "gethostbyaddr":
        return isinstance(host, str) and is_loopback_host(host)
    if name == "getaddrinfo" and host is None:
        return True  # a passive or local lookup: no name is resolved
    return is_ip_literal(host)


def _wrap_lookup(name: str, original: Callable[..., Any]) -> Callable[..., Any]:
    def guarded(*args: Any, **kwargs: Any) -> Any:
        host = kwargs["host"] if "host" in kwargs else (args[0] if args else None)
        if not _lookup_allowed(name, host):
            raise NetworkAccessBlocked("network access blocked: a name lookup")
        return original(*args, **kwargs)

    guarded.__name__ = name
    guarded._brain_netguard = True  # type: ignore[attr-defined]
    return guarded


def _check(sock: socket.socket, address: object) -> None:
    if sock.family == socket.AF_UNIX:
        return
    if not is_loopback_address(address):
        raise NetworkAccessBlocked(f"network access blocked: {_describe(address)}")


def _describe(address: object) -> str:
    if isinstance(address, tuple) and len(address) >= 2:
        return f"{address[0]!s}:{address[1]!s}"
    return "unsupported address"


def _address_of(method: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> object:
    if method in ("connect", "connect_ex"):
        return kwargs["address"] if "address" in kwargs else args[0]
    if method == "sendto":
        return kwargs["address"] if "address" in kwargs else args[-1]
    if "address" in kwargs:  # sendmsg(buffers, ancdata, flags, address)
        return kwargs["address"]
    return args[3] if len(args) > 3 else None


def _wrap(method: str, original: Callable[..., Any]) -> Callable[..., Any]:
    def guarded(self: socket.socket, *args: Any, **kwargs: Any) -> Any:
        if method == "sendmsg" and _address_of(method, args, kwargs) is None:
            return original(self, *args, **kwargs)  # connected socket: checked at connect
        _check(self, _address_of(method, args, kwargs))
        return original(self, *args, **kwargs)

    guarded.__name__ = method
    guarded._brain_netguard = True  # type: ignore[attr-defined]
    return guarded


def install() -> None:
    """Install the guard. Safe to call twice."""
    if is_installed():
        return
    for method in _METHODS:
        original = getattr(socket.socket, method)
        _originals[method] = original
        setattr(socket.socket, method, _wrap(method, original))
    for name in _LOOKUPS:
        lookup = getattr(socket, name)
        _lookup_originals[name] = lookup
        setattr(socket, name, _wrap_lookup(name, lookup))


def uninstall() -> None:
    """Remove the guard (for the guard's own tests)."""
    for method, original in _originals.items():
        setattr(socket.socket, method, original)
    _originals.clear()
    for name, lookup in _lookup_originals.items():
        setattr(socket, name, lookup)
    _lookup_originals.clear()


def is_installed() -> bool:
    return all(
        getattr(getattr(socket.socket, m), "_brain_netguard", False) for m in _METHODS
    ) and all(getattr(getattr(socket, n), "_brain_netguard", False) for n in _LOOKUPS)


def assert_installed() -> None:
    """Raise when the guard is not active, so a disabled guard fails the suite."""
    if not is_installed():
        raise AssertionError("netguard is not installed: the test run must block network access")


def _check_hosts(value: str, what: str) -> None:
    for entry in value.split(","):
        entry = entry.strip()
        if entry == "":
            continue  # the default Unix socket, checked by the caller through PGHOST
        if entry.startswith("/"):
            continue  # an absolute Unix-socket directory
        if not is_loopback_host(entry):
            raise NetworkAccessBlocked(f"network access blocked: database {what} is not loopback")


def check_conninfo(conninfo: str) -> str:
    """Return ``conninfo`` when every host it can reach is local, else raise.

    Allowed: loopback IP literals (127.0.0.0/8, ``::1``) and absolute Unix-socket directories, in
    ``host`` and ``hostaddr`` (comma lists included). A name, a non-loopback address, or a
    ``service`` entry (which could name any host) is blocked. With no host given, libpq uses its
    default Unix socket unless ``PGHOST``, ``PGHOSTADDR`` or ``PGSERVICE`` is set, and those are
    checked the same way. No name is ever resolved. The message never contains the string.
    """
    parts = conninfo_to_dict(conninfo)
    if "service" in parts or os.environ.get("PGSERVICE"):
        raise NetworkAccessBlocked("network access blocked: database service entries")
    for key, env in (("host", "PGHOST"), ("hostaddr", "PGHOSTADDR")):
        value = str(parts.get(key) or "")
        if value:
            _check_hosts(value, key)
        else:
            # Not given in the string: libpq falls back to the environment.
            _check_hosts(os.environ.get(env, ""), env)
    return conninfo
