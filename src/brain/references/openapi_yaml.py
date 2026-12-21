"""OpenAPI bytes to a bounded tree of nodes with line numbers (M09-5, spec D11).

YAML and JSON from a repository are untrusted. The text is composed, never constructed: a
subclass of the pure-Python ``yaml.SafeLoader`` (never a ``C*`` loader, whose composer recurses
out of reach of the depth counter) overrides ``compose_node`` only, refusing an alias before the
aliased node is used and bounding depth, node count and scalar length while the document is read.
No constructor runs, so a tag is never acted on and no timestamp, big integer or merge key is
built. Every refusal is a :class:`ParseRefused` with fixed text: no byte of the input appears.
"""

from __future__ import annotations

from dataclasses import dataclass

import yaml

from brain.references.errors import ParseRefused
from brain.references.openapi_policy import json_form

MAX_OPENAPI_BYTES = 2_097_152
MAX_OPENAPI_DEPTH = 64
MAX_OPENAPI_NODES = 250_000
MAX_SCALAR_CHARS = 65_536
_LINE_BREAKS = ("\x85", "\u2028", "\u2029")
_UTF8_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True, slots=True)
class Node:
    """``kind`` is ``scalar``, ``map`` or ``seq``; lines are 1-based, ``last`` the last line the
    node's text occupies. A scalar has ``text``; a map ``pairs`` (duplicates kept); a seq
    ``items``."""

    kind: str
    first: int
    last: int
    text: str = ""
    pairs: tuple[tuple[Node, Node], ...] = ()
    items: tuple[Node, ...] = ()


class _Loader(yaml.SafeLoader):
    """Refuses aliases and bounds depth, nodes and scalar size while composing."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._open = 0
        self._count = 0

    def compose_node(self, parent: yaml.nodes.Node | None, index: object) -> yaml.nodes.Node | None:
        if self.check_event(yaml.events.AliasEvent):
            raise ParseRefused("alias")
        self._count += 1
        if self._count > MAX_OPENAPI_NODES:
            raise ParseRefused("too_many_elements")
        if self._open >= MAX_OPENAPI_DEPTH:
            raise ParseRefused("too_deep")
        self._open += 1
        try:
            node = super().compose_node(parent, index)  # type: ignore[arg-type]
        finally:
            self._open -= 1
        if isinstance(node, yaml.nodes.ScalarNode) and len(node.value) > MAX_SCALAR_CHARS:
            raise ParseRefused("too_large")
        return node


def _decode(data: bytes) -> str:
    try:
        if data[:2] == b"\xff\xfe":
            text = data[2:].decode("utf-16-le")
        elif data[:2] == b"\xfe\xff":
            text = data[2:].decode("utf-16-be")
        else:
            text = (data[3:] if data[:3] == _UTF8_BOM else data).decode("utf-8")
    except UnicodeDecodeError:
        raise ParseRefused("not_yaml") from None
    if any(char in text for char in _LINE_BREAKS) or text.strip() == "":
        raise ParseRefused("not_yaml")
    return text


def _last_line(node: yaml.nodes.Node, first: int) -> int:
    """The line a node ends on from its end mark: a mark at column 0 ends the previous line."""
    mark = node.end_mark
    line = mark.line + (0 if mark.column == 0 else 1)
    return max(line, first)


def _convert(node: yaml.nodes.Node, lines: list[str]) -> Node:
    first = node.start_mark.line + 1
    if isinstance(node, yaml.nodes.ScalarNode):
        last = _last_line(node, first)
        if node.style in ("|", ">"):  # a block scalar's end mark follows its trailing blank lines
            while last > first and lines[min(last, len(lines)) - 1].strip() == "":
                last -= 1
        return Node("scalar", first, last, text=node.value)
    if isinstance(node, yaml.nodes.MappingNode):
        pairs = tuple((_convert(key, lines), _convert(value, lines)) for key, value in node.value)
        last = pairs[-1][1].last if pairs and not node.flow_style else 0
        if node.flow_style or not pairs:
            last = _last_line(node, first)
        return Node("map", first, max(first, last), pairs=pairs)
    if isinstance(node, yaml.nodes.SequenceNode):
        items = tuple(_convert(item, lines) for item in node.value)
        last = items[-1].last if items and not node.flow_style else 0
        if node.flow_style or not items:
            last = _last_line(node, first)
        return Node("seq", first, max(first, last), items=items)
    raise ParseRefused("not_yaml")


def read_openapi(data: bytes) -> Node:
    """The node tree of one YAML or JSON document; raises :class:`ParseRefused` and nothing else
    for any input (M09-5 criterion 3)."""
    if type(data) is not bytes or len(data) > MAX_OPENAPI_BYTES:
        raise ParseRefused("too_large")
    text = json_form(_decode(data))
    if text is None:
        raise ParseRefused("not_yaml")
    loader: _Loader | None = None
    try:
        loader = _Loader(text)
        node = loader.get_single_node()
        if node is None:
            raise ParseRefused("not_yaml")
        return _convert(node, text.splitlines())
    except ParseRefused:
        raise
    except (yaml.YAMLError, ValueError, LookupError):
        raise ParseRefused("not_yaml") from None
    except RecursionError:
        raise ParseRefused("too_deep") from None
    finally:
        if loader is not None:
            loader.dispose()
