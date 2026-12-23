"""SMB connection, pinning, credentials, release, the NTLM environment and the guard's placement
(``docs/work/M04-20.md`` criteria 4, 18 and 19), against the stand-in.

``smb_support.Connects`` records every socket the library opens (``socket.create_connection``,
which its ``Tcp`` calls): decision 9's recorder. Every password and
name is the stand-in's synthetic one.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from brain.connectors.files import FileShareConnector, smb_backend, smb_env_policy
from brain.connectors.files.backend import open_backend
from brain.connectors.files.errors import EnvironmentRefused, RootUnavailable
from brain.core.connector_api import (
    FetchRefused,
    ItemRef,
    PermissionUnknown,
    SecretReader,
    Source,
)
from brain.testing.fake_fetch import replay_fetcher
from tests.connectors.files import smb_support, support
from tests.connectors.files.smb_support import Area, Connects

pytestmark = pytest.mark.anyio

ENV_REFUSED = [
    ("LM_COMPAT_LEVEL", "0"),
    ("LM_COMPAT_LEVEL", "1"),
    ("LM_COMPAT_LEVEL", "2"),
    ("LM_COMPAT_LEVEL", "6"),
    ("LM_COMPAT_LEVEL", "x"),
    ("LM_COMPAT_LEVEL", ""),
    ("NTLM_ALLOW_WEAK_KEYS", "1"),
    ("PYSPNEGO_LOG_CFG", "/nonexistent/synthetic-logging.json"),
]
ENV_NAMES = ("LM_COMPAT_LEVEL", "NTLM_ALLOW_WEAK_KEYS", "PYSPNEGO_LOG_CFG")


@pytest.fixture
def area() -> Iterator[Area]:
    yield from smb_support.area_fixture()


@pytest.fixture
def connects(monkeypatch: pytest.MonkeyPatch) -> Connects:
    return Connects(monkeypatch)


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


async def _lists(src: Source) -> set[str]:
    async with open_backend(src) as backend:
        return {e.name for e in await backend.list_directory(())}


async def _refused_everywhere(src: Source, error: type[Exception]) -> None:
    before = smb_support.handles()
    with pytest.raises(error) as raised:
        async with open_backend(src):
            pass
    assert type(raised.value) is error
    connector = FileShareConnector()
    with pytest.raises(error):
        await connector.discover(src)
    with pytest.raises(PermissionUnknown):
        await connector.permissions(src, ItemRef("fid:1", "f"))
    with anyio.fail_after(10):
        while smb_support.handles() != before:  # the receive thread may still be ending
            await anyio.sleep(0.01)


# Connects and fails -------------------------------------------------------------------------


async def test_connects_to_the_pinned_literal(area: Area, connects: Connects) -> None:
    smb_support.HostWriter(area.root).file("f", b"synthetic")
    assert await _lists(smb_support.smb_source(area.stand, area.name)) == {"f"}
    assert connects.calls == [(area.stand.host, area.stand.port)]


async def test_a_name_is_connected_by_its_pinned_address(area: Area, connects: Connects) -> None:
    """``host`` is a name; the core's resolver answers the stand-in's literal (decision 9)."""
    source_id = uuid.uuid4()
    entry = {
        "sources": [str(source_id)],
        "host": "smb.share.test",
        "ports": [area.stand.port],
        "networks": ["127.0.0.0/8"],
    }
    fetcher = replay_fetcher(
        [], source_id=source_id, allow=[entry], answers={"smb.share.test": (area.stand.host,)}
    )
    base = smb_support.smb_source(area.stand, area.name)
    src = Source(
        source_id,
        "files",
        {**base.config, "host": "smb.share.test"},
        base.secrets,
        fetcher=fetcher,
        known=support.new_view(source_id),
    )
    assert await _lists(src) == set()
    assert connects.calls == [(area.stand.host, area.stand.port)]


@pytest.mark.parametrize(
    "change",
    [
        {"password": "synthetic-wrong-password"},
        {"user": "synthetic_nobody"},
        {"share": "no-such-share"},
    ],
    ids=["wrong password", "unknown user", "share not usable"],
)
async def test_a_refused_login_is_root_unavailable(area: Area, change: dict[str, str]) -> None:
    src = smb_support.smb_source(
        area.stand,
        area.name,
        user=change.get("user"),
        password=change.get("password"),
        share=change.get("share"),
    )
    await _refused_everywhere(src, RootUnavailable)


@pytest.mark.parametrize("dialect", [0x0302, 0x0210, 0x0202])
async def test_another_dialect_is_root_unavailable(
    area: Area, monkeypatch: pytest.MonkeyPatch, dialect: int
) -> None:
    """A server that negotiates another dialect (a seam over what the connection reports)."""
    from brain.connectors.files import smb_transport

    original = smb_transport.GuardedConnection.connect

    def connect(self: Any, *args: Any, **kwargs: Any) -> Any:
        result = original(self, *args, **kwargs)
        self.dialect = dialect
        return result

    monkeypatch.setattr(smb_transport.GuardedConnection, "connect", connect)
    await _refused_everywhere(smb_support.smb_source(area.stand, area.name), RootUnavailable)


async def test_an_unencrypted_session_is_root_unavailable(
    area: Area, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.connectors.files import smb_transport

    class Plain(smb_transport.Session):  # type: ignore[misc,name-defined]
        def connect(self) -> None:
            super().connect()
            self.encrypt_data = False

    monkeypatch.setattr(smb_transport, "Session", Plain)
    await _refused_everywhere(smb_support.smb_source(area.stand, area.name), RootUnavailable)


async def test_a_guest_session_is_root_unavailable(
    area: Area, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.connectors.files import smb_frame_policy

    monkeypatch.setattr(smb_frame_policy, "session_flags", lambda frame: smb_frame_policy.IS_GUEST)
    await _refused_everywhere(smb_support.smb_source(area.stand, area.name), RootUnavailable)


async def test_without_an_allow_list_entry_nothing_connects(area: Area, connects: Connects) -> None:
    src = smb_support.smb_source(area.stand, area.name, allow=False)
    with pytest.raises(FetchRefused):
        async with open_backend(src):
            pass
    with pytest.raises(FetchRefused):
        await FileShareConnector().discover(src)
    with pytest.raises(PermissionUnknown):
        await FileShareConnector().permissions(src, ItemRef("fid:1", "f"))
    assert connects.tried == []


# Credentials and release --------------------------------------------------------------------


async def test_the_password_is_read_on_every_call(area: Area) -> None:
    base = smb_support.smb_source(area.stand, area.name)
    reads: list[str] = []
    values = {smb_support.USER_REF: area.stand.user, smb_support.PASSWORD_REF: area.stand.password}

    def read(name: str) -> str:
        reads.append(name)
        return values[name]

    src = Source(
        base.id, "files", base.config, SecretReader(read), fetcher=base.fetcher, known=base.known
    )
    await _lists(src)
    await _lists(src)
    assert sorted(reads) == sorted([smb_support.USER_REF, smb_support.PASSWORD_REF] * 2)


@pytest.mark.parametrize("delay", [0, 0.001, 0.005, 0.01, 0.02, 0.05])
@pytest.mark.parametrize("native", [True, False], ids=["task", "scope"])
async def test_everything_is_released_when_a_cancelled_call_returns(
    area: Area, connects: Connects, delay: float, native: bool
) -> None:
    """Read at once, with no wait: a cancelled call returns only when its socket is closed and the
    library's thread has ended (decision 5), and nothing opens one afterwards."""
    smb_support.HostWriter(area.root).file("f", b"synthetic")
    src = smb_support.smb_source(area.stand, area.name)

    async def call() -> None:
        async with open_backend(src) as backend:
            while True:
                await backend.list_directory(())
                await backend.root_access()

    if native:
        task = asyncio.create_task(call())
        await asyncio.sleep(delay)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with anyio.move_on_after(delay):
            await call()
    assert connects.held() == []
    opened = len(connects.calls)
    await asyncio.sleep(0.1)
    assert len(connects.calls) == opened


