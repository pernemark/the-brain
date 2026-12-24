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
# The group ``list`` matches for the schema locations, whose value is a list of URIs.
_ATTRIBUTE = re.compile(
    r"(?<![\w.:-])"
    r"(?:xmlns(?::[\w.-]{1,100})?"
    r"|targetNamespace"
    r"|(?P<list>[\w.-]{1,100}:(?:schemaLocation|noNamespaceSchemaLocation)))"
    r"""[ \t\r\n]{0,1024}=[ \t\r\n]{0,1024}(?P<quote>["'])"""
)
# A value with its closing quote, by (is a list, quote). No value holds ``<``, which XML forbids;
# a single URI holds no white space either (M12-42). Bounded, one class: linear.
_VALUES = {
    (is_list, quote): re.compile(f"[^{quote}<{space}]{{0,{MAX_VALUE}}}{quote}")
    for is_list, space in ((True, ""), (False, r" \t\r\n"))
    for quote in ('"', "'")
}

Spans = tuple[list[int], list[int]]


def namespace_spans(text: str) -> Spans:
    """Starts and ends of the quoted values, in order; they never overlap. A value ends before the
    next quote of its kind. Without one in ``MAX_VALUE`` characters, or with a character before it
    that the value cannot hold, the attribute is not recognised: so a quote that opens nothing, in
    prose or in a program, hides no link. The exception is a schema location: it may hold white
    space, so one without ``<`` before the next quote of its kind still hides the links there."""
    starts: list[int] = []
    ends: list[int] = []
    at = 0
    while match := _ATTRIBUTE.search(text, at):
        begin = at = match.end()
        value = _VALUES[match.group("list") is not None, match.group("quote")].match(text, begin)
        if value is None:
            continue
        starts.append(begin)
        ends.append(value.end() - 1)
        at = value.end()  # nothing inside a value is another declaration
    return starts, ends


def value_end(spans: Spans, at: int) -> int | None:
    """The end of the value that holds position ``at``, or ``None``."""
    starts, ends = spans
    index = bisect_right(starts, at) - 1
    return ends[index] if index >= 0 and at < ends[index] else None
