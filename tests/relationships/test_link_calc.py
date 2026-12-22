"""M09-8 criterion 2: the kind map, the parser choice and the claim cut."""

from uuid import uuid4

import pytest

from brain.references import REFERENCE_KINDS
from brain.relationships import link_calc, vocabulary_policy
from tests.relationships.support import claim

_LINK = ("links_to", "link")
_ISSUE = ("mentions", "issue_key")


def test_the_map_covers_every_reference_kind() -> None:
    assert set(link_calc.KINDS) == set(REFERENCE_KINDS)
    for predicate, method in link_calc.KINDS.values():
        assert predicate in vocabulary_policy.PREDICATES
        assert method in vocabulary_policy.EXPLICIT_METHODS


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [
        (("url", "relative_link", "wiki_link", "path"), _LINK),
        (("issue_key", "github_issue"), _ISSUE),
        (("maven_artifact",), ("defines", "maven_pom")),
        (("maven_parent",), ("has_parent", "maven_pom")),
        (("maven_dependency",), ("depends_on", "maven_pom")),
        (("maven_managed",), ("manages", "maven_pom")),
        (("maven_module",), ("has_module", "maven_pom")),
        (("openapi_operation", "openapi_component"), ("defines", "openapi")),
        (("openapi_ref",), ("uses", "openapi")),
        (("sql_table", "sql_column"), ("defines", "sql_migration")),
        (("sql_foreign_key",), ("depends_on", "sql_migration")),
        (("sql_table_use", "sql_column_use"), ("uses", "sql_migration")),
        (("scip_definition",), ("defines", "scip")),
        (("scip_reference",), ("uses", "scip")),
    ],
)
def test_the_map_row_by_row(kinds: tuple[str, ...], expected: tuple[str, str]) -> None:
    for kind in kinds:
        assert link_calc.KINDS[kind] == expected


def test_scip_is_not_a_method_of_the_job() -> None:
    methods = {"link", "issue_key", "maven_pom", "openapi", "sql_migration"}
    assert methods == link_calc.LINK_METHODS


@pytest.mark.parametrize(
    ("location", "parser"),
    [
        ("pom.xml", "maven"),
        ("a/b/POM.XML", "maven"),
        ("api.yaml", "openapi"),
        ("api.yml", "openapi"),
        ("x.JSON", "openapi"),
        ("db/0001_init.sql", "sql"),
        ("pom.xml.bak", None),
        ("README.md", None),
        ("pom.xml/README", None),
    ],
)
def test_the_parser_choice(location: str, parser: str | None) -> None:
    assert link_calc.file_parser(location) == parser


def test_claims_are_distinct_and_cut_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vocabulary_policy, "MAX_CLAIMS", 2)
    subject = uuid4()
    one, two, three = (claim(subject, f"url:https://example.org/{n}") for n in range(3))
    assert link_calc.cut_claims([one, two, one]) == ((one, two), False)
    assert link_calc.cut_claims([one, one, two, three]) == ((one, two), True)
