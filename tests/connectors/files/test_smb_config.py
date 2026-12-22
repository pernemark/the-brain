"""The SMB source configuration (``docs/work/M04-20.md`` criterion 3, decision 7).

Each refused configuration is the connector's config error for ``discover``, ``changes`` and
``fetch``, and ``PermissionUnknown`` for ``permissions``, with no I/O: no secret is read and the
SMB backend is never opened. Every host and SID is synthetic.
"""

from __future__ import annotations

import socket
import uuid
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, config_policy, smb_backend
from brain.connectors.files.errors import ConfigError
from brain.core.connector_api import ItemRef, PermissionUnknown, SecretReader, Source
from brain.core.fetch_client import Fetcher
from brain.testing.fake_fetch import replay_fetcher
from tests.connectors.files import support

pytestmark = pytest.mark.anyio

BASE: dict[str, object] = {
    "backend": "smb",
    "base_url": support.BASE_URL,
    "host": "share.test",
    "share": "brain-test",
    "username_ref": "smb-user",
    "password_ref": "smb-password",
    "share_access": ["S-1-1-0"],
}
EXTRA_SIDS = [f"S-1-5-21-1-2-3-{1000 + n}" for n in range(64)]

REFUSED: dict[str, dict[str, object]] = {
    "root with smb": {"root": "/srv/share"},
    "upper-case host": {"host": "Share.test"},
    "trailing dot": {"host": "share.test."},
    "bracketed IPv6": {"host": "[::1]"},
    "non-canonical IPv6": {"host": "0:0:0:0:0:0:0:1"},
    "host not text": {"host": 1},
    "port True": {"port": True},
    "port 0": {"port": 0},
    "port 65536": {"port": 65536},
    "port text": {"port": "445"},
    "share C$": {"share": "C$"},
    "share IPC$": {"share": "IPC$"},
    "share a/b": {"share": "a/b"},
    "share empty": {"share": ""},
    "share 81 characters": {"share": "s" * 81},
    "share_path ..": {"share_path": "a/../b"},
    "share_path empty segment": {"share_path": "a//b"},
    "share_path backslash": {"share_path": "a\\b"},
    "share_path colon": {"share_path": "a:b"},
    "share_path NUL": {"share_path": "a\x00b"},
    "share_path leading slash": {"share_path": "/a"},
    "share_access empty": {"share_access": []},
    "share_access 65 entries": {"share_access": ["S-1-1-0", *EXTRA_SIDS]},
    "share_access duplicate": {"share_access": ["S-1-1-0", "S-1-1-0"]},
    "share_access lower case": {"share_access": ["s-1-1-0"]},
    "share_access leading zero": {"share_access": ["S-1-01-0"]},
    "share_access authority 2**32": {"share_access": [f"S-1-{2**32}-0"]},
    "share_access number of 5000 digits": {"share_access": ["S-1-5-" + "9" * 5000]},
    "share_access text": {"share_access": "S-1-1-0"},
    "domain with space": {"domain": "a b"},
    "unknown key": {"exclude": ["*.tmp"]},
}


class NoIo:
    """Fails the test on any secret read or backend open."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events: list[str] = []

        def opened(*args: Any, **kwargs: Any) -> Any:
            self.events.append("open")
            raise AssertionError("the SMB backend was opened")

        monkeypatch.setattr(smb_backend, "open_smb", opened)

    def read(self, name: str) -> str:
        self.events.append(f"secret {name}")
        raise AssertionError("a secret was read")


def _source(config: dict[str, object], io: NoIo) -> Source:
    source_id = uuid.uuid4()
    return Source(
        source_id,
        "files",
        config,
        SecretReader(io.read),
        fetcher=replay_fetcher([], source_id=source_id),
        known=support.new_view(source_id),
    )


@pytest.mark.parametrize("extra", REFUSED.values(), ids=REFUSED.keys())
async def test_refused(extra: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> None:
    io = NoIo(monkeypatch)
    src = _source(BASE | extra, io)
    with pytest.raises(ConfigError):
        config_policy.parse(src.config)
    connector = FileShareConnector()
    ref = ItemRef("fid:1", "a.txt")
    for call in (
        lambda: connector.discover(src),
        lambda: connector.changes(src, None),
        lambda: connector.fetch(src, ref),
    ):
        with pytest.raises(ConfigError) as raised:
            await call()
        assert str(raised.value) == "the file share configuration is not valid"
        assert raised.value.__context__ is None
    with pytest.raises(PermissionUnknown):
        await connector.permissions(src, ref)
    assert io.events == []


@pytest.mark.parametrize("key", ["host", "share", "username_ref", "password_ref"])
async def test_a_missing_required_key(key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    io = NoIo(monkeypatch)
    src = _source({k: v for k, v in BASE.items() if k != key}, io)
    with pytest.raises(ConfigError):
        await FileShareConnector().discover(src)
    with pytest.raises(PermissionUnknown):
        await FileShareConnector().permissions(src, ItemRef("fid:1", "a.txt"))
    assert io.events == []


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"host": "127.0.0.1"},
        {"host": "::1"},
        {"host": "files-1.share.test"},
        {"port": 1},
        {"port": 65535},
        {"share": "s" * 80},
        {"share": "a.b_c-d"},
        {"share_path": "a/b c/d"},
        {"share_path": "/".join(["p"] * 64)},
        {"share_access": EXTRA_SIDS},
        {"share_access": ("S-1-1-0", "S-1-5-11")},
        {"domain": "SYNTH.test"},
        {"name": "Synthetic SMB share", "page_size": 5, "principal_host": "share.test"},
    ],
)
def test_accepted(extra: dict[str, object]) -> None:
    parsed = config_policy.parse(BASE | extra).smb
    assert parsed is not None
    assert parsed.host == extra.get("host", "share.test")
    assert parsed.port == extra.get("port", 445)


async def test_permissions_without_share_access_does_no_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decisions 7 and 12: ``PermissionUnknown`` with no secret read, no ``pin``, no socket. The
    other three methods accept the same configuration and go on to open the share."""
    io = NoIo(monkeypatch)
    declared = BASE | {"principal_host": "share.test"}
    src = _source({k: v for k, v in declared.items() if k != "share_access"}, io)

    async def pin(self: Fetcher, host: str, port: int) -> Any:
        io.events.append("pin")
        raise AssertionError("an address was pinned")

    def connected(*args: Any, **kwargs: Any) -> Any:
        io.events.append("socket")
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(Fetcher, "pin", pin)
    monkeypatch.setattr(socket, "create_connection", connected)
    connector = FileShareConnector()
    for ref in (ItemRef("fid:1", "a.txt"), ItemRef("fid:1")):
        with pytest.raises(PermissionUnknown):
            await connector.permissions(src, ref)
    assert io.events == []
    # The recorder sees an open, and only the missing declaration kept ``permissions`` from it.
    with pytest.raises(AssertionError, match="the SMB backend was opened"):
        await connector.discover(src)
    with pytest.raises(AssertionError, match="the SMB backend was opened"):
        await connector.permissions(_source(declared, io), ItemRef("fid:1", "a.txt"))
    assert io.events == ["open", "open"]


def test_share_access_absent_is_accepted() -> None:
    config = {k: v for k, v in BASE.items() if k != "share_access"}
    parsed = config_policy.parse(config).smb
    assert parsed is not None
    assert parsed.share_access is None
