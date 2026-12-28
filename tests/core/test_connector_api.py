"""``brain.core.connector_api`` value types and evidence (M02-2 criteria 1 to 3 and 5, amendments 3
and 6). Fail closed: no default turns missing evidence into access. Synthetic values only."""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, get_type_hints

import pytest

from brain.core import connector_api as api
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    ContractViolation,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    InvalidPrincipal,
    InvalidValue,
    ItemDenied,
    ItemGone,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    check_namespaces,
)

CORE = Path(__file__).resolve().parents[2] / "src" / "brain" / "core"
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
SENTINEL = "fake:group/sentinel-principal-91d2"


def fetched(**overrides: Any) -> FetchedItem:
    fields: dict[str, Any] = {
        "ref": ItemRef("a", "docs/a.md", "rev-1"),
        "source_revision": "rev-1",
        "content": b"synthetic content",
        "media_type": "text/plain",
        "title": "a",
        "path": "docs/a.md",
        "canonical_url": "https://example.invalid/items/a",
        "owner": None,
        "fetched_at": NOW,
    }
    fields.update(overrides)
    return FetchedItem(**fields)


# --- criterion 2: FetchedItem ------------------------------------------------------------------


def test_content_hash_is_the_sha256_of_the_content() -> None:
    item = fetched()
    assert item.content_hash == hashlib.sha256(b"synthetic content").hexdigest()


def test_content_hash_cannot_be_supplied() -> None:
    with pytest.raises(TypeError):
        fetched(content_hash="0" * 64)
    with pytest.raises(ValueError, match="init=False"):
        dataclasses.replace(fetched(), content_hash="0" * 64)


def test_replace_recomputes_the_content_hash() -> None:
    item = dataclasses.replace(fetched(), content=b"other")
    assert item.content_hash == hashlib.sha256(b"other").hexdigest()


def test_untrusted_is_always_true_and_cannot_be_set() -> None:
    item = fetched()
    assert item.untrusted is True
    with pytest.raises(TypeError):
        fetched(untrusted=False)
    with pytest.raises((AttributeError, dataclasses.FrozenInstanceError)):
        item.untrusted = False  # type: ignore[misc,assignment]
    with pytest.raises(AttributeError):
        object.__setattr__(item, "untrusted", False)
    with pytest.raises(TypeError):
        dataclasses.replace(item, untrusted=False)  # type: ignore[call-arg]
    assert item.untrusted is True
    assert "untrusted" not in {f.name for f in dataclasses.fields(FetchedItem)}


def test_fetched_content_is_not_in_the_repr() -> None:
    assert "synthetic content" not in repr(fetched())


@pytest.mark.parametrize(
    "overrides",
    [
        {"fetched_at": datetime(2026, 1, 1)},
        {"source_revision": ""},
        {"source_revision": "  "},
        {"content": "text, not bytes"},
        {"content": bytearray(b"x")},
        {"media_type": ""},
        {"path": ""},
        {"canonical_url": ""},
        {"owner": ""},
        {"ref": "a"},
        {"title": None},
    ],
)
def test_invalid_fetched_items_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(InvalidValue):
        fetched(**overrides)


# --- criterion 2 and amendment 3: changes, discovery ---------------------------------------------


@pytest.mark.parametrize("kind", ["added", "changed", "renamed"])
def test_a_change_other_than_deleted_needs_a_path_and_a_revision(kind: Any) -> None:
    Change(kind, "a", "k1", "docs/a.md", "rev-1")
    with pytest.raises(InvalidValue):
        Change(kind, "a", "k1", None, "rev-1")
    with pytest.raises(InvalidValue):
        Change(kind, "a", "k1", "docs/a.md", None)


def test_a_deletion_needs_neither_path_nor_revision() -> None:
    change = Change("deleted", "a", "k1")
    assert change.ref == ItemRef("a")


@pytest.mark.parametrize(
    "args",
    [("moved", "a", "k1", "p", "r"), ("added", "", "k1", "p", "r"), ("added", "a", " ", "p", "r")],
)
def test_invalid_changes_are_refused(args: tuple[Any, ...]) -> None:
    with pytest.raises(InvalidValue):
        Change(*args)


