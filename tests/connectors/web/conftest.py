"""Fixtures of the web connector tests.

``generated_urls`` is the seeded URL generator of criterion 7, as a fixture so later items (M04-4:
the fetch layer must accept every URL this item admits) reuse the same inputs without importing
a test module. ``start`` gives the engine tests of M12-53 their source (``known_support``).
"""

import random
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest

from .known_support import Engine, Start, engine

SEED = 20261221
COUNT = 6000

SCHEMES = ["https", "http", "HTTPS", "Http", "https", "https", "ftp", "javascript", ""]
HOSTS = [
    "site.test",
    "Site.TEST",
    "SITE.test.",
    "docs.site.test",
    "bücher.test",
    "BÜCHER.test",
    "xn--bcher-kva.test",
    "XN--BCHER-KVA.TEST",
    "site\u3002test",
    "\uff53ite.test",
    "faß.test",
    "192.0.2.10",
    "192.0.2.010",
    "[2001:DB8::1]",
    "[2001:db8:0:0:0:0:0:1]",
    "[fe80::1%25eth0]",
    "127.1",
    "a_b.test",
    "a..test",
    "-a.test",
    "single",
    "x" * 64 + ".test",
    "xn--zz.test",
    "",
]
PORTS = ["", "", "", ":443", ":80", ":8080", ":0", ":0443", ":65536", ":", ":65535", ":+80"]
SEGMENTS = [
    "a",
    "B",
    "docs",
    "index.html",
    "x y",
    "%41",
    "%7e",
    "%2e",
    "%2E%2e",
    "%2f",
    "%2F",
    "%zz",
    "%",
    "%4",
    ".",
    "..",
    "...",
    "",
    "ä",
    "日本",
    "e\u0301",
    '"<>^`{|}[]',
    "!$&'()*+,;=:@",
    "a;b=1",
    "😀",
    "a" * 80,
]
PARAMS = [
    "a=1",
    "b=2",
    "a=3",
    "utm_source=x",
    "utm%5Fmedium=y",
    "sessionid=9",
    "id=7",
    "q=a+b c",
    "x",
    "",
    "p=%7e",
    "p=%2f",
    "k=v;w=1",
    "z[]=1",
    "ü=ö",
]
FRAGMENTS = ["", "", "#frag", "#", "#a/b?c", "#%zz"]
WRAPS = ["", "", "", "  ", "\n", "\t "]
SPECIAL = [
    "https://user:pw@site.test/",
    "https://@site.test/",
    "https://site.test/a\\b",
    "https://site.test/a\tb",
    "mailto:a@site.test",
    "data:text/html,x",
    "file:///etc/passwd",
    "https://site.test/\x00",
    "https://site.test/\ud800",
    "https:///x",
    "https:x",
    "//site.test/x",
    "/x",
    "?q=1",
    "",
    "https://site.test/" + "a" * 2100,
    "https://site.test/" + "%61" * 700,
    "https://site.test/" + "é" * 600,
]


def generate(count: int = COUNT, seed: int = SEED) -> list[str]:
    rng = random.Random(seed)
    urls = list(SPECIAL)
    while len(urls) < count:
        scheme = rng.choice(SCHEMES)
        host = rng.choice(HOSTS)
        path = "".join("/" + rng.choice(SEGMENTS) for _ in range(rng.randint(0, 6)))
        query = "&".join(rng.choice(PARAMS) for _ in range(rng.randint(0, 5)))
        query_part = ("?" + query) if rng.random() < 0.6 else ""
        base = f"{scheme}://{host}{rng.choice(PORTS)}{path}{query_part}{rng.choice(FRAGMENTS)}"
        urls.append(rng.choice(WRAPS) + base + rng.choice(WRAPS))
    return urls


@pytest.fixture(scope="session")
def generated_urls() -> list[str]:
    """At least 5000 URL texts, valid and invalid, from a fixed seed."""
    return generate()


@pytest.fixture
def start(migrated_database_url: str, monkeypatch: pytest.MonkeyPatch) -> Start:
    """``known_support.engine`` over the session's test database."""

    def build(*args: Any, **kwargs: Any) -> AbstractAsyncContextManager[Engine]:
        return engine(migrated_database_url, monkeypatch, *args, **kwargs)

    return build
