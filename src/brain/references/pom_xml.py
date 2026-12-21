"""POM bytes to a bounded tree of the elements Maven references need (M09-4, spec D11).

XML from a repository is untrusted. The parser is ``defusedxml.ElementTree.DefusedXMLParser`` with
the DTD, entity and external-reference switches written out, fed bytes (never a file name or a
URL), into a target that keeps only the paths in ``KEPT``. Depth, element count and the character
data of one element are bounded while parsing, so a hostile document stops early. Every refusal is
a :class:`ParseRefused` with fixed text: no byte of the input appears in it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import defusedxml
from defusedxml import ElementTree

from brain.references.errors import ParseRefused

MAX_POM_BYTES = 1_048_576
MAX_POM_DEPTH = 64
MAX_POM_ELEMENTS = 50_000
MAX_ELEMENT_CHARS = 65_536
POM_NAMESPACES = ("", "http://maven.apache.org/POM/4.0.0", "http://maven.apache.org/POM/4.1.0")
_XML_SPACE = " \t\r\n"
_LEAVES: tuple[tuple[str, ...], ...] = (
    ("project", "groupId"),
    ("project", "artifactId"),
    ("project", "version"),
    ("project", "packaging"),
    ("project", "parent", "groupId"),
    ("project", "parent", "artifactId"),
    ("project", "parent", "version"),
    ("project", "parent", "relativePath"),
    ("project", "modules", "module"),
    ("project", "dependencies", "dependency", "groupId"),
    ("project", "dependencies", "dependency", "artifactId"),
    ("project", "dependencies", "dependency", "version"),
    ("project", "dependencyManagement", "dependencies", "dependency", "groupId"),
    ("project", "dependencyManagement", "dependencies", "dependency", "artifactId"),
    ("project", "dependencyManagement", "dependencies", "dependency", "version"),
)
KEPT = frozenset(
    [
        *(leaf[:end] for leaf in _LEAVES for end in range(1, len(leaf) + 1)),
        ("project", "properties"),
    ]
)


def _kept(path: tuple[str, ...]) -> bool:
    return path in KEPT or (len(path) == 3 and path[:2] == ("project", "properties"))


@dataclass(slots=True)
class Node:
    """A kept element: local name, text, first and last line, order of its start tag."""

    name: str
    order: int
    first: int
    last: int = 0
    text: str = ""
    children: list[Node] = field(default_factory=list)

    def child(self, name: str) -> Node | None:
        return next((c for c in self.children if c.name == name), None)

    def named(self, name: str) -> list[Node]:
        return [c for c in self.children if c.name == name]


@dataclass(slots=True)
class _Frame:
    node: Node | None
    path: tuple[str, ...]
    chars: int = 0
    text: list[str] = field(default_factory=list)
    open: bool = True  # no child element seen yet: its character data is still the text


class _Target:
    """Builds the kept tree; ``parser`` is set to read the line of each tag."""

    def __init__(self) -> None:
        self.parser: ElementTree.DefusedXMLParser | None = None
        self.stack: list[_Frame] = []
        self.root: Node | None = None
        self.count = 0
        self.namespace = ""

    def _line(self) -> int:
        assert self.parser is not None
        return int(self.parser.parser.CurrentLineNumber)

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        self.count += 1
        if self.count > MAX_POM_ELEMENTS:
            raise ParseRefused("too_many_elements")
        if len(self.stack) >= MAX_POM_DEPTH:
            raise ParseRefused("too_deep")
        namespace, _, local = tag[1:].partition("}") if tag.startswith("{") else ("", "", tag)
        if self.stack:
            parent = self.stack[-1]
            parent.open = False
        frame = _Frame(None, ())
        if not self.stack:
            if local != "project" or namespace not in POM_NAMESPACES:
                raise ParseRefused("not_a_pom")
            self.namespace = namespace
            frame.path = ("project",)
            frame.node = self.root = Node("project", self.count, self._line())
        elif parent.node is not None and namespace == self.namespace:
            path = (*parent.path, local)
            if _kept(path):
                frame.path = path
                frame.node = Node(local, self.count, self._line())
                parent.node.children.append(frame.node)
        self.stack.append(frame)

    def data(self, text: str) -> None:
        frame = self.stack[-1]
        frame.chars += len(text)
        if frame.chars > MAX_ELEMENT_CHARS:
            raise ParseRefused("too_large")
        if frame.node is not None and frame.open:
            frame.text.append(text)

    def end(self, tag: str) -> None:
        frame = self.stack.pop()
        if frame.node is not None:
            frame.node.text = "".join(frame.text).strip(_XML_SPACE)
            frame.node.last = self._line()

    def close(self) -> Node | None:
        return self.root


def read_pom(data: bytes) -> Node:
    """The kept tree of a POM; raises :class:`ParseRefused` and nothing else for any input."""
    if type(data) is not bytes or len(data) > MAX_POM_BYTES:
        raise ParseRefused("too_large")
    target = _Target()
    parser = ElementTree.DefusedXMLParser(
        target=target, forbid_dtd=True, forbid_entities=True, forbid_external=True
    )
    target.parser = parser
    try:
        parser.feed(data)
        root = parser.close()
    except ParseRefused:
        raise
    except defusedxml.DTDForbidden:
        raise ParseRefused("dtd") from None
    except (ElementTree.ParseError, defusedxml.DefusedXmlException, ValueError, LookupError):
        raise ParseRefused("not_xml") from None
    if not isinstance(root, Node):
        raise ParseRefused("not_xml")
    return root
