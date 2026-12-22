"""Errors of the references package. Every error carries fixed text only: never document text,
a target or a candidate (spec D11)."""

from __future__ import annotations

# The reasons a whole document is refused. M09-3 never refuses a document; M09-4 (POM files)
# adds the first, M09-5 (OpenAPI documents) the YAML and OpenAPI ones, M09-7 (SCIP) `not_protobuf`.
REFUSAL_REASONS: frozenset[str] = frozenset(
    {
        "too_large",
        "not_xml",
        "dtd",
        "not_a_pom",
        "too_deep",
        "too_many_elements",
        "not_yaml",
        "alias",
        "not_openapi",
        "duplicate_key",
        "not_text",
        "not_sql",
        "too_many_tokens",
        "too_many_statements",
        "not_protobuf",
    }
)


class InvalidReference(ValueError):
    """A reference, a parse result or an argument of the parser is not valid."""


class ParseRefused(Exception):
    """A parser refused a whole document. ``reason`` is in ``REFUSAL_REASONS``."""

    def __init__(self, reason: str) -> None:
        if type(reason) is not str or reason not in REFUSAL_REASONS:
            raise InvalidReference("refusal reason is not valid")
        super().__init__("the document was refused")
        self.reason = reason