def test_a_change_gives_the_ref_to_fetch() -> None:
    assert Change("renamed", "a", "k", "new.md", "r2").ref == ItemRef("a", "new.md", "r2")


def test_a_skipped_item_needs_a_reason() -> None:
    with pytest.raises(InvalidValue):
        DiscoveredItem(ItemRef("a", "a.md"), None, "skipped")
    item = DiscoveredItem(ItemRef("a", "p.md", "r1"), None, "skipped", "too large")
    assert (item.path, item.source_revision) == ("p.md", "r1")
    with pytest.raises(InvalidValue):
        DiscoveredItem(ItemRef("a", "a.md"), None, "maybe")  # type: ignore[arg-type]


def test_discovery_items_must_name_a_discovered_collection() -> None:
    collection = DiscoveredCollection("c1", "Docs")
    Discovery([collection], [DiscoveredItem(ItemRef("a", "a.md"), "c1", "available")])
    with pytest.raises(InvalidValue):
        Discovery([collection], [DiscoveredItem(ItemRef("a", "a.md"), "c2", "available")])


def test_a_discovered_item_needs_a_path_but_not_a_revision() -> None:
    """Architect blocking 2: the engine never invents a path, and ``assets.path`` is NOT NULL."""
    for status, reason in (("available", None), ("skipped", "robots")):
        with pytest.raises(InvalidValue):
            DiscoveredItem(ItemRef("a"), None, status, reason)  # type: ignore[arg-type]
        item = DiscoveredItem(ItemRef("a", "a.md"), None, status, reason)  # type: ignore[arg-type]
        assert item.source_revision is None


def test_a_change_carries_its_collection() -> None:
    """Architect blocking 1: ``Change`` is the carrier of the collection in a sync."""
    assert Change("added", "a", "k", "a.md", "r1", collection_id="c1").collection_id == "c1"
    assert Change("added", "a", "k", "a.md", "r1").collection_id is None
    for bad in ("", " ", 42):
        with pytest.raises(InvalidValue):
            Change("added", "a", "k", "a.md", "r1", collection_id=bad)  # type: ignore[arg-type]
    assert "collection_id" not in {f.name for f in dataclasses.fields(FetchedItem)}


BAD_PATHS = [
    "/etc/passwd",
    "../secret",
    "docs/../../x",
    "docs/./a.md",
    "docs//a.md",
    "docs/",
    "a\x00b",
    "a\nb",
    "a\u202eb",
    "x" * 4097,
]


@pytest.mark.parametrize("bad", BAD_PATHS)
def test_paths_are_relative_and_normalised(bad: str) -> None:
    with pytest.raises(InvalidValue):
        ItemRef("a", bad)
    with pytest.raises(InvalidValue):
        Change("added", "a", "k", bad, "r1")
    with pytest.raises(InvalidValue):
        fetched(path=bad)
    with pytest.raises(InvalidValue):
        DiscoveredItem(ItemRef("a", bad), None, "available")


@pytest.mark.parametrize("good", ["a.md", "docs/a b.md", "wiki/Page?id=3", "x" * 4096, "\u00e5/b"])
def test_ordinary_paths_pass(good: str) -> None:
    assert ItemRef("a", good).path == good


@pytest.mark.parametrize(
    "bad",
    [
        "javascript:alert(1)",
        "file:///etc/passwd",
        "data:text/html,x",
        "ftp://example.invalid/a",
        "//example.invalid/a",
        "/items/a",
        "https://",
        "https:///a",
        "https://user:pw@example.invalid/a",
        "https://example.invalid/a b",
        "https://example.invalid/a\nb",
        "https://example.invalid/\u2028",
        "https://example.invalid/" + "x" * 2048,
        "https://[::1/a",
    ],
)
def test_canonical_urls_are_absolute_http_links(bad: str) -> None:
    with pytest.raises(InvalidValue):
        fetched(canonical_url=bad)


