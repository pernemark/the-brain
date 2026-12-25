"""One place that the settings of a source name, and how a text becomes one (``docs/work/M13-28.md``
decision 3). Pure, no I/O. What the settings of each connector type name is
``settings_review_policy``.

Host and port are those that the connector asks the fetcher for. Only scheme and authority of an
address are taken apart: the text is cut at the first ``/``, ``?`` or ``#`` behind ``://``, so
nothing in a path can make an address vanish.
"""

from __future__ import annotations

import json
import re
import stringprep
from dataclasses import dataclass
from encodings import idna
from typing import Any, Final
from unicodedata import ucd_3_2_0

from brain.core import text_policy
from brain.core.connector_api import FetchRefused
from brain.core.fetch_policy import normal_host, parse_origin, split_authority

WEB: Final = "web"
CONFLUENCE: Final = "confluence"
JIRA: Final = "jira"
GITHUB: Final = "github"
FILES: Final = "files"
READ: Final = "read"  # the platform reads from there
LINK: Final = "link"  # shown to readers, never read from
MAX_WRITTEN: Final = 2_048
_ADDRESS: Final = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]*)", re.DOTALL)
REFUSED: Final = re.compile(r"[\x00-\x1f\x7f-\x9f\\]")
_WEB_TRIM: Final = " \t\n\x0c\r"  # what the web connector trims
_MAX_PATH_BYTES: Final = 4_096
_MAX_LABEL: Final = 63


@dataclass(frozen=True, repr=False)
class Address:
    """One place. Without ``scheme`` in a rule both schemes are meant, without ``port`` the usual
    port of each; an entry that is not ``understood`` has none of the four."""

    use: str
    written: str
    where: str
    understood: bool = True
    scheme: str | None = None
    host: str | None = None
    port: int | None = None
    subdomains: bool = False
    path: str | None = None
    count: int = 1

    def __repr__(self) -> str:
        return f"<Address {self.use} understood={self.understood}>"

    @property
    def origin(self) -> tuple[str | None, str | None, int | None, bool]:
        """What two addresses share when a credential goes to the same place for both."""
        return self.scheme, self.host, self.port, self.subdomains

    def as_dict(self) -> dict[str, Any]:
        return {
            "use": self.use,
            "understood": self.understood,
            "scheme": self.scheme,
            "host": self.host,
            "port": self.port,
            "subdomains": self.subdomains,
            "path": self.path,
            "written": self.written[:MAX_WRITTEN],
            "written_cut": len(self.written) > MAX_WRITTEN,
            "where": self.where,
            "count": self.count,
        }


def shown_text(value: object) -> str:
    """A value as a person sees it: text as it is, anything else as JSON."""
    if isinstance(value, str):
        return value
    return "" if value is None else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _length(label: str) -> int:
    """Of the label after nameprep, by its steps that change the text. What it does after them looks
    at each character of the result in Python, and one character can have become 18."""
    kept = (stringprep.map_table_b2(char) for char in label if not stringprep.in_table_b1(char))
    return len(ucd_3_2_0.normalize("NFKC", "".join(kept)))


def web_host(host: str) -> str:
    """As the web connector turns a host into ASCII: IDNA 2003, and one trailing dot goes.

    The codec looks at the length of a label only after punycode, whose time grows with the square
    of it and which never makes a label shorter. So a label that is too long is refused before."""
    if not text_policy.text_ok(host, text_policy.MAX_URL_BYTES):  # as the connector does
        raise FetchRefused("host")
    if host.startswith("["):
        return host
    try:
        for label in idna.dots.split(host):
            if not label.isascii() and _length(label) > _MAX_LABEL:
                raise FetchRefused("host")
        return host.encode("idna").decode("ascii").removesuffix(".")
    except UnicodeError:
        raise FetchRefused("host") from None


def parsed(connector_type: str, text: str) -> tuple[str, str, int]:
    """Scheme, host and port that the connector asks the fetcher for, or ``FetchRefused``."""
    web = connector_type == WEB
    if not text_policy.text_ok(text, text_policy.MAX_URL_BYTES):
        raise FetchRefused("url")
    trimmed = text.strip(_WEB_TRIM) if web else text
    found = _ADDRESS.match(trimmed)
    if found is None or REFUSED.search(trimmed):
        raise FetchRefused("url")
    scheme, authority = found[1].lower(), found[2]
    if connector_type in (CONFLUENCE, JIRA):  # their connectors read `:0443` as 443
        authority = re.sub(r":0+([1-9][0-9]*)$", r":\1", authority)
    if scheme not in ("http", "https"):
        raise FetchRefused("scheme")
    host, port = split_authority(authority, scheme)
    host = normal_host(web_host(host) if web else host)
    origin = parse_origin(f"{scheme}://{host}:{port}")
    return origin.scheme, origin.host, origin.port


def url(connector_type: str, value: object, where: str, use: str = READ) -> Address:
    written = shown_text(value)
    if isinstance(value, str):
        try:
            scheme, host, port = parsed(connector_type, value)
        except FetchRefused:
            pass
        else:
            return Address(use, written, where, scheme=scheme, host=host, port=port)
    return Address(use, written, where, understood=False)


def path_ok(value: object, *, absolute: bool) -> bool:
    """A path in its canonical form, without anything that a person would not see."""
    if not isinstance(value, str) or not text_policy.text_ok(value, _MAX_PATH_BYTES):
        return False
    segments = value.split("/")
    if absolute and segments.pop(0) != "":
        return False
    return not REFUSED.search(value) and not {"", ".", ".."} & set(segments)


def is_port(value: object) -> bool:
    return type(value) is int and 1 <= value <= 65_535
