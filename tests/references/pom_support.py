"""Synthetic POM text for the Maven tests (spec D12): ``org.example`` coordinates only."""

from __future__ import annotations

from brain.references import Parsed, Reference, parse_pom

NS = "http://maven.apache.org/POM/4.0.0"
PATH = "pom.xml"


def pom(body: str, *, ns: str | None = NS, root: str = "project") -> bytes:
    attr = f' xmlns="{ns}"' if ns else ""
    return f"<{root}{attr}>\n{body}\n</{root}>\n".encode()


def parse(body: str, path: str = PATH, **kwargs: object) -> Parsed:
    return parse_pom(pom(body, **kwargs), path=path)  # type: ignore[arg-type]


def summary(parsed: Parsed) -> list[tuple[str, str, str | None]]:
    return [(r.kind, r.target, r.qualifier) for r in parsed.references]


def by_kind(parsed: Parsed, kind: str) -> list[Reference]:
    return [r for r in parsed.references if r.kind == kind]