@pytest.mark.parametrize(
    "good", ["https://example.invalid/items/a", "http://example.invalid:8080/a?b=c#d"]
)
def test_http_links_pass(good: str) -> None:
    assert fetched(canonical_url=good).canonical_url == good


class Sneaky(datetime):
    """A datetime that claims to be in the past whatever it holds."""

    def __gt__(self, other: object) -> bool:
        return False

    def __ge__(self, other: object) -> bool:
        return False


def test_a_datetime_subclass_is_refused_everywhere() -> None:
    """Security 1: a subclass could pass a future ``read_at`` past the comparison."""
    future = Sneaky(2999, 1, 1, tzinfo=UTC)
    with pytest.raises(InvalidValue):
        PermissionEvidence(["public"], future)
    with pytest.raises(InvalidValue):
        fetched(fetched_at=Sneaky(2026, 1, 1, tzinfo=UTC))


def test_sequences_are_stored_as_tuples_and_type_checked() -> None:
    batch = ChangeBatch([Change("deleted", "a", "k")], Checkpoint("1"), True)
    assert isinstance(batch.changes, tuple)
    with pytest.raises(InvalidValue):
        ChangeBatch(["not a change"], Checkpoint("1"), True)  # type: ignore[list-item]
    with pytest.raises(InvalidValue):
        ChangeBatch([], "1", True)  # type: ignore[arg-type]
    with pytest.raises(InvalidValue):
        ChangeBatch([], Checkpoint("1"), 1)  # type: ignore[arg-type]
    with pytest.raises(InvalidValue):
        Checkpoint("")


def test_value_types_are_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        ItemRef("a").external_id = "b"  # type: ignore[misc]


# --- criteria 3 and 5: errors and evidence -------------------------------------------------------


def test_errors_are_connector_errors() -> None:
    for error in (ItemDenied, ItemGone, PermissionUnknown, ContractViolation):
        assert issubclass(error, ConnectorError)
    assert not issubclass(InvalidValue, ConnectorError)


def test_evidence_parses_and_holds_principals() -> None:
    evidence = PermissionEvidence(["public", "fake:group/a", Principal("fake:group/b")], NOW)
    assert evidence.principal_strings() == ["fake:group/a", "fake:group/b", "public"]
    assert all(type(p) is Principal for p in evidence.principals)


def test_evidence_with_no_principals_means_nobody_not_everybody() -> None:
    evidence = PermissionEvidence([], NOW)
    assert evidence.principals == frozenset()
    assert not any(p.is_public for p in evidence.principals)


@pytest.mark.parametrize(
    "principals",
    [
        [""],
        [" "],
        ["PUBLIC"],
        ["\u0440ublic"],
        ["fake:group/x,public"],
        ["fake:group/a b"],
        [SENTINEL, "fake:group/\ud800"],
        [None],
        [b"public"],
    ],
)
def test_evidence_refuses_invalid_principals(principals: list[Any]) -> None:
    with pytest.raises(InvalidPrincipal) as info:
        PermissionEvidence(principals, NOW)
    assert SENTINEL not in str(info.value)


@pytest.mark.parametrize("principal", ["service:indexer/x", "user:id/x", "user:email/a"])
def test_evidence_refuses_reserved_namespaces(principal: str) -> None:
    with pytest.raises(InvalidPrincipal):
        PermissionEvidence([principal], NOW)


@pytest.mark.parametrize("principals", ["public", b"public", 42, None])
def test_evidence_refuses_a_bare_string_or_non_collection(principals: Any) -> None:
    with pytest.raises(InvalidValue):
        PermissionEvidence(principals, NOW)


# Each value is built when the test runs: a future time computed at collection can be in the
# past by the time a long suite reaches the test.
@pytest.mark.parametrize(
    "make_read_at",
    [
        lambda: datetime(2026, 1, 1),
        lambda: datetime.now(UTC) + timedelta(minutes=5),
        lambda: datetime.now(timezone(timedelta(hours=-5))) + timedelta(minutes=1),
        lambda: "2026-01-01T00:00:00Z",
        lambda: None,
    ],
    ids=["naive", "future utc", "future other zone", "string", "none"],
)
def test_evidence_refuses_a_naive_future_or_missing_read_at(make_read_at: Any) -> None:
    with pytest.raises(InvalidValue):
        PermissionEvidence(["public"], make_read_at())


