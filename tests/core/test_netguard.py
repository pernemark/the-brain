import asyncio
import socket
from collections.abc import Iterator

import pytest

from brain.testing import netguard, services
from brain.testing.netguard import NetworkAccessBlocked

pytestmark = pytest.mark.anyio


@pytest.fixture
def listener() -> Iterator[tuple[str, int]]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        yield "127.0.0.1", int(server.getsockname()[1])


def test_guard_is_installed_for_the_run() -> None:
    assert netguard.is_installed()
    netguard.assert_installed()


@pytest.mark.parametrize(
    ("family", "address"),
    [
        (socket.AF_INET, ("192.0.2.1", 80)),
        (socket.AF_INET, ("0.0.0.0", 80)),
        (socket.AF_INET, ("example.invalid", 80)),
        (socket.AF_INET, ("localhost", 80)),
    ],
)
def test_connect_and_connect_ex_to_non_loopback_are_blocked(
    family: socket.AddressFamily, address: tuple[object, ...]
) -> None:
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        with pytest.raises(NetworkAccessBlocked):
            sock.connect(address)
        with pytest.raises(NetworkAccessBlocked):
            sock.connect_ex(address)


def test_connect_to_documentation_ipv6_is_blocked() -> None:
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except OSError:
        pytest.skip("this host has no IPv6 sockets; the address rule is covered below")
    with sock:
        with pytest.raises(NetworkAccessBlocked):
            sock.connect(("2001:db8::1", 80, 0, 0))
        with pytest.raises(NetworkAccessBlocked):
            sock.connect_ex(("2001:db8::1", 80, 0, 0))


class _V6Socket:
    family = socket.AF_INET6


def test_ipv6_rule_without_an_ipv6_socket() -> None:
    with pytest.raises(NetworkAccessBlocked):
        netguard._check(_V6Socket(), ("2001:db8::1", 80, 0, 0))  # type: ignore[arg-type]
    netguard._check(_V6Socket(), ("::1", 80, 0, 0))  # type: ignore[arg-type]


def test_sendto_and_sendmsg_to_non_loopback_are_blocked() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        with pytest.raises(NetworkAccessBlocked):
            sock.sendto(b"x", ("192.0.2.1", 9))
        with pytest.raises(NetworkAccessBlocked):
            sock.sendto(b"x", 0, ("192.0.2.1", 9))
        with pytest.raises(NetworkAccessBlocked):
            sock.sendmsg([b"x"], [], 0, ("192.0.2.1", 9))


async def test_asyncio_open_connection_to_non_loopback_is_blocked() -> None:
    with pytest.raises(NetworkAccessBlocked):
        await asyncio.open_connection("192.0.2.1", 80)
    try:
        socket.socket(socket.AF_INET6).close()
    except OSError:
        return  # no IPv6 sockets on this host
    with pytest.raises(NetworkAccessBlocked):
        await asyncio.open_connection("2001:db8::1", 80)


def test_loopback_is_allowed(listener: tuple[str, int]) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.connect(listener)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        assert sock.connect_ex(listener) == 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        assert udp.sendto(b"x", ("127.0.0.1", listener[1])) == 1


def test_ipv6_loopback_is_allowed() -> None:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as server:
            server.bind(("::1", 0))
            server.listen(1)
            port = int(server.getsockname()[1])
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
                sock.connect(("::1", port))
    except OSError as exc:  # no IPv6 loopback in this sandbox: the guard is still tested below
        pytest.skip(f"IPv6 loopback unavailable: {exc.errno}")


@pytest.mark.parametrize(
    ("address", "allowed"),
    [
        (("127.0.0.1", 1), True),
        (("127.255.255.254", 1), True),
        (("::1", 1, 0, 0), True),
        (("::ffff:127.0.0.1", 1, 0, 0), True),
        (("::ffff:192.0.2.1", 1, 0, 0), False),
        (("192.0.2.1", 1), False),
        (("2001:db8::1", 1, 0, 0), False),
        (("localhost", 1), False),
        (("", 1), False),
        ((b"127.0.0.1", 1), False),
        ("not-a-tuple-but-a-path", True),
    ],
)
def test_address_classification(address: object, allowed: bool) -> None:
    assert netguard.is_loopback_address(address) is allowed


