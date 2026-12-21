"""``parse_openapi``: references from the bytes of one OpenAPI or Swagger document (M09-5, D10).

A document is parsed alone (decision 2): no ``$ref`` target is read or fetched. Operations under
``paths``, the entries of ``components`` (Swagger 2.0 roots) and every ``$ref`` become references,
anchored to the lines of the key that starts them. YAML safety is in :mod:`openapi_yaml`.
"""

from __future__ import annotations

from brain.extraction import LineAnchor
from brain.references.errors import InvalidReference, ParseRefused
from brain.references.openapi_policy import (
    METHODS,
    OPENAPI_COMPONENT_TYPES,
    SWAGGER_ROOTS,
    component_name,
    is_openapi_version,
    operation_id,
    path_template,
    ref_target,
)
from brain.references.openapi_yaml import Node, read_openapi
from brain.references.reference import MAX_REFERENCES, Parsed, Reference
from brain.references.repo_path_policy import valid_repo_path

_SKIPPED = frozenset({"example", "default", "enum", "const"})
_NAMES = frozenset({"properties", "patternProperties", "responses"})
_EXAMPLE_OBJECT = "example_object"


def _scalar(node: Node, name: str) -> str | None:
    for key, value in node.pairs:
        if key.kind == "scalar" and key.text == name and value.kind == "scalar":
            return value.text
    return None


def _skipped(name: str, kind: str) -> bool:
    """Literal data and extensions (a ``$ref`` key of a non-scalar value is a property name)."""
    literal = name == "$ref" or name in _SKIPPED or name.startswith("x-")
    return literal or (kind == _EXAMPLE_OBJECT and name == "value")


def _refuse_duplicates(node: Node) -> None:
    seen: set[str] = set()
    for key, _ in node.pairs:
        if key.kind == "scalar":
            if key.text in seen:
                raise ParseRefused("duplicate_key")
            seen.add(key.text)