async def test_the_transport_after_connect_is_the_guard(
    area: Area, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.connectors.files import smb_transport

    seen: list[type] = []
    original = smb_transport._establish

    def establish(connection: Any, *args: Any) -> Any:
        wire = original(connection, *args)
        seen.append(type(connection.transport))
        return wire

    monkeypatch.setattr(smb_transport, "_establish", establish)
    await _lists(smb_support.smb_source(area.stand, area.name))
    assert seen == [smb_transport.GuardedTcp]


# The NTLM environment (criterion 18) --------------------------------------------------------


@pytest.mark.parametrize(("name", "value"), ENV_REFUSED)
async def test_a_weakening_environment_is_refused(
    area: Area, connects: Connects, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    environment = dict(os.environ)
    src = smb_support.smb_source(area.stand, area.name)
    with pytest.raises(EnvironmentRefused) as raised:
        async with open_backend(src):
            pass
    assert str(raised.value) == (
        "the file share root is unavailable: the SMB backend refuses the environment variable "
        + name
    )
    assert raised.value.args == (str(raised.value),)
    with pytest.raises(RootUnavailable):
        await FileShareConnector().discover(src)
    with pytest.raises(PermissionUnknown):
        await FileShareConnector().permissions(src, ItemRef("fid:1", "f"))
    assert connects.tried == []
    assert dict(os.environ) == environment


@pytest.mark.parametrize("level", [None, "3", "5"])
async def test_an_accepted_level_connects(
    area: Area, monkeypatch: pytest.MonkeyPatch, level: str | None
) -> None:
    if level is not None:
        monkeypatch.setenv("LM_COMPAT_LEVEL", level)
    monkeypatch.setenv("NTLM_ALLOW_WEAK_KEYS", "0")
    assert await _lists(smb_support.smb_source(area.stand, area.name)) == set()


def test_the_policy_names_only_the_three_variables() -> None:
    for name, value in ENV_REFUSED:
        assert smb_env_policy.refusal({name: value}) == name
    for accepted in ({}, {"LM_COMPAT_LEVEL": "4"}, {"NTLM_ALLOW_WEAK_KEYS": "0"}):
        assert smb_env_policy.refusal(accepted) is None
    assert smb_env_policy.refusal({"NETBIOS_COMPUTER_NAME": "SYNTH"}) is None


IMPORT_ORDER = """
import asyncio, logging, sys, uuid
from brain.connectors.files.connector import factory
from brain.connectors.files.errors import EnvironmentRefused
from brain.core.connector_api import SecretReader, Source
from brain.testing.fake_fetch import replay_fetcher

handlers = list(logging.getLogger().handlers)
source_id = uuid.uuid4()
config = {
    "backend": "smb", "base_url": "https://files.example.test/share/", "host": "127.0.0.1",
    "port": 1, "share": "brain-test", "username_ref": "u", "password_ref": "p",
}
source = Source(source_id, "files", config, SecretReader(lambda name: "synthetic"),
                fetcher=replay_fetcher([], source_id=source_id))
try:
    asyncio.run(factory().discover(source))
    outcome = "accepted"
except EnvironmentRefused:
    outcome = "refused"
loaded = sorted(m for m in sys.modules if m.split(".")[0] in ("spnego", "smbprotocol"))
print(outcome, loaded, logging.getLogger().handlers == handlers)
"""


def test_the_logging_configuration_is_never_loaded(tmp_path: Path) -> None:
    """With ``PYSPNEGO_LOG_CFG`` naming a (synthetic) configuration that would add a handler, the
    call is refused before either library is imported (decision 19's import order)."""
    config = tmp_path / "synthetic-logging.json"
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "handlers": {"loud": {"class": "logging.StreamHandler"}},
                "root": {"handlers": ["loud"], "level": "DEBUG"},
            }
        )
    )
    environment = {k: v for k, v in os.environ.items() if k not in ENV_NAMES}
    environment["PYSPNEGO_LOG_CFG"] = str(config)
    result = subprocess.run(
        [sys.executable, "-c", IMPORT_ORDER],
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
        cwd=Path(__file__).resolve().parents[3],
    )
    assert result.stdout.split("\n")[0] == "refused [] True"


def test_the_backend_module_imports_no_library() -> None:
    assert "smb_transport" not in vars(smb_backend)
