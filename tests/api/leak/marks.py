"""What the hidden part would show if it leaked, and how an answer is searched for it (M10-6
criterion 2): a canary, an id or a digest, plain, in upper case, as hex, percent-encoded or in
base64. SYNTHETIC text only; the canaries are those of ``tests.search.leak.canaries``.
"""

from __future__ import annotations

import base64
from collections.abc import Iterable, Mapping
from functools import cache
from uuid import UUID

Mark = str | UUID


def _base64(data: bytes) -> set[str]:
    """The characters of ``data`` in base64 that do not depend on what stands beside it, at each
    of the three places it can begin, in both alphabets."""
    found = set()
    for pad in range(3):
        for encode in (base64.b64encode, base64.urlsafe_b64encode):
            text = encode(b"\0" * pad + data).decode().rstrip("=")
            first = (pad * 8 + 5) // 6
            last = (pad + len(data)) * 8 // 6
            found.add(text[first:last])
    return found


def _percent(data: bytes) -> str:
    return "".join(f"%{byte:02x}" for byte in data)


@cache
def forms(mark: Mark) -> tuple[frozenset[str], frozenset[str]]:
    """The forms to look for in any case, and those to look for as they are."""
    texts = [mark] if isinstance(mark, str) else [str(mark), mark.hex]
    data = [text.encode() for text in texts]
    data += [text.upper().encode() for text in texts]
    loose = {text.lower() for text in texts}
    loose |= {each.hex() for each in data} | {_percent(each) for each in data}
    loose |= {text.lower().replace("-", "%2d") for text in texts}
    if isinstance(mark, UUID):
        data.append(mark.bytes)
        loose.add(_percent(mark.bytes))
    return frozenset(loose), frozenset(form for each in data for form in _base64(each))


def leaks(text: str, marks: Iterable[Mark]) -> list[Mark]:
    """The ``marks`` that ``text`` holds in any form."""
    folded = text.lower()
    found = []
    for mark in marks:
        loose, exact = forms(mark)
        if any(form in folded for form in loose) or any(form in text for form in exact):
            found.append(mark)
    return found


def named(text: str, marks: Mapping[Mark, str]) -> list[str]:
    """The same, as the names of what leaked."""
    return sorted({f"{marks[mark]}: {mark}" for mark in leaks(text, marks)})
