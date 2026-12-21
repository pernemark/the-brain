"""References: what a text points at, parsed without I/O (M09-3). Pure: reads nothing, fetches
nothing and decides no access. Parsed text is untrusted (spec D11)."""

from __future__ import annotations

from brain.references.errors import REFUSAL_REASONS, InvalidReference, ParseRefused
from brain.references.maven_refs import parse_pom
from brain.references.pom_xml import (
    MAX_ELEMENT_CHARS,
    MAX_POM_BYTES,
    MAX_POM_DEPTH,
    MAX_POM_ELEMENTS,
)
from brain.references.reference import (
    DROP_REASONS,
    MAX_QUALIFIER_BYTES,
    MAX_REFERENCES,
    REFERENCE_KINDS,
    TARGET_PREFIXES,
    Parsed,
    Reference,
)
from brain.references.text_refs import parse_document

__all__ = [
    "DROP_REASONS",
    "MAX_ELEMENT_CHARS",
    "MAX_POM_BYTES",
    "MAX_POM_DEPTH",
    "MAX_POM_ELEMENTS",
    "MAX_QUALIFIER_BYTES",
    "MAX_REFERENCES",
    "REFERENCE_KINDS",
    "REFUSAL_REASONS",
    "TARGET_PREFIXES",
    "InvalidReference",
    "ParseRefused",
    "Parsed",
    "Reference",
    "parse_document",
    "parse_pom",
]
