"""The pure rules of the link job (M09-8): kinds to predicates and methods, the choice of file
parser and the claim cut. No I/O."""

from __future__ import annotations

from collections.abc import Iterable
from types import MappingProxyType

from brain.relationships import vocabulary_policy as vocab
from brain.relationships.claims import Claim

_LINK = ("links_to", "link")
_ISSUE = ("mentions", "issue_key")
# Reference kind -> (predicate, method); covers ``REFERENCE_KINDS`` exactly.
KINDS = MappingProxyType(
    {
        "url": _LINK,
        "relative_link": _LINK,
        "wiki_link": _LINK,
        "path": _LINK,
        "issue_key": _ISSUE,
        "github_issue": _ISSUE,
        "maven_artifact": ("defines", "maven_pom"),
        "maven_parent": ("has_parent", "maven_pom"),
        "maven_dependency": ("depends_on", "maven_pom"),
        "maven_managed": ("manages", "maven_pom"),
        "maven_module": ("has_module", "maven_pom"),
        "openapi_operation": ("defines", "openapi"),
        "openapi_component": ("defines", "openapi"),
        "openapi_ref": ("uses", "openapi"),
        "sql_table": ("defines", "sql_migration"),
        "sql_column": ("defines", "sql_migration"),
        "sql_foreign_key": ("depends_on", "sql_migration"),
        "sql_table_use": ("uses", "sql_migration"),
        "sql_column_use": ("uses", "sql_migration"),
        "scip_definition": ("defines", "scip"),
        "scip_reference": ("uses", "scip"),
    }
)
# SCIP indexes are not read here (decision 3), so their evidence is never replaced.
LINK_METHODS = vocab.EXPLICIT_METHODS - {"scip"}


def file_parser(location: str) -> str | None:
    """``maven``, ``openapi``, ``sql`` or ``None``, from the last segment in lower case."""
    name = location.rsplit("/", 1)[-1].lower()
    if name == "pom.xml":
        return "maven"
    if name.endswith((".yaml", ".yml", ".json")):
        return "openapi"
    if name.endswith(".sql"):
        return "sql"
    return None


def cut_claims(claims: Iterable[Claim]) -> tuple[tuple[Claim, ...], bool]:
    """Each distinct claim once, in order, cut at ``MAX_CLAIMS``; whether any was cut."""
    unique = tuple(dict.fromkeys(claims))
    return unique[: vocab.MAX_CLAIMS], len(unique) > vocab.MAX_CLAIMS
