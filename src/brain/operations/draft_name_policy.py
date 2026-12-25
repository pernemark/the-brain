"""The name of a new source that a client adds (``docs/work/M13-17.md``, amendment 7). Pure, no I/O.

A name in which something cannot be seen looks in a list like the name of another source, and a
person who removes drafts could remove the wrong one, for good. So over the door ``mcp`` such a name
is refused for a new source. In the console and with the commands a person chooses the name, and a
source that has such a name already stays usable.

What is left: letters of different scripts that look alike, upper and lower case, and long names
that differ in one place. A rule for these would refuse honest names.
"""

from __future__ import annotations

import unicodedata
from typing import Final

from brain.operations.onboard_source import INVALID, Refused

_UNSEEN: Final = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})
# A letter, a mark or a symbol by its category, and it shows nothing.
_SHOWS_NOTHING: Final = frozenset(
    chr(code)
    for first, last in (
        (0x034F, 0x034F),
        (0x115F, 0x1160),
        (0x17B4, 0x17B5),
        (0x180B, 0x180F),
        (0x2800, 0x2800),
        (0x3164, 0x3164),
        (0xFE00, 0xFE0F),
        (0xFFA0, 0xFFA0),
        (0xE0100, 0xE01EF),
    )
    for code in range(first, last + 1)
)
_TEXT: Final = (
    "`name` must show everything in it: no control, format or unassigned character, none that "
    "shows nothing, only single blanks between words, and composed letters (NFC)"
)


def seen_whole(name: str) -> bool:
    """True when a person who sees ``name`` can tell it from every other one that this accepts."""
    return (
        not any(
            char in _SHOWS_NOTHING or (char != " " and unicodedata.category(char) in _UNSEEN)
            for char in name
        )
        and name == name.strip(" ")
        and "  " not in name
        and unicodedata.is_normalized("NFC", name)
    )


def check_new_name(name: str) -> None:
    """:class:`Refused` unless a client may add a source with this name. The text never holds it."""
    if not seen_whole(name):
        raise Refused(INVALID, _TEXT, field="name")
