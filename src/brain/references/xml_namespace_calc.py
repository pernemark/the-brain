"""Where the values of XML namespace declarations are (pure, linear time, M09-17).

A namespace name identifies and a schema location is a hint to a validator: a URL there is no
link. They are found by position in the text, not by an XML parser, because the text can be a part
of a file or an example in a Markdown page. ``schemaLocation`` without a prefix, as in
``xs:include``, names a document and is not one of them.
"""

from __future__ import annotations

import re
from bisect import bisect_right

MAX_VALUE = 8192
# The names are case-sensitive, as in XML. The lookbehind makes each one a whole attribute name.
_ATTRIBUTE = re.compile(
    r"(?<![\w.:-])"
    r"(?:xmlns(?::[\w.-]{1,100})?"
    r"|targetNamespace"
    r"|[\w.-]{1,100}:(?:schemaLocation|noNamespaceSchemaLocation))"
    r"""[ \t\r\n]{0,1024}=[ \t\r\n]{0,1024}(["'])"""
)

Spans = tuple[list[int], list[int]]


def namespace_spans(text: str) -> Spans:
    """Starts and ends of the quoted values, merged, in order. A value ends before the next quote
    of its kind; without one in ``MAX_VALUE`` characters the attribute is not recognised."""
    starts: list[int] = []
    ends: list[int] = []
    for match in _ATTRIBUTE.finditer(text):
        begin = match.end()
        end = text.find(match.group(1), begin, begin + MAX_VALUE + 1)
        if end < 0:
            continue
        if ends and begin <= ends[-1]:
            ends[-1] = max(ends[-1], end)
        else:
            starts.append(begin)
            ends.append(end)
    return starts, ends


def value_end(spans: Spans, at: int) -> int | None:
    """The end of the value that holds position ``at``, or ``None``."""
    starts, ends = spans
    index = bisect_right(starts, at) - 1
    return ends[index] if index >= 0 and at < ends[index] else None
