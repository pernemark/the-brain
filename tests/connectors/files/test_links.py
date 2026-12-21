"""Citation links (``docs/work/M04-6.md`` decision 4, criteria 2 and 15; rule 12)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from brain.connectors.files import links_policy, names_policy
from brain.core.connector_api import FetchedItem, ItemRef

BASE = "https://files.example.test/share/"


def _link(*names: str) -> str | None:
    return links_policy.link(BASE, tuple(names_policy.encode(name) for name in names))


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (("report.txt",), "report.txt"),
        (("a dir", "a file.txt"), "a%20dir/a%20file.txt"),
        (("50%",), "50%2525"),
        (("\u00e9t\u00e9.md",), "%C3%A9t%C3%A9.md"),
        (("..",), "%252E%252E"),
        (("x~y_z-1",), "x~y_z-1"),
    ],
)
def test_links(names: tuple[str, ...], expected: str) -> None:
    url = _link(*names)
    assert url == BASE + expected
    item = FetchedItem(
        ref=ItemRef("fid:1", "x"),
        source_revision="sha256:" + "0" * 64,
        content=b"",
        media_type="text/plain",
        title="x",
        path="x",
        canonical_url=url,
        owner=None,
        fetched_at=datetime.now(UTC),
    )
    assert item.canonical_url == url


def test_a_link_over_the_contract_bound_is_none() -> None:
    long = "a" * (2048 - len(BASE))
    assert links_policy.link(BASE, (long,)) == BASE + long
    assert links_policy.link(BASE, (long + "a",)) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://files.example.test/",
        "http://files.example.test/share/",
        "https://files.example.test:8443/a/b/",
        "http://127.0.0.1:8080/",
        "https://[::1]/x/",
        "https://files.example.test/a%20b/",
    ],
)
def test_base_urls_in_normal_form(url: str) -> None:
    assert links_policy.base_url_ok(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://user@files.example.test/",
        "https://files.example.test:443/",
        "http://files.example.test:80/",
        "https://files.example.test:0080/",
        "https://files.example.test:/",
        "https://files.example.test:65536/",
        "https://files.example.test/?q",
        "https://files.example.test/#f",
        "https://Files.example.test/",
        "HTTPS://files.example.test/",
        "file:///srv/share/",
        "ftp://files.example.test/",
        "https://files.example.test/share",
        "https://files.example.test",
        "https:///share/",
        "https://files.example.test/a b/",
        "https://files.example.test/a\tb/",
        "https://files.example.test/\u00e9/",
        "https://files.example.test/a%2fb/",
        "https://files.example.test/a/../",
        "https://files.example.test//",
        "//files.example.test/",
        "",
        1,
    ],
)
def test_base_urls_refused(url: object) -> None:
    assert not links_policy.base_url_ok(url)
