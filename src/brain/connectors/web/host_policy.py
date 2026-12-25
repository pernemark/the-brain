"""Host and port normal form of a web URL (pure; no I/O, no name resolution).

The host is the part of the authority before the port. It is turned into one lower-case ASCII
form so that scope rules, de-duplication and identity always compare the same text:

- a bracketed IPv6 literal in its compressed lower-case form (no zone identifier, no IPvFuture);
- a canonical dotted-decimal IPv4 literal (nothing else that looks numeric: ``127.1``, octal,
  hex and integer forms, which a C resolver may read as numbers, are refused);
- otherwise a DNS name, converted by the standard library's ``idna`` codec (IDNA 2003 with
  nameprep, decision 6 of ``docs/work/M04-2.md``), one trailing dot removed, every label
  lower-cased and checked as letters, digits and hyphens.

The codec's time grows with the square of a label's length, and it refuses a long label only after
that. So text that comes from a page is measured before the codec sees it (``_fits_the_codec``,
decision 1 of ``docs/work/M12-90.md``). Only text outside ASCII of more than ``MAX_HOST_TEXT``
characters is refused by that alone; whatever else is refused there the codec refuses too.

Every function returns ``None`` for text it refuses and never raises for it, so no exception text
or context can hold the refused value. No address is classified here: whether a host may be
reached is the fetch layer's decision.
"""

from __future__ import annotations

import ipaddress
import re
from encodings import idna
from unicodedata import ucd_3_2_0  # the tables that the codec uses

MAX_HOST_LENGTH = 253
MAX_LABEL_LENGTH = 63
MAX_HOST_TEXT = 512  # characters of a host outside ASCII, as it stands in the address
MAX_NFKC_TEXT = 3 * MAX_HOST_TEXT  # of its NFKC form: one character can become 18
_MAX_PREPARED = MAX_HOST_LENGTH + 2  # each label and one more: the last label's, a final dot's
MAX_PORT = 65535
DEFAULT_PORTS = {"http": 80, "https": 443}
_LABEL_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
_IPV6_CHARS = frozenset("0123456789abcdefABCDEF:.")
_DIGITS = frozenset("0123456789")
_DOTS = re.compile("[.\u3002\uff0e\uff61]")  # where the codec cuts a name into labels


def split_authority(authority: str) -> tuple[str, str | None] | None:
    """The host text and the port text (``None`` when absent) of an authority without ``@``.

    The last ``:`` outside brackets separates the port. ``None`` for a bracket that does not
    close or is followed by anything but a port.
    """
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            return None
        rest = authority[end + 1 :]
        if rest == "":
            return authority[: end + 1], None
        if not rest.startswith(":"):
            return None
        return authority[: end + 1], rest[1:]
    host, colon, port = authority.rpartition(":")
    if colon:
        return host, port
    return authority, None


def normal_host(text: str) -> str | None:
    """The normal form of a host, or ``None`` when it is refused."""
    if text == "" or "%" in text:
        return None
    if text.startswith("["):
        return _ipv6(text)
    return _dns_or_ipv4(text)


def _ipv6(text: str) -> str | None:
    if not text.endswith("]"):
        return None
    inner = text[1:-1]
    if inner == "" or not set(inner) <= _IPV6_CHARS:
        return None
    try:
        address = ipaddress.IPv6Address(inner)
    except ValueError:
        return None
    return "[" + address.compressed.lower() + "]"


def _fits_the_codec(text: str) -> bool:
    """Whether the codec may have ``text``: measured from the cheapest question to the dearest, so
    that none of them is asked of text that would cost much."""
    if text.isascii():
        return len(text) <= MAX_HOST_LENGTH + 1  # and a final dot
    if len(text) > MAX_HOST_TEXT or len(_nfkc(text)) > MAX_NFKC_TEXT:
        return False
    total = 0
    try:
        for label in _DOTS.split(text):
            # The prepared form is measured, not the label: preparing removes and joins characters.
            # The codec's form of a label is never shorter than that, so neither is the name.
            length = len(idna.nameprep(label))
            total += length + 1
            if length > MAX_LABEL_LENGTH or total > _MAX_PREPARED:
                return False
    except UnicodeError:
        return False
    return True


def _nfkc(text: str) -> str:
    return ucd_3_2_0.normalize("NFKC", text)


def _encoded(text: str) -> str | None:
    """The codec's ASCII form of ``text``, or ``None`` when it is refused."""
    if not _fits_the_codec(text):
        return None
    try:
        return text.encode("idna").decode("ascii")
    except UnicodeError:
        return None


def _dns_or_ipv4(text: str) -> str | None:
    ascii_name = _encoded(text)
    if ascii_name is None:
        return None
    if ascii_name.endswith("."):
        ascii_name = ascii_name[:-1]
    if ascii_name == "" or len(ascii_name) > MAX_HOST_LENGTH:
        return None
    labels = ascii_name.lower().split(".")
    if not all(_label_ok(label) for label in labels):
        return None
    name = ".".join(labels)
    if labels[-1][0] in _DIGITS:
        return name if _canonical_ipv4(name) else None
    return name


def _label_ok(label: str) -> bool:
    if not 1 <= len(label) <= MAX_LABEL_LENGTH or not set(label) <= _LABEL_CHARS:
        return False
    if label.startswith("-") or label.endswith("-"):
        return False
    return not label.startswith("xn--") or _a_label_ok(label)


def _a_label_ok(label: str) -> bool:
    """An ``xn--`` label must decode, and its decoded form must encode back to the same label.

    What the codec encodes is in NFKC, so a decoded form that is not can never come back. It is
    refused first, because 57 bytes of address can decode to 50 characters that grow to 900."""
    try:
        decoded = label[4:].encode("ascii").decode("punycode")
    except UnicodeError:
        return False
    return _nfkc(decoded) == decoded and _encoded(decoded) == label


def _canonical_ipv4(text: str) -> bool:
    try:
        return str(ipaddress.IPv4Address(text)) == text
    except ValueError:
        return False


def is_ip_literal(host: str) -> bool:
    """True for a normal-form host that is an IP literal (bracketed IPv6 or dotted IPv4)."""
    return host.startswith("[") or host.rsplit(".", 1)[-1][:1] in _DIGITS


def label_count(host: str) -> int:
    return host.count(".") + 1


def parse_port(text: str) -> int | None:
    """A port from ASCII digits without sign or leading zero, 1 to 65535; ``None`` otherwise."""
    if not 1 <= len(text) <= 5 or not set(text) <= _DIGITS or text.startswith("0"):
        return None
    number = int(text)
    return number if number <= MAX_PORT else None
