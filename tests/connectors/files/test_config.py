"""The source configuration (``docs/work/M04-6.md`` criterion 2, decision 12)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from tests.connectors.files import support
from tests.connectors.files.support import write

from brain.connectors.files import FileShareConnector, config_policy
from brain.connectors.files.errors import ConfigError
from brain.core.connector_api import ItemRef, Source

pytestmark = pytest.mark.anyio

ROOTS: dict[str, Callable[[Path], object]] = {
    "relative": lambda r: "share",
    "slash": lambda r: "/",
    "dot-dot": lambda r: f"{r}/../x",
    "dot": lambda r: f"{r}/./x",
    "double slash": lambda r: f"{r.parent}//{r.name}",
    "trailing slash": lambda r: f"{r}/",
    "proc": lambda r: "/proc",
    "inside run": lambda r: "/run/secrets",
    "inside etc": lambda r: "/etc/x",
    "contains var/run": lambda r: "/var",
    "sys": lambda r: "/sys/kernel",
    "dev": lambda r: "/dev",
    "boot": lambda r: "/boot",
    "NUL": lambda r: f"{r}\x00x",
    "lone surrogate": lambda r: f"{r}\udcff",
    "not a string": lambda r: 1,
}
OTHERS: dict[str, dict[str, object]] = {
    "credentials": {"base_url": "https://user@files.example.test/"},
    "default port": {"base_url": "https://files.example.test:443/"},
    "leading zero port": {"base_url": "http://files.example.test:0080/"},
    "query": {"base_url": "https://files.example.test/?q"},
    "fragment": {"base_url": "https://files.example.test/#f"},
    "upper-case host": {"base_url": "https://FILES.example.test/"},
    "file link": {"base_url": "file:///srv/share/"},
    "page_size True": {"page_size": True},
    "page_size 0": {"page_size": 0},
    "page_size 1001": {"page_size": 1001},
    "page_size float": {"page_size": 10.0},
    "page_size None": {"page_size": None},
    "unknown key": {"exclude": ["*.tmp"]},
    "other backend": {"backend": "smb"},
    "backend None": {"backend": None},
    "blank name": {"name": "  "},
    "name None": {"name": None},
    "name with NUL": {"name": "a\x00b"},
    "name not text": {"name": 7},
}


async def _all_refused(src: Source, pure: bool = True) -> None:
    if pure:  # the pure rule first: a mutant accepting a system directory fails before any I/O
        with pytest.raises(ConfigError):
            config_policy.parse(src.config)
    connector = FileShareConnector()
    for call in (
        lambda: connector.discover(src),
        lambda: connector.changes(src, None),
        lambda: connector.fetch(src, ItemRef("fid:1", "a.txt")),
    ):
        with pytest.raises(ConfigError) as raised:
            await call()
        assert str(raised.value) == "the file share configuration is not valid"
        assert raised.value.__context__ is None


@pytest.mark.parametrize("make", ROOTS.values(), ids=ROOTS.keys())
async def test_refused_roots(root: Path, make: Callable[[Path], object]) -> None:
    await _all_refused(support.source(root, root=make(root)))


@pytest.mark.parametrize("extra", OTHERS.values(), ids=OTHERS.keys())
async def test_refused_values(root: Path, extra: dict[str, object]) -> None:
    await _all_refused(support.source_with(root, extra))


@pytest.mark.parametrize("key", ["backend", "root", "base_url"])
async def test_a_missing_required_key(root: Path, key: str) -> None:
    src = support.source(root)
    config = {k: v for k, v in src.config.items() if k != key}
    await _all_refused(Source(src.id, "files", config, src.secrets, src.limits))


async def test_a_root_through_a_symbolic_link(tmp_path: Path) -> None:
    real = tmp_path.resolve() / "real"
    write(real / "share", "a.txt")
    (tmp_path.resolve() / "link").symlink_to(real)
    await _all_refused(support.source(tmp_path.resolve() / "link" / "share"), pure=False)
    # The same tree through its canonical path is accepted.
    assert len((await support.discover(support.source(real / "share"))).items) == 1


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"name": "Synthetic share"},
        {"page_size": 1},
        {"page_size": 1000},
        {"base_url": "http://127.0.0.1:8080/files/"},
        {"base_url": "https://files.example.test/"},
    ],
)
async def test_accepted(root: Path, extra: dict[str, object]) -> None:
    write(root, "a.txt")
    src = support.source_with(root, extra)
    parsed = config_policy.parse(src.config)
    assert parsed.page_size == extra.get("page_size", 100)
    assert parsed.name == extra.get("name", "share")
    assert len((await support.discover(src)).items) == 1


async def test_the_configuration_is_read_on_every_call(root: Path, tmp_path: Path) -> None:
    other = tmp_path.resolve() / "other"
    write(root, "a.txt")
    write(other, "b.txt")
    write(other, "c.txt")
    connector = FileShareConnector()
    assert len((await connector.discover(support.source(root))).items) == 1
    assert len((await connector.discover(support.source(other))).items) == 2
    with pytest.raises(ConfigError):
        await connector.discover(support.source(root, page_size=0))
    assert len((await connector.discover(support.source(root))).items) == 1


@pytest.mark.parametrize("root_value", ["/var/run", "/run", "/proc/self", "/etc"])
def test_system_directories(root_value: str) -> None:
    assert not config_policy.root_ok(root_value)


@pytest.mark.parametrize("root_value", ["/srv/share", "/variable", "/etcetera/x", "/home/u/s"])
def test_ordinary_directories(root_value: str) -> None:
    assert config_policy.root_ok(root_value)
