"""References: what a text points at, parsed without I/O (M09-3). Pure: reads nothing, fetches
nothing and decides no access. Parsed text is untrusted (spec D11)."""

from __future__ import annotations

from brain.references.errors import REFUSAL_REASONS, InvalidReference, ParseRefused
from brain.references.maven_refs import parse_pom
from brain.references.openapi_refs import parse_openapi
from brain.references.openapi_yaml import (
    MAX_OPENAPI_BYTES,
    MAX_OPENAPI_DEPTH,
    MAX_OPENAPI_NODES,
    MAX_SCALAR_CHARS,
)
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
from brain.references.scip_refs import (
    MAX_SCIP_BYTES,
    MAX_SCIP_DOCUMENTS,
    MAX_SCIP_OCCURRENCES,
    ScipIndex,
    parse_scip,
)
from brain.references.sql_refs import (
    MAX_SQL_BYTES,
    MAX_SQL_STATEMENTS,
    MAX_SQL_TOKENS,
    MAX_STATEMENT_NODES,
    parse_sql,
)
from brain.references.text_refs import parse_document

__all__ = [
    "DROP_REASONS",
    "MAX_ELEMENT_CHARS",
    "MAX_OPENAPI_BYTES",
    "MAX_OPENAPI_DEPTH",
    "MAX_OPENAPI_NODES",
    "MAX_POM_BYTES",
    "MAX_POM_DEPTH",
    "MAX_POM_ELEMENTS",
    "MAX_QUALIFIER_BYTES",
    "MAX_REFERENCES",
    "MAX_SCALAR_CHARS",
    "MAX_SCIP_BYTES",
    "MAX_SCIP_DOCUMENTS",
    "MAX_SCIP_OCCURRENCES",
    "MAX_SQL_BYTES",
    "MAX_SQL_STATEMENTS",
    "MAX_SQL_TOKENS",
    "MAX_STATEMENT_NODES",
    "REFERENCE_KINDS",
    "REFUSAL_REASONS",
    "TARGET_PREFIXES",
    "InvalidReference",
    "ParseRefused",
    "Parsed",
    "Reference",
    "ScipIndex",
    "parse_document",
    "parse_openapi",
    "parse_pom",
    "parse_scip",
    "parse_sql",
]
