import asyncio
import socket
from collections.abc import Iterator

import pytest

from brain.testing import netguard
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
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        for host, port in (("192.0.2.7", 9200), ("192.0.2.8", 8333)):
            with pytest.raises(NetworkAccessBlocked):
                sock.connect((host, port))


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
