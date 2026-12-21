"""``parse_scip`` on synthetic indexes (M09-7 criteria 1, 2 and 6). Every index below is
invented here and written by the test encoder (spec D12); no indexer was run."""

from __future__ import annotations

import pytest

from brain.extraction import LineAnchor
from brain.references import (
    MAX_REFERENCES,
    TARGET_PREFIXES,
    InvalidReference,
    Parsed,
    Reference,
    ScipIndex,
    parse_scip,
)
from tests.references.scip_support import (
    DEFINITION,
    IMPORT,
    PKG,
    READ_ACCESS,
    WRITE_ACCESS,
    document,
    index,
    occurrence,
)

API = PKG + "api 1.0.0 "
SERVICE = PKG + "service 1.0.0 "
GREETER = API + "org/example/demo/api/Greeter#"
GREETING = API + "org/example/demo/api/Greeting#"
IMPL = SERVICE + "org/example/demo/service/GreeterImpl#"
GREET = IMPL + "greet()."
COUNT = IMPL + "count."
API_FILE = "api/src/main/java/org/example/demo/api/Greeter.java"
RECORD_FILE = "api/src/main/java/org/example/demo/api/Greeting.java"
IMPL_FILE = "service/src/main/java/org/example/demo/service/GreeterImpl.java"


def ref(kind: str, symbol: str, first: int, last: int | None = None) -> Reference:
    return Reference(kind, "scip:" + symbol, LineAnchor(first, last or first))


def project() -> bytes:
    api = document(API_FILE, [occurrence((2, 17, 24), GREETER, DEFINITION)])
    record = document(RECORD_FILE, [occurrence((5, 14, 6, 1), GREETING, DEFINITION)])
    impl = document(
        IMPL_FILE,
        [
            occurrence((1, 7, 40), GREETER, IMPORT),
            occurrence((4, 13, 24), IMPL, DEFINITION),
            occurrence((4, 36, 43), GREETER),
            occurrence((6, 18, 23), GREET, DEFINITION),
            occurrence((7, 15, 20), "local 4", DEFINITION),
            occurrence((8, 19, 27), GREETING, READ_ACCESS),
            occurrence((9, 8, 13), COUNT, WRITE_ACCESS),
            occurrence((8, 19, 27), GREETING, READ_ACCESS),  # a duplicate collapses
        ],
    )
    return index([api, record, impl])


EXPECTED = {
    API_FILE: Parsed((ref("scip_definition", GREETER, 3),)),
    RECORD_FILE: Parsed((ref("scip_definition", GREETING, 6, 7),)),
    IMPL_FILE: Parsed(
        (
            ref("scip_reference", GREETER, 2),
            ref("scip_definition", IMPL, 5),
            ref("scip_reference", GREETER, 5),
            ref("scip_definition", GREET, 7),
            ref("scip_reference", GREETING, 9),
            ref("scip_reference", COUNT, 10),
        ),
        (("local", 1),),
    ),
}


def test_the_synthetic_project() -> None:
    result = parse_scip(project())
    assert result.documents == tuple(EXPECTED.items())
    assert result.dropped == ()


def test_the_project_below_a_base_directory() -> None:
    result = parse_scip(project(), base="services/api")
    assert result == ScipIndex(
        tuple((f"services/api/{path}", parsed) for path, parsed in EXPECTED.items())
    )


def test_two_projects_meet_on_the_symbol() -> None:
    defines = parse_scip(index([document(API_FILE, [occurrence((2, 0, 4), GREETER, DEFINITION)])]))
    uses = parse_scip(
        index([document(IMPL_FILE, [occurrence((3, 0, 4), GREETER)])]), base="services/other"
    )
    (defined_path, defined), (used_path, used) = defines.documents[0], uses.documents[0]
    assert defined_path == API_FILE
    assert used_path == "services/other/" + IMPL_FILE
    assert defined.references[0].kind == "scip_definition"
    assert used.references[0].kind == "scip_reference"
    assert defined.references[0].target == used.references[0].target == "scip:" + GREETER


@pytest.mark.parametrize(
    ("roles", "kind"),
    [
        (0, "scip_reference"),
        (IMPORT, "scip_reference"),
        (WRITE_ACCESS, "scip_reference"),
        (0x40, "scip_reference"),  # ForwardDefinition
        (DEFINITION, "scip_definition"),
        (DEFINITION | READ_ACCESS, "scip_definition"),
        (DEFINITION | IMPORT, "scip_definition"),
        (0x10 | DEFINITION, "scip_definition"),
    ],
)
def test_the_definition_role_is_a_bit(roles: int, kind: str) -> None:
    data = index([document("A.java", [occurrence((0, 0, 1), GREETER, roles)])])
    assert parse_scip(data).documents[0][1].references[0].kind == kind


