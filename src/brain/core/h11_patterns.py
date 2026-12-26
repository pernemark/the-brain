"""Two patterns of h11 that need the square of a line's blanks, replaced by linear ones (M12-102).

h11 parses each request at the listeners (through uvicorn) and each answer that the platform fetches
(through httpcore). It matches a header or a trailer, and the line before a chunk, with a regular
expression, on the event loop. In h11 0.16.0 two of them try every way of dividing a run of blanks
when a byte behind the blanks refuses the line: a line of 60,000 blanks holds the process for
seconds, before any token is looked at.

- ``header_field_re``: the blanks after the colon may stand before the value or behind it.
- ``chunk_header_re``: what is behind the ``;`` may be the extension or the blanks at the end.

The two below accept the same, with the same groups. The value of a header never begins with a
blank, so the blanks before it are taken for good (``*+``). Behind a ``;`` the extension takes
everything up to the end of the line, which it did before; without one the blanks are taken for
good.

**It works by being imported:** ``import brain.core.h11_patterns  # noqa: F401`` stands in every
module that brings h11 into a process (rule ``h11-patterns`` of ``tests/test_architecture.py``).
h11 looks its patterns up by name at each line, so the import is enough. It takes over only when
h11 has the two texts that were looked at, and otherwise raises: no process runs without knowing
whether it is protected.

**When h11 is upgraded:** look at its two patterns. If they are linear, this module goes, with its
imports and the rule; if they only changed, look for the fault again and write the new texts here.
Only patterns are replaced here, never a function, and no other private name of a library.
"""

from __future__ import annotations

import re
from typing import Final

from h11 import _readers

KNOWN: Final[dict[str, bytes]] = {
    "header_field_re": (
        rb"(?P<field_name>[-!#$%&'*+.^_`|~0-9a-zA-Z]+):[ \t]*"
        rb"(?P<field_value>([^\x00\s]+(?:[ \t]+[^\x00\s]+)*)?)[ \t]*"
    ),
    "chunk_header_re": rb"(?P<chunk_size>([0-9A-Fa-f]){1,20})(?P<chunk_ext>;.*)?[ \t]*\r\n",
}
"""The two patterns of h11 0.16.0, which have no flags."""

LINEAR: Final[dict[str, re.Pattern[bytes]]] = {
    "header_field_re": re.compile(
        rb"(?P<field_name>[-!#$%&'*+.^_`|~0-9a-zA-Z]+):[ \t]*+"
        rb"(?P<field_value>([^\x00\s]+(?:[ \t]+[^\x00\s]+)*)?)[ \t]*"
    ),
    "chunk_header_re": re.compile(
        rb"(?P<chunk_size>([0-9A-Fa-f]){1,20})(?:(?P<chunk_ext>;.*)|[ \t]*+)\r\n"
    ),
}


def _to_replace() -> list[str]:
    """The names whose pattern is h11's own; raises for one that is neither h11's nor ours."""
    found: list[str] = []
    for name, linear in LINEAR.items():
        there = getattr(_readers, name, None)
        has = (getattr(there, "pattern", None), getattr(there, "flags", None))
        if has == (linear.pattern, linear.flags):
            continue
        if has != (KNOWN[name], 0):
            raise RuntimeError(
                f"h11._readers.{name} is not a pattern that was looked at, see docs/work/M12-102.md"
            )
        found.append(name)
    return found


for _name in _to_replace():  # both are looked at before one is replaced
    setattr(_readers, _name, LINEAR[_name])
