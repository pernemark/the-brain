"""The recorder's one way to the network (M11-2 decision 6): public addresses, no credential.

One request at a time with a pause; ``robots.txt`` and ``Retry-After`` are honoured; a redirect to
another host, an answer over the bound, a wait longer than the recorder will keep and a page that
asks whether the caller is a browser all end the run. No setting takes a credential, and nothing is
read from ``netrc`` or a git configuration. Answers are kept in a cache directory outside the
repository, so that a run that stopped can go on without asking again.
"""

from __future__ import annotations

import hashlib
import os
import ssl
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

CLIENT_NAME = "corpus-recorder"
MAX_BYTES = 16 * 1024 * 1024
MAX_WAIT = 120.0
MAX_REDIRECTS = 5
MAX_TRIES = 3
CHALLENGES = (b"cf_chl", b"Just a moment...", b"challenge-platform", b"awswaf")
# ``publications.europa.eu`` sends its ``robots.txt`` to this host; nothing else may cross hosts.
ROBOTS_ELSEWHERE = {"publications.europa.eu": "op.europa.eu"}


class Refused(Exception):
    """The recorder stops: the text says why and holds no content."""


@dataclass
class Fetcher:
    hosts: frozenset[str]
    cache: Path
    pause: float = 2.0
    max_bytes: int = MAX_BYTES
    scheme: str = "https"  # "http" only for the test's loopback server
    sleep: Callable[[float], None] = time.sleep
    client: httpx.Client | None = None
    _robots: dict[str, RobotFileParser] = field(default_factory=dict)
    _asked: bool = False

    def __post_init__(self) -> None:
        if self.client is None:
            proxy = os.environ.get("HTTPS_PROXY") if self.scheme == "https" else None
            context = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE"))
            self.client = httpx.Client(trust_env=False, proxy=proxy, verify=context, timeout=90)

    def get(self, url: str, headers: Mapping[str, str] | None = None) -> bytes:
        key = url + "\n" + "\n".join(f"{k}:{v}" for k, v in sorted((headers or {}).items()))
        kept = self.cache / hashlib.sha256(key.encode()).hexdigest()
        if kept.is_file():
            return kept.read_bytes()
        self._allowed(url)
        status, body = self._follow(url, dict(headers or {}), {self._host(url)})
        if status != 200:
            raise Refused(f"status {status} from {self._host(url)}")
        kept.write_bytes(body)
        return body

    def _host(self, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme != self.scheme or parts.username or parts.password:
            raise Refused("an address with another scheme or with a user")
        if parts.netloc not in self.hosts:
            raise Refused(f"host {parts.netloc} is not on the list")
        return parts.netloc

    def _allowed(self, url: str) -> None:
        host = self._host(url)
        if host not in self._robots:
            parser = RobotFileParser()
            crossing = {host, ROBOTS_ELSEWHERE.get(host, host)}
            status, body = self._follow(f"{self.scheme}://{host}/robots.txt", {}, crossing)
            if status == 200 and not body.lstrip().startswith(b"<"):
                parser.parse(body.decode("utf-8", "replace").splitlines())
            elif status in (200, 404):  # no robots file: an error page is not one
                parser.parse([])
            else:
                raise Refused(f"robots.txt of {host} answered {status}")
            self._robots[host] = parser
        if not self._robots[host].can_fetch(CLIENT_NAME, url):
            raise Refused(f"robots.txt of {host} disallows this address")

    def _follow(self, url: str, headers: dict[str, str], hosts: set[str]) -> tuple[int, bytes]:
        tries = redirects = 0
        while True:
            status, answer, body = self._once(url, headers)
            if any(mark in body[:4096] for mark in CHALLENGES) and status in (200, 202, 403, 503):
                raise Refused(f"{urlsplit(url).netloc} asks for a browser")
            if status == 202:
                raise Refused(f"{urlsplit(url).netloc} did not answer with the page")
            if status in (429, 503):
                tries += 1
                wait = self._wait(answer.get("retry-after"))
                if tries >= MAX_TRIES:
                    raise Refused(f"{urlsplit(url).netloc} stays busy")
                self.sleep(wait)
                continue
            if status not in (301, 302, 303, 307, 308):
                return status, body
            redirects += 1
            target = urlsplit(urljoin(url, answer.get("location", "")))
            if target.netloc not in hosts or redirects > MAX_REDIRECTS:
                raise Refused(f"redirect from {urlsplit(url).netloc} to another host, or too many")
            url = target._replace(scheme=self.scheme).geturl()  # never down to plain HTTP

    @staticmethod
    def _wait(given: str | None) -> float:
        if given is None:
            return 30.0
        if not given.isdigit() or float(given) > MAX_WAIT:
            raise Refused("told to wait longer than the recorder keeps")
        return float(given)

    def _once(self, url: str, headers: dict[str, str]) -> tuple[int, httpx.Headers, bytes]:
        assert self.client is not None
        if self._asked:
            self.sleep(self.pause)
        self._asked = True
        sent = {"User-Agent": CLIENT_NAME, **headers}
        with self.client.stream("GET", url, headers=sent, follow_redirects=False) as response:
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > self.max_bytes:
                    raise Refused("an answer over the bound")
            return response.status_code, response.headers, bytes(body)
