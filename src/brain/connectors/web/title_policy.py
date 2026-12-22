"""A page title as the contract may carry it (pure; criterion 11 of M04-4, rule 18).

``clean_title(raw)``: every run of whitespace (ASCII whitespace and Unicode ``Zs``, ``Zl`` and
``Zp``) becomes one space; NUL, the other C0 and C1 controls, DEL and every surrogate code point
are removed; the result is trimmed, normalised to NFC and cut to ``MAX_TITLE_BYTES`` UTF-8 bytes at
a character boundary. It must then pass ``connector_api.text_ok`` with that bound, else ``None``;
an empty result is ``None`` too.
"""

from __future__ import annotations

import unicodedata

from brain.core import connector_api

_ASCII_SPACE = frozenset(" \t\n\r\x0b\x0c")
_SPACE_CATEGORIES = frozenset({"Zs", "Zl", "Zp"})


def _kept(char: str) -> str:
    code = ord(char)
    if char in _ASCII_SPACE or unicodedata.category(char) in _SPACE_CATEGORIES:
        return " "
    if code < 0x20 or 0x7F <= code <= 0x9F or 0xD800 <= code <= 0xDFFF:
        return ""
    return char


def _cut(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def clean_title(raw: str) -> str | None:
    """The title the contract carries for ``raw``, or ``None`` (see the module docstring)."""
    if type(raw) is not str:
        raise connector_api.InvalidValue("raw must be a string")
    text = " ".join(part for part in "".join(_kept(char) for char in raw).split(" ") if part)
    bound = connector_api.MAX_TITLE_BYTES
    text = _cut(unicodedata.normalize("NFC", text), bound)
    text = _cut(unicodedata.normalize("NFC", text), bound).strip(" ")
    if text == "" or not connector_api.text_ok(text, bound):
        return None
    return text
