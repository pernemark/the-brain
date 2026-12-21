"""Percent escapes and the characters a path or query may hold (pure; RFC 3986 section 6.2.2).

``normalise_component(text, extra)`` gives the one normal form of a path or a query:

(a) every escape whose two characters are hex digits gets upper-case hex, and an escape of an
    unreserved character (``A-Z a-z 0-9 - . _ ~``) is decoded; an escape of any other byte stays
    encoded, so ``%2f`` is ``%2F`` and never ``/``; a ``%`` not followed by two hex digits is
    written ``%25``;
(b) every character that RFC 3986 does not allow there (``pchar``, plus ``/`` and, in a query,
    ``?``) is encoded as its UTF-8 bytes in upper-case hex. No Unicode normalisation is applied.

The function is idempotent. Case is kept.
"""

from __future__ import annotations

UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
SUB_DELIMS = frozenset("!$&'()*+,;=")
PATH_ALLOWED = UNRESERVED | SUB_DELIMS | frozenset(":@/")
QUERY_ALLOWED = PATH_ALLOWED | frozenset("?")
_HEX = frozenset("0123456789abcdefABCDEF")


def encode_char(char: str) -> str:
    """The upper-case ``%XX`` form of every UTF-8 byte of one character."""
    return "".join(f"%{byte:02X}" for byte in char.encode("utf-8"))


def normalise_component(text: str, allowed: frozenset[str]) -> str:
    """The normal form of a path (``PATH_ALLOWED``) or a query (``QUERY_ALLOWED``)."""
    out: list[str] = []
    i = 0
    size = len(text)
    while i < size:
        char = text[i]
        if char == "%":
            pair = text[i + 1 : i + 3]
            if len(pair) == 2 and pair[0] in _HEX and pair[1] in _HEX:
                decoded = chr(int(pair, 16))
                out.append(decoded if decoded in UNRESERVED else "%" + pair.upper())
                i += 3
                continue
            out.append("%25")
        elif char in allowed:
            out.append(char)
        else:
            out.append(encode_char(char))
        i += 1
    return "".join(out)
