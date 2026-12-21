"""Kinds and reasons of SQL migrations (M09-6 criterion 1). Synthetic values only."""

from __future__ import annotations

import pytest

from brain.extraction import LineAnchor
from brain.references import (
    DROP_REASONS,
    REFERENCE_KINDS,
    REFUSAL_REASONS,
    TARGET_PREFIXES,
    InvalidReference,
    Parsed,
    ParseRefused,
    Reference,
)

SQL_KINDS = ["sql_table", "sql_column", "sql_foreign_key", "sql_table_use", "sql_column_use"]
A = LineAnchor(1, 1)


@pytest.mark.parametrize("kind", SQL_KINDS)
def test_sql_kind_prefix(kind: str) -> None:
    assert kind in REFERENCE_KINDS
    assert TARGET_PREFIXES[kind] == "sql:"
    assert Reference(kind, "sql:public.orders", A).target == "sql:public.orders"
    with pytest.raises(InvalidReference):
        Reference(kind, "path:public.orders", A)
    with pytest.raises(InvalidReference):
        Reference(kind, "sql:", A)


def test_sql_reasons() -> None:
    assert {"not_text", "not_sql", "too_many_tokens", "too_many_statements", "too_large"} <= (
        REFUSAL_REASONS
    )
    assert {"statement", "unsupported", "type", "invalid", "unresolved"} <= DROP_REASONS
    for reason in ("not_text", "not_sql", "too_many_tokens", "too_many_statements"):
        assert ParseRefused(reason).reason == reason
    Parsed((), (("statement", 1), ("type", 2), ("unsupported", 3)))


def test_full_sets_are_pinned() -> None:
    """A new kind or reason is a deliberate change: it fails here and is added by that item."""
    assert {
        "url",
        "relative_link",
        "wiki_link",
        "path",
        "issue_key",
        "github_issue",
        "maven_artifact",
        "maven_parent",
        "maven_dependency",
        "maven_managed",
        "maven_module",
        "openapi_operation",
        "openapi_component",
        "openapi_ref",
        *SQL_KINDS,
        "scip_definition",
        "scip_reference",
    } == REFERENCE_KINDS
    assert {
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
    } == REFUSAL_REASONS
    assert {
        "credentials",
        "scheme",
        "host",
        "too_long",
        "fragment_only",
        "invalid",
        "coordinates",
        "unresolved",
        "path",
        "version",
        "remote",
        "template",
        "operation_id",
        "statement",
        "unsupported",
        "type",
        "local",
        "symbol",
        "range",
    } == DROP_REASONS