@pytest.mark.parametrize("kind", ["scip_definition", "scip_reference"])
def test_kind_prefix(kind: str) -> None:
    assert TARGET_PREFIXES[kind] == "scip:"
    assert Reference(kind, "scip:" + GREETER, LineAnchor(1, 1)).kind == kind
    for target in ("scip:", "path:" + GREETER, GREETER):
        with pytest.raises(InvalidReference):
            Reference(kind, target, LineAnchor(1, 1))


@pytest.mark.parametrize(
    ("base", "path", "joined"),
    [
        ("a", "../x.java", "x.java"),
        ("", "x.java", "x.java"),
        ("a/b", "c/../d.java", "a/b/d.java"),
        ("", "./x.java", "x.java"),
    ],
)
def test_document_paths_are_joined_to_the_base(base: str, path: str, joined: str) -> None:
    result = parse_scip(index([document(path, [occurrence((0, 0, 1), GREETER)])]), base=base)
    assert [p for p, _ in result.documents] == [joined]


@pytest.mark.parametrize(
    "path",
    [
        "../x.java",
        "/abs.java",
        "a\\b.java",
        "a//b.java",
        b"\xff.java",
        "",
        None,
        "a\nb.java",
        "a:b.java",
        ".",
        "a/..",
        "x/ .java",
        "é.java",
        "x" * 1100,
    ],
)
def test_a_bad_document_path_drops_the_document(path: str | bytes | None) -> None:
    good = document("ok.java", [occurrence((0, 0, 1), GREETER)])
    bad = document(path, [occurrence((0, 0, 1), GREETER)] * 3)
    result = parse_scip(index([bad, good, bad]))
    assert [p for p, _ in result.documents] == ["ok.java"]
    assert result.dropped == (("path", 2),)


def test_documents_with_the_same_path_are_merged() -> None:
    first = document("a/../A.java", [occurrence((0, 0, 1), GREETER), occurrence((1, 0, 1), IMPL)])
    other = document("B.java", [occurrence((0, 0, 1), IMPL)])
    again = document("A.java", [occurrence((1, 0, 1), IMPL), occurrence((2, 0, 1), GREET)])
    result = parse_scip(index([first, other, again]))
    assert [p for p, _ in result.documents] == ["A.java", "B.java"]
    assert result.documents[0][1].references == (
        ref("scip_reference", GREETER, 1),
        ref("scip_reference", IMPL, 2),
        ref("scip_reference", GREET, 3),
    )


def test_a_document_of_dropped_occurrences_is_still_listed() -> None:
    data = index([document("A.java", [occurrence((0, 0, 1), "local 1"), occurrence((), GREETER)])])
    assert parse_scip(data).documents == (("A.java", Parsed((), (("local", 1), ("range", 1)))),)


def test_references_are_bounded_per_document() -> None:
    many = [occurrence((n, 0, 1), GREETER) for n in range(MAX_REFERENCES + 5)]
    parsed = parse_scip(index([document("A.java", many)])).documents[0][1]
    assert len(parsed.references) == MAX_REFERENCES
    assert parsed.truncated
    exact = [occurrence((n, 0, 1), GREETER) for n in range(MAX_REFERENCES)]
    assert not parse_scip(index([document("A.java", exact * 2)])).documents[0][1].truncated


def test_the_result_is_deterministic_and_pure() -> None:
    assert parse_scip(project()) == parse_scip(project())


def test_bad_arguments() -> None:
    class Text(str):
        pass

    for base in (Text(""), Text("a"), "/a", "a/", "a//b", "..", "a\\b", "é", "x" * 1100, ".", 5):
        with pytest.raises(InvalidReference):
            parse_scip(project(), base=base)  # type: ignore[arg-type]


def test_scip_index_is_validated() -> None:
    parsed = Parsed(())

    class Text(str):
        pass

    good = ScipIndex((("a", parsed), ("b", parsed)), (("path", 1),))
    assert good.documents[1][0] == "b"
    bad: list[tuple[object, object]] = [
        ([("a", parsed)], ()),
        ((["a", parsed],), ()),
        ((("a", parsed, 1),), ()),
        (((Text("a"), parsed),), ()),
        (((1, parsed),), ()),
        ((("a", "not parsed"),), ()),
        ((("a", parsed), ("a", parsed)), ()),
        ((), [("path", 1)]),
        ((), (("nope", 1),)),
        ((), (("path", 0),)),
        ((), (("range", 1), ("path", 1))),
        ((), (("path", True),)),
    ]
    for documents, dropped in bad:
        with pytest.raises(InvalidReference):
            ScipIndex(documents, dropped)  # type: ignore[arg-type]
