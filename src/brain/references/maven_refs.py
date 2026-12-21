"""``parse_pom``: Maven references from the bytes of one ``pom.xml`` (M09-4, spec D10, D11).

A POM is parsed alone: no parent POM, repository or ``settings.xml`` is read. The artifact, the
parent, each dependency and managed dependency, and each module become references, anchored to
the lines of the element named. XML safety is in :mod:`brain.references.pom_xml`.
"""

from __future__ import annotations

from brain.extraction import LineAnchor
from brain.references.errors import InvalidReference
from brain.references.maven_policy import (
    coordinate,
    interpolate,
    module_path,
    valid_pom_path,
    version_qualifier,
)
from brain.references.pom_xml import Node, read_pom
from brain.references.reference import MAX_REFERENCES, Parsed, Reference


def _text(node: Node | None, name: str) -> Node | None:
    found = node.child(name) if node is not None else None
    return found if found is not None and found.text != "" else None


def _raw(node: Node | None, name: str) -> str | None:
    found = _text(node, name)
    return found.text if found is not None else None


class _Reader:
    """One POM: its raw values, the property lookup and the references found, with the order of
    the element each one is anchored to."""

    def __init__(self, root: Node, path: str) -> None:
        self.root = root
        self.path = path
        self.found: list[tuple[int, Reference]] = []
        self.dropped: dict[str, int] = {}
        parent = root.child("parent")
        self.values: dict[str, str] = {}
        for name in ("groupId", "artifactId", "version"):
            value = _raw(root, name)
            if value is None and name != "artifactId":
                value = _raw(parent, name)
            if value is not None:
                self.values[f"project.{name}"] = value
        for name in ("groupId", "version"):
            value = _raw(parent, name)
            if value is not None:
                self.values[f"project.parent.{name}"] = value
        properties = root.child("properties")
        for prop in properties.children if properties is not None else ():
            self.values.setdefault(prop.name, prop.text)

    def lookup(self, name: str) -> str | None:
        return self.values.get(name)

    def resolve(self, raw: str | None) -> tuple[str | None, bool]:
        """(value, unresolved): the interpolated text; ``unresolved`` when a ``${`` could not go."""
        if raw is None:
            return None, False
        value = interpolate(raw, self.lookup) if "${" in raw else raw
        return value, value is None

    def drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    def coordinates(self, group: str | None, artifact: str | None) -> str | None:
        """``group:artifact`` after interpolation, or ``None`` (the drop is counted)."""
        resolved = [self.resolve(group), self.resolve(artifact)]
        if any(unresolved for _, unresolved in resolved):
            self.drop("unresolved")
            return None
        g, a = coordinate(resolved[0][0]), coordinate(resolved[1][0])
        if g is None or a is None:
            self.drop("coordinates")
            return None
        return f"{g}:{a}"

    def qualifier(self, raw: str | None) -> str | None:
        if raw is None:
            return None
        value, _ = self.resolve(raw)
        result = version_qualifier(value)
        if result is None:
            self.drop("version")
        return result

    def add(self, kind: str, target: str, anchor: Node, qualifier: str | None) -> None:
        line = LineAnchor(anchor.first, max(anchor.first, anchor.last))
        self.found.append((anchor.order, Reference(kind, target, line, qualifier)))

    def dependencies(
        self, container: Node | None, kind: str, managed: dict[str, str | None]
    ) -> None:
        for dep in container.named("dependency") if container is not None else ():
            coords = self.coordinates(_raw(dep, "groupId"), _raw(dep, "artifactId"))
            if coords is None:
                continue
            raw = _raw(dep, "version")
            version = self.qualifier(raw) if raw is not None else managed.get(coords)
            self.add(kind, f"maven:{coords}", dep, version)

    def run(self) -> None:
        root = self.root
        parent = root.child("parent")
        artifact = _text(root, "artifactId")
        if artifact is not None:
            coords = self.coordinates(
                self.values.get("project.groupId"), self.values["project.artifactId"]
            )
            if coords is not None:
                version = self.qualifier(self.values.get("project.version"))
                self.add("maven_artifact", f"maven:{coords}", artifact, version)
        else:
            self.drop("coordinates")
        if parent is not None:
            coords = self.coordinates(_raw(parent, "groupId"), _raw(parent, "artifactId"))
            if coords is not None:
                version = self.qualifier(_raw(parent, "version"))
                self.add("maven_parent", f"maven:{coords}", parent, version)
        management = root.child("dependencyManagement")
        managed_node = management.child("dependencies") if management is not None else None
        managed: dict[str, str | None] = {}
        for dep in managed_node.named("dependency") if managed_node is not None else ():
            coords = self.coordinates(_raw(dep, "groupId"), _raw(dep, "artifactId"))
            raw = _raw(dep, "version")
            if coords is not None and raw is not None:
                value, _ = self.resolve(raw)
                if version_qualifier(value) is not None:
                    managed.setdefault(coords, value)
        # The managed list is read again below so a bad managed version is counted once.
        self.dependencies(managed_node, "maven_managed", {})
        self.dependencies(root.child("dependencies"), "maven_dependency", managed)
        modules = root.child("modules")
        for module in modules.named("module") if modules is not None else ():
            target = module_path(self.path, module.text) if module.text else None
            if target is None:
                self.drop("path")
                continue
            self.add("maven_module", f"path:{target}", module, None)


def parse_pom(data: bytes, *, path: str) -> Parsed:
    """References of one POM in document order, each distinct one once (M09-4 criteria 3 to 6).

    ``path`` is the repository-relative path of the POM (``services/api/pom.xml``); a bad one
    raises :class:`InvalidReference`. Refuses with :class:`ParseRefused`, and never with another
    exception type, any document that is too large, not XML, has a DTD, is not a POM, or is too
    deep or has too many elements.
    """
    if not valid_pom_path(path):
        raise InvalidReference("pom path is not valid")
    root = read_pom(data)
    reader = _Reader(root, path)
    reader.run()
    seen: dict[Reference, None] = {}
    truncated = False
    for _, ref in sorted(reader.found, key=lambda pair: pair[0]):
        if ref in seen:
            continue
        if len(seen) >= MAX_REFERENCES:
            truncated = True
            break
        seen[ref] = None
    return Parsed(tuple(seen), tuple(sorted(reader.dropped.items())), truncated)