def test_evidence_has_no_defaults() -> None:
    parameters = inspect.signature(PermissionEvidence).parameters
    assert set(parameters) == {"principals", "read_at", "at_one_moment"}
    empty = inspect.Parameter.empty
    assert parameters["principals"].default is empty
    assert parameters["read_at"].default is empty
    # The one default (M12-99 decision 9) is the strict value: the core then reads twice.
    assert parameters["at_one_moment"].default is False
    with pytest.raises(TypeError):
        PermissionEvidence()  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        PermissionEvidence(["public"])  # type: ignore[call-arg]


def test_replace_validates_evidence_again() -> None:
    evidence = PermissionEvidence(["public"], NOW)
    with pytest.raises(InvalidValue):
        dataclasses.replace(evidence, read_at=datetime(2026, 1, 1))


def test_evidence_repr_hides_the_principals() -> None:
    evidence = PermissionEvidence([SENTINEL], NOW)
    assert SENTINEL not in repr(evidence) + str(evidence)


def test_check_namespaces_allows_own_namespaces_and_public() -> None:
    check_namespaces(PermissionEvidence(["web:site/a", "public"], NOW), frozenset({"web"}))


@pytest.mark.parametrize("principal", ["github:team/x", "webx:site/a"])
def test_check_namespaces_refuses_spoofed_namespaces(principal: str) -> None:
    with pytest.raises(ContractViolation) as info:
        check_namespaces(PermissionEvidence([principal, "public"], NOW), frozenset({"web"}))
    assert principal not in str(info.value)


def test_check_namespaces_refuses_reserved_principals_slipped_in() -> None:
    evidence = PermissionEvidence(["public"], NOW)
    object.__setattr__(evidence, "principals", frozenset({Principal("service:indexer/x")}))
    with pytest.raises(ContractViolation):
        check_namespaces(evidence, frozenset({"service"}))


# --- the module as a whole ------------------------------------------------------------------------


def test_the_connector_api_exports_the_whole_contract() -> None:
    for name in api.__all__:
        assert hasattr(api, name), name
    for name in ("Connector", "Source", "SecretReader", "parse_principal", "register", "get"):
        assert name in api.__all__


def test_time_fields_are_datetimes() -> None:
    assert get_type_hints(FetchedItem)["fetched_at"] is datetime
    assert get_type_hints(PermissionEvidence)["read_at"] is datetime


CONNECTOR_MODULES = [
    *sorted(CORE.glob("connector_*.py")),
    CORE / "principals.py",
    CORE / "secret_refs.py",
]


@pytest.mark.parametrize("path", CONNECTOR_MODULES, ids=lambda p: p.name)
def test_no_connector_module_decides_access_or_defaults_to_public(path: Path) -> None:
    """ADR 0003 rule 2 and D5: no ``can_read``-style helper, and ``public`` is never a default."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            name = node.name.lower()
            assert not name.startswith(("can_", "may_", "allow", "grant")), node.name
            assert "visible" not in name, node.name
            assert "has_access" not in name, node.name
            defaults = [*node.args.defaults, *node.args.kw_defaults]
            for default in defaults:
                assert not (isinstance(default, ast.Constant) and default.value == "public")
                assert not (isinstance(default, ast.Name) and default.id == "PUBLIC")
        if isinstance(node, ast.AnnAssign) and node.value is not None:
            assert not (isinstance(node.value, ast.Constant) and node.value.value == "public")


@pytest.mark.parametrize("path", CONNECTOR_MODULES, ids=lambda p: p.name)
def test_evidence_is_never_named_after_the_table(path: Path) -> None:
    """Amendment 6: a variable holding evidence is named ``evidence``."""
    assert "permission_evidence" not in path.read_text(encoding="utf-8")