async def test_asyncio_open_connection_to_loopback_works(listener: tuple[str, int]) -> None:
    reader, writer = await asyncio.open_connection(*listener)
    writer.close()
    await writer.wait_closed()
    del reader


def test_blocked_connection_with_a_test_service_url_naming_another_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No allowance for BRAIN_TEST_* endpoints: a URL naming a non-loopback host is still blocked.
    monkeypatch.setenv("BRAIN_TEST_OPENSEARCH_URL", "http://192.0.2.7:9200")
    monkeypatch.setenv("BRAIN_TEST_S3_ENDPOINT", "http://192.0.2.8:8333")
    monkeypatch.setenv("BRAIN_TEST_DATABASE_URL", "postgresql://u:p@192.0.2.9:5432/db")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        for host, port in (("192.0.2.7", 9200), ("192.0.2.8", 8333)):
            with pytest.raises(NetworkAccessBlocked):
                sock.connect((host, port))
    # libpq opens its own sockets, so the database URL is checked before any connection.
    with pytest.raises(NetworkAccessBlocked):
        services.database_url()


def test_guard_never_resolves_names(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the guard resolved a name")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "gethostbyname", forbidden)
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(NetworkAccessBlocked),
    ):
        sock.connect(("localhost", 80))


def test_blocked_message_names_the_target_only() -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(NetworkAccessBlocked, match=r"192\.0\.2\.1:80"),
    ):
        sock.connect(("192.0.2.1", 80))


@pytest.fixture
def guard_removed() -> Iterator[None]:
    netguard.uninstall()
    try:
        yield
    finally:
        netguard.install()


def test_a_disabled_guard_fails_the_suite(guard_removed: None) -> None:
    del guard_removed
    assert not netguard.is_installed()
    with pytest.raises(AssertionError, match="netguard is not installed"):
        netguard.assert_installed()


def test_the_suite_hook_fails_a_test_when_the_guard_is_disabled(
    guard_removed: None, request: pytest.FixtureRequest
) -> None:
    del guard_removed
    from tests.conftest import pytest_runtest_setup

    with pytest.raises(AssertionError):
        pytest_runtest_setup(request.node)


def test_install_twice_wraps_once() -> None:
    netguard.install()
    netguard.install()
    netguard.uninstall()
    try:
        assert not netguard.is_installed()
    finally:
        netguard.install()
    assert netguard.is_installed()


@pytest.fixture
def no_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a name was resolved")

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        monkeypatch.setattr(socket, name, forbidden)
    for var in ("PGHOST", "PGHOSTADDR", "PGSERVICE"):
        monkeypatch.delenv(var, raising=False)


@pytest.mark.parametrize(
    "conninfo",
    [
        "postgresql://u@192.0.2.1/db",
        "postgresql://u:p@192.0.2.1:5432/db",
        "host=db.example.test dbname=x",
        "postgresql://u@db.example.test/db",
        "host=127.0.0.1,192.0.2.1 dbname=x",
        "postgresql://u@127.0.0.1,192.0.2.1/db",
        "hostaddr=2001:db8::1 dbname=x",
        "host=127.0.0.1 hostaddr=192.0.2.1",
        "host=localhost",
        "host=::ffff:192.0.2.1",
        "service=anything",
    ],
)
def test_database_conninfo_with_a_non_loopback_host_is_blocked(
    conninfo: str, no_resolver: None
) -> None:
    del no_resolver
    with pytest.raises(NetworkAccessBlocked) as info:
        netguard.check_conninfo(conninfo)
    assert "192.0.2" not in str(info.value)


@pytest.mark.parametrize(
    "conninfo",
    [
        "postgresql://u:p@127.0.0.1:5432/db",
        "host=127.0.0.1 dbname=x",
        "host=127.0.0.2,::1 dbname=x",
        "postgresql://u@[::1]/db",
        "hostaddr=127.0.0.1 dbname=x",
        "host=/var/run/postgresql dbname=x",
        "host=/tmp,127.0.0.1",
        "dbname=x",
    ],
)
def test_database_conninfo_with_loopback_or_socket_hosts_passes(
    conninfo: str, no_resolver: None
) -> None:
    del no_resolver
    assert netguard.check_conninfo(conninfo) == conninfo