class _Walker:
    """Walks the tree in document order; ``kind`` of a mapping is ``plain``, ``names`` (its keys
    are names, not keywords) or ``example_object``."""

    def __init__(self, path: str, *, swagger: bool) -> None:
        self.path = path
        self.swagger = swagger
        self.found: dict[Reference, None] = {}
        self.dropped: dict[str, int] = {}
        self.truncated = False

    def drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    def add(self, kind: str, target: str, key: Node, value: Node, qualifier: str | None) -> None:
        if self.truncated:
            return
        ref = Reference(kind, target, LineAnchor(key.first, max(key.first, value.last)), qualifier)
        if ref in self.found:
            return
        if len(self.found) >= MAX_REFERENCES:
            self.truncated = True
            return
        self.found[ref] = None

    def ref(self, key: Node, value: Node, under_id: bool) -> None:
        rest, reason = ref_target(value.text, self.path)
        if rest is None:
            self.drop(reason or "invalid")
        elif under_id and reason is None:
            self.drop("unresolved")
        else:
            self.add("openapi_ref", "openapi:" + rest, key, value, None)

    def visit(self, node: Node, kind: str, under_id: bool) -> None:
        if node.kind == "seq":
            for item in node.items:
                self.visit(item, "plain", under_id)
        elif node.kind == "map":
            self.mapping(node, kind, under_id or _scalar(node, "$id") is not None)

    def mapping(self, node: Node, kind: str, under_id: bool) -> None:
        _refuse_duplicates(node)
        for key, value in node.pairs:
            if key.kind != "scalar":
                continue
            name = key.text
            if kind == "names":
                self.visit(value, "plain", under_id)
                continue
            if name == "$ref" and value.kind == "scalar":
                self.ref(key, value, under_id)
            elif _skipped(name, kind):
                continue
            elif name in _NAMES:
                self.visit(value, "names", under_id)
            elif name == "examples" and not self.swagger:
                self.examples(value, under_id)
            elif name != "examples":
                self.visit(value, "plain", under_id)

    def examples(self, node: Node, under_id: bool) -> None:
        if node.kind != "map":
            return  # a sequence of literal examples (JSON Schema ``examples``)
        _refuse_duplicates(node)
        for _, value in node.pairs:
            if value.kind == "map":
                self.mapping(value, _EXAMPLE_OBJECT, under_id or _scalar(value, "$id") is not None)

    def path_item(self, template: str | None, node: Node) -> None:
        if template is None:
            self.drop("template")
        if node.kind != "map":
            return
        _refuse_duplicates(node)
        under_id = _scalar(node, "$id") is not None
        for key, value in node.pairs:
            if key.kind != "scalar":
                continue
            name = key.text
            if name == "$ref" and value.kind == "scalar":
                self.ref(key, value, under_id)
            elif name == "$ref" or name.startswith("x-"):
                continue
            else:
                if name in METHODS and template is not None:
                    self.operation(template, key, value)
                self.visit(value, "plain", under_id)

    def operation(self, template: str, key: Node, value: Node) -> None:
        if value.kind != "map":
            self.drop("invalid")
            return
        op_id = operation_id(_scalar(value, "operationId"))
        if op_id is None:
            self.drop("operation_id")
        self.add("openapi_operation", f"api:{key.text.upper()} {template}", key, value, op_id)

    def paths(self, node: Node) -> None:
        if node.kind != "map":
            return
        _refuse_duplicates(node)
        for key, value in node.pairs:
            if key.kind == "scalar" and not key.text.startswith("x-"):
                self.path_item(path_template(key.text), value)

    def entries(self, node: Node, pointer: str, *, examples: bool) -> None:
        if node.kind != "map":
            return
        _refuse_duplicates(node)
        for key, value in node.pairs:
            if key.kind != "scalar":
                continue
            if not component_name(key.text):
                self.drop("invalid")
                continue
            target = f"openapi:{self.path}#{pointer}/{key.text}"
            self.add("openapi_component", target, key, value, None)
            if examples and value.kind == "map":
                self.mapping(value, _EXAMPLE_OBJECT, _scalar(value, "$id") is not None)
            else:
                self.visit(value, "plain", False)

    def components(self, node: Node) -> None:
        if node.kind != "map":
            return
        _refuse_duplicates(node)
        for key, value in node.pairs:
            if key.kind != "scalar" or key.text.startswith("x-"):
                continue
            if key.text in OPENAPI_COMPONENT_TYPES:
                self.entries(value, f"/components/{key.text}", examples=key.text == "examples")
            else:
                self.visit(value, "plain", False)

    def root(self, node: Node) -> None:
        _refuse_duplicates(node)
        for key, value in node.pairs:
            if key.kind != "scalar" or key.text.startswith("x-"):
                continue
            name = key.text
            if name == "paths":
                self.paths(value)
            elif name == "components" and not self.swagger:
                self.components(value)
            elif self.swagger and name in SWAGGER_ROOTS:
                self.entries(value, f"/{name}", examples=False)
            elif name == "webhooks":
                self.visit(value, "names", False)
            else:
                self.visit(value, "plain", False)


def parse_openapi(data: bytes, *, path: str) -> Parsed:
    """References of one OpenAPI 3.x or Swagger 2.0 document in document order, each distinct
    one once (M09-5 criterion 6).

    ``path`` is the repository-relative path of the document (``services/api/openapi.yaml``); a
    bad one raises :class:`InvalidReference`. Refuses with :class:`ParseRefused`, and never with
    another exception type, any document that is too large, not YAML or JSON, has an alias, is
    too deep or has too many nodes, is not an OpenAPI document or repeats a key.
    """
    if not valid_repo_path(path):
        raise InvalidReference("openapi path is not valid")
    root = read_openapi(data)
    if root.kind != "map":
        raise ParseRefused("not_openapi")
    openapi, swagger = _scalar(root, "openapi"), _scalar(root, "swagger")
    if not is_openapi_version(openapi, swagger):
        raise ParseRefused("not_openapi")
    walker = _Walker(path, swagger=swagger is not None)
    walker.root(root)
    return Parsed(tuple(walker.found), tuple(sorted(walker.dropped.items())), walker.truncated)