@pytest.mark.parametrize("var", ["PGHOST", "PGHOSTADDR"])
def test_database_host_from_the_libpq_environment_is_checked(
    var: str, monkeypatch: pytest.MonkeyPatch, no_resolver: None
) -> None:
    del no_resolver
    monkeypatch.setenv(var, "192.0.2.1")
    with pytest.raises(NetworkAccessBlocked):
        netguard.check_conninfo("dbname=x")
    monkeypatch.setenv(var, "127.0.0.1")
    netguard.check_conninfo("dbname=x")


def test_service_env_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PGSERVICE", "somewhere")
    with pytest.raises(NetworkAccessBlocked):
        netguard.check_conninfo("dbname=x")


def test_database_url_accessor_checks_before_returning(no_resolver: None) -> None:
    del no_resolver
    good = {services.DATABASE_URL: "postgresql://u:p@127.0.0.1:5432/db"}
    assert services.database_url(good) == good[services.DATABASE_URL]
    with pytest.raises(NetworkAccessBlocked):
        services.database_url({services.DATABASE_URL: "postgresql://u:p@192.0.2.1/db"})
    with pytest.raises(pytest.skip.Exception):
        services.database_url({})


def test_the_harness_connects_nowhere_with_an_unchecked_url(no_resolver: None) -> None:
    del no_resolver
    from brain.testing.postgres import rolled_back_connection, temporary_database

    with pytest.raises(NetworkAccessBlocked), temporary_database("host=192.0.2.1 dbname=x"):
        pass
    with pytest.raises(NetworkAccessBlocked), rolled_back_connection("host=192.0.2.1 dbname=x"):
        pass


# --- M04-1 criterion 15: tests never resolve names ------------------------------------------


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("getaddrinfo", ("example.test", 80)),
        ("getaddrinfo", (b"example.test", 80)),
        ("gethostbyname", ("example.test",)),
        ("gethostbyname_ex", ("example.test",)),
        ("gethostbyaddr", ("example.test",)),
        ("gethostbyaddr", ("192.0.2.1",)),  # a reverse lookup goes to the DNS server too
        ("getaddrinfo", ("localhost", 80)),
    ],
)
def test_a_name_lookup_is_blocked(name: str, args: tuple[object, ...]) -> None:
    with pytest.raises(NetworkAccessBlocked) as info:
        getattr(socket, name)(*args)
    assert "example" not in str(info.value)


def test_a_keyword_lookup_is_blocked() -> None:
    with pytest.raises(NetworkAccessBlocked):
        socket.getaddrinfo(host="example.test", port=80)


async def test_the_event_loop_lookup_is_blocked() -> None:
    with pytest.raises(NetworkAccessBlocked):
        await asyncio.get_running_loop().getaddrinfo("example.test", 80)


@pytest.mark.parametrize(
    "host", ["127.0.0.1%example.test", "127.0.0.1%", "192.0.2.1%lo", b"127.0.0.1%x", "1.2.3.4%25"]
)
def test_a_zone_suffix_on_an_ipv4_literal_is_a_name(host: str | bytes) -> None:
    assert not netguard.is_ip_literal(host)
    with pytest.raises(NetworkAccessBlocked):
        socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM)


@pytest.mark.parametrize("host", ["fe80::1%lo", "fe80::1%1", b"::1%1"])
def test_a_zone_on_an_ipv6_literal_is_a_literal(host: str | bytes) -> None:
    assert netguard.is_ip_literal(host)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "192.0.2.1", None])
def test_literals_pass_the_lookup_guard(host: str | None) -> None:
    assert socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM)


def test_loopback_reverse_lookup_and_literal_lookups_pass() -> None:
    assert socket.gethostbyname("127.0.0.1") == "127.0.0.1"
    assert socket.gethostbyname_ex("127.0.0.1")[2] == ["127.0.0.1"]


def test_is_installed_covers_the_lookup_wrappers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert netguard.is_installed()
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        with monkeypatch.context() as patch:
            patch.setattr(socket, name, lambda *a, **k: None)
            assert not netguard.is_installed(), name
    assert netguard.is_installed()
